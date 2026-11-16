"""One physical catalog, exercised through both knowledge implementations."""
from concurrent.futures import ThreadPoolExecutor
import json
import sqlite3

import pytest

from harness.compat.catalog_bridge import SharedCatalog, notes_for_resources, relation_identity_for
from harness.knowledge import annotation_store, join_store as knowledge_manager
from harness.data.service import DataService
from harness.data.sources import Source
from harness.telemetry.context import TelemetryContext, context_scope


@pytest.fixture
def catalog(tmp_path):
    business = tmp_path / 'business.sqlite3'
    with sqlite3.connect(business) as db:
        db.execute('CREATE TABLE suppliers(id INTEGER PRIMARY KEY, name TEXT)')
        db.execute('CREATE TABLE invoices(id INTEGER PRIMARY KEY, supplier_id INTEGER)')
    service = DataService(tmp_path / 'state', [Source('business', 'sqlite', str(business)),
                                              Source('other', 'sqlite', str(business))])
    bridge = SharedCatalog(service)
    bridge.install()
    with context_scope(TelemetryContext(service.workspace, service.workspace, actor_id='test-author')):
        yield service, bridge, business


def rows(service, sql, parameters=()):
    with service._connect() as db:
        return [dict(row) for row in db.execute(sql, parameters)]


def test_graph_refresh_synchronizes_knowledge_once_and_keeps_column_index_current(catalog, monkeypatch):
    import harness.compat.catalog_bridge as projection
    service, _, business = catalog
    service.refresh('business')
    notes = annotation_store.AnnotationStore(str(service.path), sources=service.sources)
    notes.add('schema', 'business', 'main', 'warning', 'Schema-wide user knowledge')
    service.relate('data://business/main/invoices', 'data://business/main/suppliers', 'join', 'user',
                   {'columns': ['supplier_id', 'id']})
    previous_notes = rows(service, 'SELECT * FROM annotations ORDER BY id')
    previous_joins = rows(service, 'SELECT * FROM join_catalog ORDER BY id')
    original, flushes = projection._execute_script, []

    def measured(connection, script):
        if script == projection._SYNC_NOTES + projection._SYNC_JOINS:
            flushes.append(1)
            assert connection.in_transaction
            assert connection.execute('SELECT count(*) FROM shared_catalog_guard').fetchone()[0] == 1
        return original(connection, script)

    monkeypatch.setattr(projection, '_execute_script', measured)
    with sqlite3.connect(business) as db:
        db.execute('CREATE TABLE deliveries(id INTEGER PRIMARY KEY, delivery_label TEXT)')
    service.refresh('business')
    assert len(flushes) == 1
    current_notes = rows(service, 'SELECT * FROM annotations ORDER BY id')
    assert all(note in current_notes for note in previous_notes) and len(current_notes) == 3
    assert rows(service, 'SELECT * FROM join_catalog ORDER BY id') == previous_joins
    assert rows(service, "SELECT column_name FROM column_metadata WHERE table_name='deliveries' ORDER BY column_name") == [
        {'column_name': 'delivery_label'}, {'column_name': 'id'}]
    assert not rows(service, 'SELECT * FROM shared_catalog_guard')


def test_failed_graph_projection_rolls_back_history_knowledge_columns_and_guard(catalog, monkeypatch):
    import harness.data.relationships as relationships
    service, _, business = catalog
    service.refresh('business')
    annotation_store.AnnotationStore(str(service.path), sources=service.sources).add('schema', 'business', 'main', 'warning', 'Preserve this')
    tables = ('resources', 'annotations', 'data_annotations', 'shared_annotation_map', 'graph_snapshots',
              'graph_nodes', 'graph_edges', 'column_metadata', 'column_index_status')
    before = {table: rows(service, 'SELECT * FROM ' + table + ' ORDER BY rowid') for table in tables}
    with sqlite3.connect(business) as db:
        db.execute('CREATE TABLE deliveries(id INTEGER PRIMARY KEY, label TEXT)')

    def fail_after_knowledge_flush(connection, snapshot):
        assert connection.execute("SELECT count(*) FROM annotations WHERE resource LIKE '%/deliveries'").fetchone()[0] == 1
        raise RuntimeError('Synthetic relation ingestion failure')

    monkeypatch.setattr(relationships, 'ingest_observations', fail_after_knowledge_flush)
    with pytest.raises(RuntimeError, match='Synthetic relation ingestion failure'):
        service.refresh('business')
    assert {table: rows(service, 'SELECT * FROM ' + table + ' ORDER BY rowid') for table in tables} == before
    assert not rows(service, 'SELECT * FROM shared_catalog_guard')


