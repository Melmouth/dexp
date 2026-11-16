"""Serve product HTTP with a bounded drain and early stream notification."""
from __future__ import annotations

import uvicorn


class ProductServer(uvicorn.Server):
    async def shutdown(self,sockets=None):
        # Uvicorn otherwise waits for persistent SSE requests before entering
        # application lifespan cleanup. Notify them before that drain begins.
        event=getattr(self.config.app.state,'shutdown_event',None)
        if event is not None:
            event.set()
        await super().shutdown(sockets=sockets)


def run_product_server(app, *, host, port, proxy_headers=False):
    config=uvicorn.Config(app,host=host,port=port,access_log=False,log_level='warning',
                          proxy_headers=proxy_headers,timeout_graceful_shutdown=3)
    ProductServer(config).run()
