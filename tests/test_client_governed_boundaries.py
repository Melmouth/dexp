"""Product proposals and standalone approvals cannot contradict their own profiles."""
import pytest

from harness.clients import export_profiles, governed, workflows
from harness.clients.security import BUSINESS_BOUNDARY, ENGINEERING_BOUNDARY, profile_boundary


@pytest.mark.parametrize('mode,expected',[('business',BUSINESS_BOUNDARY),('engineering',ENGINEERING_BOUNDARY)])
def test_standalone_boundaries_remain_exact(mode,expected):
    assert profile_boundary(mode)==expected
    assert profile_boundary(mode,context={'knowledge_workflow':'standalone'})==expected


@pytest.mark.parametrize('mode',['business','engineering'])
@pytest.mark.parametrize('allowed,role',[(True,'main'),(False,'main'),(True,'subagent')])
def test_governed_boundary_distinguishes_proposal_from_human_decisions(mode,allowed,role):
    ctx={'knowledge_workflow':'governed','permissions':['knowledge.propose'] if allowed else [],'role':role}
    text=profile_boundary(mode,context=ctx)
    assert ('no extra user go is required' in text) is (allowed and role=='main')
    assert 'requester accepts in the product interface' in text
    assert 'steward certifies' in text and 'cannot make either human decision' in text
    assert 'existing modifying tool requests native client' not in text
    assert 'never authorize a file deliverable' in text


def test_exported_governed_profiles_use_the_actual_permission_boundary(tmp_path):
    export_profiles(tmp_path,knowledge_workflow='governed',product_permissions=['knowledge.propose'])
    for name in ('AGENTS.md','CLAUDE.md'):
        text=(tmp_path/name).read_text()
        assert 'no extra user go is required' in text
        assert 'existing modifying tool requests native client' not in text
    export_profiles(tmp_path,knowledge_workflow='governed',product_permissions=[])
    for name in ('AGENTS.md','CLAUDE.md'):
        text=(tmp_path/name).read_text()
        assert 'Private knowledge proposals are not permitted' in text
        assert 'no extra user go is required' not in text


@pytest.mark.parametrize('name,arguments,result',[
    ('legacy.execute_sql',{},None),
    ('legacy.doc_add',{},None),
    ('legacy.etl_lineage',{}, {'ok':True,'data':{}}),
    ('catalog.status',{}, {'ok':True,'data':{'status':'uninitialized'}}),
    ('legacy.validate_join',{}, {'ok':True,'data':{}}),
])
def test_partial_catalogue_never_turns_uninspected_contracts_into_unavailability(name,arguments,result):
    text=(workflows.before(name,arguments,{},catalog_complete=False) if result is None else
        workflows.after(name,arguments,result,{},catalog_complete=False))
    assert 'partiellement inspecté' in text and 'harness_capabilities' in text
    assert 'noms réellement présents dans cet index' in text
    assert 'noms supposés' in text
    assert 'ne peut pas être vérifiée' not in text
    assert 'est indisponible' not in text and 'Sans export disponible' not in text


def test_complete_catalogue_can_report_a_real_missing_capability():
    text=workflows.after('legacy.etl_lineage',{}, {'ok':True,'data':{}},{},catalog_complete=True)
    assert 'Aucune capacité d’inspection complémentaire n’est annoncée' in text
    assert 'partiellement inspecté' not in text


def test_governed_guidance_passes_partial_catalogue_state():
    ctx={'knowledge_workflow':'governed','permissions':['knowledge.propose'],'role':'main'}
    assert 'partiellement inspecté' in governed.before_tool(ctx,'legacy.execute_sql',{}, {},catalog_complete=False)
