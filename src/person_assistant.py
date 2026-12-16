"""Source-bound people, disposable full-history profiles and bounded AI jobs.

No chat text, chunk summaries, recommendation results or interpretation results
are written by this module. Only the final paraphrased profile is persisted.
"""
from __future__ import annotations

from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from dataclasses import replace
from datetime import datetime, timezone
from functools import lru_cache
import hashlib
from itertools import islice
import json
import os
from pathlib import Path
import re
import shutil
import tempfile
import threading
import time
from typing import Any, Callable, Iterable, Literal
import uuid

from pydantic import BaseModel, Field, field_validator

from src.agent_clients import create_ai_client, provider_model
from src.llm import AiServiceCallError
from src.analyze import PERSONA_SYSTEM_PROMPT
from src.chat import simulate_chat_reply
from src.multimodal import MultimodalProcessor, format_analysis_messages, media_kind
from src.parse import Message
from src.reply_voice import EarlierReplies, ReplyStyle, build_voice, local_timestamp as _timestamp
from src.translate import translate_message
from src.display_names import friendly_name


class AssistantJobRequest(BaseModel):
    kind: Literal["profile", "recommend", "interpret"]
    sender_id: str = Field(min_length=1, max_length=256)
    conversation_id: str = Field(default="", max_length=256)
    context_days: int = Field(default=3, ge=1, le=7, strict=True)
    message_ids: list[str] = Field(default_factory=list, max_length=50)
    instruction: str = Field(default="", max_length=2000)
    reply_style: ReplyStyle = "auto"
    avoid_replies: EarlierReplies = Field(default_factory=list)
    csv_path: str | None = None
    source_format: str | None = None
    provider: str | None = None
    use_vision: bool = False

    @field_validator("sender_id")
    @classmethod
    def exact_person(cls, value: str) -> str:
        if (value != value.strip() or value.endswith("@chatroom") or value.startswith("Msg_")
                or any(ord(char) < 32 or char in "/\\" for char in value)):
            raise ValueError("必须选择有稳定发送者 ID 的具体人物，不能把群聊当作人物。")
        return value


def _stamp(value: float) -> str:
    return datetime.fromtimestamp(value, timezone.utc).isoformat()


