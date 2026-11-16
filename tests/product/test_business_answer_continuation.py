"""A continuation fragment is never a replacement for a sealed business answer."""
from copy import deepcopy

import pytest

from harness.product.methodology_continuation import BusinessAnswerDraft, partial_answer
from harness.product.native_policy import ProviderAdmissionError

from test_business_answer_draft import ANSWER, knowledge, measurement, verdict


def control_verdict(records):
    value = verdict(records)
    value['pending'] = [{'kind': 'grain_completion', 'message': 'Contrôler les grains.',
        'actions': [{'name': 'check_duplicates', 'source_reexecution_required': True},
            {'name': 'validate_join', 'source_reexecution_required': True}]}]
    return value


def test_c1_nonblocking_grain_controls_cannot_replace_the_answer_with_their_short_bilan():
    records = [measurement()]
    draft = BusinessAnswerDraft()
    first = draft.observe(ANSWER, control_verdict(records))
    assert first['decision'] == 'continue'
    assert 'bref avancement factuel' in first['instruction'] and 'ne rédige ni réponse complète' in first['instruction']
    assert 'Rédige maintenant une réponse finale complète' not in first['instruction']
    assert 'text' not in draft.checkpoint()
    for index, name in enumerate(('check_duplicates', 'check_duplicates', 'validate_join'), 2):
        records.append({'call_id': str(index) * 32, 'name': 'legacy.' + name,
            'arguments': {}, 'result': {'ok': True, 'data': {'measurements': {'rows': 4}}}})
    terminal = verdict(records, decision='complete')
    before = deepcopy(terminal)
    finalization = draft.observe('Grains vérifiés. La proposition existante est conservée.', terminal)
    assert terminal == before
    assert finalization['decision'] == 'continue'
    assert finalization['pending_count'] == 0
    assert finalization['answer_finalization'] == {'status': 'required', 'review_decision': 'complete'}
    assert 'complète et autonome' in finalization['instruction']
    assert 'Ne relance pas de contrôle' in finalization['instruction']
    assert ANSWER not in finalization['instruction']
    draft = BusinessAnswerDraft(draft.checkpoint())
    standalone = 'Réponse recomposée avec le total corrigé, sa ventilation et les limites actuelles.'
    final = draft.observe(standalone, terminal)
    assert final['decision'] == 'complete'
    assert draft.answer(standalone, final) == standalone
    assert draft.checkpoint() is None


@pytest.mark.parametrize('pending', [[], [{'kind': 'relation_check'}],
    [{'kind': 'unknown_plugin_requirement'}], [{'kind': 'annotation_review',
        'actions': [{'name': 'validate_join', 'source_reexecution_required': True}]}],
    [{'kind': 'annotation_review', 'actions': None}]])
def test_only_explicit_capitalization_without_source_controls_can_request_a_brief_complement(pending):
    value = verdict([measurement()]);value['pending'] = pending
    draft = BusinessAnswerDraft()
    result = draft.observe('Opaque candidate, independently of its size or contents.', value)
    assert 'bref avancement factuel' in result['instruction']
    assert 'bref complément sur les connaissances' not in result['instruction']
    assert 'text' not in draft.checkpoint()


@pytest.mark.parametrize('kind',['annotation_review','annotation_proposal','relation_proposal'])
def test_advisory_capitalization_never_requests_a_second_business_answer(kind):
    records=[measurement()]
    terminal=verdict(records,decision='complete')
    terminal['pending']=[]
    terminal['advisory']=[{'kind':kind}]
    draft=BusinessAnswerDraft()
    result=draft.observe(ANSWER,terminal)
    assert result['decision']=='complete' and draft.answer(ANSWER,result)==ANSWER
    assert draft.checkpoint() is None


@pytest.mark.parametrize('seal', [None, 'wrong', True, 'A' * 64])
def test_a_lost_or_refused_seal_finishes_partial_without_reusing_text_or_requesting_more_tools(seal):
    records = [measurement()];draft = BusinessAnswerDraft();draft.observe(ANSWER, verdict(records))
    value = verdict(records, decision='complete');value['business_evidence_fingerprint'] = seal
    result = draft.observe('Bref bilan.', value)
    assert result['decision'] == 'partial' and result['blocking_business'] is True
    assert result['answer_finalization']['reason'] == 'current_evidence_seal_unavailable'
    assert 'actions' not in result['pending'][-1]
    final = partial_answer(draft.answer('Bref bilan.', result), result)
    assert ANSWER not in final and 'Bref bilan.' not in final
    assert draft.checkpoint() is None