def test_nested_resource_batch_keeps_outer_guard_until_single_outer_flush(catalog, monkeypatch):
    import harness.compat.catalog_bridge as projection
    service, bridge, _ = catalog
    snapshot = service.connector_registry.get('business').discover()
    original, flushes = projection._execute_script, []

    def measured(connection, script):
        if script == projection._SYNC_NOTES + projection._SYNC_JOINS:
            flushes.append(1)
        return original(connection, script)

    monkeypatch.setattr(projection, '_execute_script', measured)
    with service._connect() as db:
        db.execute('BEGIN IMMEDIATE')
        with bridge.resource_projection(db):
            service.graph_store.ingest(snapshot, project=service._project_graph, connection=db)
            assert not flushes
            assert db.execute('SELECT count(*) FROM shared_catalog_guard').fetchone()[0] == 1
        assert flushes == [1]
        assert db.execute('SELECT count(*) FROM shared_catalog_guard').fetchone()[0] == 0


def test_annotations_flow_both_ways_with_explicit_approval_and_deletion(catalog):
    service, bridge, _ = catalog
    service.refresh('business')
    resource = 'data://business/main/suppliers'
    note = service.annotate(resource, 'Supplier alias', 'alias', 'review provenance')
    legacy = rows(service, 'SELECT * FROM data_annotations')[0]
    assert legacy['content'] == 'Supplier alias' and legacy['confirmations'] == 0
    assert legacy['confirmed_by'] == ''
    store = annotation_store.AnnotationStore(str(service.path), sources=service.sources)
    assert 'Supplier alias' in store.search('Supplier')
    store.confirm(legacy['id'], 'reviewer')
    native = rows(service, 'SELECT * FROM annotations WHERE id=?', (note['id'],))[0]
    assert native['status'] == 'confirmed' and native['provenance'] == 'review provenance'
    with service._connect() as db:
        db.execute('UPDATE data_annotations SET content=? WHERE id=?', ('Renamed supplier rule', legacy['id']))
    assert rows(service, 'SELECT text FROM annotations')[0]['text'] == 'Renamed supplier rule'
    store.delete(legacy['id'])
    assert not rows(service, 'SELECT * FROM annotations')
    assert not rows(service, 'SELECT * FROM shared_annotation_map')
    assert 'ajoutée' in store.add('table', 'business', 'main', 'warning', 'New warning', table_name='suppliers')
    native = rows(service, 'SELECT * FROM annotations')[0]
    assert native['status'] == 'proposed'  # Legacy's default count=1 is not approval.
    service.confirm(native['id'])
    assert rows(service, 'SELECT confirmed_by FROM data_annotations')[0]['confirmed_by']
    with service._connect() as db:
        db.execute('DELETE FROM annotations WHERE id=?', (native['id'],))
    assert not rows(service, 'SELECT * FROM data_annotations')
    assert bridge.report()['unprojected_native_annotations'] == 0


