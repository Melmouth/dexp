"""Bound request bytes before JSON/form parsing, including chunked transports."""
import re
from starlette.responses import JSONResponse


def request_limit(path):
    """Only raw file uploads receive the file budget; metadata uses URL/headers."""
    if isinstance(path, str) and re.fullmatch(r'/api/v1/sessions/[A-Za-z0-9_-]{1,128}/documents', path):
        return 64 * 1024 * 1024
    return 1_100_000


class RequestBodyLimit:
    def __init__(self,app,maximum=1100000):
        self.app,self.maximum=app,maximum

    async def __call__(self,scope,receive,send):
        if scope['type']!='http' or scope.get('method') not in {'POST','PUT','PATCH'}:
            return await self.app(scope,receive,send)
        maximum = request_limit(scope.get('path', '')) if self.maximum == 1_100_000 else self.maximum
        body=bytearray()
        while True:
            message=await receive()
            if message['type']=='http.disconnect':
                return
            body.extend(message.get('body',b''))
            if len(body)>maximum:
                response=JSONResponse({'detail':{'code':'request_too_large'}},status_code=413)
                await response(scope,receive,send)
                return
            if not message.get('more_body',False):
                break
        delivered=False
        async def cached_receive():
            nonlocal delivered
            if not delivered:
                delivered=True
                return {'type':'http.request','body':bytes(body),'more_body':False}
            return await receive()
        await self.app(scope,cached_receive,send)
