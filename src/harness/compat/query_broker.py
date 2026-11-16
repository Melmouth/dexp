"""Private authenticated connector transport with a closed typed JSON codec.

The endpoint is scoped to one trusted backend operation. It is not an MCP tool or a
network service for clients. JSON values use a closed codec, never pickle.
"""
from __future__ import annotations

from contextlib import contextmanager
import datetime
import decimal
import hmac
import json
import math
import os
import secrets
import socket
import socketserver
import struct
import tempfile
import threading
import time

MAX_FRAME = 64 * 1024 * 1024
MAX_REQUEST = 2 * 1024 * 1024
MAX_ROWS = 5_000_000
from harness.results.query_errors import MESSAGES as MESSAGES, QueryFailure, failure_code


def encode(value, depth=0):
    if depth > 32:
        raise QueryFailure('query_result_invalid')
    if value is None or type(value) in (str, bool, int):
        return value
    if type(value) is float:
        return value if math.isfinite(value) else {'t': 'float', 'v': repr(value)}
    if isinstance(value, decimal.Decimal):
        return {'t': 'decimal', 'v': str(value)}
    if isinstance(value, datetime.datetime):
        return {'t': 'datetime', 'v': value.isoformat()}
    if isinstance(value, datetime.date):
        return {'t': 'date', 'v': value.isoformat()}
    if isinstance(value, datetime.time):
        return {'t': 'time', 'v': value.isoformat()}
    if isinstance(value, datetime.timedelta):
        return {'t': 'timedelta', 'v': [value.days, value.seconds, value.microseconds]}
    if isinstance(value, (bytes, bytearray, memoryview)):
        return {'t': 'bytes', 'v': bytes(value).hex()}
    if isinstance(value, (list, tuple)):
        return [encode(item, depth + 1) for item in value]
    if isinstance(value, dict) and all(isinstance(key, str) for key in value):
        return {'t': 'map', 'v': [[key, encode(item, depth + 1)] for key, item in value.items()]}
    raise QueryFailure('query_result_invalid')


def decode(value, depth=0):
    if depth > 32:
        raise QueryFailure('query_protocol')
    if value is None or type(value) in (str, bool, int):
        return value
    if type(value) is float and math.isfinite(value):
        return value
    if isinstance(value, list):
        return [decode(item, depth + 1) for item in value]
    if not isinstance(value, dict) or set(value) != {'t', 'v'}:
        raise QueryFailure('query_protocol')
    kind, item = value['t'], value['v']
    try:
        if kind == 'map' and isinstance(item, list):
            result = {}
            for pair in item:
                if not isinstance(pair, list) or len(pair) != 2 or not isinstance(pair[0], str) or pair[0] in result:
                    raise QueryFailure('query_protocol')
                result[pair[0]] = decode(pair[1], depth + 1)
            return result
        if kind == 'decimal' and isinstance(item, str):
            return decimal.Decimal(item)
        if kind in ('datetime', 'date', 'time') and isinstance(item, str):
            return getattr(datetime, kind).fromisoformat(item)
        if kind == 'timedelta' and isinstance(item, list) and len(item) == 3 and all(type(v) is int for v in item):
            return datetime.timedelta(days=item[0], seconds=item[1], microseconds=item[2])
        if kind == 'bytes' and isinstance(item, str):
            return bytes.fromhex(item)
        if kind == 'float' and item in ('nan', 'inf', '-inf'):
            return float(item)
    except (ValueError, TypeError, OverflowError, decimal.InvalidOperation):
        raise QueryFailure('query_protocol') from None
    raise QueryFailure('query_protocol')


def _read(sock, count):
    parts = []
    while count:
        part = sock.recv(min(count, 65536))
        if not part:
            raise QueryFailure('query_protocol')
        parts.append(part)
        count -= len(part)
    return b''.join(parts)


def receive(sock, maximum=MAX_FRAME):
    size = struct.unpack('!Q', _read(sock, 8))[0]
    if not 0 < size <= maximum:
        raise QueryFailure('query_result_too_large')
    try:
        return decode(json.loads(_read(sock, size)))
    except (UnicodeError, ValueError, RecursionError):
        raise QueryFailure('query_protocol') from None


