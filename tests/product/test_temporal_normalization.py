"""Trusted connector timezone normalization; local tests never contact a source."""
from copy import deepcopy
from contextlib import closing
from datetime import datetime,timedelta,timezone
import os
from types import SimpleNamespace
from uuid import uuid4
from zoneinfo import ZoneInfo

import pytest

from harness.connectors import default_registry
from harness.connectors.sql import SqlConnector
from harness.core import Result
from harness.data.sources import Source,parse_resource
from harness.knowledge import KnowledgeError
from harness.knowledge.assistance import prepare
from harness.product.knowledge_delivery import project_delivery
from harness.product.tool_methodology import enrich
from harness.relations import RelationError,compile_relation,compile_validation
from harness.relations.compiler import SQLBuilder

from test_tool_methodology import base_system,context,observed,system  # noqa: F401


def definition():
    return {'schema_version':1,'name':'Buyer at order instant',
        'source':'data://orders/public/orders','target':'data://users/public/users',
        'keys':[{'source':'user_id','target':'user_id'}],
        'source_grain':['id'],'target_grain':['id'],'cardinality':'N:1',
        'temporal':{'at':{'side':'source','column':'ordered_at'},
            'start':{'side':'target','column':'valid_from'},
            'end':{'side':'target','column':'valid_to'}},
        'provenance':{'ref':'observed-fixture','method':'observed'}}


def resolver(*,zone='Europe/Paris',target_zone='Europe/Paris',at_type='date',start_type='timestamp with time zone'):
    def resolve(uri):
        source,namespace,name=parse_resource(uri)
        columns=[{'name':'id','type':'integer'},{'name':'user_id','type':'integer'}]
        columns+=([{'name':'ordered_at','type':at_type}] if source=='orders' else
            [{'name':'valid_from','type':start_type},{'name':'valid_to','type':'timestamp with time zone'}])
        return {'source':source,'namespace':namespace,'name':name,'columns':columns,
            'execution_domain':'same-physical-database',
            'temporal_timezone':zone if source=='orders' else target_zone}
    return resolve


@pytest.mark.parametrize('value',[True,3,'','Invalid/TimeZone',"UTC';SELECT 1--",'/etc/passwd'])
def test_operator_timezone_is_validated_without_any_source_io(value,tmp_path):
    with pytest.raises(ValueError,match='IANA'):
        Source('warehouse','postgres','UNSET_TEST_DSN',temporal_timezone=value)
    with pytest.raises(ValueError,match='IANA'):
        default_registry().create('warehouse',{'driver':'postgres','location':'UNSET_TEST_DSN',
            'temporal_timezone':value},tmp_path)


def test_connector_config_carries_zone_separately_from_physical_domain(tmp_path):
    registry=default_registry()
    connectors=[registry.create('warehouse',{'driver':'postgres','location':'UNSET_TEST_DSN',
        'temporal_timezone':zone},tmp_path) for zone in ('UTC','Europe/Paris')]
    assert [c.temporal_timezone for c in connectors]==['UTC','Europe/Paris']
    assert connectors[0].execution_domain==connectors[1].execution_domain
    assert SqlConnector(Source('warehouse','postgres','UNSET_TEST_DSN')).temporal_timezone is None
    with pytest.raises(ValueError,match='PostgreSQL'):
        registry.create('local',{'driver':'sqlite','location':'unused.sqlite','temporal_timezone':'UTC'},tmp_path)


@pytest.mark.parametrize('at_type',['date','timestamp without time zone'])
@pytest.mark.parametrize('zone',['UTC','Europe/Paris'])
def test_naive_instants_are_normalized_only_by_bound_operator_zone(at_type,zone):
    compiled=compile_relation(definition(),resolver(zone=zone,target_zone=zone,at_type=at_type),'postgres')
    assert compiled.sql.count('AT TIME ZONE %s')==2
    assert compiled.parameters==(zone,zone)
    assert zone not in compiled.sql
    assert 'CAST("t"."valid_from"' not in compiled.sql
    assert 'CAST("t"."valid_to"' not in compiled.sql
    plan=compile_validation(definition(),resolver(zone=zone,target_zone=zone,at_type=at_type),'postgres')
    for query in plan.queries.values():
        assert query.sql.count('%s')==len(query.parameters)


