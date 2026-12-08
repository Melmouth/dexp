"""One SQL alias exposes an explicit set of schemas from one physical database."""
from contextlib import contextmanager

import pytest

from harness.connectors import SqlConnector, default_registry, postgres
from harness.data.sources import Source
from harness.graph import GraphStore


def catalog(monkeypatch, *, absent=None, fail=None, include_views=False, missing_definition=None):
    queries = []
    class Cursor:
        def __enter__(self): return self
        def __exit__(self,*args): return None
        def execute(self, statement, parameters=()):
            queries.append((statement, parameters))
            self.statement, self.parameters = statement, parameters
            if parameters == (fail,): raise RuntimeError('Metadata collection failed')
        def fetchone(self): return (self.parameters[0] != absent,)
        def fetchmany(self, limit):
            schema=self.parameters[0]
            if self.statement==postgres.RELATIONS_SQL:
                return [('records','r','id','integer',False,True,1,schema+' records',None)] + (
                    [('report','v','id','integer',True,False,None,None,None)] if include_views else [])
            if self.statement==postgres.FOREIGN_KEYS_SQL and schema=='work':
                return [('records_fk','records','business','records',['id'],['id'],True,'s','a','a')]
            if include_views and self.statement == postgres.VIEW_DEPENDENCIES_SQL:
                return [('report', 'work' if schema == 'business' else 'business', 'records')]
            if include_views and self.statement == postgres.VIEW_DEFINITIONS_SQL and schema != missing_definition:
                return [('report', 'v', 'SELECT id FROM ' + ('work' if schema == 'business' else 'business') + '.records;')]
            return []
    class Connection:
        def cursor(self): return Cursor()
    @contextmanager
    def connect(source):
        queries.append(('CONNECT',source.name))
        yield Connection()
    monkeypatch.setattr(Source,'connect',connect)
    return queries


def test_two_schemas_are_one_source_and_one_repeatable_read_snapshot(monkeypatch,tmp_path):
    queries=catalog(monkeypatch)
    connector=SqlConnector(Source('warehouse','postgres','READER_DSN','business'),schemas=['work','business'])
    snapshot=connector.discover()
    assert sum(item[0]=='CONNECT' for item in queries)==1
    assert sum(item[0].startswith('SET TRANSACTION') for item in queries)==1
    data={node.id:node for node in snapshot.nodes if node.kind=='dataset'}
    assert set(data)=={'data://warehouse/work/records','data://warehouse/business/records'}
    assert data['data://warehouse/business/records'].properties['comment']=='business records'
    assert data['data://warehouse/work/records'].properties['comment']=='work records'
    relation=next(edge for edge in snapshot.edges if edge.kind=='join')
    assert relation.source=='data://warehouse/work/records'
    assert relation.target=='data://warehouse/business/records'
    assert GraphStore(tmp_path/'graph.sqlite3').ingest(snapshot)


def test_multischema_deployed_sql_is_observed_after_metadata_in_the_same_transaction(monkeypatch):
    queries = catalog(monkeypatch, include_views=True)
    connector = SqlConnector(Source('warehouse', 'postgres', 'READER_DSN', 'business'),
                             schemas=['work', 'business'], include_view_sql=True)
    snapshot = connector.discover()
    search_path_index = next(i for i, (query, _) in enumerate(queries)
                             if query == 'SET LOCAL search_path = pg_catalog')
    assert all(i < search_path_index for i, (query, _) in enumerate(queries)
               if query in {postgres.RELATIONS_SQL, postgres.FOREIGN_KEYS_SQL, postgres.VIEW_DEPENDENCIES_SQL})
    assert queries[search_path_index + 1:] == [(postgres.VIEW_DEFINITIONS_SQL, ('work',)),
                                              (postgres.VIEW_DEFINITIONS_SQL, ('business',))]
    assert sum(query == 'CONNECT' for query, _ in queries) == 1
    assert {node.id for node in snapshot.nodes if node.kind == 'operation'} == {
        'etl://warehouse/views/business/report', 'etl://warehouse/views/work/report'}
    assert {(edge.source, edge.target) for edge in snapshot.edges if edge.kind == 'reads'} == {
        ('data://warehouse/work/records', 'etl://warehouse/views/business/report'),
        ('data://warehouse/business/records', 'etl://warehouse/views/work/report')}


def test_missing_definition_in_later_schema_preserves_previous_complete_catalog(monkeypatch, tmp_path):
    catalog(monkeypatch, include_views=True)
    connector = SqlConnector(Source('warehouse', 'postgres', 'READER_DSN', 'business'),
                             schemas=['work', 'business'], include_view_sql=True)
    store = GraphStore(tmp_path / 'graph.sqlite3')
    first = connector.discover()
    store.ingest(first)
    catalog(monkeypatch, include_views=True, missing_definition='business')
    with pytest.raises(ValueError, match='every observed view definition'):
        store.ingest(connector.discover())
    assert len(store.snapshots()) == 1


