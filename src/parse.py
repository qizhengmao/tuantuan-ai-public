from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
import re
from typing import Iterable

import pandas as pd

from src.events import ChatEvent, clean_message_text, infer_conversation_id, message_from_event as _message_from_event


TEXT_TYPE_VALUES = {"1", "1.0", "text", "文本", "文字", "消息", "普通消息"}
SYSTEM_TYPE_VALUES = {
    "10000", "10000.0", "system", "系统", "系统消息", "撤回消息", "拍一拍",
}

COLUMN_ALIASES = {
    "time": (
        "time",
        "create_time",
        "createtime",
        "strtime",
        "str_time",
        "发送时间",
        "时间",
        "日期",
    ),
    "sender": (
        "sender",
        "from",
        "speaker",
        "nickname",
        "nick_name",
        "remark",
        "发送者",
        "发送人",
        "发言人",
        "昵称",
        "备注",
    ),
    "conversation": (
        "conversation",
        "session",
        "chat",
        "room",
        "talker",
        "会话",
        "聊天对象",
        "联系人",
        "群聊",
    ),
    "is_sender": ("issender", "is_sender", "is_send", "is_self", "是否发送", "我发送"),
    "type": ("type", "msgtype", "msg_type", "消息类型", "类型"),
    "content": (
        "content",
        "strcontent",
        "str_content",
        "message",
        "msg",
        "text",
        "消息内容",
        "内容",
        "文本",
    ),
    "message_id": ("message_id", "messageid", "msg_id", "msgid", "消息id"),
    "sender_id": ("sender_id", "senderid", "sender_wxid", "sender_username", "发送者id"),
    "conversation_id": ("conversation_id", "conversationid", "talker_id", "talker_wxid", "wxid", "会话id"),
    "conversation_type": ("conversation_type", "conversationtype", "chat_type"),
    "media_path": ("media_path", "mediapath", "媒体路径", "文件路径"),
    "duration_seconds": ("duration_seconds", "duration", "时长", "时长秒"),
    "transcript": ("transcript", "audio_text", "语音转文字", "转写文字"),
}


@dataclass(frozen=True)
class Message:
    time: str
    sender: str
    type: str
    content: str
    conversation: str = ""
    message_id: str = ""
    media_path: str = ""
    duration_seconds: float | None = None
    transcript: str = ""
    # Names are presentation only. Preserve source identities separately so
    # duplicate nicknames and later contact renames cannot merge people.
    sender_id: str = ""
    conversation_id: str = ""
    is_self: bool | None = None
    conversation_type: str = ""


def load_messages(
    csv_path: str | Path,
    *,
    local_sender_name: str = "我",
    remote_sender_name: str | None = None,
    text_only: bool = True,
    source_format: str | None = None,
) -> list[Message]:
    """Load a registered chat source into normalized Message objects.

    ``csv`` remains the default for backwards compatibility.  Other formats
    go through the source-neutral importer registry, either by an explicit
    ``source_format`` or by the file extension when ``auto`` is used.
    """

    path = Path(csv_path)
    format_name = (source_format or "").strip().lower()
    if format_name in {"jsonl", "ndjson", "json"} or (
        format_name in {"", "auto"} and path.suffix.lower() not in {"", ".csv"}
    ):
        from src.importers import load_messages_from_source

        return load_messages_from_source(
            path,
            source_format=None if format_name == "auto" else (format_name or None),
            local_sender_name=local_sender_name,
            remote_sender_name=remote_sender_name,
            text_only=text_only,
        )
    if format_name not in {"", "auto", "csv"}:
        # Explicit custom formats must reach the registry so a plugin can
        # provide the adapter without modifying this legacy parser.
        from src.importers import load_messages_from_source

        return load_messages_from_source(
            path,
            source_format=format_name,
            local_sender_name=local_sender_name,
            remote_sender_name=remote_sender_name,
            text_only=text_only,
        )
    return _load_csv_messages(
        path,
        local_sender_name=local_sender_name,
        remote_sender_name=remote_sender_name,
        text_only=text_only,
    )


