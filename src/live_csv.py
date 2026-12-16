"""Persist captured live WeChat events into the canonical CSV incrementally."""

from __future__ import annotations

import csv
import hashlib
import json
import os
import threading
import time
from dataclasses import replace
from pathlib import Path
from typing import Any

from src.events import ChatEvent, event_from_dict


CSV_WRITE_LOCK = threading.RLock()
_KNOWN_IDS: dict[Path, tuple[int, set[str]]] = {}
_FIELDS = [
    "时间", "发送人", "类型", "内容", "会话", "wxid", "message_id",
    "media_path", "duration_seconds", "transcript",
    "sender_id", "conversation_id", "is_sender", "conversation_type", "role", "source_kind",
]


def append_live_event_to_csv(event: ChatEvent, csv_path: str | Path) -> bool:
    """Append one event exactly once, extending older CSV headers when needed."""

    path = Path(csv_path).resolve()
    item = normalize_live_event_for_csv(event)
    if not item.id:
        return False
    with CSV_WRITE_LOCK:
        path.parent.mkdir(parents=True, exist_ok=True)
        # Backfills normally contain already persisted ids. Avoid reading and
        # migrating the header for every historical duplicate during startup.
        if path.exists() and path.stat().st_size and item.id in _known_message_ids(path):
            return False
        _ensure_csv_fields(path)
        known = _known_message_ids(path)
        row = _event_row(item)
        # The file already owns its optional BOM. Using utf-8-sig for every
        # append would inject a BOM at the start of each newly appended row.
        with path.open("a", newline="", encoding="utf-8") as file:
            writer = csv.DictWriter(file, fieldnames=_csv_fields(path))
            writer.writerow(row)
        known.add(item.id)
        _KNOWN_IDS[path] = (path.stat().st_mtime_ns, known)
        return True


def normalize_live_event_for_csv(event: ChatEvent) -> ChatEvent:
    """Return the exact normalized event persisted by the live CSV writer."""

    item = event.normalized()
    if str(item.source_ref.get("kind", "")).strip() == "wechat_session_summary":
        username = str(item.source_ref.get("username", "") or item.conversation).strip()
        fingerprint = hashlib.sha256(
            "\x1f".join((item.occurred_at, item.sender, item.text)).encode("utf-8")
        ).hexdigest()[:12]
        item = replace(item, id=f"session_{username}_{fingerprint}").normalized()
    return item


def prime_live_csv_index(csv_path: str | Path) -> int:
    """Load the append deduplication set during application startup."""

    path = Path(csv_path).resolve()
    if not path.exists():
        return 0
    with CSV_WRITE_LOCK:
        return len(_known_message_ids(path))


def backfill_live_jsonl_to_csv(jsonl_path: str | Path, csv_path: str | Path) -> int:
    """Copy previously captured events into CSV without duplicating ids."""

    source = Path(jsonl_path)
    if not source.exists():
        return 0
    added = 0
    with source.open("r", encoding="utf-8-sig") as file:
        for raw_line in file:
            line = raw_line.strip()
            if not line:
                continue
            try:
                value = json.loads(line)
                if isinstance(value, dict) and append_live_event_to_csv(
                    event_from_dict(value, source_path=str(source)), csv_path
                ):
                    added += 1
            except (json.JSONDecodeError, ValueError, OSError):
                continue
    return added


def _event_row(event: ChatEvent) -> dict[str, Any]:
    source_kind = str(event.source_ref.get("kind", "")).strip()
    type_name = {
        "text": "文本",
        "image": "图片",
        "voice": "语音",
        "video": "视频",
        "sticker": "表情包",
        "file": "文件",
        "system": "系统消息",
        "session_summary": "会话摘要",
    }.get(event.type, event.type or "未知类型")
    if source_kind == "wechat_session_summary":
        type_name = "会话摘要"
    return {
        "时间": event.occurred_at,
        "发送人": event.sender,
        "类型": type_name,
        "内容": event.text or event.transcript or f"[{type_name}]",
        "会话": event.conversation or event.sender,
        "wxid": event.conversation_id or str(event.source_ref.get("username", "") or ""),
        "sender_id": event.sender_id,
        "conversation_id": event.conversation_id,
        "is_sender": "" if event.is_self is None else int(event.is_self),
        "conversation_type": event.conversation_type,
        "role": event.role,
        "source_kind": source_kind,
        "message_id": event.id,
        "media_path": event.media_path,
        "duration_seconds": "" if event.duration_seconds is None else event.duration_seconds,
        "transcript": event.transcript,
    }


def _ensure_csv_fields(path: Path) -> None:
    if not path.exists() or path.stat().st_size == 0:
        with path.open("w", newline="", encoding="utf-8-sig") as file:
            csv.DictWriter(file, fieldnames=_FIELDS).writeheader()
        return
    fields = _csv_fields(path)
    missing = [field for field in _FIELDS if field not in fields]
    if not missing:
        return
    rows = _read_rows(path)
    new_fields = [*fields, *missing]
    temporary = path.with_name(f".{path.name}.{os.getpid()}.{time.time_ns()}.tmp")
    try:
        with temporary.open("w", newline="", encoding="utf-8-sig") as file:
            writer = csv.DictWriter(file, fieldnames=new_fields)
            writer.writeheader()
            writer.writerows(rows)
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)
    _KNOWN_IDS.pop(path, None)


def _csv_fields(path: Path) -> list[str]:
    with path.open("r", newline="", encoding="utf-8-sig") as file:
        return list(csv.DictReader(file).fieldnames or [])


def _read_rows(path: Path) -> list[dict[str, str]]:
    with path.open("r", newline="", encoding="utf-8-sig") as file:
        return list(csv.DictReader(file))


def _known_message_ids(path: Path) -> set[str]:
    stat = path.stat()
    cached = _KNOWN_IDS.get(path)
    if cached and cached[0] == stat.st_mtime_ns:
        return cached[1]
    with path.open("r", newline="", encoding="utf-8-sig") as file:
        ids = {
            str(row.get("message_id", "") or "").strip()
            for row in csv.DictReader(file)
            if str(row.get("message_id", "") or "").strip()
        }
    _KNOWN_IDS[path] = (stat.st_mtime_ns, ids)
    return ids
