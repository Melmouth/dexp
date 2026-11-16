"""Context admission is distinct from an unavailable provider or storage event."""
import pytest

from harness.product.execution_errors import error_payload
from harness.product.native_policy import ProviderAdmissionError


@pytest.mark.parametrize('code',['context_budget_exceeded','context_result_budget_exceeded','api_context_length_exceeded'])
def test_context_failure_preserves_typed_diagnostic_and_action(code):
    payload=error_payload(ProviderAdmissionError(code),partial_results_preserved=True)
    assert payload['category']=='context'
    assert 'périmètre' in payload['message'] and 'davantage de contexte' in payload['message']
    assert payload['recovery']=={'action':'retry_new_request','automatic':False,'review_required':True}
    assert payload['partial_results_preserved'] and payload['code']==code


def test_storage_event_ceiling_is_not_mislabeled_as_a_model_token_window():
    payload=error_payload(ProviderAdmissionError('event_too_large'))
    assert payload['category']=='processing'