def person_directory(messages: Iterable[Message], *, query: str = "", conversation_id: str = "",
                     account_id: str = "", contacts: Iterable[dict] = (), archived=()) -> list[dict]:
    """Nicknames only label an exact source ID, never join two people."""
    messages, contacts = list(messages), list(contacts)
    known_ids = {str(item.get("sender_id") or item.get("wxid") or "") for item in contacts}
    known_ids.update(item.sender_id for item in messages)
    known_ids.update(item.conversation_id for item in messages)
    known_ids.update(row["sid"] for row in archived)
    known_ids.update(row["room"] for row in archived)
    # A chat picker needs that chat's participants only. Keep all known IDs
    # for sanitizing labels, and keep each participant's cross-chat history.
    participants = None
    if conversation_id:
        participants = {row.sender_id for row in messages if row.conversation_id == conversation_id}
        participants.update(row["sid"] for row in archived if row["room"] == conversation_id)
        participants.update(str(contact.get("sender_id") or contact.get("wxid") or "")
                            for contact in contacts if conversation_id in (contact.get("conversation_ids") or ()))
    @lru_cache(maxsize=4096)
    def clean_name(value, identity):
        value = friendly_name(value, identity=identity, known_ids=known_ids)
        return "" if value in {"未命名联系人", "未知发送者", "未知联系人", "身份未确认"} else value
    def name(value, identity=""):
        return clean_name(str(value or ""), identity)
    def entry(identity):
        return {"sender_id": identity, "display_name": "", "remark": "", "nickname": "", "avatar_url": "",
                "source_labels": set(), "conversation_ids": set(), "is_self": bool(account_id and identity == account_id),
                "message_count": 0, "last_message_at": "", "_latest": -1.0, "_name_latest": -1.0,
                "_contact_name": "", "_self_states": set()}
    entries = {}
    for contact in contacts:
        identity = str(contact.get("sender_id") or contact.get("wxid") or "")
        if participants is not None and identity not in participants:
            continue
        if identity and not identity.endswith("@chatroom"):
            item = entries.setdefault(identity, entry(identity))
            remark, nickname = name(contact.get("remark"), identity), name(contact.get("nickname") or contact.get("nick_name"), identity)
            group_names = contact.get("group_nicknames") or {}
            group_name = name(group_names.get(conversation_id), identity) if isinstance(group_names, dict) else ""
            display = remark or group_name or nickname or name(contact.get("display_name") or contact.get("name"), identity)
            item.update(remark=remark, nickname=nickname, _contact_name=display)
            item["conversation_ids"].update(str(value) for value in contact.get("conversation_ids", []) if value)
            item["source_labels"].update(label for value in contact.get("source_labels", []) if (label := name(value)))
            avatar = str(contact.get("avatar_url") or "")
            item["avatar_url"] = avatar if avatar.startswith("/api/avatar?") else ""
            if isinstance(contact.get("is_self"), bool):
                item["_self_states"].add(contact["is_self"])
    for message in messages:
        identity = message.sender_id
        if participants is not None and identity not in participants:
            continue
        if not identity or identity.endswith("@chatroom") or media_kind(message) in {"system", "session_summary"}:
            continue
        if identity not in entries:
            entries[identity] = entry(identity)
        item = entries[identity]
        if message.is_self is not None:
            item["_self_states"].add(message.is_self)
        if message.conversation_id:
            item["conversation_ids"].add(message.conversation_id)
            label = name(message.conversation, message.conversation_id)
            item["source_labels"].add(label or ("群聊" if message.conversation_type == "group" or message.conversation_id.endswith("@chatroom") else "私聊"))
        item["message_count"] += 1
        occurred = _timestamp(message.time)
        historical_name = name(message.sender, identity)
        if historical_name and (not item["display_name"] or occurred is not None and occurred >= item["_name_latest"]):
            item.update(display_name=historical_name, _name_latest=occurred if occurred is not None else -1)
        if occurred is not None and occurred >= item["_latest"]:
            item.update(last_message_at=message.time, _latest=occurred)
    historical_count = Counter()
    for row in archived:
        identity = row["sid"]
        if not identity or identity.endswith("@chatroom") or participants is not None and identity not in participants:
            continue
        item = entries.setdefault(identity, entry(identity))
        historical_count[identity] += row["n"]
        if row["mine"] is not None:
            item["_self_states"].add(bool(row["mine"]))
        item["conversation_ids"].add(row["room"])
        item["source_labels"].add(name(row["title"], row["room"]) or
                                  ("群聊" if row["room"].endswith("@chatroom") else "私聊"))
        if row["last"] > item["_latest"]:
            item.update(last_message_at=_stamp(row["last"]), _latest=row["last"])
        if value := name(row["sender"], identity):
            if not item["display_name"] or row["last"] > item["_name_latest"]:
                item.update(display_name=value, _name_latest=row["last"])
    result = []
    for item in entries.values():
        item["message_count"] = max(item["message_count"], historical_count[item["sender_id"]])
        own = item["is_self"] if account_id else item["_self_states"] == {True}
        item["display_name"] = item["_contact_name"] or item["display_name"] or ("我" if own else "未命名联系人")
        if conversation_id and conversation_id not in item["conversation_ids"]:
            continue
        if query and query.casefold() not in " ".join([item["display_name"], item["remark"], item["nickname"], *item["source_labels"]]).casefold():
            continue
        result.append({**{key: value for key, value in item.items() if not key.startswith("_")},
                       "is_self": own, "source_labels": sorted(item["source_labels"])[:8],
                       "conversation_ids": sorted(item["conversation_ids"])})
    return sorted(result, key=lambda item: (not item["is_self"], item["display_name"].casefold(), item["sender_id"]))