def _load_csv_messages(
    csv_path: str | Path,
    *,
    local_sender_name: str = "我",
    remote_sender_name: str | None = None,
    text_only: bool = True,
) -> list[Message]:
    """Load a WeChatMsg CSV export into the legacy normalized objects."""
    df = _read_csv(csv_path)
    columns = _resolve_columns(df.columns)

    if "content" not in columns:
        raise ValueError(
            "找不到消息内容列。请确认 CSV 至少包含 content/StrContent/消息内容/内容 等字段。"
        )

    messages: list[Message] = []
    # ``iterrows`` coerces every row into a pandas Series and is surprisingly
    # expensive for a large WeChat export.  Tuple iteration keeps the same
    # parsing semantics while making the first page load practical.
    column_names = list(df.columns)
    fallback_conversation = ""
    if "conversation" not in columns:
        peer_column = columns.get("sender") or columns.get("sender_id")
        if not peer_column:
            fallback_conversation = remote_sender_name or ""
        else:
            flags = df[columns["is_sender"]] if "is_sender" in columns else [None] * len(df)
            peers = set()
            for value, flag in zip(df[peer_column], flags):
                name = _clean(value)
                direction = _parse_bool(flag)
                if name and direction is not True and (direction is False or name != local_sender_name):
                    peers.add(name)
            if len(peers) == 1:
                fallback_conversation = peers.pop()
    for values in df.itertuples(index=False, name=None):
        row = dict(zip(column_names, values))
        msg_type = _clean(row.get(columns.get("type", ""), ""))
        raw_content = _clean(row.get(columns["content"], ""))
        if not raw_content:
            continue
        if text_only and not _is_text_message(msg_type):
            continue

        sender = _resolve_sender(row, columns, local_sender_name, remote_sender_name)
        sender_id = _clean(row.get(columns.get("sender_id", ""), ""))
        conversation_id = _clean(row.get(columns.get("conversation_id", ""), ""))
        conversation = _clean(row.get(columns.get("conversation", ""), "")) or conversation_id or fallback_conversation
        conversation_id = conversation_id or infer_conversation_id(
            row.get(columns.get("message_id", ""), ""), conversation
        )
        if not conversation:
            conversation = conversation_id or (sender if sender != local_sender_name else "未知会话")
        if not conversation_id and conversation.endswith("@chatroom"):
            conversation_id = conversation
        conversation_type = _clean(row.get(columns.get("conversation_type", ""), "")).lower()
        if (conversation_id or conversation).endswith("@chatroom"):
            conversation_type = "group"
        is_self = _parse_bool(row.get(columns.get("is_sender", ""), ""))
        if is_self is None and sender == local_sender_name:
            is_self = True
        if conversation_type == "group" and sender == conversation and not is_self and msg_type.strip().lower() not in SYSTEM_TYPE_VALUES:
            # WeChat stores the actual member before the first newline. A room
            # is never the author of an ordinary member's message.
            match = re.match(r"^([^\r\n:：]+)[:：]\r?\n", raw_content)
            if match:
                sender = match.group(1).strip()
                sender_id = sender_id or sender
            else:
                sender = "未知群成员"
        # WeChatMsg assigns the room name as sender for revoke/pat/system rows.
        # Media in a private chat also legitimately uses the contact as sender,
        # so only rewrite actual system types.
        if sender == conversation and msg_type.strip().lower() in SYSTEM_TYPE_VALUES:
            sender = "系统消息"
        content = clean_message_text(raw_content, sender)
        messages.append(
            Message(
                time=_clean(row.get(columns.get("time", ""), "")),
                sender=sender,
                type=msg_type or "text",
                content=content,
                conversation=conversation,
                message_id=_clean(row.get(columns.get("message_id", ""), "")),
                media_path=_clean(row.get(columns.get("media_path", ""), "")),
                duration_seconds=_clean_duration(
                    row.get(columns.get("duration_seconds", ""), "")
                ),
                transcript=_clean(row.get(columns.get("transcript", ""), "")),
                sender_id=sender_id,
                conversation_id=conversation_id,
                is_self=is_self,
                conversation_type=conversation_type,
            )
        )

    return sorted(messages, key=lambda message: message_time_sort_key(message.time))


