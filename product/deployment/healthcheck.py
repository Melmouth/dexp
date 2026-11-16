#!/usr/bin/env python3
"""Read only the product's source/model-free health endpoints."""
from __future__ import annotations

import argparse
import json
from urllib.request import build_opener, ProxyHandler, HTTPRedirectHandler, Request


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def check(kind='ready', *, port=8787, timeout=3):
    if kind not in ('live', 'ready') or type(port) is not int or not 1024 <= port <= 65535:
        raise ValueError('Invalid local product health check')
    opener=build_opener(ProxyHandler({}), NoRedirect())
    request=Request('http://127.0.0.1:'+str(port)+'/health/'+kind, method='GET')
    with opener.open(request, timeout=timeout) as response:
        if response.status!=200:
            return False
        raw=response.read(4097)
    if len(raw)>4096:
        return False
    value=json.loads(raw)
    return (isinstance(value,dict) and value.get('status')==('alive' if kind=='live' else 'ready')
            and (kind=='live' or value.get('source_services_started') is False
                 and value.get('model_request_performed') is False))


def main(argv=None):
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--kind', choices=('live','ready'), default='ready')
    parser.add_argument('--port', type=int, default=8787)
    args=parser.parse_args(argv)
    try:
        success=check(args.kind, port=args.port)
    except Exception:
        success=False
    # Fixed output: never expose an upstream error, URL, header or environment.
    print('ready' if success else 'unavailable')
    return 0 if success else 1


if __name__=='__main__':
    raise SystemExit(main())
