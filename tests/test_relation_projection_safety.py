"""P0 regression: conditional knowledge must never collapse to a column pair."""
import json
import sqlite3

import pytest

from harness.compat.catalog_bridge import SharedCatalog
from harness.data import DataService
from harness.data.sources import Source
from harness.relations import RelationError


@pytest.fixture
def catalog(tmp_path):
    database = tmp_path / 'client.sqlite'
    with sqlite3.connect(database) as db:
        db.executescript('CREATE TABLE orders(id INTEGER,supplier_id INTEGER,org TEXT);'
                         'CREATE TABLE suppliers(id INTEGER,org TEXT,valid_from TEXT,valid_to TEXT,deleted BOOLEAN);')
    service = DataService(tmp_path / 'catalog', [Source('client', 'sqlite', str(database))])
    service.refresh('client')
    bridge = SharedCatalog(service)
    bridge.install()
    return service, bridge


SOURCE, TARGET = 'data://client/main/orders', 'data://client/main/suppliers'


def rows(service, sql):
    with service._connect() as db:
        return [dict(row) for row in db.execute(sql)]


@pytest.mark.parametrize('condition', [
    {'conditions': {'deleted': False}}, {'predicates': [{'column': 'org', 'value': 'A'}]},
    {'temporal': {'start': 'valid_from', 'end': 'valid_to'}}, {'join_type': 'left'},
    {'columns': [['supplier_id', 'id'], ['org', 'org']]},
])
def test_nonrepresentable_information_is_never_projected(catalog, condition):
    service, bridge = catalog
    details = {'columns': ['supplier_id', 'id'], **condition}
    record = service.relate(SOURCE, TARGET, 'join', 'business declaration', details)
    assert rows(service, 'SELECT * FROM join_catalog') == []
    assert json.loads(rows(service, 'SELECT details_json FROM relations')[0]['details_json']) == details
    assert bridge.report()['unprojected_native_joins'] == 1
    assert record['id']


def test_identical_columns_with_different_conditions_do_not_overwrite(catalog):
    service, bridge = catalog
    first = service.relate(SOURCE, TARGET, 'join', 'first scope',
        {'columns': ['supplier_id', 'id'], 'conditions': {'org': 'A'}})
    second = service.relate(SOURCE, TARGET, 'join', 'second scope',
        {'columns': ['supplier_id', 'id'], 'conditions': {'org': 'B'}})
    assert first['id'] != second['id']
    assert len(rows(service, 'SELECT * FROM relations')) == 2
    assert bridge.report()['unprojected_native_joins'] == 2


def test_relation_extension_quarantines_old_projection_without_losing_either_definition(catalog):
    service, bridge = catalog
    record = service.relate(SOURCE, TARGET, 'join', 'original note', {'columns': ['supplier_id', 'id']})
    legacy = rows(service, 'SELECT * FROM join_catalog')[0]
    complete = {'columns': ['supplier_id', 'id'], 'conditions': {'deleted': False},
                'temporal': {'start': 'valid_from', 'end': 'valid_to'}}
    with service._connect() as db:
        db.execute('UPDATE relations SET details_json=? WHERE id=?', (json.dumps(complete), record['id']))
    assert rows(service, 'SELECT * FROM join_catalog') == []
    quarantined = rows(service, 'SELECT * FROM shared_join_quarantine')[0]
    assert quarantined['native_id'] == record['id'] and json.loads(quarantined['row_json']) == legacy
    assert json.loads(rows(service, 'SELECT details_json FROM relations')[0]['details_json']) == complete
    assert bridge.report()['quarantined_legacy_joins'] == 1