def test_schema_and_column_scopes_survive_future_discovery_and_active_changes(catalog):
    service, bridge, business = catalog
    store = annotation_store.AnnotationStore(str(service.path), sources=service.sources)
    store.add('schema', 'business', 'main', 'rule', 'Schema rule')
    store.add('column', 'business', 'main', 'warning', 'Identifier warning',
              table_name='suppliers', column_name='id')
    assert bridge.report()['unresolved_legacy_annotation_scopes'] == 2
    service.refresh('business')
    with service._connect() as db:
        notes = notes_for_resources(db, ['data://business/main/suppliers'])
    assert {(note['scope'], note['column_name'], note['text']) for note in notes} == {
        ('schema', '', 'Schema rule'), ('column', 'id', 'Identifier warning')}
    column_note = next(note for note in notes if note['scope']=='column')
    assert column_note['resource'].startswith('column://')
    with sqlite3.connect(business) as db:
        db.execute('CREATE TABLE later(id INTEGER)')
    service.refresh('business')
    with service._connect() as db:
        later = notes_for_resources(db, ['data://business/main/later'])
    assert len(later)==1 and later[0]['scope']=='schema'
    legacy_id = later[0]['legacy_annotation_id']
    with service._connect() as db:
        db.execute('UPDATE data_annotations SET active=0 WHERE id=?', (legacy_id,))
    assert all(row['text'] != 'Schema rule' for row in rows(service, 'SELECT * FROM annotations'))
    with service._connect() as db:
        db.execute('UPDATE data_annotations SET active=1 WHERE id=?', (legacy_id,))
    assert sum(row['text']=='Schema rule' for row in rows(service, 'SELECT * FROM annotations')) == 3
    assert bridge.report()['unresolved_legacy_annotation_scopes'] == 0


def test_legacy_join_reaches_native_and_health_updates_do_not_duplicate_it(catalog):
    service, bridge, _ = catalog
    joins = knowledge_manager.JoinCatalog(str(service.path), sources=service.sources)
    added = joins.add('main','invoices','supplier_id','main','suppliers','id','N:1',
                       source_db='business',target_db='business')
    assert 'ajoutée' in added
    assert bridge.report()['unresolved_legacy_joins']==1
    service.refresh('business')
    native = rows(service, 'SELECT * FROM relations')[0]
    assert native['source']=='data://business/main/invoices'
    assert json.loads(native['details_json'])['columns'] == ['supplier_id','id']
    legacy = rows(service,'SELECT * FROM join_catalog')[0]
    with service._connect() as db:
        db.execute("UPDATE join_catalog SET healthy=0,health_details='orphan measured' WHERE id=?", (legacy['id'],))
        assert relation_identity_for(db, native['source'], native['target'], 'join',
                                     {'columns':['supplier_id','id']}) == native['identity']
    updated = rows(service, 'SELECT * FROM relations')[0]
    assert updated['id']==native['id']
    assert json.loads(updated['details_json'])['healthy']==0
    assert 'orphan measured' in updated['details_json']
    refreshed=service.relate(native['source'],native['target'],'join','native follow-up',
                             {'columns':['supplier_id','id'],'notes':'Reviewed via native interface'})
    assert refreshed['id']==native['id'] and len(rows(service,'SELECT * FROM relations'))==1
    assert rows(service,'SELECT notes FROM join_catalog')[0]['notes']=='Reviewed via native interface'
    joins.delete(legacy['id'])
    assert not rows(service,'SELECT * FROM relations')
    assert not rows(service,'SELECT * FROM shared_join_map')


def test_native_join_projection_and_deletion_preserve_provenance(catalog):
    service, _, _ = catalog
    service.refresh('business')
    result = service.relate('data://business/main/invoices','data://business/main/suppliers',
                             'join','reviewed declaration',{'columns':['supplier_id','id']})
    legacy = rows(service,'SELECT * FROM join_catalog')[0]
    assert legacy['source_db']=='business' and legacy['cardinality']=='unknown'
    assert legacy['healthy'] is None and legacy['context']=='reviewed declaration'
    with service._connect() as db:
        db.execute('UPDATE join_catalog SET notes=? WHERE id=?', ('Updated context',legacy['id']))
    relation = rows(service,'SELECT * FROM relations')[0]
    assert relation['id']==result['id'] and relation['provenance']=='reviewed declaration'
    assert json.loads(relation['details_json'])['notes']=='Updated context'
    with service._connect() as db:
        db.execute('DELETE FROM relations WHERE id=?', (result['id'],))
    assert not rows(service,'SELECT * FROM join_catalog')