def test_missing_or_inconsistent_operator_zone_fails_closed():
    for resolve,code in ((resolver(zone=None,target_zone=None),'ambiguous_temporal_timezone'),
            (resolver(zone=None),'ambiguous_temporal_timezone'),
            (resolver(zone='UTC'),'inconsistent_temporal_timezone')):
        with pytest.raises(RelationError) as caught:
            compile_relation(definition(),resolve,'postgres')
        assert caught.value.code==code
    # Both endpoints remain joinable for their non-temporal key.
    plain=definition();plain['temporal']=None
    assert compile_relation(plain,resolver(zone='UTC'),'postgres').parameters==()


def test_aware_instants_are_retained_and_zone_changes_semantic_fingerprint():
    value=definition()
    first=compile_relation(value,resolver(zone='UTC',target_zone='UTC',at_type='timestamptz'),'postgres')
    second=compile_relation(value,resolver(at_type='timestamptz'),'postgres')
    assert 'AT TIME ZONE' not in first.sql and first.parameters==()
    assert first.schema_fingerprint!=second.schema_fingerprint
    different=compile_relation(value,resolver(zone='UTC',target_zone='Europe/Paris',at_type='timestamptz'),'postgres')
    assert 'AT TIME ZONE' not in different.sql and different.parameters==()


def test_current_normalized_schema_supports_a_typed_temporal_annotation_without_inference():
    from harness.product.methodology_annotations import reusable_fact
    from harness.product.methodology_observations import CatalogEvidence
    from harness.relations import validate_definition
    value=validate_definition(definition());resolve=resolver()
    connectors={name:SqlConnector(Source(name,'postgres','UNSET_TEST_DSN',temporal_timezone='Europe/Paris'))
        for name in ('orders','users')}
    evidence=object.__new__(CatalogEvidence)
    evidence.service=SimpleNamespace(connector_registry=SimpleNamespace(get=connectors.__getitem__))
    evidence.datasets={uri:resolve(uri) for uri in (value['source'],value['target'])}
    compiled=compile_relation(value,resolve,'postgres')
    schemas=evidence.measured_schema_types(value,compiled.schema_fingerprint)
    assert schemas and all(item['temporal_timezone']=='Europe/Paris' for item in schemas.values())
    # Recorded measurements are a unit fixture; this is not PostgreSQL evidence.
    report={'definition':value,'relation_revision':compiled.revision,'schema_fingerprint':compiled.schema_fingerprint,
        'source_state':{'read_snapshot':'unit-recorded-snapshot','temporal_normalization':{
            uri:'Europe/Paris' for uri in schemas}},'incomplete_checks':[],
        'structural_validity':{'status':'valid'},'aggregation_safety':{'source_rows_multiplied':False},
        'measurements':{'source_matches':{'rows':2,'joined_rows':2,'multi_match_rows':0}}}
    fact=reusable_fact(report,schemas=schemas)
    assert fact and fact['kind']=='temporal_attribution'
    assert fact['report']['source_state']==report['source_state']
    connectors['orders'].source=Source('orders','postgres','UNSET_TEST_DSN',temporal_timezone='UTC')
    assert evidence.measured_schema_types(value,compiled.schema_fingerprint) is None


def test_source_namespace_changes_with_declared_normalization(tmp_path,monkeypatch):
    from harness.product.source_identity import identities
    monkeypatch.setenv('TEMPORAL_IDENTITY_FIXTURE_DSN','host=localhost dbname=fixture user=reader')
    settings={'warehouse':{'driver':'postgres','location':'TEMPORAL_IDENTITY_FIXTURE_DSN'}}
    first=identities(settings,tmp_path)
    settings['warehouse']['temporal_timezone']='UTC'
    assert identities(settings,tmp_path)!=first


def test_temporal_literals_keep_parameter_order_and_mixed_interval_checks_are_normalized():
    builder=SQLBuilder(resolver(),'postgres')
    source=builder.resolve(definition()['source']);target=builder.resolve(definition()['target'])
    predicate={'op':'lt','left':{'type':'date','value':'2025-03-30'},
        'right':{'side':'target','column':'valid_from'}}
    sql=builder.predicate(predicate,{'source':(source,'s'),'target':(target,'t')})
    assert sql.count('%s')==len(builder.parameters)==2
    assert str(builder.parameters[0])=='2025-03-30' and builder.parameters[1]=='Europe/Paris'
    mixed=resolver(start_type='timestamp without time zone')
    plan=compile_validation(definition(),mixed,'postgres')
    for key in ('source_matches','target_matches','target_temporal','target_overlaps'):
        query=plan.queries[key]
        assert 'AT TIME ZONE' in query.sql
        assert query.sql.count('%s')==len(query.parameters)