def test_new_evidence_during_the_only_composition_ends_partial_across_restart():
    records=[measurement()];draft=BusinessAnswerDraft()
    draft.observe(ANSWER,control_verdict(records))
    assert draft.observe('Contrôles terminés.',verdict(records,decision='complete'))['decision']=='continue'
    saved=draft.checkpoint()
    assert saved['composing'] and 'text' not in saved
    draft=BusinessAnswerDraft(saved)
    records.append({**measurement(999),'call_id':'4'*32})
    result=draft.observe('Synthèse devenue périmée.',verdict(records,decision='complete'))
    assert result['decision']=='partial'
    assert result['answer_finalization']['reason']=='evidence_changed_during_composition'
    assert 'Synthèse devenue périmée' not in partial_answer('Synthèse devenue périmée.',result)
    assert draft.checkpoint() is None


def test_more_controls_cannot_reset_the_finalization_budget():
    records=[measurement()];draft=BusinessAnswerDraft()
    draft.observe(ANSWER,control_verdict(records))
    assert draft.observe('Bilan.',verdict(records,decision='complete'))['decision']=='continue'
    result=BusinessAnswerDraft(draft.checkpoint()).observe('Contrôle supplémentaire.',control_verdict(records))
    assert result['decision']=='partial' and result['blocking_business'] is True


def test_first_server_admitted_composition_cannot_request_another_after_a_new_claim():
    draft = BusinessAnswerDraft()
    binding = {'answer_composition_started': True, 'answer_publication_ready': True}
    draft.admit_publication(binding)
    # The post-generation review can revoke readiness, never the first stream.
    binding['answer_publication_ready'] = False
    saved = draft.checkpoint()
    assert saved['publication_started'] is True and 'text' not in saved
    restored = BusinessAnswerDraft(saved)
    result = restored.observe(ANSWER, control_verdict([measurement()]))
    assert result['decision'] == 'partial'
    assert result['answer_finalization']['reason'] == 'evidence_changed_during_composition'
    assert ANSWER not in partial_answer(ANSWER, result)
    assert BusinessAnswerDraft(restored.checkpoint()).publication_started is True


def test_readiness_alone_does_not_consume_the_single_visible_composition():
    draft = BusinessAnswerDraft()
    draft.admit_publication({'answer_publication_ready': True})
    result = draft.observe(ANSWER, control_verdict([measurement()]))
    assert result['decision'] == 'continue'
    assert not draft.publication_started


def test_already_visible_supported_answer_is_not_recomposed_after_private_control_work():
    draft = BusinessAnswerDraft()
    draft.observe(ANSWER, control_verdict([measurement()]))
    draft.admit_publication({'answer_composition_started': True})
    result = draft.observe('Réponse complète vérifiée.', verdict([measurement()], decision='complete'))
    assert result['decision'] == 'complete'
    assert 'answer_finalization' not in result


def test_v2_checkpoint_remains_readable_without_claiming_a_visible_publication():
    restored = BusinessAnswerDraft({'schema_version': 2, 'needs_composition': True,
        'composing': True, 'fingerprint': 'a' * 64})
    assert restored.composing and not restored.publication_started


@pytest.mark.parametrize('marker', ['true', 1, None, {}])
def test_v3_publication_marker_requires_a_boolean(marker):
    with pytest.raises(ProviderAdmissionError):
        BusinessAnswerDraft({'schema_version': 3, 'needs_composition': False,
            'composing': False, 'fingerprint': None, 'publication_started': marker})


def test_partial_review_stays_partial_without_another_model_turn():
    records=[measurement()];draft=BusinessAnswerDraft()
    draft.observe(ANSWER,control_verdict(records))
    value=verdict(records,decision='partial')
    result=draft.observe('Contrôle indisponible.',value)
    assert result['decision']=='partial' and draft.checkpoint() is None