def send(sock, value, maximum=MAX_FRAME):
    payload = bytearray()
    for part in json.JSONEncoder(allow_nan=False, separators=(',', ':')).iterencode(encode(value)):
        chunk = part.encode()
        if len(payload) + len(chunk) > maximum:
            raise QueryFailure('query_result_too_large')
        payload.extend(chunk)
    sock.sendall(struct.pack('!Q', len(payload)))
    sock.sendall(payload)


from harness.connectors.query_execution import QueryDispatcher as QueryDispatcher, validate_result


@contextmanager
def serve(dispatcher):
    """Short-lived private authenticated endpoint; never logged or persisted."""
    token = secrets.token_urlsafe(32)
    slots = threading.BoundedSemaphore(10)
    class Handler(socketserver.BaseRequestHandler):
        def handle(self):
            self.request.settimeout(max(1, dispatcher.deadline - time.monotonic()))
            try:
                envelope = receive(self.request, MAX_REQUEST)
                if (not isinstance(envelope, dict) or set(envelope) != {'token', 'query'}
                        or not isinstance(envelope['token'], str)
                        or not hmac.compare_digest(envelope['token'], token)):
                    raise QueryFailure('query_protocol')
                with slots:
                    result = dispatcher.execute(envelope['query'])
                send(self.request, {'ok': True, 'result': result})
            except Exception as error:
                code = failure_code(error)
                try:
                    send(self.request, {'ok': False, 'code': code})
                except (OSError, QueryFailure):
                    pass
    unix = hasattr(socket, 'AF_UNIX') and os.name != 'nt'
    base = socketserver.UnixStreamServer if unix else socketserver.TCPServer
    class Server(socketserver.ThreadingMixIn, base):
        daemon_threads = True
        block_on_close = False
        def handle_error(self, request, client_address):
            pass  # No SQL, credentials, or private endpoint in exception logs.
    with tempfile.TemporaryDirectory(prefix='harness-query-') as directory:
        os.chmod(directory, 0o700)
        address = os.path.join(directory, 'query.sock') if unix else ('127.0.0.1', 0)
        with Server(address, Handler) as server:
            if unix:
                os.chmod(address, 0o600)
            thread = threading.Thread(target=server.serve_forever, kwargs={'poll_interval': 0.05}, daemon=True)
            thread.start()
            try:
                yield {'family': 'unix' if unix else 'tcp', 'address': server.server_address, 'token': token,
                       'timeout': max(1, int(dispatcher.deadline - time.monotonic()))}
            finally:
                dispatcher.closed.set()
                server.shutdown()
                thread.join(timeout=1)


class QueryClient:
    def __init__(self, endpoint):
        self.endpoint = endpoint

    def query(self, source, sql, parameters=(), max_rows=500, include_total=True):
        return self._request({'source': source, 'sql': sql, 'parameters': parameters,
            'max_rows': max_rows, 'include_total': include_total},max_rows)

    def column_exists(self, source, schema, table, column):
        return self._request({'operation':'column_exists','source':source,'schema':schema,
            'table':table,'column':column},1)

    def _request(self, request, max_rows):
        family = socket.AF_UNIX if self.endpoint['family'] == 'unix' else socket.AF_INET
        address = self.endpoint['address'] if family == socket.AF_UNIX else tuple(self.endpoint['address'])
        try:
            with socket.socket(family, socket.SOCK_STREAM) as connection:
                connection.settimeout(self.endpoint['timeout'])
                connection.connect(address)
                send(connection, {'token': self.endpoint['token'], 'query': request}, MAX_REQUEST)
                response = receive(connection)
        except (OSError, ValueError, KeyError):
            raise QueryFailure('query_protocol') from None
        if not isinstance(response, dict) or type(response.get('ok')) is not bool:
            raise QueryFailure('query_protocol')
        if not response['ok']:
            raise QueryFailure(response.get('code'))
        return validate_result(response.get('result'), max_rows)