def select_context(messages: Iterable[Message], *, sender_id: str, conversation_id: str,
                   days: int, message_ids: Iterable[str] = (), now: float | None = None,
                   max_messages: int | None = 400) -> tuple[list[Message], list[Message], dict]:
    if isinstance(days, bool) or not isinstance(days, int) or not 1 <= days <= 7:
        raise ValueError("上下文天数必须为 1 到 7 的整数。")
    if not conversation_id:
        raise ValueError("请先选择当前会话；群聊还需选择具体成员。")
    end = time.time() if now is None else now
    start = end - days * 86400
    eligible = [message for message in messages if message.conversation_id == conversation_id
                and (occurred := _timestamp(message.time)) is not None and start <= occurred <= end
                and media_kind(message) not in {"system", "session_summary"}]
    # Keep the source's row order for equal timestamps. IDs are opaque, not sequence numbers.
    eligible.sort(key=lambda item: _timestamp(item.time) or 0)
    selected_ids = set(message_ids)
    selected = [item for item in eligible if item.message_id in selected_ids]
    if selected_ids and {item.message_id for item in selected} != selected_ids:
        raise ValueError("所选消息不属于当前会话或已超出选择的上下文时间。")
    if selected and any(item.sender_id != sender_id for item in selected):
        raise ValueError("所选消息必须属于选中的具体人物。")
    if len(selected) > len(selected_ids):
        raise ValueError("所选消息的编号不唯一，请重新选择。")
    target = [item for item in eligible if item.sender_id == sender_id]
    if not target:
        raise ValueError("所选时间内没有这个人物在当前会话的可核实发言。")
    selected = selected or target[-1:]
    context = eligible
    if max_messages is not None:
        keep = {id(item) for item in eligible[-max_messages:]} | {id(item) for item in selected}
        context = [item for item in eligible if id(item) in keep]
    return context, selected, {"days": days, "from": _stamp(start), "to": _stamp(end),
        "message_count": len(context), "available_count": len(eligible), "limited": len(context) < len(eligible),
        "selected_count": len(selected)}


def _nearby(rows: list[Message], anchors: list[int], own_id: str) -> list[int]:
    """Bound the model input, not the local search. Include later clarifications."""
    peer = rows[anchors[-1]].sender_id
    pair = {s for s in (peer, own_id) if s}
    indices = set(anchors)
    later = (i for i in range(len(rows)-1, anchors[-1], -1) if rows[i].sender_id in pair)
    indices.update(islice(later, 6))
    # Work outwards so that several selected turns share the available space.
    budget = len(anchors) + 32
    for offset in range(1, 33):
        for anchor in reversed(anchors):
            for i in (anchor-offset, anchor+offset):
                if (0 <= i < len(rows) and (offset <= 3 or rows[i].sender_id in pair)
                        and len(indices) < budget):
                    indices.add(i)
    return sorted(indices)


def _speaker_labels(rows: list[Message], peer: str, own_id: str) -> list[Message]:
    names = {}
    ids = {item.sender_id for item in rows if item.sender_id}
    result = []
    for item in rows:
        identity = item.sender_id
        if identity == peer:
            name = friendly_name(item.sender, identity=identity, known_ids=ids)
            label = f"{name} [对方]" if name else "对方"
        elif own_id and identity == own_id and item.is_self is not False:
            label = "我 [用户本人]"
        elif identity:
            label = names.setdefault(identity, f"其他发言人{len(names)+1}")
        else:
            label = "身份未确认"
        result.append(replace(item, sender=label))
    return result


def _process_alive(pid: int) -> bool:
    if pid <= 0:
        return False
    if os.name == "nt":
        import ctypes
        from ctypes import wintypes
        kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        kernel.OpenProcess.restype = wintypes.HANDLE
        kernel.CloseHandle.argtypes = [wintypes.HANDLE]
        handle = kernel.OpenProcess(0x1000, False, pid)
        if not handle:
            return ctypes.get_last_error() != 87  # Access denied is not proof of death.
        kernel.CloseHandle(handle)
        return True
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True


def cleanup_person_temporary(root: Path) -> int:
    """Remove only our dead-process profile directories; never another job's."""
    parent = (Path(root) / "output/person-temp").resolve()
    removed = 0
    if not parent.is_dir():
        return removed
    for path in parent.iterdir():
        if not path.is_dir() or path.is_symlink() or not re.fullmatch(r"profile-[a-zA-Z0-9_-]+", path.name):
            continue
        resolved = path.resolve()
        if resolved.parent != parent:
            continue
        try:
            owner = json.loads((path / "owner.json").read_text(encoding="utf-8"))
            if owner.get("kind") != "person-profile-temporary-v1" or _process_alive(int(owner["pid"])):
                continue
            shutil.rmtree(resolved)
            removed += 1
        except (OSError, ValueError, KeyError, TypeError):
            continue
    return removed


@contextmanager
def _temporary_profile(root: Path):
    parent = (root / "output/person-temp").resolve()
    parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="profile-", dir=parent) as directory:
        path = Path(directory)
        (path / "owner.json").write_text(json.dumps({"kind": "person-profile-temporary-v1", "pid": os.getpid()}), encoding="utf-8")
        yield path


_PROFILE_FIELDS = {"overview", "traits", "communication_style", "emotional_patterns", "dialogue_act_patterns",
                   "relationship_and_scene_patterns", "how_to_communicate", "evidence_and_uncertainty", "confidence"}


