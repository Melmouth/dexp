"""The shipped ingress and raw upload transport preserve the advertised bounds."""

import asyncio
from pathlib import Path
import re

import pytest

from harness.product.documents import FORMAT_LIMITS
from harness.product.http_security import RequestBodyLimit, request_limit


ROOT = Path(__file__).resolve().parents[2]
UPLOAD = "/api/v1/sessions/" + "a" * 32 + "/documents"


def test_ingress_admits_the_advertised_raw_upload_only_on_its_exact_route():
    text = (ROOT / "product/ingress.example.conf").read_text()
    location = re.search(r'location\s+~\s+"([^"\n]+)"\s*\{\s*client_max_body_size\s+(\d+)m;', text)
    assert location is not None
    assert re.fullmatch(location[1], UPLOAD)
    assert not re.fullmatch(location[1], UPLOAD + "/extract")
    assert not re.fullmatch(location[1], "/api/v1/sessions/" + "a" * 129 + "/documents")
    assert int(location[2]) * 1024 * 1024 == request_limit(UPLOAD) == max(FORMAT_LIMITS.values())
    assert location.start() < text.index("location ~ ^/(api/v1/|auth/|console")
    assert "client_max_body_size 2m;" in text[:text.index("location = /health/live")]
    assert request_limit("/api/v1/sessions/abc/messages") == 1_100_000


@pytest.mark.parametrize("path,size,expected", [
    (UPLOAD, 64 * 1024 * 1024, 204),
    (UPLOAD, 64 * 1024 * 1024 + 1, 413),
    ("/api/v1/sessions/abc/messages", 2 * 1024 * 1024, 413),
])
def test_raw_upload_body_edge_uses_no_multipart_allowance(path, size, expected):
    async def scenario():
        remaining = size
        sent, received = [], []
        chunk = b"x" * 65536

        async def receive():
            nonlocal remaining
            count = min(remaining, len(chunk))
            remaining -= count
            return {"type": "http.request", "body": chunk[:count], "more_body": remaining > 0}

        async def send(message):
            sent.append(message)

        async def downstream(scope, body, send):
            message = await body()
            received.append(len(message["body"]))
            await send({"type": "http.response.start", "status": 204, "headers": []})
            await send({"type": "http.response.body", "body": b""})

        scope = {"type": "http", "method": "POST", "path": path, "headers": []}
        await RequestBodyLimit(downstream)(scope, receive, send)
        assert next(message["status"] for message in sent if message["type"] == "http.response.start") == expected
        assert received == ([size] if expected == 204 else [])

    asyncio.run(scenario())
