"""Usage facts and honest unavailable telemetry never become customer data."""
from copy import deepcopy

import pytest

from harness.product.methodology_intent import classify_intent
from harness.product.methodology_usage import usage_evidence
from test_methodology_review import record, rig, statement, usage_record  # noqa: F401


@pytest.mark.parametrize('name',['Atlas','Acme Assistant','mon application','notre moteur'])
def test_operational_consumption_cost_and_environment_do_not_depend_on_application_identity(name):
    question=f'Combien consomme {name} et combien cela nous coûte ? Estime son empreinte environnementale.'
    intent=classify_intent(question,operational_subjects=(name,))
    assert intent['measurement_family']=='usage' and not intent['usage_mixed_with_data']


@pytest.mark.parametrize('question',[
    'Quel est le coût des factures ?', 'Combien de lignes dans la table tokens ?',
    'Calcule le montant du fichier tokens.csv.', 'What is the amount in the quota table?',
    "Combien l'usine consomme de gaz, combien cela coûte et quelle empreinte environnementale ?",
    'Combien consomme ce véhicule en carburant, combien cela coûte et quelle empreinte environnementale ?',
    'Combien consomme le client en électricité, combien cela coûte et quelle empreinte environnementale ?',
    'Combien consomme Atlas et combien cela coûte ? Estime son empreinte environnementale.',
])
def test_business_amount_or_count_is_not_replaced_by_an_operational_report(question):
    assert classify_intent(question)['measurement_family']!='usage'


def test_default_application_identity_is_server_owned_not_a_customer_name():
    question='Combien consomme Data Explorer et combien cela nous coûte ? Estime son empreinte environnementale.'
    assert classify_intent(question)['measurement_family']=='usage'
    assert classify_intent(question,operational_subjects=())['measurement_family']=='data'


def test_real_zero_tokens_is_observed_but_missing_money_or_environment_is_not_invented(rig):
    result=rig.controller('Combien de tokens et quel montant coûte notre moteur IA ?').evaluate(
        [usage_record()],available_tools={'usage_session_cost'})
    assert result['decision']=='complete' and not result['pending']
    support=result['state']['usage_evidence']
    assert support['count'] and support['observation'] and not support['amount']
    assert support['unavailable_claims']==['amount']
    assert not support['billing_or_environmental_factors_inferred'] and not support['environmental_impact_measured']


def test_typed_unavailability_can_be_reported_without_claiming_measurement(rig):
    item=usage_record(status='unavailable',tokens=None)
    result=rig.controller('Combien de tokens et quel montant coûte notre moteur IA ?').evaluate(
        [item],available_tools={'usage_session_cost'})
    assert result['decision']=='complete' and result['state']['empirical_observed'] is False
    assert result['state']['coverage']=={'observation':False,'amount':False,'count':False}
    assert result['state']['usage_evidence']['resolved']


@pytest.mark.parametrize('change',['untyped','failed','cached','invalid_scope','metadata'])
def test_non_measurements_never_create_usage_counts(change):
    item=usage_record()
    if change=='untyped':item['result']['data']={'tokens':0}
    elif change=='failed':item['result']['ok']=False
    elif change=='cached':item['result']['cached']=True
    elif change=='invalid_scope':item['result']['data']['scope'].pop('workspace_id')
    else:item['result']['methodology']['phase']='metadata'
    assert usage_evidence([item])['observation'] is False


def test_operational_counters_cannot_discharge_a_business_amount(rig):
    request='Quel montant total des factures et combien de tokens du moteur IA ?'
    intent=classify_intent(request)
    assert intent['measurement_family']=='data' and intent['usage_mixed_with_data']
    assert intent['requested_claims']==['amount']
    usage=usage_record(money=42)
    control=rig.controller(request)
    first=control.evaluate([usage],available_tools={'usage_session_cost','execute_sql'})
    assert first['decision']=='continue' and not first['state']['coverage']['amount']
    data=statement('SELECT SUM(amount) FROM main.orders')
    second=control.evaluate([usage,data],available_tools={'usage_session_cost','execute_sql'})
    assert second['decision']=='complete'


def test_business_measurement_does_not_discharge_the_separate_operational_question(rig):
    request='Quel montant total des factures et combien de tokens du moteur IA ?'
    result=rig.controller(request).evaluate([statement('SELECT SUM(amount) FROM main.orders')],
        available_tools={'usage_session_cost','execute_sql'})
    assert result['decision']=='continue' and any(item['kind']=='usage_observation' for item in result['pending'])


def test_usage_inquiry_does_not_change_receipts_or_grant_sources():
    item=usage_record(tokens=12,money=0);before=deepcopy(item)
    support=usage_evidence([item])
    assert support['count'] and support['amount'] and not support['data_measurement']
    assert item==before and support['receipts'][0]['scope_policy']=='current_actor_workspace_personal_activity'
