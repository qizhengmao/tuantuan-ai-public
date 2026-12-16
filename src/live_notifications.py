"""Best-effort Windows notification capture for live WeChat updates.

This source is intentionally separate from encrypted database export. It can
provide recent incoming-message summaries while a database shard is missing,
but it is not advertised as a complete history source.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import os
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

from src.events import ChatEvent
from src.live_csv import CSV_WRITE_LOCK

logger = logging.getLogger(__name__)


def _event_time(value: object) -> str:
    if isinstance(value, datetime):
        if value.tzinfo is None:
            value = value.replace(tzinfo=timezone.utc)
        return value.astimezone().replace(tzinfo=None).strftime("%Y-%m-%d %H:%M:%S")
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def _text_elements(notification: Any) -> list[str]:
    binding = notification.visual.get_binding("ToastGeneric")
    if binding is None:
        return []
    return [str(item.text or "").strip() for item in binding.get_text_elements() if str(item.text or "").strip()]


def _is_wechat(app_info: Any) -> bool:
    identity = " ".join(
        str(value or "")
        for value in (
            getattr(app_info, "app_user_model_id", ""),
            getattr(app_info, "id", ""),
            getattr(getattr(app_info, "display_info", None), "display_name", ""),
        )
    ).lower()
    configured = {
        item.strip().lower()
        for item in str(os.environ.get("WECHAT_NOTIFICATION_APP_IDS", "")).split(",")
        if item.strip()
    }
    return any(token in identity for token in configured) or any(
        token in identity for token in ("weixin", "wechat", "weixin.exe", "tencent.wechat")
    )


def notification_to_event(item: Any) -> ChatEvent | None:
    if not _is_wechat(item.app_info):
        return None
    texts = _text_elements(item.notification)
    if not texts:
        return None
    sender = texts[0]
    content = "\n".join(texts[1:]).strip()
    if not content:
        content = sender
        sender = ""
    occurred_at = _event_time(getattr(item, "creation_time", None))
    event_id = "live_" + hashlib.sha256(
        f"{item.id}\x1f{occurred_at}\x1f{sender}\x1f{content}".encode("utf-8")
    ).hexdigest()[:24]
    return ChatEvent(
        id=event_id,
        occurred_at=occurred_at,
        role="persona",
        type="text",
        text=content,
        sender=sender,
        conversation=sender,
        source_ref={"kind": "windows_notification", "notification_id": int(item.id)},
        metadata={"possibly_partial": True, "identity_unverified": True},
    ).normalized()


class NotificationCapture:
    def __init__(self, output_path: Path, *, interval_seconds: float = 1.0,
                 should_capture: Callable[[], bool] | None = None) -> None:
        self.output_path = output_path
        self.interval_seconds = max(0.1, float(interval_seconds))
        self.should_capture = should_capture
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._on_event: Callable[[ChatEvent], None] | None = None

    def start(self, *, on_event: Callable[[ChatEvent], None] | None = None) -> bool:
        if self._thread and self._thread.is_alive():
            return True
        try:
            from winrt.windows.ui.notifications.management import UserNotificationListener
        except ImportError:
            logger.info("Windows notification capture disabled: install winrt packages")
            return False
        if UserNotificationListener.current.get_access_status().value != 1:
            logger.warning("Windows notification listener access is not allowed")
            return False
        self._on_event = on_event
        self._stop.clear()
        self._thread = threading.Thread(target=self._run, name="wechat-notifications", daemon=True)
        self._thread.start()
        return True

    def stop(self) -> None:
        self._stop.set()

    def _run(self) -> None:
        try:
            asyncio.run(self._poll())
        except Exception:
            logger.exception("Windows notification listener stopped")

    async def _poll(self) -> None:
        from winrt.windows.ui.notifications import NotificationKinds
        from winrt.windows.ui.notifications.management import UserNotificationListener

        listener = UserNotificationListener.current
        seen: dict[str, None] = {}
        first_poll = True
        while not self._stop.is_set():
            try:
                if self.should_capture is not None and not self.should_capture():
                    # Don't enumerate the user's notification centre while the
                    # full source is working. Re-baseline after any gap.
                    first_poll = True
                    await asyncio.sleep(self.interval_seconds)
                    continue
                notifications = await listener.get_notifications_async(NotificationKinds.TOAST)
                for item in notifications:
                    event = notification_to_event(item)
                    if event is None or event.id in seen:
                        continue
                    if first_poll:
                        seen[event.id] = None
                        continue
                    if self.should_capture is None or self.should_capture():
                        self._append(event)
                    seen[event.id] = None
                first_poll = False
                # Keep recent content fingerprints in arrival order; Windows
                # may replace an existing notification with the same numeric id.
                if len(seen) > 5000:
                    seen = dict(list(seen.items())[-2000:])
            except Exception:
                logger.exception("Windows notification poll failed")
            await asyncio.sleep(self.interval_seconds)

    def _append(self, event: ChatEvent) -> None:
        with CSV_WRITE_LOCK:
            self.output_path.parent.mkdir(parents=True, exist_ok=True)
            with self.output_path.open("a", encoding="utf-8") as file:
                file.write(event.to_json() + "\n")
        if self._on_event:
            self._on_event(event)


def live_notification_path(config: dict[str, Any]) -> Path:
    configured = str(config.get("live_notifications_path") or "data/live_notifications.jsonl")
    path = Path(configured)
    return path if path.is_absolute() else Path.cwd() / path