def test_nonrepresentable_composite_stays_native_and_namespace_collision_is_explicit(catalog):
    service, bridge, _ = catalog
    service.refresh('business')
    service.refresh('other')
    service.relate('data://business/main/invoices','data://business/main/suppliers',
                   'join','composite declaration',{'columns':[['supplier_id','id'],['id','id']]})
    assert not rows(service,'SELECT * FROM join_catalog')
    assert bridge.report()['unprojected_native_joins']==1
    service.relate('data://business/main/invoices','data://business/main/suppliers',
                   'join','single pair',{'columns':['supplier_id','id']})
    with pytest.raises(sqlite3.IntegrityError, match='collide across data sources'):
        service.relate('data://other/main/invoices','data://other/main/suppliers',
                       'join','another source',{'columns':['supplier_id','id']})
    assert len(rows(service,'SELECT * FROM relations'))==2
    joins = knowledge_manager.JoinCatalog(str(service.path), sources=service.sources)
    with pytest.raises(sqlite3.IntegrityError, match='collide across data sources'):
        joins.add('main','invoices','supplier_id','main','suppliers','id','N:1',
                  source_db='other',target_db='other')
    assert len(rows(service,'SELECT * FROM join_catalog'))==1


def test_projection_rolls_back_with_writer_and_does_not_leave_guard_rows(catalog):
    service, _, _ = catalog
    service.refresh('business')
    with pytest.raises(RuntimeError):
        with service._connect() as db:
            db.execute('''INSERT INTO data_annotations(scope,db,schema_name,table_name,category,content)
                        VALUES('table','business','main','suppliers','warning','rollback marker')''')
            assert db.execute('SELECT count(*) FROM annotations').fetchone()[0]==1
            assert not rows(service, 'SELECT * FROM annotations')
            raise RuntimeError('Rollback the whole write')
    assert not rows(service,'SELECT * FROM annotations')
    assert not rows(service,'SELECT * FROM data_annotations')
    assert not rows(service,'SELECT * FROM shared_catalog_guard')
    assert not rows(service,'SELECT * FROM shared_annotation_map')


def test_concurrent_native_and_legacy_notes_share_one_catalog(catalog):
    service, bridge, _ = catalog
    service.refresh('business')
    def native():
        for index in range(12):
            service.annotate('data://business/main/suppliers',f'native {index}','tip','native review')
    def legacy():
        store = annotation_store.AnnotationStore(str(service.path), sources=service.sources)
        with context_scope(TelemetryContext(service.workspace, service.workspace, actor_id='test-author')):
            for index in range(12):
                assert 'ajoutée' in store.add('table','business','main','tip',f'legacy {index}',table_name='suppliers')
    with ThreadPoolExecutor(max_workers=2) as pool:
        futures=[pool.submit(native),pool.submit(legacy)]
        for future in futures:
            future.result()
    assert len(rows(service,'SELECT * FROM annotations'))==24
    assert len(rows(service,'SELECT * FROM data_annotations'))==24
    assert len(rows(service,'SELECT * FROM shared_annotation_map'))==24
    assert not rows(service,'SELECT * FROM shared_catalog_guard')
    before=rows(service,'SELECT * FROM annotations ORDER BY id')
    bridge.install()
    assert rows(service,'SELECT * FROM annotations ORDER BY id')==before


def test_legacy_approval_immediately_updates_native_search_and_concurrent_votes(catalog):
    service, _, _ = catalog
    service.refresh('business')
    resource='data://business/main/suppliers'
    service.annotate(resource,'Supplier alias uniqueword','alias','review')
    legacy_id=rows(service,'SELECT id FROM data_annotations')[0]['id']
    assert not service.search('uniqueword')['matches']
    def confirm(author):
        store=annotation_store.AnnotationStore(str(service.path), sources=service.sources)
        for _ in range(8):
            store.confirm(legacy_id,author)
    with ThreadPoolExecutor(max_workers=2) as pool:
        futures=[pool.submit(confirm,'reviewer-a'),pool.submit(confirm,'reviewer-b')]
        for future in futures:
            future.result()
    assert rows(service,'SELECT confirmations FROM data_annotations')[0]['confirmations']==16
    assert rows(service,'SELECT status FROM annotations')[0]['status']=='confirmed'
    assert resource in {item['resource'] for item in service.search('uniqueword')['matches']}