@pytest.mark.parametrize('failure',['absent','failing'])
def test_any_failed_or_missing_schema_preserves_the_previous_catalog(monkeypatch,tmp_path,failure):
    catalog(monkeypatch)
    connector=SqlConnector(Source('warehouse','postgres','READER_DSN','business'),schemas=['work','business'])
    store=GraphStore(tmp_path/'graph.sqlite3')
    first=connector.discover();store.ingest(first)
    catalog(monkeypatch,absent='business' if failure=='absent' else None,
            fail='business' if failure=='failing' else None)
    with pytest.raises((ValueError,RuntimeError)):
        connector.discover()
    assert len(store.snapshots())==1


@pytest.mark.parametrize('schemas',[[],['other'],['business','business'],['business',None],['business',[]],'business'])
def test_invalid_namespace_configuration_never_opens_a_source(tmp_path,monkeypatch,schemas):
    monkeypatch.setattr(Source,'connect',lambda *a:pytest.fail('Invalid settings opened a source'))
    with pytest.raises(ValueError):
        default_registry().create('warehouse',{'driver':'postgres','location':'READER_DSN',
            'schema':'business','schemas':schemas},tmp_path)


def test_profile_uses_the_requested_admitted_schema(monkeypatch):
    seen=[]
    monkeypatch.setattr(Source,'columns',lambda source,table:seen.append((source.namespace,table)) or [{'name':'id'}])
    monkeypatch.setattr(Source,'query',lambda source,sql,limit: {'rows':[[2,2]],'truncated':False})
    connector=SqlConnector(Source('warehouse','postgres','READER_DSN','business'),schemas=['work','business'])
    result=connector.profile('data://warehouse/work/records')
    assert result['row_count']==2 and seen==[('work','records')]
    with pytest.raises(ValueError):connector.profile('data://warehouse/private/records')


def test_namespace_scope_is_part_of_identity_without_source_io(tmp_path,monkeypatch):
    from harness.product.source_identity import identities
    monkeypatch.setenv('READER_DSN','host=127.0.0.1 port=5432 dbname=warehouse user=reader')
    settings={'driver':'postgres','location':'READER_DSN','schema':'business'}
    old=identities({'warehouse':settings},tmp_path)
    first=identities({'warehouse':dict(settings,schemas=['business','work'])},tmp_path)
    reordered=identities({'warehouse':dict(settings,schemas=['work','business'])},tmp_path)
    smaller=identities({'warehouse':dict(settings,schemas=['business'])},tmp_path)
    assert first==reordered and first!=smaller and old!=first


def test_automatic_discovery_tracks_added_and_removed_schemas_atomically(monkeypatch):
    available=['business','work']
    queries=catalog(monkeypatch)
    original=Source.connect
    @contextmanager
    def connect(source):
        with original(source) as connection:
            cursor=connection.cursor()
            fetch=cursor.fetchmany
            cursor.fetchmany=lambda limit: [(name,) for name in available] if cursor.statement==postgres.SCHEMAS_SQL else fetch(limit)
            connection.cursor=lambda:cursor
            yield connection
    monkeypatch.setattr(Source,'connect',connect)
    connector=SqlConnector(Source('warehouse','postgres','READER_DSN','business'),schemas='accessible')
    first=connector.discover()
    assert {node.namespace for node in first.nodes}=={'business','work'}
    available[:]=['business','new_business']
    second=connector.discover()
    assert {node.namespace for node in second.nodes}=={'business','new_business'}
    assert connector.namespaces==('business','new_business')
    assert any(statement==postgres.SCHEMAS_SQL for statement,_ in queries)


def test_automatic_mode_identity_is_stable_as_structure_changes(tmp_path,monkeypatch):
    from harness.product.source_identity import identities
    monkeypatch.setenv('READER_DSN','host=localhost dbname=warehouse user=reader')
    settings={'driver':'postgres','location':'READER_DSN','schema':'business','schemas':'accessible'}
    connector=default_registry().create('warehouse',settings,tmp_path)
    assert connector.discover_accessible_schemas
    assert identities({'warehouse':settings},tmp_path)['warehouse']['schemas']=='accessible'


def test_automatic_mode_can_profile_a_current_schema_after_worker_restart(monkeypatch):
    seen=[]
    monkeypatch.setattr(Source,'columns',lambda source,table:seen.append((source.namespace,table)) or [{'name':'id'}])
    monkeypatch.setattr(Source,'query',lambda *a,**kw: {'rows':[[3,3]],'truncated':False})
    connector=SqlConnector(Source('warehouse','postgres','READER_DSN','business'),schemas='accessible')
    # Catalogue materialization survives the service/collector process. A new
    # query worker must not require rediscovery before using its current IDs.
    assert connector.profile('data://warehouse/new_business/records')['row_count']==3
    assert seen==[('new_business','records')]


def test_automatic_discovery_excludes_postgres_internal_schemas():
    assert "left(n.nspname, 3) <> 'pg_'" in postgres.SCHEMAS_SQL
    assert "n.nspname <> 'information_schema'" in postgres.SCHEMAS_SQL
    assert "has_schema_privilege" in postgres.SCHEMAS_SQL


def test_one_missing_explicit_schema_is_not_a_successful_empty_catalog(monkeypatch):
    catalog(monkeypatch,absent='business')
    connector=SqlConnector(Source('warehouse','postgres','READER_DSN','business'),schemas=['business'])
    with pytest.raises(ValueError,match='absent or inaccessible'):connector.discover()
