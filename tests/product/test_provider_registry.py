"""Operator connection changes use revisions; startup only bootstraps once."""
from concurrent.futures import ThreadPoolExecutor

import pytest

from harness.product.store import ProductStore,ProductError


def connection(identity='team',label='Équipe'):
    return {'id':identity,'driver':'openai_responses','endpoint':'https://api.example.test/v1/responses',
            'api_key_env':'HARNESS_FIXTURE_KEY','workspace_ids':['main'],'models':['fixture-model'],'label':label}


def test_initialization_is_first_writer_wins_and_empty_is_an_authoritative_configuration(tmp_path):
    store=ProductStore(tmp_path)
    try:
        with ThreadPoolExecutor(2) as executor:
            outcomes=list(executor.map(lambda identity:store.bootstrap_provider_connections([connection(identity)]),('a','b')))
        assert outcomes.count(True)==1
        assert store.provider_connections_revision()==1
        values=store.load_provider_connections()
        assert len(values)==1 and values[0]['id'] in {'a','b'}
        assert store.replace_provider_connections([],1)['revision']==2
        store.save_provider_connections([connection('late-startup')])
        assert store.load_provider_connections()==[]
        assert store.provider_connections_revision()==2
    finally:store.close()


def test_concurrent_operator_compare_and_swap_has_one_winner_and_an_audit_record(tmp_path):
    store=ProductStore(tmp_path)
    try:
        store.bootstrap_provider_connections([connection()])
        def replace(label):
            try:return store.replace_provider_connections([connection(label=label)],1,actor_user_id='operator-'+label)
            except ProductError as error:return error.code
        with ThreadPoolExecutor(2) as executor:results=list(executor.map(replace,('A','B')))
        assert sum(isinstance(value,dict) for value in results)==1
        assert results.count('provider_registry_revision_conflict')==1
        assert store.provider_connections_revision()==2
        with store.read_db() as db:
            records=db.execute('SELECT revision,actor_user_id,before_sha256,after_sha256 FROM provider_registry_audit ORDER BY revision').fetchall()
            assert len(records)==2 and records[1]['actor_user_id'] in {'operator-A','operator-B'}
            assert records[1]['before_sha256']!=records[1]['after_sha256']
        with pytest.raises(ValueError):store.replace_provider_connections([dict(connection(),api_key='not-a-real-secret')],2)
        assert store.provider_connections_revision()==2
    finally:store.close()