def message_from_event(
    event: ChatEvent,
    *,
    local_sender_name: str = "我",
    remote_sender_name: str | None = None,
) -> Message:
    """Public compatibility wrapper for source adapters."""

    message = _message_from_event(
        event,
        local_sender_name=local_sender_name,
        remote_sender_name=remote_sender_name,
    )
    return Message(
        time=message.time,
        sender=message.sender,
        type=message.type,
        content=clean_message_text(message.content, message.sender),
        conversation=message.conversation,
        message_id=message.message_id,
        media_path=message.media_path,
        duration_seconds=message.duration_seconds,
        transcript=message.transcript,
        sender_id=message.sender_id,
        conversation_id=message.conversation_id,
        is_self=message.is_self,
        conversation_type=message.conversation_type,
    )


def message_time_sort_key(value: object) -> tuple[int, float, str]:
    """Return a stable chronological key for mixed exporter timestamps."""

    text = _clean(value)
    if not text:
        return (0, 0.0, "")
    if re.fullmatch(r"\d+(?:\.\d+)?", text):
        number = float(text)
        if number > 100_000_000_000:
            number /= 1000.0
        return (1, number, "")
    try:
        parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=timezone.utc)
        return (1, parsed.timestamp(), "")
    except ValueError:
        return (2, 0.0, text)


def source_requires_remote_sender(
    source_path: str | Path,
    *,
    source_format: str | None = None,
) -> bool:
    """Return whether parsing semantics change with ``remote_sender_name``.

    Canonical events may be role-only, while legacy CSV exports normally have
    either a sender or conversation column.  This cheap header check lets the
    Web cache share ordinary CSV parses across contacts without conflating
    role-only sources that genuinely need a contact-name fallback.
    """

    path = Path(source_path)
    format_name = str(source_format or "").strip().lower()
    is_csv = format_name == "csv" or (
        format_name in {"", "auto"} and path.suffix.lower() in {"", ".csv"}
    )
    if not is_csv:
        return True
    columns = _resolve_columns(_read_csv_columns(path))
    return not any(field in columns for field in ("sender", "sender_id", "conversation", "conversation_id"))


def get_messages_by_person(messages: Iterable[Message], person: str) -> list[Message]:
    return [message for message in messages if message.sender == person]


def get_messages_by_conversation(messages: Iterable[Message], conversation: str) -> list[Message]:
    return [message for message in messages if message.conversation == conversation]


def list_people(messages: Iterable[Message], *, exclude: str | None = None) -> list[str]:
    people = {message.conversation or message.sender for message in messages if message.conversation or message.sender}
    if exclude:
        people.discard(exclude)
    people.discard("未知发送者")
    return sorted(people)


def message_to_dict(message: Message) -> dict[str, str]:
    data: dict[str, object] = {
        "time": message.time,
        "sender": message.sender,
        "type": message.type,
        "content": message.content,
        "conversation": message.conversation,
        "message_id": message.message_id,
        "media_path": message.media_path,
        "duration_seconds": message.duration_seconds,
        "transcript": message.transcript,
        "sender_id": message.sender_id,
        "conversation_id": message.conversation_id,
        "is_self": message.is_self,
        "conversation_type": message.conversation_type,
    }
    return {key: value for key, value in data.items() if value not in ("", None)}


def chunk_messages(messages: list[Message], chunk_size: int) -> list[list[Message]]:
    if chunk_size <= 0:
        raise ValueError("chunk_size 必须大于 0")
    return [messages[index : index + chunk_size] for index in range(0, len(messages), chunk_size)]


