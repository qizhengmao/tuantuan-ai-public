"""Friendly UI labels; stable identifiers remain separate, never fallback text."""
from __future__ import annotations

import re
from typing import Iterable


def friendly_name(value: object, *, identity: str = "", known_ids: Iterable[str] = ()) -> str:
    text = str(value or "").strip()
    identities = known_ids if isinstance(known_ids, (set, frozenset)) else set(known_ids)
    match = re.search(r"\s+\[([^\[\]]+)\]$", text)
    if match and (match.group(1) == identity or match.group(1) in identities or _technical_id(match.group(1))):
        text = text[:match.start()].strip()
    if not text or text == identity or text in identities or _technical_id(text):
        return ""
    if any(ord(char) < 32 for char in text):
        text = " ".join(text.split())
    return text[:256]


def _technical_id(value: str) -> bool:
    return (value.startswith(("wxid_", "gh_", "Msg_")) or value.endswith("@chatroom")
            or bool(re.fullmatch(r"(?:session_|notification_)[a-zA-Z0-9_-]+", value)))
