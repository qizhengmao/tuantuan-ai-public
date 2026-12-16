"""Pluggable import boundary for chat exports.

Built-in CSV and JSONL importers cover the formats currently used by the
project and by local-first persona tools.  Third-party integrations can
register a loader without changing analysis, Web or model code.
"""

from __future__ import annotations

import json
import hashlib
from dataclasses import replace
from pathlib import Path
from typing import Iterable, Protocol

from src.events import ChatEvent, event_from_dict


class EventLoader(Protocol):
    def __call__(
        self,
        path: Path,
        *,
        local_sender_name: str,
        remote_sender_name: str | None,
        text_only: bool,
    ) -> list[ChatEvent]:
        ...


class ImporterRegistry:
    """Name and extension based registry for source adapters."""

    def __init__(self) -> None:
        self._loaders: dict[str, EventLoader] = {}
        self._extensions: dict[str, str] = {}

    def register(
        self,
        name: str,
        loader: EventLoader,
        *,
        extensions: Iterable[str] = (),
        replace: bool = False,
    ) -> None:
        key = _normalize_name(name)
        if not key:
            raise ValueError("导入器名称不能为空")
        if key in self._loaders and not replace:
            raise ValueError(f"导入器已存在：{key}")
        normalized_extensions: list[str] = []
        for extension in extensions:
            normalized_extension = str(extension).strip().lower()
            if normalized_extension and not normalized_extension.startswith("."):
                normalized_extension = "." + normalized_extension
            if normalized_extension:
                existing = self._extensions.get(normalized_extension)
                if existing and existing != key and not replace:
                    raise ValueError(
                        f"文件扩展名已用于导入器：{normalized_extension} -> {existing}"
                    )
                normalized_extensions.append(normalized_extension)
        self._loaders[key] = loader
        for normalized_extension in normalized_extensions:
            self._extensions[normalized_extension] = key

    def resolve(self, path: str | Path, name: str | None = None) -> tuple[str, EventLoader]:
        if name and _normalize_name(name) not in {"", "auto"}:
            key = _normalize_name(name)
            if key not in self._loaders:
                raise ValueError(f"未注册的聊天导入器：{name}")
            return key, self._loaders[key]
        suffix = Path(path).suffix.lower()
        key = self._extensions.get(suffix)
        if key and key in self._loaders:
            return key, self._loaders[key]
        raise ValueError(f"无法根据文件扩展名识别聊天导入器：{suffix or '(无扩展名)'}。请配置 input_format。")

    def names(self) -> list[str]:
        return sorted(self._loaders)


REGISTRY = ImporterRegistry()


def register_importer(
    name: str,
    loader: EventLoader,
    *,
    extensions: Iterable[str] = (),
    replace: bool = False,
) -> None:
    REGISTRY.register(name, loader, extensions=extensions, replace=replace)


def load_events(
    path: str | Path,
    *,
    source_format: str | None = None,
    local_sender_name: str = "我",
    remote_sender_name: str | None = None,
    text_only: bool = True,
) -> list[ChatEvent]:
    source_path = Path(path)
    _, loader = REGISTRY.resolve(source_path, source_format)
    events = loader(
        source_path,
        local_sender_name=local_sender_name,
        remote_sender_name=remote_sender_name,
        text_only=text_only,
    )
    normalized: list[ChatEvent] = []
    seen_ids: set[str] = set()
    seen_records: set[tuple[str, str]] = set()
    for event in events:
        item = event.normalized()
        record = item.to_dict()
        record.pop("sourceRef", None)
        record.pop("metadata", None)
        signature = json.dumps(record, sort_keys=True, ensure_ascii=False)
        # Repeated exports of the same source message are duplicates. Without
        # a source ID, equal content can also be two real messages in a second;
        # preserve those occurrences instead of guessing.
        if not item.id.startswith("evt_") and (item.id, signature) in seen_records:
            continue
        seen_records.add((item.id, signature))
        if item.id in seen_ids:
            base_id = item.id
            if not base_id.startswith("evt_"):
                base_id += "_" + hashlib.sha256(signature.encode("utf-8")).hexdigest()[:12]
            suffix = 1
            candidate = f"{base_id}_{suffix}"
            while candidate in seen_ids:
                suffix += 1
                candidate = f"{base_id}_{suffix}"
            item = replace(item, id=candidate).normalized()
        seen_ids.add(item.id)
        normalized.append(item)
    from src.parse import message_time_sort_key

    normalized.sort(key=lambda item: message_time_sort_key(item.occurred_at))
    return normalized