def test_upgrade_quarantines_preexisting_lossy_projection_and_is_idempotent(catalog):
    service, bridge = catalog
    record = service.relate(SOURCE, TARGET, 'join', 'old declaration', {'columns': ['supplier_id', 'id']})
    legacy = rows(service, 'SELECT * FROM join_catalog')[0]
    complete = {'columns': ['supplier_id', 'id'], 'conditions': {'org': 'A', 'deleted': False}}
    with service._connect() as db:
        # Simulate the historical bug: native semantics were extended while an
        # old pair projection remained recorded. The test never edits references.
        db.execute('INSERT INTO shared_catalog_guard VALUES(1)')
        db.execute('UPDATE relations SET details_json=? WHERE id=?', (json.dumps(complete), record['id']))
        db.execute('DELETE FROM shared_catalog_guard')
    assert rows(service, 'SELECT * FROM join_catalog')
    for _ in range(2):
        report = bridge.install()
        assert report['quarantined_legacy_joins'] == 1 and report['unprojected_native_joins'] == 1
        assert rows(service, 'SELECT * FROM join_catalog') == []
        assert json.loads(rows(service, 'SELECT details_json FROM relations')[0]['details_json']) == complete
        assert json.loads(rows(service, 'SELECT row_json FROM shared_join_quarantine')[0]['row_json']) == legacy


def test_legacy_scd_flag_does_not_invent_an_executable_temporal_rule(catalog):
    service, _ = catalog
    service.relate(SOURCE, TARGET, 'join', 'incomplete historic rule',
                   {'columns': ['supplier_id', 'id'], 'is_scd2': True})
    service.relationships.sync_legacy()
    assert service.relationships.list()['total'] == 0
    assert rows(service, 'SELECT is_scd2 FROM join_catalog')[0]['is_scd2'] == 1


def test_simple_legacy_pair_import_preserves_provenance_and_does_not_invent_grain(catalog):
    service, _ = catalog
    service.relate(SOURCE, TARGET, 'join', 'plain legacy', {'columns': ['supplier_id', 'id']})
    service.relationships.sync_legacy()
    imported = service.relationships.list()['relations'][0]
    assert imported['id'].startswith('legacy-join:')
    assert imported['definition']['keys'] == [{'source': 'supplier_id', 'target': 'id'}]
    assert imported['definition']['source_grain'] == imported['definition']['target_grain'] == []
    assert imported['definition']['temporal'] is None
    assert imported['status'] == 'proposed'


@pytest.mark.parametrize('status', ['approved', 'retired'])
def test_legacy_import_cannot_diverge_from_its_original_pair_status(catalog, status):
    service, _ = catalog
    service.relate(SOURCE, TARGET, 'join', 'plain legacy', {'columns': ['supplier_id', 'id']})
    service.relationships.sync_legacy()
    imported = service.relationships.list()['relations'][0]
    with pytest.raises(RelationError) as caught:
        service.relationships.status(imported['id'], imported['revision'], status)
    assert caught.value.code == 'legacy_relation_immutable'
    assert len(rows(service, 'SELECT * FROM join_catalog')) == 1
    assert service.relationships.get(imported['id'])['status'] == 'proposed'


def test_failed_extension_rolls_back_native_projection_quarantine_and_guards_together(catalog):
    service, bridge = catalog
    record = service.relate(SOURCE, TARGET, 'join', 'original', {'columns': ['supplier_id', 'id']})
    before_native = rows(service, 'SELECT * FROM relations')
    before_legacy = rows(service, 'SELECT * FROM join_catalog')
    with pytest.raises(RuntimeError, match='abort entire transaction'):
        with service._connect() as db:
            db.execute('UPDATE relations SET details_json=? WHERE id=?',
                       (json.dumps({'columns': ['supplier_id', 'id'], 'conditions': {'org': 'A'}}), record['id']))
            assert db.execute('SELECT count(*) FROM shared_join_quarantine').fetchone()[0] == 1
            assert db.execute('SELECT count(*) FROM join_catalog').fetchone()[0] == 0
            raise RuntimeError('abort entire transaction')
    assert rows(service, 'SELECT * FROM relations') == before_native
    assert rows(service, 'SELECT * FROM join_catalog') == before_legacy
    assert rows(service, 'SELECT * FROM shared_join_quarantine') == []
    assert rows(service, 'SELECT * FROM shared_catalog_guard') == []
    assert bridge.report()['quarantined_legacy_joins'] == 0