@pytest.mark.parametrize('text', ['', ' \n\t'])
def test_a_terminal_empty_answer_is_partial_without_another_model_or_source_request(text):
    draft = BusinessAnswerDraft()
    terminal = verdict([measurement()], decision='complete')
    before = deepcopy(terminal)
    result = draft.observe(text, terminal)
    assert terminal == before
    assert result['decision'] == 'partial' and result['blocking_business'] is True
    assert result['answer_finalization'] == {'status': 'unavailable', 'reason': 'empty_final_answer'}
    assert 'actions' not in result['pending'][-1]
    assert partial_answer(draft.answer(text, result), result).strip()
    assert draft.checkpoint() is None


@pytest.mark.parametrize('text',['',' \n\t'])
def test_empty_completion_cannot_restore_a_saved_business_answer(text):
    draft=BusinessAnswerDraft({'text':ANSWER,'fingerprint':'a'*64})
    terminal=verdict([measurement()],decision='complete')
    assert draft.observe('Contrôles terminés.',terminal)['decision']=='continue'
    result=draft.observe(text,terminal)
    assert result['decision']=='partial' and ANSWER not in partial_answer(text,result)


def test_expiry_during_full_recomposition_then_empty_turn_cannot_complete_or_restore_stale_text():
    from datetime import datetime, timedelta

    from harness.product.methodology_continuation import business_evidence_fingerprint
    from test_methodology_progress_regressions import catalogued_record

    observed = catalogued_record()
    freshness = observed['result']['methodology']['catalog_freshness']['sources'][0]['observations'][0]
    checked = datetime.fromisoformat(freshness['authoritative_checked_at'])
    freshness['max_age_seconds'] = 900
    freshness['delivery_expires_at'] = (checked + timedelta(seconds=1800)).isoformat()
    records = [measurement(), observed]
    early = checked.timestamp() + 899
    late = checked.timestamp() + 901
    fresh_seal = business_evidence_fingerprint(records, {}, {'read'}, clock=lambda: early)
    expired_seal = business_evidence_fingerprint(records, {}, {'read'}, clock=lambda: late)
    assert fresh_seal != expired_seal
    controls = control_verdict(records)
    controls['business_evidence_fingerprint'] = fresh_seal
    draft = BusinessAnswerDraft()
    draft.observe(ANSWER, controls)
    terminal = verdict(records, decision='complete')
    terminal['business_evidence_fingerprint'] = fresh_seal
    assert draft.observe('Les contrôles sont terminés.', terminal)['decision'] == 'continue'
    draft = BusinessAnswerDraft(draft.checkpoint())
    terminal['business_evidence_fingerprint'] = expired_seal
    result=draft.observe('Réponse complète composée pendant la validité du catalogue.',terminal)
    assert result['decision']=='partial'
    assert result['answer_finalization']['reason']=='evidence_changed_during_composition'
    answer = partial_answer(draft.answer('', result), result)
    assert answer.strip() and ANSWER not in answer
    assert 'Réponse complète composée' not in answer
    assert draft.checkpoint() is None


@pytest.mark.parametrize('change', ['extra', 'old_text', 'invalid_seal', 'invalid_attempts',
    'negative_attempts', 'too_many_attempts', 'requested_without_attempt', 'not_requested_with_seal'])
def test_new_checkpoint_shape_is_strict_and_never_contains_an_old_answer(change):
    saved = {'text': None, 'fingerprint': None, 'standalone': {
        'requested': True, 'fingerprint': 'a' * 64, 'attempts': 1}}
    if change == 'extra':saved['standalone']['unexpected'] = True
    if change == 'old_text':saved.update(text=ANSWER, fingerprint='a' * 64)
    if change == 'invalid_seal':saved['standalone']['fingerprint'] = 'wrong'
    if change == 'invalid_attempts':saved['standalone']['attempts'] = True
    if change == 'negative_attempts':saved['standalone']['attempts'] = -1
    if change == 'too_many_attempts':saved['standalone']['attempts'] = 3
    if change == 'requested_without_attempt':saved['standalone']['attempts'] = 0
    if change == 'not_requested_with_seal':saved['standalone']['requested'] = False
    with pytest.raises(ProviderAdmissionError) as caught:BusinessAnswerDraft(saved)
    assert caught.value.code == 'methodology_draft_invalid'
