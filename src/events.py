"""Canonical, source-neutral chat events.

The application historically consumed a small CSV-specific ``Message``
dataclass.  ``ChatEvent`` is deliberately richer and follows the event shape
used by several newer local-first persona projects.  Keeping this object at
the import boundary lets the rest of the application remain compatible while
new exporters can preserve media, transcripts and provenance.
"""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any


SUPPORTED_ROLES = {"user", "persona", "system"}
SUPPORTED_TYPES = {
    "text", "sticker", "image", "voice", "video", "file", "system",
    "session_summary", "unknown",
}


def clean_message_text(text: object, sender: object = "") -> str:
    """Remove the sender line duplicated by some group-chat exporters.

    WeChat group exports commonly store ``sender:\nmessage`` in the content
    while also exposing the sender as a separate column.  Keeping both makes
    the UI and prompts repeat the same name.  The match is deliberately exact
    and anchored to the first line so ordinary messages containing a colon are
    left untouched.
    """

    value = str(text or "").strip()
    sender_value = str(sender or "").strip()
    if not value or not sender_value:
        return value
    # The duplicated sender format always contains a line break. Ordinary
    # one-line messages need no dynamic regex compilation (or cache churn).
    if "\n" not in value and "\r" not in value:
        return value
    pattern = re.compile(
        r"^\s*" + re.escape(sender_value) + r"\s*[:：]\s*(?:\r\n|\n|\r)",
        flags=re.IGNORECASE,
    )
    match = pattern.match(value)
    if not match:
        return value
    remainder = value[match.end() :].strip()
    return remainder or value


@dataclass(frozen=True)
class ChatEvent:
    """A normalized event independent of the original export format."""

    occurred_at: str
    role: str
    type: str = "text"
    text: str = ""
    id: str = ""
    sender: str = ""
    conversation: str = ""
    transcript: str = ""
    media_path: str = ""
    duration_seconds: float | None = None
    source_ref: dict[str, Any] = field(default_factory=dict)
    metadata: dict[str, Any] = field(default_factory=dict)
    sender_id: str = ""
    conversation_id: str = ""
    is_self: bool | None = None
    conversation_type: str = ""

    def normalized(self) -> "ChatEvent":
        """Return a validated event with a deterministic id when absent."""

        role = str(self.role or "system").strip().lower()
        role = {
            "assistant": "persona",
            "ai": "persona",
            "bot": "persona",
            "contact": "persona",
            "remote": "persona",
            "对方": "persona",
            "助手": "persona",
            "human": "user",
            "local": "user",
            "me": "user",
            "self": "user",
            "我": "user",
            "自己": "user",
        }.get(role, role)
        if role not in SUPPORTED_ROLES:
            role = "system"
        if self.is_self is not None and role != "system":
            role = "user" if self.is_self else "persona"
        event_type = str(self.type or "text").strip().lower()
        event_type = {
            "文本": "text",
            "文字": "text",
            "消息": "text",
            "普通消息": "text",
            "message": "text",
            "txt": "text",
            "图片": "image",
            "photo": "image",
            "语音": "voice",
            "audio": "voice",
            "视频": "video",
            "movie": "video",
            "表情包": "sticker",
            "emoji": "sticker",
            "文件": "file",
            "attachment": "file",
            "系统消息": "system",
            "会话摘要": "session_summary",
            "session-summary": "session_summary",
            "1": "text", "1.0": "text", "3": "image", "34": "voice",
            "43": "video", "47": "sticker", "49": "file", "10000": "system",
        }.get(event_type, event_type)
        if event_type not in SUPPORTED_TYPES:
            event_type = "unknown"
        if event_type == "system":
            role = "system"
        sender_id = str(self.sender_id or "").strip()
        conversation_id = str(self.conversation_id or "").strip()
        if not conversation_id:
            conversation_id = str((self.source_ref or {}).get("username", "") or "").strip()
        if not conversation_id:
            conversation_id = infer_conversation_id(self.id, self.conversation)
        conversation_type = str(self.conversation_type or "").strip().lower()
        if (conversation_id or self.conversation).endswith("@chatroom"):
            conversation_type = "group"
        occurred_at = str(self.occurred_at or "").strip()
        text = clean_message_text(self.text, self.sender)
        transcript = str(self.transcript or "").strip()
        event_id = str(self.id or "").strip() or make_event_id(
            occurred_at=occurred_at,
            role=role,
            sender=sender_id or str(self.sender or "").strip(),
            conversation=conversation_id or str(self.conversation or "").strip(),
            event_type=event_type,
            text=text,
            transcript=transcript,
        )
        duration = self.duration_seconds
        if duration is not None:
            try:
                duration = max(0.0, float(duration))
            except (TypeError, ValueError):
                duration = None
        return ChatEvent(
            occurred_at=occurred_at,
            role=role,
            type=event_type,
            text=text,
            id=event_id,
            sender=str(self.sender or "").strip(),
            conversation=str(self.conversation or "").strip(),
            transcript=transcript,
            media_path=str(self.media_path or "").strip(),
            duration_seconds=duration,
            source_ref=dict(self.source_ref or {}),
            metadata=dict(self.metadata or {}),
            sender_id=sender_id,
            conversation_id=conversation_id,
            is_self=True if role == "user" else False if role == "persona" else None,
            conversation_type=conversation_type,
        )

    def to_dict(self) -> dict[str, Any]:
        """Serialize using the public JSONL field names."""

        event = self.normalized()
        data = asdict(event)
        data["occurredAt"] = data.pop("occurred_at")
        data["mediaPath"] = data.pop("media_path")
        data["durationSeconds"] = data.pop("duration_seconds")
        data["sourceRef"] = data.pop("source_ref")
        data["senderId"] = data.pop("sender_id")
        data["conversationId"] = data.pop("conversation_id")
        data["isSelf"] = data.pop("is_self")
        data["conversationType"] = data.pop("conversation_type")
        data["metadata"] = data.pop("metadata")
        # Empty optional fields make exported JSONL noisy and are not useful to
        # importers, so omit them while retaining explicit zero durations.
        return {key: value for key, value in data.items() if value not in ("", None, {}, [])}

    def to_json(self) -> str:
        return json.dumps(self.to_dict(), ensure_ascii=False, separators=(",", ":"))


