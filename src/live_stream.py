"""Bounded server-sent event fanout for the independent workbench."""
import asyncio
import json
import threading


class MessageStream:
    def __init__(self):
        self._lock = threading.Lock()
        self._subscribers = {}
        self._revision = 0

    def publish(self, event):
        self._publish({"conversation_id": event.conversation_id, "message_id": event.id})

    def publish_state_change(self, kind="conversations"):
        """Invalidate metadata without inventing a chat message or unread event."""
        self._publish({"kind": kind})

    def _publish(self, fields):
        with self._lock:
            self._revision += 1
            payload = {"revision": self._revision, **fields}
            subscribers = list(self._subscribers.items())
        for queue, loop in subscribers:
            if not loop.is_closed():
                try:
                    loop.call_soon_threadsafe(self._offer, queue, payload)
                except RuntimeError:
                    pass

    @staticmethod
    def _offer(queue, payload):
        if queue.full():
            queue.get_nowait()
        queue.put_nowait(payload)

    async def events(self):
        queue = asyncio.Queue(maxsize=1)
        with self._lock:
            self._subscribers[queue] = asyncio.get_running_loop()
            revision = self._revision
        try:
            # A reconnect always invalidates client state, so missed events
            # during a network interruption are recovered by the normal API.
            yield f"event: messages\ndata: {json.dumps({'revision': revision})}\n\n"
            while True:
                try:
                    payload = await asyncio.wait_for(queue.get(), timeout=15)
                    yield f"event: messages\ndata: {json.dumps(payload)}\n\n"
                except asyncio.TimeoutError:
                    yield ": heartbeat\n\n"
        finally:
            with self._lock:
                self._subscribers.pop(queue, None)
