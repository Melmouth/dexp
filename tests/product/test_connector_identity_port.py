"""Trusted connector identity composition preserves existing source scopes."""
from pathlib import Path
from types import SimpleNamespace

import pytest

from harness.product.source_identity import identities
from harness.product.store import ProductError


def test_custom_identity_port_is_local_and_an_explicit_namespace_keeps_old_scope(tmp_path):
    called=[]
    class Registry:
        def create(self,name,settings,root):
            assert root==tmp_path and name=='source'
            called.append(name)
            return SimpleNamespace(identity_contract={'system':'fixture','endpoint_id':'warehouse-a'})
    sources={'source':{'driver':'custom','location':'private-reference'}}
    actual=identities(sources,tmp_path,connector_registry=Registry())
    assert actual=={'source':{'driver':'custom','schema':'','schema_sources':{},
                              'connector_identity':{'system':'fixture','endpoint_id':'warehouse-a'}}}
    previous={'source':{'driver':'custom','schema':'','schema_sources':{},'operator_namespace':'stable'}}
    assert identities(sources,tmp_path,{'source':'stable'},connector_registry=Registry())==previous
    assert called==['source']


def test_private_identity_is_not_serialized_into_a_product_error(tmp_path):
    class Registry:
        def create(self,*args):
            return SimpleNamespace(identity_contract={'password':'NEVER_PUBLIC'})
    with pytest.raises(ProductError) as failure:
        identities({'source':{'driver':'custom'}},tmp_path,connector_registry=Registry())
    assert failure.value.code=='source_identity_unavailable'
    assert 'NEVER_PUBLIC' not in str(failure.value)


def test_builtin_identity_does_not_change_when_a_registry_is_injected(tmp_path):
    class Registry:
        def create(self,*args):
            raise AssertionError('Builtin scope must not require a connector construction')
    source={'source':{'driver':'sqlite','location':'source.db'}}
    assert identities(source,tmp_path)==identities(source,tmp_path,connector_registry=Registry())
    assert identities(source,tmp_path)['source']['paths']=={'location':str(Path(tmp_path/'source.db').resolve())}