def make_event_id(
    *,
    occurred_at: str,
    role: str,
    sender: str,
    conversation: str,
    event_type: str,
    text: str,
    transcript: str,
) -> str:
    """Create a stable content fingerprint for exports without message ids."""

    payload = "\x1f".join(
        (occurred_at, role, sender, conversation, event_type, text, transcript)
    )
    return "evt_" + hashlib.sha256(payload.encode("utf-8")).hexdigest()[:24]


def event_from_dict(data: dict[str, Any], *, source_path: str = "") -> ChatEvent:
    """Parse both the public camelCase protocol and snake_case variants."""

    source_ref = data.get("sourceRef", data.get("source_ref", {}))
    metadata = data.get("metadata", data.get("meta", {}))
    if not isinstance(source_ref, dict):
        source_ref = {"value": source_ref}
    if not isinstance(metadata, dict):
        metadata = {"value": metadata}
    if source_path:
        metadata = {**metadata, "source_path": source_path}
    event = ChatEvent(
        id=str(data.get("id", "") or ""),
        occurred_at=str(data.get("occurredAt", data.get("occurred_at", data.get("time", ""))) or ""),
        role=str(data.get("role", "system") or "system"),
        type=str(data.get("type", "text") or "text"),
        text=str(data.get("text", data.get("content", "")) or ""),
        sender=str(data.get("sender", data.get("senderName", "")) or ""),
        conversation=str(
            data.get("conversation", data.get("conversationId", data.get("session", ""))) or ""
        ),
        transcript=str(data.get("transcript", "") or ""),
        media_path=str(data.get("mediaPath", data.get("media_path", "")) or ""),
        duration_seconds=data.get("durationSeconds", data.get("duration_seconds")),
        source_ref=source_ref,
        metadata=metadata,
        sender_id=str(data.get("senderId", data.get("sender_id", "")) or ""),
        conversation_id=str(data.get("conversationId", data.get("conversation_id", "")) or ""),
        is_self=_optional_bool(data.get("isSelf", data.get("is_self"))),
        conversation_type=str(data.get("conversationType", data.get("conversation_type", "")) or ""),
    )
    normalized = event.normalized()
    if not normalized.occurred_at:
        raise ValueError("聊天事件缺少 occurredAt/time 字段")
    if not normalized.text and not normalized.transcript and normalized.type == "text":
        raise ValueError("文本聊天事件缺少 text/content 字段")
    return normalized


