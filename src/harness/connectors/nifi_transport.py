"""Bounded NiFi reads; source credentials never enter the translated graph."""
from __future__ import annotations

import json
import os
import ssl
import time
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import (HTTPHandler, HTTPRedirectHandler, HTTPSHandler, ProxyHandler,
                            Request, build_opener)


class NiFiReadError(ValueError):
    """A source read failed, without echoing source bodies or credential values."""


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, request, response, code, message, headers, newurl):
        raise NiFiReadError('NiFi redirects are not followed; configure its final approved API origin')


def decode_json(raw):
    def pairs(values):
        result = {}
        for key, value in values:
            if key in result:
                raise NiFiReadError('NiFi JSON contains duplicate keys')
            result[key] = value
        return result

    def invalid(_):
        raise NiFiReadError('NiFi JSON contains a non-finite number')

    try:
        result = json.loads(raw.decode('utf-8'), object_pairs_hook=pairs, parse_constant=invalid)
    except (UnicodeError, json.JSONDecodeError, RecursionError):
        raise NiFiReadError('NiFi response must be valid bounded UTF-8 JSON') from None
    if not isinstance(result, dict):
        raise NiFiReadError('NiFi response must be a JSON object')
    return result


class NiFiReader:
    """One explicit collection, with lazy authentication and an aggregate budget.

    Only ``GET`` and the official credential-to-token authentication request are
    possible. URLs are assembled from trusted configuration and validated IDs.
    No redirects, ambient proxies, TLS downgrade or UI-only API fields are used.
    """

    def __init__(self, settings):
        self.settings = settings
        self.base = settings['location'].rstrip('/')
        if not self.base.endswith('/nifi-api'):
            self.base += '/nifi-api'
        self.timeout = settings.get('timeout_seconds', 15)
        self.max_bytes = settings.get('max_response_bytes', 16 * 1024 * 1024)
        self.deadline = time.monotonic() + settings.get('collection_timeout_seconds', 120)
        self.remaining_bytes = settings.get('max_total_bytes', 64 * 1024 * 1024)
        self.remaining_requests = settings.get('max_requests', 2000)
        self.token = None
        self.opener = None

    def _environment(self, field):
        name = self.settings.get(field)
        value = os.environ.get(name, '') if name else ''
        if name and (not value or any(c in value for c in '\r\n\0')):
            raise NiFiReadError('A required NiFi credential environment variable is unavailable or invalid')
        return value

    def _open(self):
        if self.opener is None:
            try:
                context = ssl.create_default_context(cafile=self.settings.get('ca_file'))
                if self.settings.get('client_certificate'):
                    context.load_cert_chain(self.settings['client_certificate'], self.settings.get('client_key'))
            except (OSError, ssl.SSLError):
                raise NiFiReadError('NiFi TLS configuration could not be loaded') from None
            self.opener = build_opener(ProxyHandler({}), _NoRedirect(),
                                      HTTPSHandler(context=context), HTTPHandler())
        return self.opener

    def _request(self, path, *, data=None, authenticate=False):
        if self.remaining_requests <= 0:
            raise NiFiReadError('NiFi collection request limit reached')
        remaining = self.deadline - time.monotonic()
        if remaining <= 0:
            raise NiFiReadError('NiFi collection deadline reached')
        self.remaining_requests -= 1
        headers = {'Accept': 'text/plain' if authenticate else 'application/json', 'Accept-Encoding': 'identity'}
        if self.token and not authenticate:
            headers['Authorization'] = 'Bearer ' + self.token
        if data is not None:
            headers['Content-Type'] = 'application/x-www-form-urlencoded'
        request = Request(self.base + path, headers=headers, data=data,
                          method='POST' if authenticate else 'GET')
        try:
            response = self._open().open(request, timeout=min(self.timeout, remaining))
            with response:
                if response.headers.get('Content-Encoding', 'identity').lower() != 'identity':
                    raise NiFiReadError('NiFi compressed responses are not accepted')
                length = response.headers.get('Content-Length')
                try:
                    if length is not None and (int(length) < 0 or int(length) > self.max_bytes):
                        raise NiFiReadError('NiFi response exceeds the configured byte limit')
                except ValueError:
                    raise NiFiReadError('NiFi returned an invalid or oversized content length') from None
                chunks, total = [], 0
                while True:
                    chunk = response.read(min(65536, self.max_bytes + 1 - total))
                    if not chunk:
                        break
                    total += len(chunk)
                    self.remaining_bytes -= len(chunk)
                    if total > self.max_bytes or self.remaining_bytes < 0:
                        raise NiFiReadError('NiFi response or collection exceeds the configured byte limit')
                    chunks.append(chunk)
                    if time.monotonic() >= self.deadline:
                        raise NiFiReadError('NiFi collection deadline reached')
                return b''.join(chunks)
        except HTTPError as error:
            # Neither error bodies nor echoed credentials belong in diagnostics.
            code = error.code
            try:
                error.close()
            finally:
                raise NiFiReadError(f'NiFi source read was refused (HTTP {code})') from None
        except (URLError, TimeoutError, OSError):
            raise NiFiReadError('NiFi source transport or TLS read failed') from None

    def _authenticate(self):
        if self.token is not None:
            return
        if self.settings.get('token_env'):
            self.token = self._environment('token_env')
        elif self.settings.get('username_env'):
            body = urlencode({'username': self._environment('username_env'),
                              'password': self._environment('password_env')}).encode()
            raw = self._request('/access/token', data=body, authenticate=True)
            try:
                token = raw.decode('ascii').strip()
            except UnicodeError:
                raise NiFiReadError('NiFi authentication returned an invalid token') from None
            if not token or len(token) > 32768 or any(c.isspace() or ord(c) < 32 for c in token):
                raise NiFiReadError('NiFi authentication returned an invalid token')
            self.token = token
        else:
            self.token = ''

    def get(self, path):
        self._authenticate()
        return decode_json(self._request(path))
