"""A small native loop keeps time even when Qt suspends the hidden page."""
from __future__ import annotations

import json
import re
import threading
from urllib.parse import urlsplit
from urllib.request import build_opener, HTTPRedirectHandler, ProxyHandler, Request


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None


def _count(value):
    if type(value) is not int or not 0 <= value <= 1000000:
        raise ValueError("Invalid reminder count")
    return value


def public_notice(payload):
    """Strictly whitelist the only data allowed onto the desktop."""
    result = {"count": _count(payload["count"]), "quiet": payload.get("quiet") is True, "signal": None}
    value = payload.get("signal")
    if value and not result["quiet"]:
        if (value.get("kind") not in ("reply", "important", "due") or
                not re.fullmatch(r"(?:[0-9a-f]{32})?", value.get("key", ""))):
            raise ValueError("Invalid notice")
        result["signal"] = {"kind": value["kind"], "key": value.get("key", ""),
                            "count": _count(value["count"]), "windows": value.get("windows") is True}
        if not 0 < result["signal"]["count"] <= result["count"]:
            raise ValueError("Invalid notice count")
    return result


def notice_text(signal):
    n = signal["count"]
    if signal.get("preview"):
        return "这是一条试提醒。点击可回到团团。"
    if signal["kind"] == "due":
        return "你设的提醒到时间了，点击查看。" if n == 1 else f"有 {n} 件待跟进的事，包含到点提醒。"
    if signal["kind"] == "important":
        return f"有 {n} 条消息值得先看，点击查看。"
    return f"有 {n} 条消息可能需要回复，点击查看。"


class ReminderWorker:
    def __init__(self, url, deliver, *, interval=4, opener=None):
        parts = urlsplit(url)
        if (parts.scheme != "http" or parts.hostname not in ("localhost", "127.0.0.1", "::1")
                or parts.username or parts.password or parts.path not in ("", "/") or parts.query or parts.fragment):
            raise ValueError("Reminders need a local API")
        self.url = url.rstrip("/") + "/api/followups/pulse"
        self._opener = opener or build_opener(ProxyHandler({}), _NoRedirect())
        self._deliver = deliver
        self._last = None
        self._pending = None
        self._attempts = 0
        self._stop = threading.Event()
        self._interval = interval
        self._thread = threading.Thread(target=self._run, name="pet-reminders", daemon=True)

    def check_once(self):
        if self._pending is None:
            request = Request(self.url, method="POST", data=b"{}", headers={"Content-Type": "application/json"})
            with self._opener.open(request, timeout=3) as response:
                data = response.read(4097)
                if len(data) > 4096:
                    raise ValueError("Oversized notice")
                self._pending = public_notice(json.loads(data))
                self._attempts = 0
        notice = self._pending
        state = notice["count"], notice["quiet"]
        if not self._stop.is_set() and (notice["signal"] or self._last != state):
            # Retry a temporarily blocked GUI once, then recheck current settings
            # and pending messages instead of replaying an obsolete notice forever.
            self._attempts += 1
            if self._attempts > 1:
                self._pending = None
            self._deliver(notice)
            self._last = state
        self._pending = None

    def _run(self):
        while not self._stop.is_set():
            try:
                self.check_once()
            except Exception:
                # The embedded server can restart, and Qt can temporarily be busy.
                # Never expose its response, a chat or a traceback on the desktop.
                self._last = None
            self._stop.wait(self._interval)

    def start(self):
        self._thread.start()

    def close(self):
        self._stop.set()  # Never join on the GUI thread while dispatch is pending.
