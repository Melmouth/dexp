"""Programmer failures are service errors, never invented provider outages."""

import pytest

from harness.core import StoreError
from harness.product.app import _provider_error
from harness.product.execution_errors import error_payload
from harness.product.native_policy import ProviderAdmissionError


@pytest.mark.parametrize(
    "error", [KeyError("PRIVATE"), IndexError("PRIVATE"), TypeError("PRIVATE"), AttributeError("PRIVATE")]
)
def test_untyped_programmer_failure_retains_no_payload_and_names_service_origin(error):
    value = error_payload(error, partial_results_preserved=True)
    assert value["code"] == "server_processing_failed" and value["category"] == "processing"
    assert value["diagnostic"]["phase"] == "server_processing"
    assert value["diagnostic"]["exception_type"] == type(error).__name__
    assert value["partial_results_preserved"] is True and value["recovery"]["automatic"] is False
    assert "PRIVATE" not in str(value)
    assert _provider_error(error).code == "server_processing_failed"


@pytest.mark.parametrize(
    "error", [ProviderAdmissionError("api_transport_interrupted"), StoreError("permission_denied", "PRIVATE")]
)
def test_existing_provider_and_authority_codes_remain_exact(error):
    assert error_payload(error)["code"] == error.code