def format_messages(messages: Iterable[Message]) -> str:
    lines = []
    for message in messages:
        prefix = f"[{message.time}] " if message.time else ""
        lines.append(f"{prefix}{message.sender}: {message.content}")
    return "\n".join(lines)


def _read_csv(csv_path: str | Path) -> pd.DataFrame:
    path = Path(csv_path)
    if not path.exists():
        raise FileNotFoundError(f"找不到 CSV 文件：{path}")

    last_error: Exception | None = None
    for encoding in ("utf-8-sig", "utf-8", "gb18030"):
        try:
            # IDs are opaque strings, not numbers. Type inference rounds long
            # IDs, removes leading zeros and treats the literal name NA as null.
            # dtype=object also avoids pandas 3 StringArray scalar conversion
            # on every cell when iterating a large export.
            return pd.read_csv(path, encoding=encoding, dtype=object, keep_default_na=False)
        except UnicodeDecodeError as error:
            last_error = error
    raise ValueError(f"无法读取 CSV 编码：{path}") from last_error


def _read_csv_columns(csv_path: str | Path) -> list[str]:
    path = Path(csv_path)
    if not path.exists():
        raise FileNotFoundError(f"找不到 CSV 文件：{path}")

    last_error: Exception | None = None
    for encoding in ("utf-8-sig", "utf-8", "gb18030"):
        try:
            return [str(column) for column in pd.read_csv(path, encoding=encoding, nrows=0).columns]
        except UnicodeDecodeError as error:
            last_error = error
    raise ValueError(f"无法读取 CSV 编码：{path}") from last_error


def _resolve_columns(columns: Iterable[str]) -> dict[str, str]:
    normalized = {_normalize_column(column): column for column in columns}
    resolved: dict[str, str] = {}
    for field, aliases in COLUMN_ALIASES.items():
        for alias in aliases:
            column = normalized.get(_normalize_column(alias))
            if column:
                resolved[field] = column
                break
    return resolved


def _resolve_sender(
    row: pd.Series,
    columns: dict[str, str],
    local_sender_name: str,
    remote_sender_name: str | None,
) -> str:
    # An explicit direction flag is stronger evidence than a display name.
    # Some exports put the peer's name on every row, including outgoing rows.
    is_self = _parse_bool(row.get(columns.get("is_sender", ""), ""))
    if is_self is True:
        return local_sender_name
    sender_column = columns.get("sender")
    if sender_column:
        sender = _clean(row.get(sender_column, ""))
        if sender:
            return sender

    sender_id = _clean(row.get(columns.get("sender_id", ""), ""))
    if sender_id:
        return sender_id

    is_sender_column = columns.get("is_sender")
    conversation_column = columns.get("conversation")
    conversation = _clean(row.get(conversation_column, "")) if conversation_column else ""
    conversation = conversation or _clean(row.get(columns.get("conversation_id", ""), ""))
    if is_sender_column:
        return conversation or remote_sender_name or "未知发送者"

    if sender_column:
        return conversation or "未知发送者"
    return conversation or remote_sender_name or "未知发送者"


def _parse_bool(value: object) -> bool | None:
    text = _clean(value).lower()
    if text in {"1", "1.0", "true", "yes", "是"}:
        return True
    if text in {"0", "0.0", "false", "no", "否"}:
        return False
    return None


def _is_text_message(msg_type: str) -> bool:
    if not msg_type:
        return True
    return msg_type.strip().lower() in TEXT_TYPE_VALUES


def _clean(value: object) -> str:
    if isinstance(value, str):
        return value.strip()
    if value is None:
        return ""
    if pd.isna(value):
        return ""
    return str(value).strip()


def _clean_duration(value: object) -> float | None:
    text = _clean(value)
    if not text:
        return None
    try:
        return max(0.0, float(text))
    except ValueError:
        return None


def _normalize_column(column: str) -> str:
    return column.lower().replace(" ", "").replace("_", "").replace("-", "")