def event_from_message(message: Any, *, local_sender_name: str = "我") -> ChatEvent:
    """Convert the legacy parser object without requiring it at import time."""

    sender = str(getattr(message, "sender", "") or "")
    is_self = getattr(message, "is_self", None)
    role = "user" if (is_self is True or (is_self is None and sender == local_sender_name)) else "persona"
    if str(getattr(message, "type", "")).lower() in {"system", "系统", "系统消息", "10000", "10000.0", "撤回消息", "拍一拍"}:
        role = "system"
    return ChatEvent(
        id=str(getattr(message, "message_id", "") or getattr(message, "id", "") or ""),
        occurred_at=str(getattr(message, "time", "") or ""),
        role=role,
        type=str(getattr(message, "type", "text") or "text"),
        text=str(getattr(message, "content", "") or ""),
        sender=sender,
        conversation=str(getattr(message, "conversation", "") or ""),
        sender_id=str(getattr(message, "sender_id", "") or ""),
        conversation_id=str(getattr(message, "conversation_id", "") or ""),
        is_self=is_self,
        conversation_type=str(getattr(message, "conversation_type", "") or ""),
        media_path=str(getattr(message, "media_path", "") or ""),
        duration_seconds=getattr(message, "duration_seconds", None),
        transcript=str(getattr(message, "transcript", "") or ""),
    ).normalized()


def message_from_event(
    event: ChatEvent,
    *,
    local_sender_name: str = "我",
    remote_sender_name: str | None = None,
) -> Any:
    """Convert a canonical event to the legacy ``parse.Message`` object."""

    # Imported lazily to keep ``src.events`` usable by standalone importers.
    from src.parse import Message

    item = event.normalized()
    if item.role == "user":
        sender = local_sender_name
    elif item.role == "system":
        sender = "系统消息"
    elif item.sender:
        sender = item.sender
    elif item.role == "persona":
        # Role-only exports often omit a sender.  The conversation name is a
        # more useful stable fallback than an opaque placeholder in that case.
        if item.conversation_type == "group":
            sender = item.sender_id or "未知群成员"
        else:
            sender = item.conversation or item.sender_id or remote_sender_name or "未知发送者"
    else:
        sender = "系统"
    content = clean_message_text(item.text or item.transcript, sender)
    if not content and item.type != "text":
        content = f"[{item.type}]"
    message_type = item.type
    if str(item.source_ref.get("kind", "")).strip() == "wechat_session_summary":
        message_type = "会话摘要"
    return Message(
        time=item.occurred_at,
        sender=sender,
        type=message_type,
        content=content,
        conversation=item.conversation or item.conversation_id or remote_sender_name or sender,
        message_id=item.id,
        media_path=item.media_path,
        duration_seconds=item.duration_seconds,
        transcript=item.transcript,
        sender_id=item.sender_id,
        conversation_id=item.conversation_id,
        is_self=item.is_self,
        conversation_type=item.conversation_type,
    )


def infer_conversation_id(message_id: object, conversation: object = "") -> str:
    """Recover identities encoded by the older bundled WeChat exporters."""
    name = str(conversation or "").strip()
    if name.endswith("@chatroom") or name.startswith("wxid_"):
        return name
    identifier = str(message_id or "").strip()
    summary = re.fullmatch(r"session_(.+)_[0-9a-f]{12}", identifier)
    if summary:
        return summary.group(1)
    username, separator, source_id = identifier.partition(":")
    if separator and source_id and username:
        return username
    return ""


def _optional_bool(value: Any) -> bool | None:
    if isinstance(value, bool):
        return value
    if str(value).strip().lower() in {"1", "true", "yes"}:
        return True
    if str(value).strip().lower() in {"0", "false", "no"}:
        return False
    return None


def write_jsonl(events: list[ChatEvent], path: str | Path) -> Path:
    """Write canonical events for interoperability with other tools."""

    output = Path(path)
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(
        "\n".join(event.normalized().to_json() for event in events) + ("\n" if events else ""),
        encoding="utf-8",
    )
    return output