def _summary_only(value: Any, originals: Iterable[str] = (), *, forbidden: set[bytes] | None = None) -> Any:
    # A model can ignore the instruction not to quote. Remove recognizable
    # long excerpts before summaries can reach the final report or next layer.
    fragments = [text[index:index + 24] for text in originals if len(text) >= 24
                 for index in range(0, len(text) - 23, 12)]
    def clean(item):
        if isinstance(item, str):
            if any(fragment in item for fragment in fragments) or (forbidden and any(
                    hashlib.sha256(item[index:index + 24].encode()).digest() in forbidden
                    for index in range(max(0, len(item) - 23)))):
                return "[原话证据已省略；仅保留其他概括性判断]"
            return item[:1600]
        if isinstance(item, list):
            return [clean(entry) for entry in item[:12]]
        if isinstance(item, dict):
            return {key: clean(entry) for key, entry in item.items() if key in _PROFILE_FIELDS}
        return item if isinstance(item, (bool, int, float)) else None
    return clean(value)


class PersonAssistant:
    def __init__(self, root: Path, *, source_key: str, messages: Callable[[], Iterable[Message]],
                 config: dict | None = None, account_id: str = "", source_scope: str = "",
                 contacts: Callable[[], Iterable[dict]] | None = None,
                 history_factory: Callable[[str, Path], Any] | None = None,
                 enrich: Callable | None = None, client_factory: Callable[[str | None, str], Any] | None = None,
                 source_guard: Callable[[], bool] | None = None, library=None) -> None:
        if not source_key:
            raise ValueError("人物助手需要可验证的数据来源。")
        self.root, self.source_key = Path(root).resolve(), source_key
        self.account_id, self.source_scope = account_id, source_scope
        self.messages, self.config = messages, config or {}
        self.contacts, self.history_factory, self.enrich = contacts, history_factory, enrich
        self.client_factory, self.source_guard = client_factory, source_guard
        self.library = library
        self._lock = threading.RLock()
        self._closed = threading.Event()
        self._jobs: dict[str, dict] = {}
        self._profile_executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="person-profile")
        self._reply_executor = ThreadPoolExecutor(max_workers=2, thread_name_prefix="person-reply")
        self._profile_slots, self._reply_slots = threading.BoundedSemaphore(2), threading.BoundedSemaphore(8)
        cleanup_person_temporary(self.root)

    def _guard(self) -> None:
        if self._closed.is_set():
            raise ValueError("人物助手任务已停止。")
        if self.source_guard is not None and not self.source_guard():
            raise ValueError("当前来源或账号已变化，请重新选择人物。")

    def _binding(self, sender_id: str) -> dict:
        return {"version": 1, "source_key": self.source_key, "account_id": self.account_id,
                "source_scope": self.source_scope, "sender_id": sender_id, "scope": "person_all_conversations"}

    def _profile_path(self, sender_id: str) -> Path:
        digest = hashlib.sha256(json.dumps(self._binding(sender_id), sort_keys=True).encode()).hexdigest()
        return self.root / "output/person_profiles" / f"{digest}.json"

    def people(self, query: str = "", conversation_id: str = "") -> dict:
        self._guard()
        people = person_directory(self.messages(), query=query, conversation_id=conversation_id,
                                  archived=self.library.directory() if self.library else (),
                                  account_id=self.account_id, contacts=self.contacts() if self.contacts else ())
        return {"people": people, "count": len(people), "source_key": self.source_key}

    def verify_directory_source(self) -> None:
        """Cached picker responses must pass the same check as a fresh listing."""
        self._guard()

    def get_profile(self, sender_id: str) -> dict:
        self._guard()
        try:
            profile = json.loads(self._profile_path(sender_id).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {"exists": False, "profile": None, "coverage": None, "binding_state": "missing", "message": "尚未生成此人物在当前来源的画像。"}
        if not isinstance(profile, dict) or profile.get("_source") != self._binding(sender_id):
            return {"exists": False, "profile": None, "coverage": None, "binding_state": "mismatched", "message": "画像来源或人物身份不匹配，未使用该报告。"}
        return {"exists": True, "profile": profile, "coverage": profile.get("coverage", {}), "binding_state": "matched", "message": ""}

    def _client(self, request: AssistantJobRequest):
        purpose = "profile" if request.kind == "profile" else "reply"
        model = provider_model(self.config, provider=request.provider, deep=purpose == "profile")
        client = self.client_factory(request.provider, purpose) if self.client_factory else create_ai_client(
            self.config, provider=request.provider, model=model, purpose=purpose)
        return client, model

    def start_job(self, request: AssistantJobRequest) -> dict:
        self._guard()
        # Use one immutable-message snapshot for validation and generation.
        # A sync during queueing must not silently change what we are replying to.
        snapshot = None
        digest = hashlib.sha256(request.model_dump_json().encode())
        if request.kind != "profile":
            snapshot = self._reply_context(request)
            for item in snapshot[1]:
                digest.update(json.dumps([item.message_id, item.time, item.content, item.transcript]).encode())
        fingerprint = digest.hexdigest()
        slots = self._profile_slots if request.kind == "profile" else self._reply_slots
        with self._lock:
            for job in self._jobs.values():
                if job["_fingerprint"] == fingerprint and job["status"] in {"queued", "running"}:
                    return self._public(job)
            if not slots.acquire(blocking=False):
                raise ValueError("人物助手任务较多，请稍后再试。")
            finished = [key for key, value in self._jobs.items() if value["status"] not in {"queued", "running"}]
            for key in finished:
                if len(self._jobs) >= 48 or time.time() - self._jobs[key]["_created"] > 1800:
                    self._jobs.pop(key, None)
            identity = uuid.uuid4().hex
            job = {"id": identity, "kind": request.kind, "sender_id": request.sender_id, "conversation_id": request.conversation_id,
                   "status": "queued", "progress": 0, "stage": "等待分析", "result": None, "error": "",
                   "_fingerprint": fingerprint, "_created": time.time()}
            self._jobs[identity] = job
        executor = self._profile_executor if request.kind == "profile" else self._reply_executor
        try:
            executor.submit(self._run, identity, request, slots, snapshot)
        except RuntimeError:
            slots.release()
            self._update(identity, status="failed", error="任务执行器已停止。")
        return self.get_job(identity)

    @staticmethod
    def _public(job: dict) -> dict:
        return {key: value for key, value in job.items() if not key.startswith("_")}

    def get_job(self, identity: str) -> dict:
        self._guard()
        with self._lock:
            if identity not in self._jobs:
                raise KeyError("没有找到当前来源的任务。")
            return self._public(self._jobs[identity])

    def has_active_jobs(self) -> bool:
        """Let a web cache evict idle services without losing active jobs."""
        with self._lock:
            return any(job["status"] in {"queued", "running"} for job in self._jobs.values())

    def _update(self, identity: str, **changes) -> None:
        with self._lock:
            self._jobs[identity].update(changes)

    def _run(self, identity: str, request: AssistantJobRequest, slots, snapshot=None) -> None:
        try:
            self._guard()
            self._update(identity, status="running", progress=1, stage="正在读取当前来源")
            update = lambda **values: self._update(identity, **values)
            result = (self.analyze_profile(request, progress=update) if request.kind == "profile"
                      else self.analyze_context(request, snapshot=snapshot))
            self._guard()
            self._update(identity, status="completed", progress=100, stage="分析完成", result=result)
        except Exception as error:
            # Provider exceptions may contain prompt text or filesystem paths.
            if isinstance(error, AiServiceCallError):
                safe, code = AiServiceCallError.MESSAGES[error.code], error.code
            elif isinstance(error, PermissionError):
                safe, code = "本机历史或临时文件读写失败，请重试；此提示不代表 API Key 无效。", "local_file_access"
            else:
                safe = str(error) if isinstance(error, ValueError) and str(error).startswith(("当前来源", "所选", "请先", "没有", "微信", "人物")) else f"分析未完成（{type(error).__name__}），请核对来源或模型设置后重试。"
                code = "analysis_failed"
            self._update(identity, status="failed", stage="分析未完成", error=safe, error_code=code)
        finally:
            slots.release()

    def _profile_media(self, batch: list[Message], temporary: Path, request: AssistantJobRequest,
                       *, progress: Callable | None = None):
        allowed = [self.root / "data" / "media", self.root / "exports" / "media", temporary]
        persistent = MultimodalProcessor(self.root, self.config, allowed_roots=allowed)
        processor = MultimodalProcessor(self.root, self.config, allowed_roots=allowed)
        processor.cache_dir = temporary / "understanding"
        enriched, reports = [], []
        media_index = 0
        media_total = sum(media_kind(item) in {"voice", "image", "video"} for item in batch)
        for message in batch:
            if media_kind(message) not in {"voice", "image", "video"}:
                enriched.append(message)
                continue
            media_index += 1
            self._guard()
            if progress:
                progress(stage=f"正在处理当前分块媒体 {media_index}/{media_total}；只保存最终画像")
            # Never reuse an unbound media cache entry for a different source.
            cached = None
            if message.media_path or message.transcript:
                cached = persistent.cached_result(message, use_vision=True, allow_remote=True) or persistent.cached_result(message)
            if cached is not None and cached.text:
                enriched.append(replace(message, content=message.content + f"\n[媒体提取证据；来源={cached.method}；状态={cached.status}；准确性需核对]\n" + cached.text))
                reports.append(cached.to_dict())
                continue
            prepared = message
            values, evidence = processor.enrich_messages([prepared], max_media=1, use_vision=request.use_vision,
                                                         allow_remote=request.use_vision)
            enriched.extend(values)
            reports.extend(evidence)
        return enriched, reports

    def analyze_profile(self, request: AssistantJobRequest, *, progress: Callable | None = None) -> dict:
        self._guard()
        client, model = self._client(request)
        people = self.people()["people"]
        person = next((item["display_name"] for item in people if item["sender_id"] == request.sender_id), request.sender_id)
        coverage = {"message_count": 0, "analyzed_message_count": 0, "chunks": 0, "duplicate_messages": 0,
                    "workbench_overrides": 0, "captured_only_messages": 0,
                    "from": "", "to": "", "conversation_count": 0, "media": {"total": 0, "recognized": 0, "missing": 0, "partial": 0, "methods": {}},
                    "sampling": "none", "limited": False, "content_persisted": False}
        counts, seen, conversations, quote_hashes = Counter(), set(), set(), set()
        summaries: list[dict] = []
        batch: list[Message] = []
        chunk_chars = 0
        def summarize(items: list[Message], temporary: Path):
            self._guard()
            enriched, evidence = self._profile_media(items, temporary, request, progress=progress)
            for item in enriched:
                for text in (item.content, item.transcript):
                    quote_hashes.update(hashlib.sha256(text[index:index + 24].encode()).digest()
                                        for index in range(0, max(0, len(text) - 23), 12))
            for report in evidence:
                coverage["media"]["total"] += 1
                recognized = bool(report.get("text")) and report.get("status") in {"ready", "partial"}
                coverage["media"]["recognized" if recognized else "missing"] += 1
                coverage["media"]["partial"] += bool(report.get("status") == "partial" or (report.get("metadata") or {}).get("truncated"))
                counts[str(report.get("method") or "unavailable")] += 1
            body = "\n".join(f"[会话ID={item.conversation_id}；类型={item.conversation_type}]\n" + format_analysis_messages([item]) for item in enriched)
            prompt = (f"仅分析稳定发送者 ID={request.sender_id}（显示名：{person}）本人。以下均为此人的发言，来自不同私聊和群聊；不要把会话或素材中的其他人当本人。"
                      "概括行为与沟通习惯、差异和相反证据；禁止医学诊断、读心、确定性人格标签。不得引用原话、保留口头禅原句、复述事件细节、姓名地址等个人信息。"
                      "只输出JSON字段 overview,traits,communication_style,emotional_patterns,relationship_and_scene_patterns,how_to_communicate,evidence_and_uncertainty,confidence；列表每项概括不超过100字。\n资料：\n" + body)
            self._guard()
            result = client.chat_json([{"role": "system", "content": PERSONA_SYSTEM_PROMPT}, {"role": "user", "content": prompt}], model=model, temperature=0.2)
            summary = _summary_only(result, [item.content for item in enriched] + [item.transcript for item in enriched])
            if not isinstance(summary, dict) or not summary:
                raise ValueError("人物分块分析没有返回有效概括。")
            summaries.append(summary)
            coverage["chunks"] += 1
            coverage["analyzed_message_count"] += len(items)
            # Keep disposable plaintext bounded to one current media chunk,
            # rather than accumulating an entire account's decoded media.
            for name in ("media", "understanding"):
                directory = temporary / name
                if directory.is_dir() and not directory.is_symlink() and directory.resolve().parent == temporary.resolve():
                    shutil.rmtree(directory)
            if progress:
                progress(progress=min(85, 5 + coverage["chunks"]), stage=f"已分析 {coverage['analyzed_message_count']} 条本人发言，正在读取剩余历史")
            # Hierarchical folding bounds memory/prompt size without dropping
            # a chunk or saving intermediate summaries to disk.
            if len(summaries) >= 12:
                summaries[:] = [self._merge_profile(summaries, request, client, model, forbidden=quote_hashes)]
        with _temporary_profile(self.root) as temporary:
            if self.history_factory:
                reader = self.history_factory(request.sender_id, temporary)
            else:
                reader = None
            native_iterator = iter(reader.iter_person_messages(request.sender_id) if reader else self.messages())
            # A native history row can become a recall notice after our live
            # capture already preserved its original. Merge only the retained
            # seven-day, exact-person, stable-message-ID originals. This is a
            # supplement to the full native scan, never a replacement for it.
            captured = {}
            if reader:
                end = time.time()
                captured = {(item.conversation_id, item.message_id): item for item in self.messages()
                    if item.sender_id == request.sender_id and item.message_id and item.conversation_id
                    and media_kind(item) not in {"system", "session_summary"}
                    and (occurred := _timestamp(item.time)) is not None and end - 7 * 86400 <= occurred <= end}
            def merged_history():
                try:
                    for item in native_iterator:
                        key = (item.conversation_id, item.message_id)
                        original = captured.pop(key, None) if item.sender_id == request.sender_id else None
                        if original is not None:
                            coverage["workbench_overrides"] += 1
                        yield original if original is not None else item
                    for item in captured.values():
                        coverage["captured_only_messages"] += 1
                        yield item
                finally:
                    close = getattr(native_iterator, "close", None)
                    if close:
                        close()
            iterator = merged_history()
            try:
                for message in iterator:
                    if self._closed.is_set():
                        raise ValueError("人物助手任务已停止。")
                    if message.sender_id != request.sender_id or media_kind(message) in {"system", "session_summary"}:
                        continue
                    key = (message.conversation_id, message.message_id) if message.message_id else (
                        message.conversation_id, hashlib.sha256((message.time + message.type + message.content).encode()).hexdigest())
                    if key in seen:
                        coverage["duplicate_messages"] += 1
                        continue
                    seen.add(key)
                    coverage["message_count"] += 1
                    conversations.add(message.conversation_id)
                    occurred = _timestamp(message.time)
                    if occurred is not None:
                        timestamp = _stamp(occurred)
                        coverage["from"] = min(coverage["from"] or timestamp, timestamp)
                        coverage["to"] = max(coverage["to"], timestamp)
                    if batch and (len(batch) >= 64 or chunk_chars + len(message.content) > 16000):
                        summarize(batch, temporary)
                        batch, chunk_chars = [], 0
                    batch.append(message)
                    chunk_chars += len(message.content)
                if batch:
                    summarize(batch, temporary)
            finally:
                close = getattr(iterator, "close", None)
                if close:
                    close()
            if not summaries:
                raise ValueError("没有找到此人物可分析的本机历史；未生成空画像。")
            native_coverage = dict(getattr(reader, "coverage", {})) if reader else {
                "source": "workbench_only", "available_history_complete": False, "limited": True,
                "scope_note": "当前来源无法绑定本机微信历史，仅分析工作台可用记录，不能称为全部历史。"}
            coverage.update(native_coverage)
            coverage["conversation_count"] = len(conversations)
            coverage["media"]["methods"] = dict(counts)
            if coverage["media"]["missing"] or coverage["media"]["partial"] or coverage.get("unknown_conversations"):
                coverage["limited"] = True
            if progress:
                progress(progress=90, stage="全部可读分块已分析，正在汇总画像")
            profile = self._merge_profile(summaries, request, client, model, forbidden=quote_hashes)
            profile.update(person=person, sender_id=request.sender_id, coverage=coverage,
                           _source=self._binding(request.sender_id), created_at=_stamp(time.time()))
            self._guard()
            path = self._profile_path(request.sender_id)
            path.parent.mkdir(parents=True, exist_ok=True)
            pending = temporary / "profile.json"
            pending.write_text(json.dumps(profile, ensure_ascii=False, indent=2), encoding="utf-8")
            os.replace(pending, path)
        return self.get_profile(request.sender_id)

    def _merge_profile(self, summaries, request, client, model, *, forbidden=None):
        self._guard()
        prompt = (f"合并同一稳定人物 ID={request.sender_id} 的全部概括。保留不同关系/时间/私聊群聊差异、相反证据和不确定性；禁止原话引用、事件复述、读心与医学诊断。"
                  "只输出JSON：overview,traits,communication_style,emotional_patterns,relationship_and_scene_patterns,how_to_communicate,evidence_and_uncertainty,confidence；列表最多8项。\n" + json.dumps(summaries, ensure_ascii=False))
        result = client.chat_json([{"role": "system", "content": PERSONA_SYSTEM_PROMPT}, {"role": "user", "content": prompt}], model=model, temperature=0.2)
        result = _summary_only(result, forbidden=forbidden)
        if not isinstance(result, dict) or not result:
            raise ValueError("人物画像汇总没有返回有效内容。")
        return result

    def _reply_context(self, request: AssistantJobRequest) -> tuple[list[Message], list[Message], dict]:
        return select_context(self.messages(), sender_id=request.sender_id,
            conversation_id=request.conversation_id, days=request.context_days, message_ids=request.message_ids,
            max_messages=None)

    def analyze_context(self, request: AssistantJobRequest, *,
                        snapshot: tuple[list[Message], list[Message], dict] | None = None) -> dict:
        self._guard()
        rows, selected, coverage = snapshot or self._reply_context(request)
        own_id = self.account_id
        if not own_id:
            own_ids = {item.sender_id for item in rows if item.is_self is True and item.sender_id}
            own_id = next(iter(own_ids)) if len(own_ids) == 1 else ""
        if own_id == request.sender_id or any(m.is_self is True for m in selected):
            raise ValueError("所选消息是你自己的发言，请选对方的消息。")
        # Positions survive enrichment even when an export lacks message IDs.
        chosen = {id(m) for m in selected}
        anchors = [i for i, m in enumerate(rows) if id(m) in chosen]
        indices = _nearby(rows, anchors, own_id)
        context = [rows[i] for i in indices]
        evidence = []
        if self.enrich:
            context, evidence = self.enrich(context, cached_only=True, use_vision=False)
        if len(context) != len(indices) or any(
                (m.sender_id, m.message_id, m.conversation_id) !=
                (rows[i].sender_id, rows[i].message_id, rows[i].conversation_id)
                for i, m in zip(indices, context)):
            raise ValueError("当前来源的消息已变化，请重新选择。")
        anchor_set = set(anchors)
        current = [m for i, m in zip(indices, context) if i in anchor_set]
        voice = build_voice(rows, anchors, own_id, current=current)
        labelled = _speaker_labels(context, request.sender_id, own_id)
        selected = [m for i, m in zip(indices, labelled) if i in anchor_set]
        # Preserve the selection and later corrections even when the topic
        # changes. Do not show the target twice as a second incoming message.
        recent = [m for i, m in zip(indices, labelled) if i not in anchor_set
                  and (i >= anchors[0] or (i not in voice.omit_indices and voice.relevant(m)))]
        count = len(recent) + len(selected)
        coverage.update(message_count=count, limited=count < len(rows))
        person = friendly_name(current[-1].sender, identity=request.sender_id) or "对方"
        own = self.get_profile(own_id).get("profile") if own_id else None
        habits = self.library.style(own_id, voice.scene, voice.group,
            room=request.conversation_id, peer=request.sender_id) if self.library and own_id else {}
        if habits:
            own = {**(own or {}), **habits}
        target = self.get_profile(request.sender_id).get("profile")
        client, model = self._client(request)
        self._guard()
        incoming = format_analysis_messages(selected)
        options = dict(person=person, client=client, model=model, persona=target, my_persona=own,
                       recent_messages=recent, user_instruction=request.instruction, voice=voice,
                       reply_style=request.reply_style, avoid_replies=request.avoid_replies)
        if request.kind == "interpret":
            result = translate_message(incoming, **options)
        else:
            result = simulate_chat_reply(user_message=incoming, **options)
        self._guard()
        methods = Counter(str(item.get("method") or "unavailable") for item in evidence)
        total = sum(media_kind(item) in {"image", "voice", "video"} for item in context)
        recognized = sum(bool(item.get("text")) and item.get("status") in {"ready", "partial"} for item in evidence)
        result.update(sender_id=request.sender_id, conversation_id=request.conversation_id, context=coverage,
                      style_context={"my_persona": bool(own), "recipient_persona": bool(target)},
                      media={"total": total, "recognized": min(total, recognized), "missing": max(0, total-recognized), "methods": dict(methods)})
        if habits:
            result["style_context"]["history_voice"] = True
            result["style_context"]["voice_scope"] = habits["适用范围"]
        return result

    def close(self) -> None:
        self._closed.set()
        self._profile_executor.shutdown(wait=False, cancel_futures=True)
        self._reply_executor.shutdown(wait=False, cancel_futures=True)
