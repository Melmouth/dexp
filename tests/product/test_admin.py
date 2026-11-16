from __future__ import annotations

import json
import sqlite3

import pytest

from harness.product_admin import initialize_catalog
from harness.product.config import ProductConfig
from harness.product.runtime_bridge import RuntimeBridge
from harness.product.store import ProductStore
from harness.product_release import ProductReleaseError


def configuration(tmp_path):
    source = tmp_path/'warehouse.sqlite3'
    with sqlite3.connect(source) as db:
        db.execute('CREATE TABLE orders(id INTEGER, label TEXT)')
        db.execute("INSERT INTO orders VALUES (1,'fixture')")
    workspace=tmp_path/'harness.toml'
    workspace.write_text('[harness]\nstate="business-state"\ncompatibility=true\n'
        'grants=["read","legacy","data.write"]\n'
        '[sources.warehouse]\ndriver="sqlite"\nlocation='+json.dumps(str(source))+'\n')
    server=tmp_path/'server.json'
    server.write_text(json.dumps({'state':str(tmp_path/'product-state'),'issuer':'https://identity.example.test',
        'workspaces':[{'id':'business','config_path':str(workspace),'capabilities':['read','legacy'],
                       'sources':['warehouse']}]}))
    return server


def test_metadata_initialization_requires_explicit_source_access_without_creating_state(tmp_path):
    config=configuration(tmp_path)
    with pytest.raises(ProductReleaseError, match='confirmation'):
        initialize_catalog(config,'business')
    assert not (tmp_path/'product-state').exists()
    assert not (tmp_path/'business-state').exists()


def test_operator_bootstrap_seals_scope_and_leaves_business_permissions_unchanged(tmp_path):
    path=configuration(tmp_path)
    first=initialize_catalog(path,'business',confirm_source_access=True,idempotency_key='bootstrap-first')
    assert first['initialized'] and first['catalog']['initialized']
    assert first['models_called']==0 and not first['source_services_started']
    second=initialize_catalog(path,'business',confirm_source_access=True,idempotency_key='bootstrap-first')
    assert second['replayed']
    config=ProductConfig.load(path)
    store=ProductStore(config.state); bridge=RuntimeBridge(config,store)
    try:
        runtime=bridge.runtime(config.workspace('business'))
        assert 'data.write' not in runtime.grants
        assert runtime.call('catalog.status',{}).data['initialized'] is True
        with sqlite3.connect(tmp_path/'business-state/data/catalog.sqlite3') as db:
            assert db.execute('SELECT count(*) FROM resources').fetchone()[0]>0
            assert db.execute('SELECT count(*) FROM annotations').fetchone()[0]==0
    finally:
        bridge.close();store.close()


def test_operator_maintenance_cannot_run_while_product_server_owns_state(tmp_path):
    path=configuration(tmp_path);config=ProductConfig.load(path)
    store=ProductStore(config.state)
    try:
        with pytest.raises(ValueError):
            initialize_catalog(path,'business',confirm_source_access=True)
    finally:
        store.close()
