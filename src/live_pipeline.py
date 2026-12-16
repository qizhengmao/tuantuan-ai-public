"""Acknowledge captured events only after persistence and index repair succeed."""
from collections import OrderedDict
import threading


class LiveEventSink:
    def __init__(self, persist, update_index, notify=None, *, dedupe_limit=10000):
        self.persist = persist
        self.update_index = update_index
        self.notify = notify
        self.dedupe_limit = dedupe_limit
        self._completed = OrderedDict()
        self._lock = threading.Lock()

    def __call__(self, event):
        key = (event.conversation_id or event.conversation, event.id)
        with self._lock:
            if event.id and key in self._completed:
                return
            self.persist(event)
            # persist may return False on retry because the prior attempt wrote
            # the file but failed before updating the index or notifications.
            self.update_index(event)
            if self.notify:
                self.notify(event)
            if event.id:
                self._completed[key] = None
                while len(self._completed) > self.dedupe_limit:
                    self._completed.popitem(last=False)
