"""Literal SQL coordinates resolve existing graph identities without source IO."""
import pytest

from harness.compat.canonical import CanonicalCompatibility
from harness.data import DataService
from harness.data.sources import Source,resource_id
from harness.graph import GraphSnapshot,Node,Provenance
from test_canonical_compat import ingest


@pytest.fixture
def lookup(tmp_path,monkeypatch):
    monkeypatch.setattr(Source,'connect',lambda *a,**k:pytest.fail('Metadata lookup opened a source'))
    coordinates=[('silver','staging','stg_latest'),('other','staging','stg_latest'),
                 ('silver','Stage Area','Fact"Sales'),('silver','staging','CaseTable'),
                 ('silver','staging','casetable')]
    provenance=Provenance('fixture:observed-catalog','observed')
    nodes=tuple(Node(resource_id(source,namespace,name),'dataset',name,namespace,provenance=provenance)
                for source,namespace,name in coordinates)
    service=DataService(tmp_path/'catalog')
    ingest(service,GraphSnapshot('etl','revision-1','2026-11-12T00:00:00Z',nodes,()))
    return CanonicalCompatibility(service)


@pytest.mark.parametrize('value',[
    '"silver"."staging"."stg_latest"',
    ' "silver" . "staging" . "stg_latest" ',
    'silver.STAGING.STG_LATEST',
    '"silver" . STAGING . "stg_latest"',
    'data://silver/staging/stg_latest',
])
@pytest.mark.parametrize('tool',['etl_get_sql','etl_lineage'])
def test_exact_three_part_sql_names_select_existing_source(lookup,value,tool):
    result=lookup.call(tool,{'table':value})
    assert result.ok,result.to_dict()
    assert (result.data['table']['id'] if tool=='etl_get_sql' else result.data['table'])=='data://silver/staging/stg_latest'


@pytest.mark.parametrize('value',['staging.stg_latest','"staging"."stg_latest"','"stg_latest"'])
def test_partial_sql_names_remain_ambiguous_between_sources(lookup,value):
    result=lookup.call('etl_get_sql',{'table':value})
    assert not result.ok and result.error.code=='ambiguous_resource'
    assert {item['id'] for item in result.error.details['candidates']}=={
        'data://silver/staging/stg_latest','data://other/staging/stg_latest'}


@pytest.mark.parametrize('value',['"silver"."Stage Area"."Fact""Sales"','"Stage Area" . "Fact""Sales"'])
def test_quotes_spaces_and_escaped_quotes_preserve_exact_catalog_names(lookup,value):
    result=lookup.call('etl_lineage',{'table':value})
    assert result.ok,result.to_dict()
    assert result.data['table']==resource_id('silver','Stage Area','Fact"Sales')


def test_quoted_case_is_exact_and_unquoted_qualified_case_folds(lookup):
    for value,name in [('"silver"."staging"."CaseTable"','CaseTable'),
                       ('silver.staging.CASETABLE','casetable')]:
        result=lookup.call('etl_lineage',{'table':value})
        assert result.ok,result.to_dict()
        assert result.data['table']==resource_id('silver','staging',name)
    absent=lookup.call('etl_lineage',{'table':'"silver"."staging"."CASETABLE"'})
    assert not absent.ok and absent.error.code=='resource_not_found'


@pytest.mark.parametrize('value',[
    'SELECT * FROM "silver"."staging"."stg_latest"',
    '"silver"."staging"."stg_latest" WHERE true',
    '"silver"."staging"."stg_latest" AS t',
    '"silver"."staging"."stg_latest";',
    '"silver"."staging"."stg_latest"; DROP TABLE staging.stg_latest',
    '"silver"."staging"."stg_latest" -- comment',
    '"silver"."staging"."stg_latest" /* comment */',
    '"silver"."staging"."stg_latest"()',
    '"silver"."staging"."stg_latest".extra',
    '"silver".."stg_latest"',
    "'silver'.'staging'.'stg_latest'",
    '`silver`.`staging`.`stg_latest`',
    'silver.staging.stg_latest JOIN other.staging.stg_latest USING(id)',
    'silver.staging.stg_latest UNION SELECT 1',
])
def test_sql_fragments_cannot_be_interpreted_as_a_table_prefix(lookup,value):
    result=lookup.call('etl_get_sql',{'table':value})
    assert not result.ok and result.error.code=='resource_not_found'


def test_explicit_external_alias_collision_does_not_override_qualified_identity(tmp_path):
    value='"silver"."staging"."stg_latest"'
    p=Provenance('fixture:declared','declared')
    nodes=(Node('data://silver/staging/stg_latest','dataset','stg_latest','staging',provenance=p),
           Node('data://other/mart/different','dataset','different','mart',{'external_id':value},p))
    service=DataService(tmp_path/'catalog')
    ingest(service,GraphSnapshot('etl','revision-1','2026-11-12T00:00:00Z',nodes,()))
    result=CanonicalCompatibility(service).call('etl_get_sql',{'table':value})
    assert not result.ok and result.error.code=='ambiguous_resource'