def test_native_column_endpoints_survive_legacy_health_update(catalog):
    service, _, _ = catalog
    service.refresh('business')
    source='column://business/main/invoices/supplier_id'
    target='column://business/main/suppliers/id'
    relation=service.relate(source,target,'join','declared column relation')
    legacy=rows(service,'SELECT * FROM join_catalog')[0]
    with service._connect() as db:
        db.execute('UPDATE join_catalog SET healthy=1 WHERE id=?',(legacy['id'],))
    native=rows(service,'SELECT * FROM relations WHERE id=?',(relation['id'],))[0]
    assert (native['source'],native['target'])==(source,target)
    assert json.loads(native['details_json'])['healthy']==1


def test_schema_note_confirmed_natively_keeps_its_schema_scope(catalog):
    service, _, _ = catalog
    service.refresh('business')
    store=annotation_store.AnnotationStore(str(service.path), sources=service.sources)
    store.add('schema','business','main','rule','Whole schema rule')
    notes=rows(service,'SELECT * FROM annotations')
    assert len(notes)==2 and all(row['status']=='proposed' for row in notes)
    service.confirm(notes[0]['id'])
    assert rows(service,'SELECT scope FROM data_annotations')==[{'scope':'schema'}]
    assert all(row['status']=='confirmed' for row in rows(service,'SELECT * FROM annotations'))


def test_install_projects_preexisting_native_and_historical_notes_without_losing_ids(tmp_path):
    source=tmp_path/'business.sqlite3'
    with sqlite3.connect(source) as db:
        db.execute('CREATE TABLE suppliers(id INTEGER)')
    service=DataService(tmp_path/'state',[Source('business','sqlite',str(source))])
    service.refresh('business')
    native=service.annotate('data://business/main/suppliers','Native before install','tip','native provenance')
    store=annotation_store.AnnotationStore(str(service.path), sources=service.sources)
    store.add('table','business','main','rule','Historical before install',table_name='suppliers')
    before=rows(service,'SELECT id FROM data_annotations')[0]['id']
    SharedCatalog(service).install()
    assert len(rows(service,'SELECT * FROM annotations'))==2
    assert rows(service,'SELECT id FROM annotations WHERE text=?',('Native before install',))[0]['id']==native['id']
    assert rows(service,'SELECT id FROM data_annotations WHERE content=?',('Historical before install',))[0]['id']==before
    assert 'Native before install' in store.search('Native')
    assert 'Historical before install' in store.search('Historical')


def test_native_annotation_duplicate_cannot_silently_merge_provenance(catalog):
    service, _, _ = catalog
    service.refresh('business')
    service.annotate('data://business/main/suppliers','Same fact','tip','first provenance')
    with pytest.raises(sqlite3.IntegrityError):
        service.annotate('data://business/main/suppliers','Same fact','tip','second provenance')
    assert len(rows(service,'SELECT * FROM annotations'))==1
    assert rows(service,'SELECT provenance FROM annotations')[0]['provenance']=='first provenance'


def test_old_annotation_storage_gains_repairable_fts_without_losing_notes(tmp_path):
    source=tmp_path/'business.sqlite3'
    with sqlite3.connect(source) as db:
        db.execute('CREATE TABLE suppliers(id INTEGER)')
    service=DataService(tmp_path/'state',[Source('business','sqlite',str(source))])
    service.refresh('business')
    store=annotation_store.AnnotationStore(str(service.path), sources=service.sources)
    store.add('table','business','main','rule','Retained older storage',table_name='suppliers')
    with service._connect() as db:
        for name in ('annot_fts_ai','annot_fts_ad','annot_fts_au'):
            db.execute('DROP TRIGGER '+name)
        db.execute('DROP TABLE data_annotations_fts')
        db.execute('ALTER TABLE data_annotations DROP COLUMN search_text')
    SharedCatalog(service).install()
    assert 'Retained older storage' in store.search('older')
    assert rows(service,'SELECT text FROM annotations')==[{'text':'Retained older storage'}]


