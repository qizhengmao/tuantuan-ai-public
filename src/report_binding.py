"""Bind reusable reports to source semantics and stable people, never nicknames."""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
from typing import Any, Iterable


def source_key(path: str | Path, *, source_format: str | None, local_sender_name: str) -> str:
    resolved = Path(path).resolve()
    kind = str(source_format or "").strip().lower()
    if kind in {"", "auto"}:
        kind = resolved.suffix.lower().lstrip(".") or "csv"
    if kind == "ndjson":
        kind = "jsonl"
    value = [os.path.normcase(str(resolved)), kind, local_sender_name]
    # No mtime, size or message count: normal appends must not invalidate an
    # existing identity. IDs below detect replacement by a different person.
    return hashlib.sha256(json.dumps(value, ensure_ascii=False).encode("utf-8")).hexdigest()


def make_binding(key: str, messages: Iterable[Any], *, scope: str) -> dict[str, Any]:
    rows = list(messages)
    senders = sorted({str(getattr(item, "sender_id", "") or "").strip() for item in rows} - {""})
    conversations = sorted({str(getattr(item, "conversation_id", "") or "").strip() for item in rows} - {""})
    verified = bool(rows) and len(senders) == 1 and all(getattr(item, "sender_id", "") for item in rows)
    if scope in {"conversation", "group_member"}:
        verified = verified and len(conversations) == 1 and all(getattr(item, "conversation_id", "") for item in rows)
    else:
        conversations = []  # A person can legitimately add new conversations.
    return {"version": 1, "source_key": key, "scope": scope,
            "conversation_ids": conversations, "sender_ids": senders, "verified": bool(verified)}


def matches(saved: Any, current: Any) -> bool:
    if not isinstance(saved, dict) or not isinstance(current, dict):
        return False
    if saved.get("verified") is not True or current.get("verified") is not True:
        return False
    fields = ("version", "source_key", "scope", "conversation_ids", "sender_ids")
    return all(saved.get(name) == current.get(name) for name in fields)


def historical_state(binding: Any) -> str:
    return "bound_to_recorded_source" if isinstance(binding, dict) and binding.get("verified") is True else "unverified_legacy"