def test_changed_timezone_retires_old_offer_and_replay_without_new_km_write(observed):
    authority,_,data,binding,ctx,report=observed
    service=authority.service('space')
    original=service.temporal_normalization_resolver
    measured=enrich(authority,binding,'legacy.validate_join',{'definition':report['definition']},
        Result(data=deepcopy(report)),SimpleNamespace(call_id='timezone-offer'))
    offer=measured.data['capitalization']['assistance']
    first=service.propose_assisted(offer['assistance_id'],idempotency_key='before-zone-change',context=ctx)
    service.temporal_normalization_resolver=lambda _: 'UTC'
    try:
        for key in ('before-zone-change','after-zone-change'):
            with pytest.raises(KnowledgeError) as caught:
                service.propose_assisted(offer['assistance_id'],idempotency_key=key,context=ctx)
            assert caught.value.code=='knowledge_assistance_normalization_changed'
        with pytest.raises(KnowledgeError) as caught:
            prepare(service,report,call_id='old-measurement-after-zone-change',context=ctx)
        assert caught.value.code=='knowledge_assistance_normalization_changed'
        projected=project_delivery(authority,binding,'legacy.validate_join',{'definition':report['definition']},measured)
        assert projected.ok and projected.data['measurements']==report['measurements']
        assert projected.data['capitalization']['status']=='assistance_stale'
        assert projected.data['capitalization']['next_actions']==[]
        with service._db(ctx) as db:
            assert db.execute('SELECT count(*) FROM knowledge_objects').fetchone()[0]==1
        assert service.get(first['id'],purpose='consult',context=ctx)['id']==first['id']
    finally:
        service.temporal_normalization_resolver=original


def test_real_postgres_date_normalization_covers_dst_and_session_timezone_independence():
    dsn=os.environ.get('HARNESS_RELATION_TEST_DSN')
    if not dsn:
        pytest.skip('Explicit disposable PostgreSQL relation fixture DSN required')
    psycopg2=pytest.importorskip('psycopg2')
    with closing(psycopg2.connect(dsn,connect_timeout=5)) as connection:
        with connection.cursor() as cursor:
            cursor.execute('CREATE TEMP TABLE orders(id INTEGER,user_id INTEGER,ordered_at DATE)')
            cursor.execute('CREATE TEMP TABLE users(id INTEGER,user_id INTEGER,valid_from TIMESTAMPTZ,valid_to TIMESTAMPTZ)')
            cursor.execute("INSERT INTO orders VALUES(1,10,'2025-03-30'),(2,11,'2025-03-31')")
            cursor.execute("INSERT INTO users VALUES(101,10,'2025-03-29 23:00+00','2025-03-30 22:00+00'),"
                "(102,11,'2025-03-30 22:00+00','2025-03-31 22:00+00')")
            cursor.execute('SELECT nspname FROM pg_namespace WHERE oid=pg_my_temp_schema()')
            namespace=cursor.fetchone()[0]
            value=definition()
            value.update(source=f'data://orders/{namespace}/orders',target=f'data://users/{namespace}/users')
            base=resolver()
            compiled=compile_relation(value,base,'postgres')
            for session_zone in ('America/New_York','Asia/Tokyo'):
                cursor.execute('SELECT set_config(%s,%s,true)',('TimeZone',session_zone))
                cursor.execute(f'SELECT s.id,t.id FROM "{namespace}".orders s JOIN "{namespace}".users t ON '+compiled.sql,
                    compiled.parameters)
                assert cursor.fetchall()==[(1,101),(2,102)]
            cursor.execute('SELECT CAST(%s AS timestamp without time zone) AT TIME ZONE %s',
                ('2025-03-31','Europe/Paris'))
            assert cursor.fetchone()[0].astimezone(timezone.utc)==datetime(2025,3,30,22,tzinfo=timezone.utc)