def test_incomplete_multi_column_shape_is_not_flattened_to_a_fake_pair(catalog):
    service,bridge,_=catalog
    service.refresh('business')
    service.relate('data://business/main/invoices','data://business/main/suppliers','join',
                   'multi-column declaration',{'columns':['supplier_id','id','other']})
    assert not rows(service,'SELECT * FROM join_catalog')
    assert bridge.report()['unprojected_native_joins']==1


def test_install_does_not_overwrite_conflicting_preexisting_join_observations(tmp_path):
    source=tmp_path/'business.sqlite3'
    with sqlite3.connect(source) as db:
        db.execute('CREATE TABLE suppliers(id INTEGER)')
        db.execute('CREATE TABLE invoices(supplier_id INTEGER)')
    service=DataService(tmp_path/'state',[Source('business','sqlite',str(source))])
    service.refresh('business')
    native=service.relate('data://business/main/invoices','data://business/main/suppliers','join',
                          'native observation',{'columns':['supplier_id','id'],'cardinality':'1:1','healthy':True})
    joins=knowledge_manager.JoinCatalog(str(service.path), sources=service.sources)
    joins.add('main','invoices','supplier_id','main','suppliers','id','N:1',source_db='business',target_db='business')
    bridge=SharedCatalog(service)
    report=bridge.install()
    preserved=rows(service,'SELECT details_json FROM relations WHERE id=?',(native['id'],))[0]
    assert json.loads(preserved['details_json'])['cardinality']=='1:1'
    assert json.loads(preserved['details_json'])['healthy'] is True
    assert report['unprojected_native_joins']==1
    assert len(rows(service,'SELECT * FROM relations'))==2


def test_projection_is_removed_when_a_relation_becomes_nonrepresentable(catalog):
    service,bridge,_=catalog
    service.refresh('business')
    relation=service.relate('data://business/main/invoices','data://business/main/suppliers','join',
                            'declared',{'columns':['supplier_id','id']})
    with service._connect() as db:
        db.execute('UPDATE relations SET details_json=? WHERE id=?',
                   (json.dumps({'columns':[['a','b'],['c','d']]}),relation['id']))
    assert not rows(service,'SELECT * FROM join_catalog')
    assert bridge.report()['unprojected_native_joins']==1


def test_real_isolated_legacy_workers_use_the_canonical_catalog(catalog,tmp_path):
    from harness.compat import LegacyBridge
    service,_,_=catalog
    service.refresh('business')
    bridge=LegacyBridge(tmp_path/'client',data_service=service)
    search=bridge.call('search_columns',{'query':'supplier'})
    assert search.ok and 'suppliers' in search.data['text']
    note=bridge.call('doc_add',{'scope':'table','db':'business','schema_name':'main',
        'table_name':'suppliers','category':'warning','content':'isolatedworkerterm'},
        grants=('legacy','legacy.write'),idempotency_key='worker-note')
    assert note.ok,note.to_dict()
    legacy_id=rows(service,'SELECT id FROM data_annotations')[0]['id']
    assert rows(service,'SELECT status FROM annotations')[0]['status']=='proposed'
    approved=bridge.call('doc_confirm',{'annotation_id':legacy_id},
                         grants=('legacy','legacy.approve'),idempotency_key='worker-approval')
    assert approved.ok,approved.to_dict()
    assert 'data://business/main/suppliers' in {
        item['resource'] for item in service.search('isolatedworkerterm')['matches']}
    found=bridge.call('doc_search',{'query':'isolatedworkerterm'})
    assert found.ok and 'isolatedworkerterm' in found.data['text']
    removed=bridge.call('doc_delete',{'annotation_id':legacy_id},
                        grants=('legacy','legacy.write'),idempotency_key='worker-remove')
    assert removed.ok and not rows(service,'SELECT * FROM annotations')