def load_messages_from_source(
    path: str | Path,
    *,
    source_format: str | None = None,
    local_sender_name: str = "我",
    remote_sender_name: str | None = None,
    text_only: bool = True,
):
    """Load any registered source and convert it to the legacy Message type."""

    from src.parse import message_from_event

    return [
        message_from_event(
            event,
            local_sender_name=local_sender_name,
            remote_sender_name=remote_sender_name,
        )
        for event in load_events(
            path,
            source_format=source_format,
            local_sender_name=local_sender_name,
            remote_sender_name=remote_sender_name,
            text_only=text_only,
        )
    ]


def _csv_loader(
    path: Path,
    *,
    local_sender_name: str,
    remote_sender_name: str | None,
    text_only: bool,
) -> list[ChatEvent]:
    from src.parse import _load_csv_messages
    from src.events import event_from_message

    messages = _load_csv_messages(
        path,
        local_sender_name=local_sender_name,
        remote_sender_name=remote_sender_name,
        text_only=text_only,
    )
    return [event_from_message(message, local_sender_name=local_sender_name) for message in messages]


def _jsonl_loader(
    path: Path,
    *,
    local_sender_name: str,
    remote_sender_name: str | None,
    text_only: bool,
) -> list[ChatEvent]:
    events: list[ChatEvent] = []
    with path.open("r", encoding="utf-8-sig") as file:
        for line_number, raw_line in enumerate(file, start=1):
            line = raw_line.strip()
            if not line:
                continue
            try:
                value = json.loads(line)
            except json.JSONDecodeError as error:
                raise ValueError(f"JSONL 第 {line_number} 行格式错误：{error.msg}") from error
            if not isinstance(value, dict):
                raise ValueError(f"JSONL 第 {line_number} 行不是对象")
            try:
                event = event_from_dict(value, source_path=str(path))
            except ValueError as error:
                raise ValueError(f"JSONL 第 {line_number} 行无效：{error}") from error
            if text_only and event.type not in {"text"}:
                continue
            events.append(event)
    return events


def _json_loader(
    path: Path,
    *,
    local_sender_name: str,
    remote_sender_name: str | None,
    text_only: bool,
) -> list[ChatEvent]:
    """Read a JSON array or a wrapper object from common exporters."""

    try:
        value = json.loads(path.read_text(encoding="utf-8-sig"))
    except json.JSONDecodeError as error:
        raise ValueError(f"JSON 文件格式错误：{error.msg}") from error
    if isinstance(value, dict):
        for key in ("events", "messages", "data", "records"):
            if isinstance(value.get(key), list):
                value = value[key]
                break
    if not isinstance(value, list):
        raise ValueError("JSON 导出必须是事件数组，或包含 events/messages/data/records 数组")
    events: list[ChatEvent] = []
    for index, item in enumerate(value, start=1):
        if not isinstance(item, dict):
            raise ValueError(f"JSON 第 {index} 项不是对象")
        try:
            event = event_from_dict(item, source_path=str(path))
        except ValueError as error:
            raise ValueError(f"JSON 第 {index} 项无效：{error}") from error
        if text_only and event.type not in {"text"}:
            continue
        events.append(event)
    return events


def _normalize_name(name: str) -> str:
    return str(name or "").strip().lower().replace("-", "_")


register_importer("csv", _csv_loader, extensions=(".csv",))
register_importer("jsonl", _jsonl_loader, extensions=(".jsonl", "ndjson"))
register_importer("json", _json_loader, extensions=(".json",))
