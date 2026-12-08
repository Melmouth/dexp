"""Adversarial business authority checks with local fixture state only."""
from types import SimpleNamespace

import pytest

from harness.core import Capability
from harness.product.admin_service import AdminService
from harness.product.auth import Principal
from harness.product.config import ProductConfig, Workspace
from harness.product.store import ProductError, ProductStore


@pytest.fixture
def unmanaged_permissions(tmp_path):
    owner,user='a'*64,'b'*64
    workspace=Workspace('space',sources=('business','hidden'))
    config=ProductConfig(tmp_path/'state',workspaces=(workspace,))
    store=ProductStore(config.state)
    auth=SimpleNamespace(is_operator=lambda principal:principal.user_id==owner,can_access=lambda *_:False)
    admin=AdminService(store,config,auth)
    store.admin=admin
    principal=Principal(owner,owner,'https://id.example','Owner',(),1,9999999999)
    admin.observe(principal)
    with store.db() as db:
        db.execute('INSERT INTO authz_users VALUES(?,?,?)',(user,'User','active'))
    admin.mutate(principal,'assignment',user,dict(workspace_id='space',profile_ids=['user'],
        sources=['business'],connections=[],expected_revision=admin.state(principal)['revision'],
        idempotency_key='restricted-source-scope'))
    try:yield store,workspace,user
    finally:store.close()


def test_unmanaged_direct_sql_obeys_live_assignment_source_scope(unmanaged_permissions):
    store,workspace,user=unmanaged_permissions
    sql=Capability('legacy.execute_sql','SQL fixture',lambda *_:None)
    assert store.admin.effective(user,'space')['sources']==('business',)
    assert store.authorize_capability('space',user,sql,{'db':'business','sql':'SELECT 1'},
        configured_sources=workspace.sources)
    with pytest.raises(ProductError,match='capability_source_scope_denied'):
        store.authorize_capability('space',user,sql,{'db':'hidden','sql':'SELECT 1'},
            configured_sources=workspace.sources)


@pytest.mark.parametrize('name',[
    'legacy.describe_schema','legacy.etl_lineage','legacy.km_find_path','legacy.execute_sql_batch',
])
def test_unmanaged_transverse_tools_keep_partial_source_fail_closed(unmanaged_permissions,name):
    store,workspace,user=unmanaged_permissions
    capability=Capability(name,'Transverse fixture',lambda *_:None)
    with pytest.raises(ProductError,match='capability_source_scope_denied'):
        store.authorize_capability('space',user,capability,{'db':'business'},configured_sources=workspace.sources)
