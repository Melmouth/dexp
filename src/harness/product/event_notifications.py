"""Wake durable event readers after commit, including writes from runtime threads.

Notifications carry no authority or event payload. Readers always drain SQLite
after registering and clearing their wakeup, so a notification race loses no data.
"""
from __future__ import annotations

import asyncio
from dataclasses import dataclass
import threading


@dataclass(eq=False)
class EventSubscription:
    loop: asyncio.AbstractEventLoop
    event: asyncio.Event

    def wake(self):
        if not self.loop.is_closed():
            try:
                self.loop.call_soon_threadsafe(self.event.set)
            except RuntimeError:
                # Loop shutdown may race this best-effort notification. The
                # committed journal remains the source for the next reader.
                pass


class EventNotifications:
    def __init__(self, store):
        self._lock = threading.RLock()
        self._sessions = {}
        self._closed = False
        self._unsubscribe = store.subscribe(self.publish)

    def subscribe(self, session_id):
        value = EventSubscription(asyncio.get_running_loop(), asyncio.Event())
        with self._lock:
            if self._closed:
                value.event.set()
            else:
                self._sessions.setdefault(session_id, set()).add(value)
        return value

    def unsubscribe(self, session_id, value):
        with self._lock:
            values = self._sessions.get(session_id, set())
            values.discard(value)
            if not values:
                self._sessions.pop(session_id, None)

    def publish(self, event):
        with self._lock:
            values = tuple(self._sessions.get(event['session_id'], ()))
        for value in values:
            value.wake()

    def close(self):
        self._unsubscribe()
        with self._lock:
            self._closed = True
            values = [value for values in self._sessions.values() for value in values]
            self._sessions.clear()
        for value in values:
            value.wake()


async def wait_for_event(subscription, stopping, timeout=1.0):
    waits = {asyncio.create_task(subscription.event.wait()), asyncio.create_task(stopping.wait())}
    try:
        await asyncio.wait(waits, timeout=timeout, return_when=asyncio.FIRST_COMPLETED)
    finally:
        for task in waits:
            task.cancel()
        await asyncio.gather(*waits, return_exceptions=True)
