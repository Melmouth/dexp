"""Refused HTTP responses are closed without reading or leaking their body."""

import io
from types import SimpleNamespace
from urllib.error import HTTPError

import pytest

from harness.connectors.nifi_transport import NiFiReadError, NiFiReader
from harness.models.http import ChatCompletionsModel, ModelTransportError


class UnreadBody(io.BytesIO):
    def read(self, *args, **kwargs):
        raise AssertionError("The private upstream response body must not be read")


@pytest.mark.parametrize("code", [302, 401, 403, 500])
@pytest.mark.parametrize("client", ["nifi", "model"])
def test_refused_response_is_closed_and_not_retried(monkeypatch, code, client):
    body = UnreadBody(b"PRIVATE_UPSTREAM_BODY")
    failure = HTTPError("https://example.invalid", code, "PRIVATE_PROVIDER_DIAGNOSTIC", {}, body)
    requests = []

    def refuse(request, **kwargs):
        requests.append(request)
        raise failure

    if client == "nifi":
        reader = NiFiReader({"location": "https://example.invalid"})
        reader.opener = SimpleNamespace(open=refuse)
        invoke = lambda: reader._request("/flow/process-groups/root")
        error_type = NiFiReadError
    else:
        monkeypatch.setattr("harness.models.http.build_opener", lambda *_: SimpleNamespace(open=refuse))
        model = ChatCompletionsModel("https://example.invalid/v1", "fixture", api_key="PRIVATE_KEY")
        invoke = lambda: model.complete([{"role": "user", "content": "PRIVATE_PROMPT"}], [])
        error_type = ModelTransportError
    with pytest.raises(error_type) as error:
        invoke()
    assert body.closed
    assert len(requests) == 1
    assert f"HTTP {code}" in str(error.value)
    assert "PRIVATE" not in str(error.value)


@pytest.mark.parametrize("client", ["nifi", "model"])
def test_cleanup_failure_keeps_the_original_safe_http_diagnostic(monkeypatch, client):
    class FailingClose(UnreadBody):
        def close(self):
            super().close()
            raise OSError("PRIVATE_CLOSE_FAILURE")

    body = FailingClose()
    failure = HTTPError("https://example.invalid", 403, "PRIVATE_PROVIDER_DIAGNOSTIC", {}, body)

    def refuse(*args, **kwargs):
        raise failure

    if client == "nifi":
        reader = NiFiReader({"location": "https://example.invalid"})
        reader.opener = SimpleNamespace(open=refuse)
        invoke = lambda: reader._request("/flow/process-groups/root")
        error_type = NiFiReadError
    else:
        monkeypatch.setattr("harness.models.http.build_opener", lambda *_: SimpleNamespace(open=refuse))
        model = ChatCompletionsModel("https://example.invalid/v1", "fixture")
        invoke = lambda: model.complete([], [])
        error_type = ModelTransportError
    with pytest.raises(error_type, match="HTTP 403") as error:
        invoke()
    assert body.closed and "PRIVATE" not in str(error.value)