def test_real_postgres_source_session_matches_compiler_and_does_not_leak_timezone(monkeypatch):
    dsn=os.environ.get('HARNESS_RELATION_TEST_DSN')
    operator=os.environ.get('HARNESS_PERSISTENCE_TEST_MIGRATION_DSN')
    if not dsn or not operator:
        pytest.skip('Explicit disposable source and migration PostgreSQL fixture DSNs required')
    psycopg2=pytest.importorskip('psycopg2')
    from psycopg2 import sql
    from harness.data.query_session import query_session
    variable='HARNESS_TEMPORAL_SESSION_FIXTURE_DSN'
    monkeypatch.setenv(variable,dsn)
    namespace='temporal_session_'+uuid4().hex
    baseline=Source('fixture','postgres',variable,namespace)
    observed=baseline.query("SELECT current_setting('TimeZone'),current_user,"
        "TIMESTAMP '2025-03-31 00:00:00' AT TIME ZONE current_setting('TimeZone')")['rows'][0]
    default_zone,role,default_instant=observed
    default_instant=datetime.fromisoformat(default_instant)
    zone=next(name for name in ('Europe/Paris','UTC','Asia/Tokyo')
        if datetime(2025,3,31,tzinfo=ZoneInfo(name)).astimezone(timezone.utc)!=default_instant)
    active=Source('fixture','postgres',variable,namespace,temporal_timezone=zone)
    setup=psycopg2.connect(operator,connect_timeout=5)
    try:
        with setup,setup.cursor() as cursor:
            cursor.execute(sql.SQL('CREATE SCHEMA {}').format(sql.Identifier(namespace)))
            cursor.execute(sql.SQL('CREATE TABLE {}.orders(id INTEGER,user_id INTEGER,ordered_at DATE)').format(sql.Identifier(namespace)))
            cursor.execute(sql.SQL('CREATE TABLE {}.users(id INTEGER,user_id INTEGER,valid_from TIMESTAMPTZ,valid_to TIMESTAMPTZ)').format(sql.Identifier(namespace)))
            for number,day in enumerate((30,31),1):
                instant=datetime(2025,3,day,tzinfo=ZoneInfo(zone)).astimezone(timezone.utc)
                cursor.execute(sql.SQL('INSERT INTO {}.orders VALUES(%s,%s,%s)').format(sql.Identifier(namespace)),
                    (number,number,datetime(2025,3,day).date()))
                cursor.execute(sql.SQL('INSERT INTO {}.users VALUES(%s,%s,%s,%s)').format(sql.Identifier(namespace)),
                    (100+number,number,instant,instant+timedelta(minutes=30)))
            cursor.execute(sql.SQL('GRANT USAGE ON SCHEMA {} TO {}').format(sql.Identifier(namespace),sql.Identifier(role)))
            cursor.execute(sql.SQL('GRANT SELECT ON ALL TABLES IN SCHEMA {} TO {}').format(sql.Identifier(namespace),sql.Identifier(role)))
        plain=(f'SELECT s.id,t.id FROM "{namespace}".orders s JOIN "{namespace}".users t '
            'ON s.user_id=t.user_id AND s.ordered_at>=t.valid_from AND s.ordered_at<t.valid_to ORDER BY s.id')
        assert baseline.query(plain)['rows']!=[[1,101],[2,102]],'The fixture must expose the unnormalized disagreement'
        assert active.query(plain)['rows']==[[1,101],[2,102]]
        value=definition();value.update(source=f'data://fixture/{namespace}/orders',target=f'data://fixture/{namespace}/users')
        def resolve(uri):
            source,ns,name=parse_resource(uri)
            return {'source':source,'namespace':ns,'name':name,'columns':active.columns(name),
                'temporal_timezone':zone}
        compiled=compile_relation(value,resolve,'postgres')
        explicit=f'SELECT s.id,t.id FROM "{namespace}".orders s JOIN "{namespace}".users t ON '+compiled.sql+' ORDER BY s.id'
        assert active.query(explicit,compiled.parameters)['rows']==active.query(plain)['rows']
        with active.connect() as connection,connection.cursor() as cursor:
            cursor.execute("SELECT current_setting('TimeZone'),current_setting('transaction_read_only')")
            assert cursor.fetchone()==(zone,'on')
        assert connection.closed
        with query_session(active) as session:
            settings=session.query("SELECT current_setting('TimeZone'),current_setting('transaction_isolation'),"
                "current_setting('transaction_read_only')")
            assert settings['rows']==[[zone,'repeatable read','on']]
        assert session.connection.closed
        assert baseline.query("SELECT current_setting('TimeZone')")['rows']==[[default_zone]]
    finally:
        with setup,setup.cursor() as cursor:
            cursor.execute(sql.SQL('DROP SCHEMA IF EXISTS {} CASCADE').format(sql.Identifier(namespace)))
        setup.close()
