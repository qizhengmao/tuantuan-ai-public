from __future__ import annotations

import json
import hashlib
import logging
import mimetypes
import re
import sqlite3
import threading
import time
from bisect import bisect_right
from copy import deepcopy
import uuid
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from contextlib import asynccontextmanager
from dataclasses import replace
from datetime import datetime
from pathlib import Path
import sys
from typing import Any
from urllib.parse import quote

from fastapi import FastAPI, File, HTTPException, Query, UploadFile, Request
from fastapi.responses import FileResponse, JSONResponse, Response, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from src.agent_clients import create_ai_client, provider_model
from src.analyze import (
    StratifiedPersonaMessage,
    analyze_persona,
    analyze_stratified_persona,
    generate_slang_dictionary,
    render_dictionary_markdown,
    render_persona_markdown,
    save_report,
)
from src.chat import simulate_chat_reply
from src.display_names import friendly_name
from src.config import get_analysis_config, get_input_format, get_memory_config, get_output_dir, load_config
from src.events import ChatEvent, clean_message_text, message_from_event
from src.identity import (
    is_self as _message_is_self, resolve_identities, resolve_message,
    extend_identities,
)
from src.memory import MemoryStore
from src.importers import REGISTRY
from src.parse import (
    SYSTEM_TYPE_VALUES,
    TEXT_TYPE_VALUES,
    load_messages,
    message_time_sort_key,
    message_to_dict,
    source_requires_remote_sender,
)
from src.translate import load_json_if_exists, translate_message
from src.report_binding import source_key as _report_source_key, make_binding as _make_report_binding, matches as _binding_matches, historical_state as _binding_state
from src.live_notifications import live_notification_path
from src.live_stream import MessageStream
from src.multimodal import MultimodalProcessor, media_kind
from src.live_alerts import (
    LiveAlertAnalyzer,
    LiveAlertEngine,
    LiveAlertStore,
    alert_store_path,
)
from src.live_csv import (
    append_live_event_to_csv,
    backfill_live_jsonl_to_csv,
    normalize_live_event_for_csv,
    prime_live_csv_index,
)
from src.pet_settings import PetSettingsStore
from src.followups import FollowUpLedger, digest as reminder_digest
from src.followup_api import Inbox, create_router as create_followup_router
from src.retention import RetentionPolicy, utc_datetime
from src.chat_retention import ChatRetention, retention_enabled, record_artifact, trim_source
from src.person_assistant import PersonAssistant, AssistantJobRequest
from src.history_sync import HistorySync, history_enabled, LibraryReader
from src.history_api import create_router as create_history_router
from src.reader_api import make_router as create_reader_router
from src.ai_service_api import _guard as _local_guard
from starlette.concurrency import run_in_threadpool


class LocalDesktopOnly:
    """Apply the local-origin check before parsing a body or starting a stream."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        request = Request(scope)
        try:
            if len(request.headers.getlist("host")) != 1 or len(request.headers.getlist("origin")) > 1:
                raise ValueError
            _local_guard(request)
            if request.headers.get("sec-fetch-site") == "same-site" and not request.headers.get("origin"):
                raise ValueError
        except (HTTPException, ValueError, UnicodeError):
            return await JSONResponse({"detail":{"code":"forbidden"}}, status_code=403)(scope, receive, send)

        async def local_response(event):
            if event["type"] == "http.response.start":
                from starlette.datastructures import MutableHeaders
                headers = MutableHeaders(scope=event)
                headers.setdefault("X-Content-Type-Options","nosniff")
                headers.setdefault("Referrer-Policy","no-referrer")
                headers.setdefault("X-Frame-Options","SAMEORIGIN")
                if not scope["path"].startswith("/static/"):
                    headers["Cache-Control"] = "no-store"
            await send(event)
        return await self.app(scope, receive, local_response)


@asynccontextmanager
async def _desktop_lifespan(_app):
    try:
        start_live_notification_capture()
        yield
    finally:
        stop_live_notification_capture()


app = FastAPI(title="团团 AI 公开版", docs_url=None, redoc_url=None, openapi_url=None,
              lifespan=_desktop_lifespan)
app.add_middleware(LocalDesktopOnly)
from src.ai_service_api import router as ai_service_router
from src.ai_services import AiServiceStore
app.include_router(ai_service_router)
_HISTORY: HistorySync | None = None
_FILE_ONLY = True
app.include_router(create_history_router(lambda: _HISTORY))
app.include_router(create_reader_router(lambda: _HISTORY))
WEB_DIR = Path(getattr(sys, "_MEIPASS", Path(__file__).parent)) / "web"
app.mount("/static", StaticFiles(directory=WEB_DIR), name="static")
_MESSAGE_STREAM = MessageStream()
_WECHAT_CONVERSATIONS = None  # File-only compatibility for older views.
_SEND_ATTEMPTS: dict[str, dict[str, Any]] = {}
_SEND_ATTEMPTS_LOCK = threading.RLock()
_MEDIA_PROCESSORS: dict[str, MultimodalProcessor] = {}
_MEDIA_JOBS: dict[str, dict[str, Any]] = {}
_MEDIA_JOB_LOCK = threading.RLock()
_MEDIA_EXECUTOR = ThreadPoolExecutor(max_workers=2, thread_name_prefix="local-media")
_MEDIA_PREFETCH: dict[str, dict[str, Any]] = {}
_CHAT_RETENTION: ChatRetention | None = None
_PERSON_ASSISTANTS: dict[tuple, PersonAssistant] = {}
_PERSON_ASSISTANT_LOCK = threading.RLock()


def _current_wechat_source(config: dict, csv_path: str | None, store: dict | None = None, account_id: str = "") -> bool:
    selected = Path(csv_path or config.get("input_csv", "data/chat.csv")).resolve()
    if selected != Path(config.get("input_csv", "data/chat.csv")).resolve():
        return False
    own_ids = (store or {}).get("self_sender_ids", set())
    # A default filename alone is not proof that an imported history belongs
    # to the currently logged-in account (including receive-only exports).
    return not (account_id and store is not None and own_ids != {account_id})


def _native_summary() -> dict:
    return {}


def _native_metadata(config, csv_path=None, store=None, *, summary=False):
    return {"available": False, "revision": "imported", "conversations": {},
            "state": "imported_source"}, {}
def _native_metadata_revision(state: dict, avatars: dict) -> str:
    values = [state.get("scope", ""), state.get("revision", ""), state.get("available", False),
              avatars.get("scope", ""), avatars.get("revision", ""), avatars.get("available", False)]
    return hashlib.sha256(json.dumps(values, sort_keys=True).encode()).hexdigest()[:24]


def _public_wechat_state(state: dict, avatars: dict) -> dict:
    return {**{key: state.get(key) for key in (
        "available", "state", "unread_available", "pinned_available", "source_confirmed", "last_error")},
        "scope": state.get("scope", ""), "revision": _native_metadata_revision(state, avatars),
        "avatar_scope": avatars.get("scope", ""), "avatar_revision": avatars.get("revision", "")}


def _avatar_url(identity: str, context: dict) -> str:
    if not identity or not context.get("scope") or not context.get("available"):
        return ""
    return (f"/api/avatar?identity={quote(identity, safe='')}&scope={quote(str(context['scope']), safe='')}"
            f"&v={quote(str(context.get('revision', '')), safe='')}")


def _media_processor(config: dict[str, Any]) -> MultimodalProcessor:
    roots = _media_roots(config)
    key = json.dumps([config.get("multimodal", {}), config.get("ai", {}), [str(path) for path in roots]], sort_keys=True, ensure_ascii=False)
    with _MEDIA_JOB_LOCK:
        if key not in _MEDIA_PROCESSORS:
            _MEDIA_PROCESSORS.clear()
            _MEDIA_PROCESSORS[key] = MultimodalProcessor(Path.cwd(), config, allowed_roots=roots)
        return _MEDIA_PROCESSORS[key]


def _prefetch_media(config: dict[str, Any], message) -> str:
    identity = [message.message_id, message.conversation_id, message.time, message.media_path,
                config.get("multimodal", {})]
    key = hashlib.sha256(json.dumps(identity, sort_keys=True, ensure_ascii=False).encode("utf-8")).hexdigest()
    with _MEDIA_JOB_LOCK:
        previous = _MEDIA_PREFETCH.get(key)
        if previous and (previous["status"] in {"queued", "running"} or time.monotonic() - previous["at"] < 30):
            return previous["status"]
        active = sum(item["status"] in {"queued", "running"} for item in _MEDIA_PREFETCH.values())
        if active >= 6:
            return "deferred"
        finished = [item for item, value in _MEDIA_PREFETCH.items() if value["status"] not in {"queued", "running"}]
        for old in finished[:-40]:
            _MEDIA_PREFETCH.pop(old, None)
        _MEDIA_PREFETCH[key] = {"status": "queued", "at": time.monotonic()}

    def work():
        with _MEDIA_JOB_LOCK:
            _MEDIA_PREFETCH[key]["status"] = "running"
        state = "failed"
        try:
            _, evidence = _enrich_for_analysis(config, [message], max_media=1)
            if evidence:
                state = evidence[0].get("status", "unavailable")
        except Exception:
            pass
        finally:
            with _MEDIA_JOB_LOCK:
                _MEDIA_PREFETCH[key] = {"status": state, "at": time.monotonic()}
    try:
        _MEDIA_EXECUTOR.submit(work)
    except RuntimeError:
        with _MEDIA_JOB_LOCK:
            _MEDIA_PREFETCH[key] = {"status": "failed", "at": time.monotonic()}
        return "failed"
    return "queued"


def _enrich_for_analysis(config: dict[str, Any], messages: list, *, max_media: int = 8,
                         cached_only: bool = False, use_vision: bool = False):
    result = list(messages)
    if max_media <= 0:
        return result, []
    selected = [index for index, item in enumerate(result) if media_kind(item) in {"voice", "image", "video"}][-max_media:]
    if not selected:
        return result, []
    prepared = [result[index] for index in selected]
    enriched, evidence = _media_processor(config).enrich_messages(prepared, max_media=max_media,
        cached_only=cached_only, use_vision=use_vision, allow_remote=use_vision)
    if retention_enabled(config):
        for item, report in zip(prepared, evidence):
            if item.media_path:
                try:
                    record_artifact(Path.cwd(), Path(item.media_path), item.time)
                except ValueError:
                    pass  # A source attachment is read-only, never a cleanup target.
            if report.get("cache_key"):
                record_artifact(Path.cwd(), Path.cwd() / "output/multimodal_cache" / report["cache_key"], item.time)
                pointer = _media_processor(config)._cache_pointer(item, use_vision=use_vision, allow_remote=use_vision)
                record_artifact(Path.cwd(), pointer, item.time)
    if cached_only:
        for item, report in zip(prepared, evidence):
            if report["status"] == "pending":
                report["metadata"]["background_status"] = _prefetch_media(config, item)
    for index, item in zip(selected, enriched):
        result[index] = item
    return result, evidence


def _reply_media_context(config: dict[str, Any], messages: list, message_ids: list[str]):
    """Include explicitly selected older messages, always within this conversation."""
    selected = set(message_ids)
    first_recent = max(0, len(messages) - 40)
    context = [item for index, item in enumerate(messages)
               if index >= first_recent or (item.message_id and item.message_id in selected)]
    # Cache reads are cheap; do not let the eight most recent media messages
    # displace an older image that the user explicitly chose to discuss.
    return _enrich_for_analysis(config, context, max_media=len(context), cached_only=True)


class MediaAnalysisRequest(BaseModel):
    person: str
    csv_path: str | None = None
    source_format: str | None = None
    message_ids: list[str] = Field(default_factory=list, max_length=10)
    use_vision: bool = False


@app.get("/api/media-capabilities")
def api_media_capabilities():
    return _media_processor(_config()).capabilities()


@app.post("/api/media-analysis", status_code=202)
def api_start_media_analysis(request: MediaAnalysisRequest):
    config = _config()
    store = _message_store(config, request.csv_path, text_only=False,
                           remote_sender_name=request.person,
                           source_format=request.source_format or get_input_format(config))
    messages = [item for item in store["by_conversation"].get(request.person, [])
                if media_kind(item) in {"voice", "image", "video"}
                and (not request.message_ids or item.message_id in request.message_ids)][-10:]
    if not messages:
        raise HTTPException(404, "当前会话没有匹配的图片、语音或视频")
    with _MEDIA_JOB_LOCK:
        finished = [key for key, value in _MEDIA_JOBS.items() if value["status"] in {"completed", "failed"}]
        for key in finished[:-40]:
            _MEDIA_JOBS.pop(key, None)
        if sum(job["status"] in {"queued", "running"} for job in _MEDIA_JOBS.values()) >= 8:
            raise HTTPException(429, "本机媒体处理队列已满，请稍候")
        job_id = uuid.uuid4().hex
        _MEDIA_JOBS[job_id] = {"id": job_id, "status": "queued", "person": request.person, "results": []}
    def work():
        with _MEDIA_JOB_LOCK:
            _MEDIA_JOBS[job_id]["status"] = "running"
        try:
            _, results = _enrich_for_analysis(config, messages, max_media=10, use_vision=request.use_vision)
            with _MEDIA_JOB_LOCK:
                _MEDIA_JOBS[job_id].update(status="completed", results=results)
        except Exception as error:
            with _MEDIA_JOB_LOCK:
                _MEDIA_JOBS[job_id].update(status="failed", error=f"本机处理失败：{type(error).__name__}")
    _MEDIA_EXECUTOR.submit(work)
    return {"id": job_id, "status": "queued"}


@app.get("/api/media-analysis/{job_id}")
def api_media_analysis(job_id: str):
    with _MEDIA_JOB_LOCK:
        if job_id not in _MEDIA_JOBS:
            raise HTTPException(404, "媒体处理任务不存在")
        return deepcopy(_MEDIA_JOBS[job_id])


class SendAttemptRequest(BaseModel):
    conversation_id: str = Field(min_length=1, max_length=200)
    text: str = Field(min_length=1, max_length=10000)


@app.post("/api/send-attempts", status_code=201)
def api_prepare_send_attempt(request: SendAttemptRequest):
    config = _config()
    store = _message_store(config, text_only=False, source_format=get_input_format(config))
    key = store.get("identities", {}).get("conversation", {}).get("keys", {}).get(request.conversation_id)
    if not key:
        raise HTTPException(409, "无法确认目标会话身份，请刷新会话后重试")
    now = time.time()
    with _MESSAGE_CACHE_LOCK:
        baseline = {_store_message_id(item) for item in store["by_conversation"].get(key, [])}
    attempt_id = uuid.uuid4().hex
    with _SEND_ATTEMPTS_LOCK:
        expired = [token for token, item in _SEND_ATTEMPTS.items() if item["created_at"] < now - 300]
        for token in expired:
            _SEND_ATTEMPTS.pop(token, None)
        if len(_SEND_ATTEMPTS) >= 50:
            raise HTTPException(429, "发送确认任务过多，请稍候重试")
        _SEND_ATTEMPTS[attempt_id] = {
            "conversation_id": request.conversation_id, "text": request.text.strip(),
            "baseline": baseline, "created_at": now,
        }
    return {"attempt_id": attempt_id, "state": "prepared"}


@app.get("/api/send-attempts/{attempt_id}")
def api_send_attempt(attempt_id: str):
    with _SEND_ATTEMPTS_LOCK:
        attempt = _SEND_ATTEMPTS.get(attempt_id)
    if attempt is None:
        raise HTTPException(404, "发送确认任务不存在")
    if time.time() - attempt["created_at"] > 300:
        return {"attempt_id": attempt_id, "state": "expired"}
    config = _config()
    store = _message_store(config, text_only=False, source_format=get_input_format(config))
    key = store.get("identities", {}).get("conversation", {}).get("keys", {}).get(attempt["conversation_id"])
    with _MESSAGE_CACHE_LOCK:
        candidates = list(store["by_conversation"].get(key, []))[-100:]
    for item in reversed(candidates):
        occurred = _capture_epoch(item.time)
        if (_store_message_id(item) not in attempt["baseline"]
                and getattr(item, "conversation_id", "") == attempt["conversation_id"]
                and _message_is_self(item, str(config.get("local_sender_name", "我")))
                and str(item.content).strip() == attempt["text"]
                and occurred is not None and occurred >= attempt["created_at"] - 2):
            return {"attempt_id": attempt_id, "state": "observed", "message_id": item.message_id,
                    "observed_at": item.time, "meaning": "已在微信本地记录中确认发出，不代表对方已读"}
    return {"attempt_id": attempt_id, "state": "pending"}


@app.get("/api/events")
async def api_events():
    return StreamingResponse(_MESSAGE_STREAM.events(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


@app.get("/api/health")
def api_health() -> dict[str, Any]:
    return {"ok": True, "application": "tuantuan-ai-public", "revision": 3}



def _history_changed():
    _clear_message_caches()
    _MESSAGE_STREAM.publish_state_change("history")


def start_live_notification_capture() -> None:
    """Open the user's local library. Only explicitly imported files are read."""
    global _HISTORY, _CHAT_RETENTION
    config = _base_config()
    full = history_enabled(config)
    if full:
        config["history"] = {**(config.get("history") or {}), "enabled": True}
    _INBOX.started = int(time.time())
    _retention_changed({})
    if retention_enabled(config):
        from src.person_assistant import cleanup_person_temporary
        cleanup_person_temporary(Path.cwd())
        _CHAT_RETENTION = ChatRetention(Path.cwd(), config, record_locks={
            "reply_feedback": _REPLY_FEEDBACK_LOCK, "live_alerts": _LEGACY_ALERT_LOCK})
        preview = _CHAT_RETENTION.run(migration=True)
        Path("output").mkdir(exist_ok=True)
        Path("output/retention-migration-preview.json").write_text(json.dumps(preview, ensure_ascii=False, indent=2), encoding="utf-8")
        _CHAT_RETENTION.run(execute=True, migration=True)
        _clear_message_caches()
        _CHAT_RETENTION.start(on_change=_retention_changed)
    if full:
        _HISTORY = HistorySync(Path.cwd(), config, on_change=_history_changed)
        _HISTORY.start()

def stop_live_notification_capture() -> None:
    global _HISTORY
    if _HISTORY is not None:
        _HISTORY.close()
        _HISTORY = None
    if _CHAT_RETENTION is not None:
        _CHAT_RETENTION.stop()
    with _PERSON_ASSISTANT_LOCK:
        assistants = list(_PERSON_ASSISTANTS.values())
        _PERSON_ASSISTANTS.clear()
    for assistant in assistants:
        assistant.close()
    if _LIVE_ALERT_ENGINE is not None:
        _LIVE_ALERT_ENGINE.stop()


_MESSAGE_CACHE: dict[tuple[str, bool, str, str, str], tuple[int, dict[str, Any]]] = {}
# Reuse normalized in-memory messages for the text filter without sidecar files.
_BASE_MESSAGE_CACHE: dict[
    tuple[str, bool, str, str, str], tuple[int, int, dict[str, Any]]
] = {}
_MESSAGE_CACHE_LOCK = threading.RLock()
_STATUS_CACHE: dict[tuple[Any, ...], dict[str, Any]] = {}
_SOURCE_DB_DIR_CACHE: dict[tuple[str, str], Path | None] = {}
_CONFIG_CACHE = None
_ALIAS_CACHE = {}
logger = logging.getLogger(__name__)
_LIVE_ALERT_ENGINE: LiveAlertEngine | None = None
_LIVE_ALERT_STORE: LiveAlertStore | None = None
_PERSONA_JOBS: dict[str, dict[str, Any]] = {}
_PERSONA_JOB_LOCK = threading.Lock()
_PERSONA_JOB_EXECUTOR = ThreadPoolExecutor(max_workers=2, thread_name_prefix="persona-analysis")
_DICTIONARY_JOBS: dict[str, dict[str, Any]] = {}
_DICTIONARY_JOB_LOCK = threading.Lock()
_DICTIONARY_JOB_EXECUTOR = ThreadPoolExecutor(max_workers=2, thread_name_prefix="dictionary-analysis")
_REPLY_FEEDBACK_LOCK = threading.Lock()
_LEGACY_ALERT_LOCK = threading.RLock()
_RETAINED_METADATA_CACHE: tuple[
    tuple[int, int, int, int],
    tuple[dict[str, list[dict[str, str]]], dict[str, dict[str, str]]],
] | None = None


def _retention_changed(result: dict) -> None:
    if result.get("rows_removed"):
        _clear_message_caches()
        _MESSAGE_STREAM.publish_state_change("retention")
    try:
        FollowUpLedger(Path.cwd()).prune()
    except (ValueError, OSError):
        logger.warning("提醒记录暂时无法整理")


def _clear_message_caches() -> None:
    """Invalidate both the historical index and the live overlay safely."""

    global _RETAINED_METADATA_CACHE
    with _MESSAGE_CACHE_LOCK:
        _MESSAGE_CACHE.clear()
        _BASE_MESSAGE_CACHE.clear()
        _STATUS_CACHE.clear()
        _RETAINED_METADATA_CACHE = None


def _append_live_event_to_message_caches(
    event: ChatEvent,
    csv_path: str | Path,
    config: dict[str, Any],
) -> None:
    """Advance loaded message indexes after one append-only CSV write."""

    path = Path(csv_path).resolve()
    stat = path.stat()
    item = normalize_live_event_for_csv(event)
    local_sender_name = str(config.get("local_sender_name", "我"))
    message = message_from_event(item, local_sender_name=local_sender_name)
    normalized = _apply_sender_aliases(
        [message],
        aliases=_sender_aliases(config, path),
        local_sender_name=local_sender_name,
    )[0]

    with _MESSAGE_CACHE_LOCK:
        keys = {
            key
            for key in (*_BASE_MESSAGE_CACHE.keys(), *_MESSAGE_CACHE.keys())
            if key[0] == str(path)
        }
        updated_stores: set[int] = set()
        for key in keys:
            if len(key) > 5:
                archive = _HISTORY.library() if _HISTORY else None
                if (not archive or key[5] != archive.scope or _HISTORY.is_file_library()
                        or (event.source_ref or {}).get("scope") != _native_summary().get("scope")):
                    continue
            include_message = not key[1] or str(getattr(normalized, "type", "")).strip().lower() in TEXT_TYPE_VALUES
            base_entry = _BASE_MESSAGE_CACHE.get(key)
            if base_entry is not None:
                store = base_entry[2]
                if include_message and id(store) not in updated_stores:
                    _append_message_to_store(store, normalized)
                    updated_stores.add(id(store))
                _BASE_MESSAGE_CACHE[key] = (stat.st_mtime_ns, stat.st_size, store)

            message_entry = _MESSAGE_CACHE.get(key)
            if message_entry is not None:
                store = message_entry[1]
                if include_message and id(store) not in updated_stores:
                    _append_message_to_store(store, normalized)
                    updated_stores.add(id(store))
                _MESSAGE_CACHE[key] = (stat.st_mtime_ns, store)
        _STATUS_CACHE.clear()


class PersonRequest(BaseModel):
    person: str
    csv_path: str | None = None
    deep: bool = False
    provider: str | None = None
    analysis_scope: str = "conversation"
    group_member: str | None = None
    source_format: str | None = None


class TranslateRequest(PersonRequest):
    text: str
    message_ids: list[str] = Field(default_factory=list, max_length=50)


class ChatRequest(PersonRequest):
    message: str
    message_ids: list[str] = Field(default_factory=list, max_length=50)


class MyPersonaRequest(BaseModel):
    csv_path: str | None = None
    deep: bool = False
    provider: str | None = None
    source_format: str | None = None


class ExportRequest(BaseModel):
    person: str | None = None
    automatic: bool = False


class SearchRequest(BaseModel):
    query: str
    person: str | None = None
    csv_path: str | None = None
    source_format: str | None = None
    limit: int = 6


class AnalysisTargetRequest(BaseModel):
    text: str
    csv_path: str | None = None
    source_format: str | None = None


class ReplyFeedbackRequest(BaseModel):
    conversation: str
    csv_path: str | None = None
    source_format: str | None = None
    speaker: str | None = None
    source_text: str = ""
    reply_text: str
    label: str = ""
    action: str = "selected"


class LiveAlertAnalyzeRequest(BaseModel):
    conversation: str


class LiveAlertStatusRequest(BaseModel):
    status: str


@app.get("/reader")
def reader_page(request: Request):
    _local_guard(request)
    # pywebview builds bridge method wrappers at runtime. Only the dedicated
    # desktop view needs that capability. Browser imports stay strict.
    scripts = "script-src 'self' 'unsafe-eval'; " if request.query_params.get("desktop") == "1" else ""
    return FileResponse(WEB_DIR / "reader.html", headers={
        "Cache-Control": "no-store",
        "Content-Security-Policy": scripts + "default-src 'self'; img-src 'self' data:; media-src 'none'; "
                                   "connect-src 'self'; frame-ancestors 'none'; object-src 'none'; "
                                   "base-uri 'none'; form-action 'none'; style-src 'self' 'unsafe-inline'",
        "Referrer-Policy": "no-referrer", "X-Frame-Options": "DENY",
        "Permissions-Policy": "camera=(), microphone=(), display-capture=()",
    })


@app.get("/classic")
def index() -> FileResponse:
    return FileResponse(WEB_DIR / "index.html")


@app.get("/")
@app.get("/daily")
@app.get("/pet")
def pet_index() -> FileResponse:
    return FileResponse(WEB_DIR / "pet.html", headers={"Cache-Control": "no-store"})


@app.get("/api/pet/settings")
def api_pet_settings() -> dict:
    return PetSettingsStore(Path.cwd()).public()


def _person_assistant_context(csv_path=None, source_format=None):
    config = _config()
    selected = str(Path(csv_path or config.get("input_csv", "data/chat.csv")).resolve())
    kind = source_format or get_input_format(config)
    local_name = str(config.get("local_sender_name", "我"))
    binding = _report_source_key(selected, source_format=kind, local_sender_name=local_name)
    store = _message_store(config, selected, text_only=False, source_format=kind)
    account, scope = "", ""
    if _HISTORY and _current_wechat_source(config, selected):
        library = _HISTORY.library()
        if library:
            account = library.owner
    return config, selected, kind, binding, account, scope


def _person_assistant(csv_path=None, source_format=None) -> PersonAssistant:
    config, selected, kind, binding, account, scope = _person_assistant_context(csv_path, source_format)
    library = _HISTORY.library() if _HISTORY and _current_wechat_source(config, selected) else None
    if library and account != library.owner:
        raise HTTPException(409, "微信账号发生变化，请稍后重试")
    config_version = hashlib.sha256(json.dumps([config.get("ai", {}), config.get("multimodal", {})], sort_keys=True).encode()).hexdigest()
    key = (binding, account, scope, config_version, library.scope if library else "")

    def current_messages():
        return _message_store(_config(), selected, text_only=False, source_format=kind)["messages"]

    def current_source():
        current_config = _base_config()
        if library and (not _HISTORY or _HISTORY.library() is not library):
            return False
        if csv_path is None and str(Path(current_config.get("input_csv", "data/chat.csv")).resolve()) != selected:
            return False
        return True

    with _PERSON_ASSISTANT_LOCK:
        if key not in _PERSON_ASSISTANTS:
            if len(_PERSON_ASSISTANTS) >= 8:
                old_key = next((item for item, service in _PERSON_ASSISTANTS.items()
                                if not service.has_active_jobs()), None)
                if old_key is None:
                    raise HTTPException(status_code=429, detail="分析任务较多，请等待已有任务完成后再切换来源")
                _PERSON_ASSISTANTS.pop(old_key).close()
            _PERSON_ASSISTANTS[key] = PersonAssistant(Path.cwd(), source_key=binding,
                account_id=account, source_scope=scope, messages=current_messages, config=config,
                source_guard=current_source,
                library=library,
                history_factory=(lambda *_: LibraryReader(library)) if library else None,
                enrich=lambda messages, **options: _enrich_for_analysis(config, messages,
                    max_media=len(messages), **options))
        return _PERSON_ASSISTANTS[key]


def _directory_revision(assistant, store, native, avatars):
    # Changes to unread counts and pin order do not invalidate contacts.
    return (assistant.source_key, assistant.account_id, assistant.source_scope,
            store.get("revision", 0), native.get("account_id"), native.get("scope"),
            native.get("available"), native.get("people_revision") or native.get("revision"),
            avatars.get("scope"), avatars.get("revision"), avatars.get("available"))


@app.get("/api/assistant/people")
def api_assistant_people(query: str = "", conversation_id: str = "", csv_path: str | None = None,
                         source_format: str | None = None):
    try:
        assistant = _person_assistant(csv_path, source_format)
        config = _base_config()
        store = _message_store(config, csv_path, text_only=False,
                               source_format=source_format or get_input_format(config))
        native, avatars = _native_metadata(config, csv_path, store, summary=True)
        # Keep ready-to-send bytes in this source's in-memory index only. Never
        # retain search terms or let an arbitrary conversation ID fill the cache.
        cacheable = not query and (not conversation_id or
            conversation_id in store["identities"]["conversation"]["keys"])
        with _MESSAGE_CACHE_LOCK:
            stamp = _directory_revision(assistant, store, native, avatars)
            revision, pages = store.get("_directory_pages", (None, {}))
            payload = pages.get(conversation_id) if cacheable and revision == stamp else None
        if payload is None:
            result = assistant.people(query=query, conversation_id=conversation_id)
            rows = [{**item, "avatar_url": _avatar_url(item["sender_id"], avatars)}
                    for item in result["people"]]
            payload = json.dumps({**result, "people": rows}, ensure_ascii=False, separators=(",", ":")).encode()
            assistant.verify_directory_source()
            latest, images = _native_metadata(config, csv_path, store, summary=True)
            if (native.get("scope"), native.get("account_id")) != (latest.get("scope"), latest.get("account_id")):
                raise HTTPException(status_code=409, detail="微信账号已切换，请重新打开人物列表")
            with _MESSAGE_CACHE_LOCK:
                if cacheable and _directory_revision(assistant, store, latest, images) == stamp:
                    revision, pages = store.get("_directory_pages", (None, {}))
                    if revision != stamp:
                        pages = {}
                        store["_directory_pages"] = (stamp, pages)
                    if len(pages) >= 8:
                        pages.pop(next(iter(pages)))
                    pages[conversation_id] = payload
        else:
            assistant.verify_directory_source()
        return Response(payload, media_type="application/json", headers={"Cache-Control": "no-store"})
    except ValueError as error:
        raise HTTPException(status_code=400, detail=str(error)) from error


@app.get("/api/assistant/profile")
def api_assistant_profile(sender_id: str = Query(..., min_length=1, max_length=256),
                          csv_path: str | None = None, source_format: str | None = None):
    try:
        AssistantJobRequest(kind="profile", sender_id=sender_id)
        return _person_assistant(csv_path, source_format).get_profile(sender_id)
    except ValueError as error:
        raise HTTPException(status_code=400, detail=str(error)) from error


@app.post("/api/assistant/jobs", status_code=202)
def api_assistant_start_job(request: AssistantJobRequest):
    try:
        return _person_assistant(request.csv_path, request.source_format).start_job(request)
    except ValueError as error:
        raise HTTPException(status_code=400, detail=str(error)) from error


@app.get("/api/assistant/jobs/{job_id}")
def api_assistant_job(job_id: str, csv_path: str | None = None, source_format: str | None = None):
    try:
        _, _, _, binding, account, scope = _person_assistant_context(csv_path, source_format)
        with _PERSON_ASSISTANT_LOCK:
            candidates = [service for key, service in _PERSON_ASSISTANTS.items()
                          if key[:3] == (binding, account, scope)]
        for service in candidates:
            try:
                return service.get_job(job_id)
            except KeyError:
                continue
        raise KeyError(job_id)
    except KeyError as error:
        raise HTTPException(status_code=404, detail="未找到当前来源的分析任务") from error
    except ValueError as error:
        raise HTTPException(status_code=400, detail=str(error)) from error


@app.get("/api/recalls")
def api_recalls(conversation_id: str = "", limit: int = Query(100, ge=1, le=200),
                offset: int = Query(0, ge=0), scope: str = ""):
    if scope:
        raise HTTPException(status_code=409, detail="当前使用本机导入记录")
    return {"items": [], "total": 0, "scope": "", "retention_days": 7,
            "limitations": "导入模式不监听微信撤回事件。"}


@app.get("/api/retention")
def api_retention():
    return {"days": 7, "cutoff": RetentionPolicy().cutoff().isoformat(),
            "last_cleanup": _CHAT_RETENTION.last_result if _CHAT_RETENTION else {},
            "recall": {},
            "profile_history": "all_locally_readable", "profile_raw_history_saved": False}


@app.get("/api/pet/skins/{skin_id}/asset")
def api_pet_skin(skin_id: str) -> FileResponse:
    try:
        path = PetSettingsStore(Path.cwd()).asset(skin_id)
    except ValueError:
        path = None
    if path is None:
        raise HTTPException(status_code=404, detail="未找到桌宠外观")
    return FileResponse(path, headers={"X-Content-Type-Options": "nosniff"})


@app.get("/favicon.ico", include_in_schema=False)
def favicon() -> Response:
    return Response(status_code=204)


@app.get("/api/capabilities")
def api_capabilities() -> dict[str, Any]:
    """Expose configured extension points without revealing credentials."""

    config = _config()
    ai = config.get("ai", {}) if isinstance(config.get("ai", {}), dict) else {}
    providers = ai.get("providers", {}) if isinstance(ai.get("providers", {}), dict) else {}
    provider_info = {}
    for name, value in providers.items():
        if not isinstance(value, dict):
            continue
        provider_info[str(name)] = {
            "enabled": bool(value.get("enabled", True)),
            "model": str(value.get("model") or ""),
            "base_url": str(value.get("base_url") or ""),
        }
    return {
        "importers": REGISTRY.names(),
        "providers": provider_info,
        "default_provider": str(ai.get("default_provider") or "deepseek"),
        "input_format": get_input_format(config) or "auto",
        "memory": get_memory_config(config),
    }


async def _archive_upload(file):
    sync = _HISTORY
    lib = sync.library()
    if not lib:
        raise HTTPException(409, "正在核对账号，请稍后重试")
    try:
        await run_in_threadpool(sync.import_file, lib.scope, Path(file.filename).suffix.lower(), file.file)
    except ValueError:
        raise HTTPException(400, "导入失败，请检查文件、大小和当前来源") from None
    return {"path": str(sync.config.get("input_csv","data/chat.csv")), "filename": file.filename,
            "source_format": get_input_format(sync.config) or "auto", "archive_pending": True}


@app.post("/api/upload-csv")
async def api_upload_csv(request: Request, file: UploadFile = File(...)) -> dict[str, Any]:
    _local_guard(request)
    if not file.filename or not file.filename.lower().endswith(".csv"):
        raise HTTPException(status_code=400, detail="请上传 CSV 文件")
    if _HISTORY:
        return await _archive_upload(file)

    data_dir = Path("data")
    data_dir.mkdir(parents=True, exist_ok=True)
    output_path = data_dir / "chat.csv"
    output_path.write_bytes(await file.read())
    if retention_enabled(_config()):
        trim_source(output_path, RetentionPolicy(), execute=True)
    output_path.with_suffix(".meta.json").unlink(missing_ok=True)
    return {"path": str(output_path), "filename": file.filename}


@app.post("/api/upload-chat")
async def api_upload_chat(request: Request, file: UploadFile = File(...)) -> dict[str, Any]:
    """Upload either the legacy CSV or the canonical JSONL event export."""

    _local_guard(request)
    filename = (file.filename or "").strip()
    suffix = Path(filename).suffix.lower()
    if suffix not in {".csv", ".jsonl", ".ndjson", ".json"}:
        raise HTTPException(status_code=400, detail="请上传 CSV、JSON、JSONL 或 NDJSON 文件")
    if _HISTORY:
        return await _archive_upload(file)
    data_dir = Path("data")
    data_dir.mkdir(parents=True, exist_ok=True)
    output_path = data_dir / f"chat{suffix}"
    output_path.write_bytes(await file.read())
    if retention_enabled(_config()):
        trim_source(output_path, RetentionPolicy(), execute=True)
    output_path.with_suffix(".meta.json").unlink(missing_ok=True)
    return {
        "path": str(output_path),
        "filename": filename,
        "source_format": "jsonl" if suffix in {".jsonl", ".ndjson"} else ("json" if suffix == ".json" else "csv"),
    }


@app.post("/api/export-csv")
def api_export_csv(request: ExportRequest) -> dict[str, Any]:
    if _HISTORY:
        state = _HISTORY.status()
        if state.get("stage") not in {"syncing","profiling"}:
            _HISTORY.request()
        return {"ok": False, "sync_state":"in_progress", "added_rows":0,
                "sync_message":"已在后台核对本机历史，请在本机历史中查看进度。"}
    raise HTTPException(status_code=409, detail="请先启用本机历史，再导入聊天记录。")
@app.get("/api/live-state")
def api_live_state(response: Response, csv_path: str | None = None) -> dict[str, Any]:
    """Return a cheap append-only revision for frequent browser polling."""

    response.headers["Cache-Control"] = "no-store, no-cache, must-revalidate, max-age=0"
    response.headers["Pragma"] = "no-cache"
    config = _base_config()
    path = Path(csv_path or config.get("input_csv", "data/chat.csv"))
    if not path.exists():
        raise HTTPException(status_code=404, detail=f"Chat file not found: {path}")
    stat = path.stat()
    live_path = live_notification_path(config)
    live_stat = live_path.stat() if live_path.exists() else None
    live_mtime = live_stat.st_mtime_ns if live_stat else 0
    live_size = live_stat.st_size if live_stat else 0
    state, avatars = _native_metadata(config, csv_path, summary=True)
    metadata_revision = _native_metadata_revision(state, avatars)
    messages_fingerprint = f"{stat.st_mtime_ns}:{stat.st_size}:{live_mtime}:{live_size}"
    if _HISTORY:
        messages_fingerprint += f":{_HISTORY.generation}"
    return {
        "mtime": stat.st_mtime_ns,
        "size": stat.st_size,
        "live_capture_mtime": live_mtime,
        "live_capture_size": live_size,
        "fingerprint": f"{messages_fingerprint}:{metadata_revision}",
        "messages_fingerprint": messages_fingerprint,
        "wechat_state_revision": metadata_revision,
        "history": _HISTORY.status() if _HISTORY else {"enabled": False},
        "pet_settings_revision": PetSettingsStore(Path.cwd()).revision(),
        "wechat_state": _public_wechat_state(state, avatars),
        "capture": _capture_status(),
    }


def _capture_status() -> dict[str, Any]:
    return {"mode": "files", "running": False, "state": "imported", "last_error": "",
            "freshness_state": "imported", "last_event_at": "", "source_confirmed": False}
def _capture_epoch(value: Any) -> float | None:
    try:
        return datetime.fromisoformat(str(value).replace("Z", "+00:00")).timestamp()
    except (ValueError, TypeError, OSError):
        return None


def _capture_freshness(status: dict[str, Any]) -> dict[str, Any]:
    source_time = _capture_epoch(status.get("source_latest_at"))
    event_time = _capture_epoch(status.get("last_event_at"))
    now = time.time()
    if status.get("last_error") or status.get("mode") == "unavailable":
        state = "unavailable"
    elif not status.get("source_confirmed") and source_time and source_time < now - 86400:
        state = "stale"
    elif (status.get("running") and status.get("mode") == "full_messages"
          and status.get("source_confirmed") and event_time and now - 300 <= event_time <= now + 60):
        state = "live"
    else:
        state = "waiting"
    return {**status, "freshness_state": state}


@app.get("/api/live-alerts")
def api_live_alerts(
    response: Response,
    conversation: str | None = None,
    include_dismissed: bool = False,
    include_irrelevant: bool = False,
    limit: int = Query(default=100, ge=1, le=500),
) -> dict[str, Any]:
    response.headers["Cache-Control"] = "no-store, no-cache, must-revalidate, max-age=0"
    config = _config()
    store = _LIVE_ALERT_STORE or LiveAlertStore(alert_store_path(config))
    items = store.list(
        conversation=conversation,
        include_dismissed=include_dismissed,
        include_irrelevant=include_irrelevant,
        limit=limit,
    )
    engine_status = _LIVE_ALERT_ENGINE.status() if _LIVE_ALERT_ENGINE is not None else {
        "running": False,
        "pending_conversations": 0,
        "analyzing": 0,
        "last_error": "实时预警引擎未启动",
        "last_analyzed_at": "",
    }
    return {
        "items": items,
        "new_count": sum(1 for item in items if item.get("status") == "new"),
        "engine": engine_status,
    }


@app.post("/api/live-alerts/analyze", status_code=202)
def api_analyze_live_alert(request: LiveAlertAnalyzeRequest) -> dict[str, Any]:
    conversation = request.conversation.strip()
    if not conversation:
        raise HTTPException(status_code=400, detail="会话不能为空")
    if _LIVE_ALERT_ENGINE is None or not _LIVE_ALERT_ENGINE.status().get("running"):
        raise HTTPException(status_code=503, detail="实时预警引擎未启动")
    _LIVE_ALERT_ENGINE.enqueue_conversation(conversation)
    return {"queued": True, "conversation": conversation}


@app.patch("/api/live-alerts/{alert_id}")
def api_update_live_alert(alert_id: str, request: LiveAlertStatusRequest) -> dict[str, Any]:
    config = _config()
    store = _LIVE_ALERT_STORE or LiveAlertStore(alert_store_path(config))
    try:
        with _LEGACY_ALERT_LOCK:
            item = store.update_status(alert_id, request.status)
    except ValueError as error:
        raise HTTPException(status_code=400, detail=str(error)) from error
    if item is None:
        raise HTTPException(status_code=404, detail="预警不存在")
    return {"item": item}


@app.get("/api/assistant-context")
def api_assistant_context(
    response: Response,
    csv_path: str | None = None,
    source_format: str | None = None,
) -> dict[str, Any]:
    """Return the newest conversation as a compact, reply-oriented context."""

    response.headers["Cache-Control"] = "no-store, no-cache, must-revalidate, max-age=0"
    response.headers["Pragma"] = "no-cache"
    config = _config()
    store = _message_store(
        config,
        csv_path,
        text_only=False,
        source_format=source_format or get_input_format(config),
    )
    return _assistant_context_from_store(
        store,
        str(config.get("local_sender_name", "我")),
    )


@app.post("/api/reply-feedback")
def api_reply_feedback(request: ReplyFeedbackRequest) -> dict[str, Any]:
    conversation = request.conversation.strip()
    reply_text = request.reply_text.strip()
    if not conversation or not reply_text:
        raise HTTPException(status_code=400, detail="会话和回复内容不能为空")
    action = request.action.strip().lower() or "selected"
    if action not in {"selected", "copied", "inserted"}:
        raise HTTPException(status_code=400, detail="不支持的回复反馈动作")
    config = _config()
    store = _message_store(config, request.csv_path, remote_sender_name=conversation,
                           text_only=False, source_format=request.source_format or get_input_format(config))
    group = any(_is_group_message(item) for item in store["by_conversation"].get(conversation, []))
    target = PersonRequest(person=conversation, csv_path=request.csv_path, source_format=request.source_format,
                           group_member=request.speaker if group else None)
    binding = _recipient_report_binding(config, target, store)
    output_dir = get_output_dir(config)
    output_dir.mkdir(parents=True, exist_ok=True)
    record = {
        "id": uuid.uuid4().hex,
        "created_at": datetime.now().astimezone().isoformat(timespec="seconds"),
        "conversation": conversation,
        "speaker": str(request.speaker or "").strip(),
        "source_text": request.source_text.strip(),
        "reply_text": reply_text,
        "label": request.label.strip(),
        "action": action,
        "binding": binding,
    }
    feedback_path = output_dir / "reply_feedback.jsonl"
    with _REPLY_FEEDBACK_LOCK:
        with feedback_path.open("a", encoding="utf-8") as file:
            file.write(json.dumps(record, ensure_ascii=False) + "\n")
    return {"ok": True, "id": record["id"]}


@app.get("/api/status")
def api_status(csv_path: str | None = None, source_format: str | None = None) -> dict[str, Any]:
    config = _config()
    path = Path(csv_path or config.get("input_csv", "data/chat.csv"))
    if not path.exists():
        raise HTTPException(status_code=404, detail=f"找不到聊天文件：{path}")
    stat = path.stat()
    live_path = live_notification_path(config)
    live_stat = live_path.stat() if live_path.exists() else None
    status_key = (
        str(path.resolve()),
        str(source_format or get_input_format(config) or "auto"),
        stat.st_mtime_ns,
        stat.st_size,
        live_stat.st_mtime_ns if live_stat else 0,
        live_stat.st_size if live_stat else 0,
        int(time.monotonic() // 2),
    )
    with _MESSAGE_CACHE_LOCK:
        cached_status = _STATUS_CACHE.get(status_key)
        if cached_status is not None:
            return {
                **cached_status,
                "capture": _capture_status(),
                "live_capture_enabled": False,
                "live_session_capture_enabled": False,
                "live_media_capture_enabled": False,
                "live_voice_capture_enabled": False,
                "captured_image_count": 0,
            }
    store = _message_store(
        config,
        csv_path,
        text_only=False,
        source_format=source_format or get_input_format(config),
    )
    messages = store["messages"]
    first_message = messages[0] if messages else None
    last_message = messages[-1] if messages else None
    source_status = _empty_source_status()
    export_metadata = _read_export_metadata(path)
    exported_mtime_ns = stat.st_mtime_ns
    source_mtime_ns = source_status.get("message_latest_mtime_ns") or source_status["latest_mtime_ns"]
    source_stale = bool(
        source_status["available"]
        and source_mtime_ns > exported_mtime_ns + 1_000_000_000
    )
    result = {
        "path": str(path),
        "mtime": stat.st_mtime,
        "size": stat.st_size,
        "message_count": len(store["messages"]),
        "conversation_count": len(store["overview"]),
        "source_format": source_format or get_input_format(config) or "auto",
        "first_message_time": first_message.time if first_message else "",
        "last_message_time": last_message.time if last_message else "",
        "exported_at": _format_epoch(stat.st_mtime),
        "source_available": source_status["available"],
        "source_latest_at": source_status["latest_at"],
        "source_message_latest_at": source_status.get("message_latest_at", ""),
        "source_session_latest_at": _format_epoch(
            export_metadata.get("source_session_latest_timestamp")
        ),
        "source_stale": source_stale,
        "source_mode": str(export_metadata.get("mode") or ""),
        "capture": _capture_status(),
        "source_partial": bool(export_metadata.get("partial")),
        "source_missing_shards": list(export_metadata.get("missing_message_shards") or []),
        "live_capture_enabled": False,
        "live_session_capture_enabled": False,
        "live_media_capture_enabled": False,
        "live_voice_capture_enabled": False,
        "captured_image_count": 0,
        "live_capture_path": str(live_path),
        "live_capture_mtime": live_stat.st_mtime if live_stat else 0,
        "live_overlay_count": int(store.get("live_message_count", 0)),
        "live_last_message_time": str(store.get("live_last_message_time", "") or ""),
        "sync_state": str(export_metadata.get("sync_state") or ""),
        "sync_message": str(export_metadata.get("sync_message") or ""),
        "sync_attempted_at": _format_epoch(export_metadata.get("sync_attempted_at")),
        "logical_changed": bool(export_metadata.get("logical_changed")),
    }
    with _MESSAGE_CACHE_LOCK:
        _STATUS_CACHE.clear()
        _STATUS_CACHE[status_key] = result
    return result


@app.get("/api/people")
def api_people(csv_path: str | None = None, source_format: str | None = None) -> dict[str, Any]:
    config = _config()
    store = _message_store(
        config,
        csv_path,
        text_only=False,
        source_format=source_format or get_input_format(config),
    )
    local_sender = str(config.get("local_sender_name", "我"))
    overview = dict(store["overview"])
    people = list(overview)

    ids = store.get("identities", {}).get("conversation", {}).get("keys", {})
    by_key = {key: identity for identity, key in ids.items()}
    history_keys = set(store.get("by_conversation", {}))

    def unused_key(name: str, identity: str) -> str:
        # Hidden summary histories still own their selection keys. A new
        # same-name contact must never acquire another identity's old page.
        def occupied(key: str) -> bool:
            return key in overview or (key in history_keys and by_key.get(key) != identity)
        key = name
        if occupied(key):
            key = f"{name} [{identity}]"
        while occupied(key):
            key += f" [{identity}]"
        return key

    known_ids = {by_key[key] for key in people if key in by_key}
    for contact in _load_contact_records(Path(csv_path or config.get("input_csv", "data/chat.csv"))):
        identity, name = contact["id"], contact["name"]
        if not name or identity in known_ids or identity in store.get("self_sender_ids", set()):
            continue
        if not identity and (name == local_sender or name in overview or name in history_keys):
            continue
        key = unused_key(ids.get(identity) or name, identity)
        people.append(key)
        overview[key] = {"time": "", "content": "", "count": 0}
        if identity:
            by_key[key] = identity
            known_ids.add(identity)
    state, avatars = _native_metadata(config, csv_path, store)
    known_ids = {by_key[key] for key in people if key in by_key}
    # Native sessions can have unread messages even before their body/history
    # has been captured. Keep their real ID and state without inventing messages.
    for identity, native in state.get("conversations", {}).items():
        if identity in known_ids or native.get("is_hidden") is True:
            continue
        name = str(ids.get(identity) or native.get("display_name") or identity)
        if name in people and not by_key.get(name) and not overview.get(name, {}).get("count"):
            people.remove(name)
            overview.pop(name, None)
        key = unused_key(name, identity)
        people.append(key)
        by_key[key] = identity
        known_ids.add(identity)
        overview[key] = {"time": _format_epoch(native.get("last_timestamp")), "content": "消息正文尚未同步", "count": 0}
    conversations = []
    for key in people:
        identity = by_key.get(key, "")
        native = state.get("conversations", {}).get(identity, {})
        if native and not overview.get(key, {}).get("count"):
            overview[key] = {"time": _format_epoch(native.get("last_timestamp")), "content": "消息正文尚未同步", "count": 0}
        conversations.append({
            "id": identity, "name": key, "key": key,
            "display_name": friendly_name(native.get("display_name"), identity=identity),
            "unread_count": native.get("unread_count") if native.get("unread_valid") else None,
            "is_pinned": native.get("is_pinned") if native.get("pinned_valid") else None,
            "pin_order": native.get("pin_order"),
            "wechat_state_available": bool(state.get("available") and (native.get("unread_valid") or native.get("pinned_valid"))),
            "avatar_url": _avatar_url(identity, avatars),
        })
    return {"people": people, "previews": overview, "local_sender": local_sender,
            "conversations": conversations, "wechat_state": _public_wechat_state(state, avatars)}


class WeChatReadRequest(BaseModel):
    conversation_id: str = Field(min_length=1, max_length=256)
    conversation: str = Field(min_length=1, max_length=512)
    scope: str = Field(min_length=1, max_length=64)
    csv_path: str | None = None
    source_format: str | None = None


@app.post("/api/wechat/read-target")
def api_wechat_read_target(request: WeChatReadRequest) -> dict[str, Any]:
    return {"available": False, "message": "查看本机历史不会改变微信已读状态。"}
@app.get("/api/messages")
def api_messages(
    person: str = Query(...),
    csv_path: str | None = None,
    limit: int = 80,
    before: str | None = None,
    source_format: str | None = None,
    anchor_id: str | None = None,
    anchor_sender: str | None = None,
) -> dict[str, Any]:
    config = _config()
    store = _message_store(
        config,
        csv_path,
        text_only=False,
        source_format=source_format or get_input_format(config),
    )
    limit = max(1, min(int(limit), 500))
    selected = store["by_conversation"].get(person, [])
    local_sender = str(config.get("local_sender_name", "我"))
    conversation_messages, page_keys = _conversation_page(store, person)
    page_end = len(conversation_messages)
    if anchor_id:
        matches = [i for i, item in enumerate(conversation_messages)
                   if item.message_id == anchor_id and (not anchor_sender or item.sender_id == anchor_sender)]
        if len(matches) != 1 or before:
            raise HTTPException(409, detail="未能定位这条原消息，请重新查看会话。")
        page_end = min(page_end, max(limit, matches[0] + min(limit, 15)))
    if before:
        try:
            page_end = page_keys.index(before)
        except ValueError as error:
            raise HTTPException(status_code=409, detail="消息分页游标已失效，请刷新当前会话") from error
    page_start = max(0, page_end - limit)
    page_messages = conversation_messages[page_start:page_end]
    state, avatars = _native_metadata(config, csv_path, store)
    return {
        "person": person,
        "total": len(conversation_messages),
        "has_more": page_start > 0,
        "has_newer": page_end < len(conversation_messages),
        "next_cursor": page_keys[page_start] if page_start > 0 else None,
        "messages": [
            {
                **_public_message_dict(message, config),
                "sender": _display_sender(message, selected, local_sender),
                "is_mine": _message_is_self(message, local_sender),
                "sender_avatar_url": _avatar_url(
                    message.sender_id or (state.get("account_id", "") if _message_is_self(message, local_sender) else ""), avatars),
                "is_partial": _is_session_summary(message),
                "page_key": page_keys[page_start + index],
            }
            for index, message in enumerate(page_messages)
        ],
    }


@app.get("/api/avatar")
def api_avatar(request: Request, identity: str = Query(..., min_length=1, max_length=256),
               scope: str = Query(..., min_length=1, max_length=64)) -> Response:
    return Response(status_code=404, headers={"Cache-Control": "no-store"})
@app.get("/api/media")
def api_media(path: str = Query(...)) -> FileResponse:
    config = _config()
    resolved = _resolve_media_path(config, path)
    if resolved is None:
        raise HTTPException(status_code=404, detail="媒体文件不存在或不在允许读取的目录中")
    media_type, _ = mimetypes.guess_type(resolved.name)
    return FileResponse(resolved, media_type=media_type or "application/octet-stream")


@app.get("/api/media/resolve")
def api_resolve_media(
    message_id: str = Query(...),
    media_type: str = Query(...),
    occurred_at: str = "",
) -> FileResponse:
    raise HTTPException(status_code=404, detail="本机未导入这条消息的附件。")
@app.get("/api/conversation-members")
def api_conversation_members(
    person: str = Query(...),
    csv_path: str | None = None,
    source_format: str | None = None,
) -> dict[str, Any]:
    config = _config()
    store = _message_store(
        config,
        csv_path,
        text_only=False,
        source_format=source_format or get_input_format(config),
    )
    local_sender = str(config.get("local_sender_name", "我"))
    members = sorted({message.sender for message in _conversation_person_messages(
        store["by_conversation"].get(person, []), local_sender
    ) if message.sender and not _is_local_sender(message.sender, local_sender)})
    return {"person": person, "members": members}


@app.post("/api/resolve-analysis-target")
def api_resolve_analysis_target(request: AnalysisTargetRequest) -> dict[str, Any]:
    config = _config()
    store = _message_store(
        config,
        request.csv_path,
        text_only=False,
        source_format=request.source_format or get_input_format(config),
    )
    return _resolve_analysis_target(
        request.text,
        store["messages"],
        str(config.get("local_sender_name", "我")),
    )


@app.get("/api/my-persona")
def api_get_my_persona(csv_path: str | None = None, source_format: str | None = None) -> dict[str, Any]:
    config = _config()
    path = get_output_dir(config) / "my_persona.json"
    persona = load_json_if_exists(path)
    source = (persona or {}).get("_source")
    saved = source.get("binding") if isinstance(source, dict) else None
    valid = False
    if isinstance(saved, dict) and saved.get("verified"):
        request = MyPersonaRequest(csv_path=csv_path, source_format=source_format)
        try:
            store = _message_store(config, csv_path, text_only=False, source_format=source_format or get_input_format(config))
            valid = _binding_matches(saved, _own_report_binding(config, request, store))
        except (OSError, ValueError, HTTPException):
            valid = False
    return {
        "exists": bool(persona) and valid,
        "persona": persona if valid else None,
        "legacy_exists": bool(persona) and not valid,
        "binding_state": "matched" if valid else "unverified_or_mismatched",
        "message": "" if valid or not persona else "历史画像未验证为当前来源和本人，已保留但不会自动使用。",
        "json_path": str(path),
    }


@app.get("/api/personas")
def api_personas() -> dict[str, Any]:
    config = _config()
    output_dir = get_output_dir(config)
    items: list[dict[str, Any]] = []
    for path in output_dir.glob("*_persona.json"):
        persona = load_json_if_exists(path)
        if not persona:
            continue
        is_mine = path.name == "my_persona.json"
        source = persona.get("_source") if isinstance(persona.get("_source"), dict) else {}
        if not source:
            source = {
                "kind": "my_persona" if is_mine else "conversation_persona",
                "person": "" if is_mine else str(persona.get("person") or path.stem.removesuffix("_persona")),
                "analysis_scope": "conversation",
                "group_member": "",
            }
        source = {**source, "binding_state": _binding_state(source.get("binding"))}
        items.append(
            {
                "id": path.name,
                "display_name": "我的人格画像" if is_mine else str(persona.get("person") or path.stem),
                "is_mine": is_mine,
                "updated_at": _format_epoch(path.stat().st_mtime),
                "sample_size": persona.get("sample_size"),
                "source_message_count": persona.get("source_message_count"),
                "overview": str(persona.get("overview") or ""),
                "source": source,
                "persona": persona,
            }
        )
    items.sort(key=lambda item: str(item.get("updated_at") or ""), reverse=True)
    return {"personas": items, "count": len(items)}


@app.get("/api/dictionaries")
def api_dictionaries() -> dict[str, Any]:
    config = _config()
    output_dir = get_output_dir(config)
    items: list[dict[str, Any]] = []
    for path in output_dir.glob("*_dictionary.json"):
        dictionary = load_json_if_exists(path)
        if not dictionary:
            continue
        is_mine = path.name == "my_dictionary.json"
        person = str(dictionary.get("person") or path.stem.removesuffix("_dictionary"))
        source = dictionary.get("_source") if isinstance(dictionary.get("_source"), dict) else {}
        if not source:
            source = {
                "kind": "my_dictionary" if is_mine else "conversation_dictionary",
                "person": "" if is_mine else person,
                "analysis_scope": "conversation",
                "group_member": "",
            }
        source = {**source, "binding_state": _binding_state(source.get("binding"))}
        items.append(
            {
                "id": path.name,
                "display_name": "我的表达词典" if is_mine else person,
                "is_mine": is_mine,
                "updated_at": _format_epoch(path.stat().st_mtime),
                "source": source,
                "dictionary": dictionary,
            }
        )
    items.sort(key=lambda item: str(item.get("updated_at") or ""), reverse=True)
    return {"dictionaries": items, "count": len(items)}


@app.get("/api/retained-assets")
def api_retained_assets(
    kind: str | None = None,
    conversation: str | None = None,
    limit: int = 300,
) -> dict[str, Any]:
    normalized_kind = str(kind or "all").strip().casefold()
    if normalized_kind not in {"all", "withdrawn", "voice", "image", "video"}:
        raise HTTPException(status_code=400, detail="未知的留存类型")
    limit = max(1, min(int(limit), 1000))
    items = _retained_asset_items(_config())
    if normalized_kind != "all":
        if normalized_kind == "withdrawn":
            items = [item for item in items if item.get("withdrawn")]
        else:
            items = [item for item in items if item.get("kind") == normalized_kind]
    conversation_stats: dict[str, dict[str, Any]] = {}
    for item in items:
        name = str(item.get("conversation") or "待识别会话")
        stats = conversation_stats.setdefault(name, {"name": name, "count": 0, "latest_at": ""})
        stats["count"] += 1
        stats["latest_at"] = max(str(stats["latest_at"]), _retained_item_time(item))
    selected_conversation = str(conversation or "").strip()
    if selected_conversation:
        items = [
            item for item in items
            if str(item.get("conversation") or "待识别会话") == selected_conversation
        ]
    items.sort(key=_retained_item_time, reverse=True)
    counts = Counter(str(item.get("kind") or "unknown") for item in items)
    return {
        "items": items[:limit],
        "total": len(items),
        "counts": dict(counts),
        "conversations": sorted(
            conversation_stats.values(),
            key=lambda item: str(item.get("latest_at") or ""),
            reverse=True,
        ),
        "selected_conversation": selected_conversation,
        "playable": sum(1 for item in items if item.get("media_url")),
        "pending": sum(1 for item in items if item.get("state") == "encrypted"),
    }


@app.get("/api/persona-jobs")
def api_persona_jobs() -> dict[str, Any]:
    with _PERSONA_JOB_LOCK:
        jobs = [_public_persona_job(job) for job in _PERSONA_JOBS.values()]
    jobs.sort(key=lambda item: str(item.get("created_at") or ""), reverse=True)
    return {"jobs": jobs[:30]}


@app.get("/api/persona-jobs/{job_id}")
def api_persona_job(job_id: str) -> dict[str, Any]:
    with _PERSONA_JOB_LOCK:
        job = _PERSONA_JOBS.get(job_id)
        if not job:
            raise HTTPException(status_code=404, detail="找不到该人格画像分析任务")
        return _public_persona_job(job)


@app.post("/api/persona-jobs", status_code=202)
def api_start_persona_job(request: PersonRequest) -> dict[str, Any]:
    if not request.person.strip():
        raise HTTPException(status_code=400, detail="请选择要分析的联系人")
    request_data = request.model_dump() if hasattr(request, "model_dump") else request.dict()
    job_key = _persona_job_key(request_data)
    now = datetime.now().astimezone().isoformat(timespec="seconds")
    with _PERSONA_JOB_LOCK:
        for existing in _PERSONA_JOBS.values():
            if existing.get("key") == job_key and existing.get("status") in {"queued", "running"}:
                return _public_persona_job(existing)
        job_id = uuid.uuid4().hex
        job = {
            "id": job_id,
            "key": job_key,
            "status": "queued",
            "progress": 0,
            "stage": "等待后台分析",
            "person": request.person,
            "group_member": request.group_member or "",
            "created_at": now,
            "updated_at": now,
            "result_persona_id": "",
            "error": "",
        }
        _PERSONA_JOBS[job_id] = job
    _PERSONA_JOB_EXECUTOR.submit(_run_persona_job, job_id, request_data)
    return _public_persona_job(job)


@app.get("/api/dictionary-jobs")
def api_dictionary_jobs() -> dict[str, Any]:
    with _DICTIONARY_JOB_LOCK:
        jobs = [_public_analysis_job(job) for job in _DICTIONARY_JOBS.values()]
    jobs.sort(key=lambda item: str(item.get("created_at") or ""), reverse=True)
    return {"jobs": jobs[:30]}


@app.get("/api/dictionary-jobs/{job_id}")
def api_dictionary_job(job_id: str) -> dict[str, Any]:
    with _DICTIONARY_JOB_LOCK:
        job = _DICTIONARY_JOBS.get(job_id)
        if not job:
            raise HTTPException(status_code=404, detail="找不到该表达词典生成任务")
        return _public_analysis_job(job)


@app.post("/api/dictionary-jobs", status_code=202)
def api_start_dictionary_job(request: PersonRequest) -> dict[str, Any]:
    if not request.person.strip():
        raise HTTPException(status_code=400, detail="请选择要分析的联系人")
    request_data = request.model_dump() if hasattr(request, "model_dump") else request.dict()
    job_key = _analysis_job_key(request_data)
    now = datetime.now().astimezone().isoformat(timespec="seconds")
    with _DICTIONARY_JOB_LOCK:
        for existing in _DICTIONARY_JOBS.values():
            if existing.get("key") == job_key and existing.get("status") in {"queued", "running"}:
                return _public_analysis_job(existing)
        job_id = uuid.uuid4().hex
        job = {
            "id": job_id,
            "key": job_key,
            "status": "queued",
            "progress": 0,
            "stage": "等待后台分析",
            "person": request.person,
            "group_member": request.group_member or "",
            "created_at": now,
            "updated_at": now,
            "result_dictionary_id": "",
            "error": "",
        }
        _DICTIONARY_JOBS[job_id] = job
    _DICTIONARY_JOB_EXECUTOR.submit(_run_dictionary_job, job_id, request_data)
    return _public_analysis_job(job)


@app.post("/api/my-dictionary-jobs", status_code=202)
def api_start_my_dictionary_job(request: MyPersonaRequest) -> dict[str, Any]:
    request_data = request.model_dump() if hasattr(request, "model_dump") else request.dict()
    request_data["kind"] = "my_dictionary"
    job_key = _analysis_job_key(request_data)
    now = datetime.now().astimezone().isoformat(timespec="seconds")
    with _DICTIONARY_JOB_LOCK:
        for existing in _DICTIONARY_JOBS.values():
            if existing.get("key") == job_key and existing.get("status") in {"queued", "running"}:
                return _public_analysis_job(existing)
        job_id = uuid.uuid4().hex
        job = {
            "id": job_id,
            "key": job_key,
            "status": "queued",
            "progress": 0,
            "stage": "等待后台分析",
            "person": "我的表达词典",
            "group_member": "",
            "created_at": now,
            "updated_at": now,
            "result_dictionary_id": "",
            "error": "",
        }
        _DICTIONARY_JOBS[job_id] = job
    _DICTIONARY_JOB_EXECUTOR.submit(_run_my_dictionary_job, job_id, request_data)
    return _public_analysis_job(job)


@app.post("/api/my-persona")
def api_generate_my_persona(request: MyPersonaRequest) -> dict[str, Any]:
    try:
        config = _config()
        local_sender = str(config.get("local_sender_name", "我"))
        store = _message_store(
            config,
            request.csv_path,
            text_only=False,
            source_format=request.source_format or get_input_format(config),
        )
        own_messages = [
            message
            for message in store["messages"]
            if _message_is_self(message, local_sender)
        ]
        if not own_messages:
            raise HTTPException(status_code=404, detail="没有找到你的可分析文本消息")

        own_messages, media_evidence = _enrich_for_analysis(config, own_messages, max_media=20)
        records, coverage = _build_my_persona_records(own_messages, store, local_sender)
        persona_config = config.get("my_persona", {})
        if not isinstance(persona_config, dict):
            persona_config = {}
        chunk_size = max(100, int(persona_config.get("chunk_size", 800)))
        workers = max(1, min(int(persona_config.get("workers", 3)), 4))
        model = provider_model(config, provider=request.provider, deep=request.deep)
        client = create_ai_client(config, provider=request.provider, model=model)
        persona, chunk_summaries = analyze_stratified_persona(
            records,
            person=f"{local_sender}（我）",
            client=client,
            model=model,
            coverage=coverage,
            chunk_size=chunk_size,
            workers=workers,
            client_factory=lambda: create_ai_client(
                config, provider=request.provider, model=model
            ),
        )
        persona["_media_evidence"] = media_evidence
        persona["source_message_count"] = len(own_messages)
        persona["analysis_mode"] = "full_stratified_hierarchical"
        persona["analysis_dimensions"] = ["时间段", "联系人", "私聊/群聊", "工作/生活场景"]
        persona["sample_strategy"] = "全部本人文本消息按四维标签分层分析；未抽样"
        persona["coverage"] = coverage
        persona["_source"] = {
            "kind": "my_persona",
            "analysis_mode": "full_stratified_hierarchical",
            "binding": _report_binding(config, request, own_messages, scope="self"),
        }

        output_dir = get_output_dir(config)
        json_path = output_dir / "my_persona.json"
        md_path = output_dir / "my_persona.md"
        strata_path = output_dir / "my_persona_strata.json"
        save_report(json.dumps(persona, ensure_ascii=False, indent=2), json_path)
        save_report(render_persona_markdown(persona), md_path)
        save_report(
            json.dumps(
                {
                    "person": persona.get("person"),
                    "analysis_mode": persona["analysis_mode"],
                    "coverage": coverage,
                    "chunk_count": len(chunk_summaries),
                    "chunk_summaries": chunk_summaries,
                },
                ensure_ascii=False,
                indent=2,
            ),
            strata_path,
        )
        return {
            "exists": True,
            "persona": persona,
            "json_path": str(json_path),
            "markdown_path": str(md_path),
            "strata_path": str(strata_path),
        }
    except HTTPException:
        raise
    except Exception as error:
        raise _bad_request(error, "生成我的人格画像失败") from error


@app.post("/api/analyze")
def api_analyze(request: PersonRequest) -> dict[str, Any]:
    try:
        config = _config()
        return _generate_persona_report(config, request)
    except HTTPException:
        raise
    except Exception as error:
        raise _bad_request(error, "分析当前用户失败") from error


@app.post("/api/dictionary")
def api_dictionary(request: PersonRequest) -> dict[str, Any]:
    try:
        return _generate_dictionary_report(_config(), request)
    except HTTPException:
        raise
    except Exception as error:
        raise _bad_request(error, "生成表达词典失败") from error


@app.post("/api/translate")
def api_translate(request: TranslateRequest) -> dict[str, Any]:
    try:
        config = _config()
        output_dir = get_output_dir(config)
        model = provider_model(config, provider=request.provider, deep=request.deep)
        client = create_ai_client(config, provider=request.provider, model=model, purpose="reply")
        source_format = request.source_format or get_input_format(config)
        store = _message_store(
            config,
            request.csv_path,
            remote_sender_name=request.person,
            text_only=False,
            source_format=source_format,
        )
        local_sender = str(config.get("local_sender_name", "我"))
        conversation_messages = _conversation_person_messages(
            store["by_conversation"].get(request.person, []), local_sender
        )
        my_reply_samples = _targeted_reply_samples(
            conversation_messages,
            local_sender,
            request.group_member,
            limit=80,
        )
        chat_target = _safe_report_name(_chat_target_name(request))
        recipient_binding = _recipient_report_binding(config, request, store)
        own_binding = _own_report_binding(config, request, store)
        other_persona = _load_bound_report(output_dir / f"{chat_target}_persona.json", recipient_binding)
        other_dictionary = _load_bound_report(output_dir / f"{chat_target}_dictionary.json", recipient_binding)
        remote_senders = {
            message.sender for message in conversation_messages
            if message.sender and not _message_is_self(message, local_sender)
        }
        if len(remote_senders) > 1 and not request.group_member:
            other_persona = {}
            other_dictionary = {}
        my_persona = _load_bound_report(output_dir / "my_persona.json", own_binding)
        my_dictionary = _load_bound_report(output_dir / "my_dictionary.json", own_binding)
        accepted_reply_samples = _accepted_reply_feedback(
            output_dir,
            request.person,
            request.group_member,
            limit=20,
            binding=recipient_binding,
        )
        recent, media_evidence = _reply_media_context(config, conversation_messages, request.message_ids)
        result = translate_message(
            request.text,
            person=request.group_member or request.person,
            client=client,
            model=model,
            persona=other_persona,
            slang_dictionary=other_dictionary,
            my_persona=my_persona,
            my_slang_dictionary=my_dictionary,
            my_reply_samples=my_reply_samples,
            accepted_reply_samples=accepted_reply_samples,
            recent_messages=recent,
        )
        result["media_evidence"] = media_evidence
        result["matched_role"] = {
            "conversation": request.person,
            "speaker": request.group_member or request.person,
        }
        result["style_context"] = {
            "my_persona": bool(my_persona),
            "my_dictionary": bool(my_dictionary),
            "my_reply_samples": len(my_reply_samples),
            "accepted_reply_samples": len(accepted_reply_samples),
            "recipient_persona": bool(other_persona),
            "recipient_dictionary": bool(other_dictionary),
        }
        return result
    except HTTPException:
        raise
    except Exception as error:
        raise _bad_request(error, "语言含义分析失败") from error


@app.post("/api/chat")
def api_chat(request: ChatRequest) -> dict[str, Any]:
    try:
        config = _config()
        output_dir = get_output_dir(config)
        model = provider_model(config, provider=request.provider, deep=request.deep)
        client = create_ai_client(config, provider=request.provider, model=model, purpose="reply")
        source_format = request.source_format or get_input_format(config)
        store = _message_store(
            config,
            request.csv_path,
            remote_sender_name=request.person,
            text_only=False,
            source_format=source_format,
        )
        conversation_messages = _conversation_person_messages(
            store["by_conversation"].get(request.person, []),
            str(config.get("local_sender_name", "我")),
        )
        recent, media_evidence = _reply_media_context(config, conversation_messages, request.message_ids)
        local_sender = str(config.get("local_sender_name", "我"))
        my_reply_samples = _targeted_reply_samples(
            conversation_messages,
            local_sender,
            request.group_member,
            limit=80,
        )
        own_binding = _own_report_binding(config, request, store)
        recipient_binding = _recipient_report_binding(config, request, store)
        my_persona = _load_bound_report(output_dir / "my_persona.json", own_binding)
        my_dictionary = _load_bound_report(output_dir / "my_dictionary.json", own_binding)
        chat_target = _safe_report_name(_chat_target_name(request))
        remote_senders = {
            message.sender
            for message in conversation_messages
            if message.sender and not _message_is_self(message, local_sender)
        }
        other_persona = _load_bound_report(output_dir / f"{chat_target}_persona.json", recipient_binding)
        other_dictionary = _load_bound_report(output_dir / f"{chat_target}_dictionary.json", recipient_binding)
        if len(remote_senders) > 1 and not request.group_member:
            other_persona = {}
            other_dictionary = {}
        path = Path(request.csv_path or config.get("input_csv", "data/chat.csv"))
        source_key = _memory_source_key(
            path,
            config=config,
            remote_sender_name=request.person,
            source_format=source_format,
            text_only=False,
        )
        retrieved = _retrieve_memory_context(
            config,
            path=path,
            messages=store["messages"],
            query=request.message,
            conversation=request.person,
            source_key=source_key,
        )

        result = simulate_chat_reply(
            person=request.group_member or request.person,
            user_message=request.message,
            client=client,
            model=model,
            my_persona=my_persona,
            my_slang_dictionary=my_dictionary,
            my_reply_samples=my_reply_samples,
            persona=other_persona,
            slang_dictionary=other_dictionary,
            recent_messages=recent,
            retrieved_messages=retrieved,
        )
        result["media_evidence"] = media_evidence
        result["style_context"] = {
            "conversation": request.person,
            "recipient": request.group_member or request.person,
            "my_persona": bool(my_persona),
            "my_dictionary": bool(my_dictionary),
            "my_reply_samples": len(my_reply_samples),
            "recipient_persona": bool(other_persona),
            "recipient_dictionary": bool(other_dictionary),
        }
        return result
    except HTTPException:
        raise
    except Exception as error:
        raise _bad_request(error, "生成回复建议失败") from error


@app.post("/api/search")
def api_search(request: SearchRequest) -> dict[str, Any]:
    """Search historical messages through the configured memory backend."""

    try:
        config = _config()
        memory_config = get_memory_config(config)
        if not memory_config["enabled"]:
            return {
                "query": request.query,
                "person": request.person,
                "messages": [],
                "scores": [],
                "stats": {"message_count": 0, "first_time": "", "last_time": ""},
                "enabled": False,
            }
        path = Path(request.csv_path or config.get("input_csv", "data/chat.csv"))
        source_format = request.source_format or get_input_format(config)
        store = _message_store(
            config,
            request.csv_path,
            remote_sender_name=request.person,
            text_only=False,
            source_format=source_format,
        )
        memory = _memory_store(config)
        source_key = _memory_source_key(
            path,
            config=config,
            remote_sender_name=request.person,
            source_format=source_format,
            text_only=False,
        )
        memory.sync(source_key, store["messages"], fingerprint=_source_fingerprint(path))
        hits = memory.search_hits(
            request.query,
            source_key=source_key,
            conversation=request.person,
            limit=request.limit,
            window=memory_config["window"],
        )
        return {
            "query": request.query,
            "person": request.person,
            "messages": [message_to_dict(hit.message) for hit in hits],
            "scores": [hit.score for hit in hits],
            "stats": memory.stats(source_key=source_key),
            "enabled": True,
        }
    except HTTPException:
        raise
    except Exception as error:
        raise _bad_request(error, "搜索聊天记录失败") from error


def _format_epoch(value: float | int | None) -> str:
    if not value:
        return ""
    try:
        return datetime.fromtimestamp(float(value)).strftime("%Y-%m-%d %H:%M")
    except (TypeError, ValueError, OSError):
        return ""


def _empty_source_status() -> dict[str, Any]:
    return {
        "available": False,
        "latest_mtime_ns": 0,
        "latest_at": "",
        "message_latest_mtime_ns": 0,
        "message_latest_at": "",
    }


def _read_export_metadata(csv_path: Path) -> dict[str, Any]:
    metadata_path = csv_path.with_suffix(".meta.json")
    if not metadata_path.exists():
        return {}
    try:
        value = json.loads(metadata_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}
    return value if isinstance(value, dict) else {}


def _base_config() -> dict[str, Any]:
    global _CONFIG_CACHE
    try:
        stat = Path("config.yaml").stat()
        signature = (Path.cwd(), stat.st_mtime_ns, stat.st_size)
        with _MESSAGE_CACHE_LOCK:
            if _CONFIG_CACHE is None or _CONFIG_CACHE[0] != signature:
                _CONFIG_CACHE = (signature, load_config())
            return deepcopy(_CONFIG_CACHE[1])
    except Exception as error:
        raise HTTPException(status_code=400, detail=str(error)) from error


def _config() -> dict[str, Any]:
    return AiServiceStore(Path.cwd()).overlay(_base_config())


def _followup_context():
    config = _base_config()
    path = Path(config.get("input_csv", "data/chat.csv")).resolve()
    kind = get_input_format(config)
    local_name = str(config.get("local_sender_name", "我"))
    binding = _report_source_key(path, source_format=kind, local_sender_name=local_name)
    store = _message_store(config, str(path), text_only=False, source_format=kind)
    owners = store.get("self_sender_ids", set())
    if len(owners) > 1:
        raise HTTPException(409, "消息中有多个本机账号，已暂停判断待回。")
    owner = next(iter(owners), "")
    aliases, groups = (), {}
    return store, reminder_digest(binding, owner), local_name, aliases, groups


_INBOX = Inbox(_followup_context)
app.include_router(create_followup_router(_INBOX, lambda: _config(),
                   lambda kind: _MESSAGE_STREAM.publish_state_change(kind), _MESSAGE_CACHE_LOCK))


def _bad_request(error: Exception, title: str) -> HTTPException:
    logger.exception("%s: %s", title, error)
    return HTTPException(status_code=400, detail=f"{title}：{error}")


def _load_all_messages(
    config: dict[str, Any],
    csv_path: str | None = None,
    *,
    remote_sender_name: str | None = None,
    text_only: bool = True,
    source_format: str | None = None,
):
    try:
        return _message_store(
            config,
            csv_path,
            remote_sender_name=remote_sender_name,
            text_only=text_only,
            source_format=source_format or get_input_format(config),
        )["messages"]
    except Exception as error:
        raise HTTPException(status_code=400, detail=str(error)) from error


def _message_store(
    config: dict[str, Any],
    csv_path: str | None = None,
    *,
    remote_sender_name: str | None = None,
    text_only: bool = True,
    source_format: str | None = None,
) -> dict[str, Any]:
    path = Path(csv_path or config.get("input_csv", "data/chat.csv"))
    stat = path.stat()
    configured_input = Path(config.get("input_csv", "data/chat.csv"))
    mtime = stat.st_mtime_ns
    local_sender_name = str(config.get("local_sender_name", "我"))
    format_key = str(source_format or "").strip().lower()
    remote_sender_variant = _remote_sender_variant(path, remote_sender_name, format_key)
    archive = _HISTORY if _HISTORY and path.resolve() == configured_input.resolve() else None
    library = archive.library() if archive else None
    history_key = (library.scope if library else "pending") if archive else ""
    suffix = (history_key,) if archive else ()
    key = (str(path.resolve()), text_only, format_key, remote_sender_variant, local_sender_name) + suffix
    with _MESSAGE_CACHE_LOCK:
        cached = _MESSAGE_CACHE.get(key)
        if cached and cached[0] == mtime:
            return _retained_store(config, cached[1])

        base_entry = _BASE_MESSAGE_CACHE.get(key)
        if base_entry and base_entry[0] == mtime and base_entry[1] == stat.st_size:
            base_store = base_entry[2]
        else:
            all_key = (str(path.resolve()), False, format_key, remote_sender_variant, local_sender_name) + suffix
            all_entry = _BASE_MESSAGE_CACHE.get(all_key) if text_only else None
            if all_entry and all_entry[0] == mtime and all_entry[1] == stat.st_size:
                text_messages = [
                    message
                    for message in all_entry[2].get("raw_messages", all_entry[2]["messages"])
                    if str(getattr(message, "type", "")).strip().lower() in TEXT_TYPE_VALUES
                ]
                persisted_live = [
                    message for message in text_messages if _is_persisted_live_message(message)
                ]
                base_store = _build_message_store(
                    text_messages,
                    exclude=local_sender_name,
                    live_messages=persisted_live,
                )
            else:
                messages = [] if archive and (not library or archive.is_file_library()) else load_messages(
                    path,
                    local_sender_name=local_sender_name,
                    remote_sender_name=remote_sender_variant,
                    text_only=text_only,
                    source_format=source_format,
                )
                if retention_enabled(config):
                    messages = RetentionPolicy().filter_messages(messages)
                if archive:
                    messages = archive.recent(library, messages, text_only=text_only)
                messages = _apply_sender_aliases(
                    messages,
                    aliases=_sender_aliases(config, path),
                    local_sender_name=local_sender_name,
                )
                persisted_live = [message for message in messages if _is_persisted_live_message(message)]
                base_store = _build_message_store(
                    messages,
                    exclude=local_sender_name,
                    live_messages=persisted_live,
                )
                base_store = _retained_store(config, base_store)
            _BASE_MESSAGE_CACHE[key] = (mtime, stat.st_size, base_store)

        base_store = _retained_store(config, base_store)

        _MESSAGE_CACHE[key] = (mtime, base_store)
        return base_store


def _retained_store(config: dict, store: dict) -> dict:
    if not retention_enabled(config):
        return store
    now = time.time()
    if store.get("_retention_next_expiry", 0) > now:
        return store
    policy = RetentionPolicy()
    raw = store.get("raw_messages", store.get("messages", []))
    messages = policy.filter_messages(raw)
    if len(messages) != len(raw):
        revision = store.get("revision", 0) + 1
        store.clear()
        store.update(_build_message_store(messages, exclude=str(config.get("local_sender_name", "我")),
            live_messages=[item for item in messages if _is_persisted_live_message(item)]))
        store["revision"] = revision
    expiries = [utc_datetime(item.time).timestamp() + 7 * 86400 for item in messages if utc_datetime(item.time)]
    store["_retention_next_expiry"] = min(expiries, default=now + 60)
    return store


def _is_persisted_live_message(message: Any) -> bool:
    message_id = str(getattr(message, "message_id", "") or "").strip()
    return _is_session_summary(message) or message_id.startswith("live_")


def _memory_store(config: dict[str, Any]) -> MemoryStore:
    memory_config = get_memory_config(config)
    db_path = Path(memory_config["db_path"])
    if not db_path.is_absolute():
        db_path = Path.cwd() / db_path
    return MemoryStore(db_path)


def _retrieve_memory_context(
    config: dict[str, Any],
    *,
    path: Path,
    messages: list,
    query: str,
    conversation: str | None,
    source_key: str | None = None,
) -> list:
    """Synchronize and recall relevant history, degrading to recent history."""

    memory_config = get_memory_config(config)
    if not memory_config["enabled"]:
        return []
    try:
        memory = _memory_store(config)
        resolved_source_key = source_key or _memory_source_key(path, config=config, text_only=False)
        memory.sync(resolved_source_key, messages, fingerprint=_source_fingerprint(path))
        return memory.search(
            query,
            source_key=resolved_source_key,
            conversation=conversation,
            limit=memory_config["top_k"],
            window=memory_config["window"],
        )
    except Exception as error:
        logger.warning("记忆检索不可用，将使用最近消息：%s", error)
        return []


def _source_fingerprint(path: Path) -> str:
    stat = path.stat()
    return f"{stat.st_mtime_ns}:{stat.st_size}"


def _memory_source_key(
    path: Path,
    *,
    config: dict[str, Any],
    remote_sender_name: str | None = None,
    source_format: str | None = None,
    text_only: bool = False,
) -> str:
    """Namespace memory rows by parser semantics as well as file path.

    A role-only JSON export can derive its fallback sender from the selected
    conversation.  Keeping that variant in the key prevents one person's
    normalized view from being reused for another person.
    """

    remote_sender_variant = _remote_sender_variant(path, remote_sender_name, source_format)
    payload = json.dumps(
        {
            "path": str(path.resolve()),
            "local_sender_name": str(config.get("local_sender_name", "我")),
            "remote_sender_name": remote_sender_variant,
            "source_format": str(source_format or "").strip().lower(),
            "text_only": bool(text_only),
        },
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    )
    digest = hashlib.sha256(payload.encode("utf-8")).hexdigest()[:20]
    return f"{path.resolve()}#{digest}"


def _remote_sender_variant(
    path: Path,
    remote_sender_name: str | None,
    source_format: str | None,
) -> str:
    if not remote_sender_name:
        return ""
    if source_requires_remote_sender(path, source_format=source_format):
        return remote_sender_name
    return ""


def _load_person_messages(config: dict[str, Any], request: PersonRequest) -> tuple[list, str]:
    store = _message_store(
        config,
        request.csv_path,
        remote_sender_name=request.person,
        text_only=False,
        source_format=request.source_format or get_input_format(config),
    )
    local_sender = str(config.get("local_sender_name", "我"))
    scope = (request.analysis_scope or "conversation").strip()

    if scope == "global_sender":
        messages = store["by_sender"].get(request.person, [])
        target_name = f"{request.person}_全局发言"
    elif scope == "group_member":
        member = (request.group_member or "").strip()
        if not member:
            raise HTTPException(status_code=400, detail="请选择要分析的群聊成员")
        messages = [message for message in _conversation_person_messages(
            store["by_conversation"].get(request.person, []), local_sender
        ) if message.sender == member]
        target_name = f"{request.person}_{member}"
    else:
        conversation_messages = _conversation_person_messages(
            store["by_conversation"].get(request.person, []), local_sender
        )
        remote_senders = {
            message.sender
            for message in conversation_messages
            if message.sender and not _message_is_self(message, local_sender)
        }
        if len(remote_senders) > 1 or any(_is_group_message(item) for item in conversation_messages):
            raise HTTPException(
                status_code=409,
                detail="当前是多人群聊，不能把群内所有人合并成人格画像；请在样本范围中选择具体群成员",
            )
        messages = [
            message for message in conversation_messages
            if not _message_is_self(message, local_sender)
        ]
        target_name = request.person

    if not messages:
        raise HTTPException(status_code=404, detail=f"没有找到“{target_name}”的可分析文本消息")
    return messages, _safe_report_name(target_name)


def _report_binding(config: dict[str, Any], request: Any, messages: list, *, scope: str) -> dict:
    key = _report_source_key(request.csv_path or config.get("input_csv", "data/chat.csv"),
        source_format=request.source_format or get_input_format(config),
        local_sender_name=str(config.get("local_sender_name", "我")))
    return _make_report_binding(key, messages, scope=scope)


def _recipient_report_binding(config: dict[str, Any], request: PersonRequest, store: dict) -> dict:
    local_sender = str(config.get("local_sender_name", "我"))
    member = str(request.group_member or "").strip()
    messages = [item for item in _conversation_person_messages(
        store["by_conversation"].get(request.person, []), local_sender)
        if not _message_is_self(item, local_sender) and (not member or item.sender == member)]
    return _report_binding(config, request, messages, scope="group_member" if member else "conversation")


def _own_report_binding(config: dict[str, Any], request: Any, store: dict) -> dict:
    local_sender = str(config.get("local_sender_name", "我"))
    messages = [item for item in store["messages"] if _message_is_self(item, local_sender)]
    return _report_binding(config, request, messages, scope="self")


def _load_bound_report(path: Path, binding: dict) -> dict:
    try:
        report = load_json_if_exists(path)
    except (OSError, ValueError):
        return {}
    if not isinstance(report, dict):
        return {}
    source = report.get("_source")
    saved = source.get("binding") if isinstance(source, dict) else None
    return report if _binding_matches(saved, binding) else {}


def _generate_persona_report(
    config: dict[str, Any],
    request: PersonRequest,
    progress_callback: Any = None,
) -> dict[str, Any]:
    person_messages, target_name = _load_person_messages(config, request)
    if progress_callback:
        progress_callback(2, "正在本机识别最近的图片、语音和视频")
    person_messages, media_evidence = _enrich_for_analysis(config, person_messages, max_media=20)
    analysis_config = get_analysis_config(config)
    model = provider_model(config, provider=request.provider, deep=request.deep)
    client = create_ai_client(config, provider=request.provider, model=model)
    persona = analyze_persona(
        person_messages,
        person=target_name,
        client=client,
        model=model,
        chunk_size=analysis_config["chunk_size"],
        max_messages=analysis_config["max_messages"],
        progress_callback=progress_callback,
        workers=max(1, min(int(config.get("analysis", {}).get("workers", 3)), 4)),
        client_factory=lambda: create_ai_client(config, provider=request.provider, model=model),
    )
    persona["_media_evidence"] = media_evidence
    persona["_source"] = {
        "kind": "conversation_persona",
        "person": request.person,
        "analysis_scope": request.analysis_scope,
        "group_member": request.group_member or "",
        "binding": _report_binding(config, request, person_messages, scope=request.analysis_scope or "conversation"),
    }
    output_dir = get_output_dir(config)
    json_path = output_dir / f"{target_name}_persona.json"
    md_path = output_dir / f"{target_name}_画像.md"
    save_report(json.dumps(persona, ensure_ascii=False, indent=2), json_path)
    save_report(render_persona_markdown(persona), md_path)
    if progress_callback:
        progress_callback(100, "人格画像已保存")
    return {"persona": persona, "json_path": str(json_path), "markdown_path": str(md_path)}


def _generate_dictionary_report(
    config: dict[str, Any],
    request: PersonRequest,
    progress_callback: Any = None,
) -> dict[str, Any]:
    if progress_callback:
        progress_callback(5, "正在读取聊天记录")
    person_messages, target_name = _load_person_messages(config, request)
    analysis_config = get_analysis_config(config)
    model = provider_model(config, provider=request.provider, deep=request.deep)
    client = create_ai_client(config, provider=request.provider, model=model)
    if progress_callback:
        progress_callback(20, "AI 正在提炼高频表达")
    try:
        dictionary = generate_slang_dictionary(
            person_messages,
            person=target_name,
            client=client,
            model=model,
            max_messages=analysis_config["max_messages"],
        )
    except ValueError as error:
        if "JSON" not in str(error).upper():
            raise
        logger.warning("表达词典模型返回格式异常，正在自动重试：%s", error)
        if progress_callback:
            progress_callback(55, "返回格式异常，正在自动校正")
        dictionary = generate_slang_dictionary(
            person_messages,
            person=target_name,
            client=client,
            model=model,
            max_messages=analysis_config["max_messages"],
        )
    dictionary["_source"] = {
        "kind": "conversation_dictionary",
        "person": request.person,
        "analysis_scope": request.analysis_scope,
        "group_member": request.group_member or "",
        "binding": _report_binding(config, request, person_messages, scope=request.analysis_scope or "conversation"),
    }
    if progress_callback:
        progress_callback(90, "正在保存表达词典")
    output_dir = get_output_dir(config)
    json_path = output_dir / f"{target_name}_dictionary.json"
    md_path = output_dir / f"{target_name}_词典.md"
    save_report(json.dumps(dictionary, ensure_ascii=False, indent=2), json_path)
    save_report(render_dictionary_markdown(dictionary), md_path)
    if progress_callback:
        progress_callback(100, "表达词典已保存")
    return {"dictionary": dictionary, "json_path": str(json_path), "markdown_path": str(md_path)}


def _generate_my_dictionary_report(
    config: dict[str, Any],
    request: MyPersonaRequest,
    progress_callback: Any = None,
) -> dict[str, Any]:
    if progress_callback:
        progress_callback(5, "正在读取我发出的消息")
    store = _message_store(
        config,
        request.csv_path,
        text_only=True,
        source_format=request.source_format or get_input_format(config),
    )
    local_sender = str(config.get("local_sender_name", "我"))
    own_messages = [
        message for message in store["messages"]
        if _message_is_self(message, local_sender)
    ]
    if not own_messages:
        raise HTTPException(status_code=404, detail="没有找到我发出的可分析文本消息")
    analysis_config = get_analysis_config(config)
    max_messages = analysis_config["max_messages"]
    selected = _sample_messages_across_timeline(
        own_messages, min(max_messages, len(own_messages))
    )
    model = provider_model(config, provider=request.provider, deep=request.deep)
    client = create_ai_client(config, provider=request.provider, model=model)
    if progress_callback:
        progress_callback(20, "AI 正在提炼我的常用表达")
    dictionary = generate_slang_dictionary(
        selected,
        person="我",
        client=client,
        model=model,
        max_messages=max_messages,
    )
    dictionary["source_message_count"] = len(own_messages)
    dictionary["_source"] = {"kind": "my_dictionary", "binding": _report_binding(config, request, own_messages, scope="self")}
    if progress_callback:
        progress_callback(90, "正在保存我的表达词典")
    output_dir = get_output_dir(config)
    json_path = output_dir / "my_dictionary.json"
    md_path = output_dir / "my_dictionary.md"
    save_report(json.dumps(dictionary, ensure_ascii=False, indent=2), json_path)
    save_report(render_dictionary_markdown(dictionary), md_path)
    if progress_callback:
        progress_callback(100, "我的表达词典已保存")
    return {"dictionary": dictionary, "json_path": str(json_path), "markdown_path": str(md_path)}


def _run_dictionary_job(job_id: str, request_data: dict[str, Any]) -> None:
    _update_dictionary_job(job_id, status="running", progress=2, stage="正在读取聊天记录")

    def report(progress: int, stage: str) -> None:
        _update_dictionary_job(job_id, progress=progress, stage=stage)

    try:
        result = _generate_dictionary_report(_config(), PersonRequest(**request_data), report)
        _update_dictionary_job(
            job_id,
            status="completed",
            progress=100,
            stage="表达词典已保存",
            result_dictionary_id=Path(result["json_path"]).name,
        )
    except HTTPException as error:
        _update_dictionary_job(
            job_id,
            status="failed",
            stage="生成失败",
            error=str(error.detail),
        )
    except Exception as error:
        logger.exception("后台表达词典生成失败：%s", error)
        _update_dictionary_job(
            job_id,
            status="failed",
            stage="生成失败",
            error=str(error),
        )


def _run_my_dictionary_job(job_id: str, request_data: dict[str, Any]) -> None:
    _update_dictionary_job(job_id, status="running", progress=2, stage="正在读取我发出的消息")

    def report(progress: int, stage: str) -> None:
        _update_dictionary_job(job_id, progress=progress, stage=stage)

    try:
        clean_data = {key: value for key, value in request_data.items() if key != "kind"}
        result = _generate_my_dictionary_report(_config(), MyPersonaRequest(**clean_data), report)
        _update_dictionary_job(
            job_id,
            status="completed",
            progress=100,
            stage="我的表达词典已保存",
            result_dictionary_id=Path(result["json_path"]).name,
        )
    except HTTPException as error:
        _update_dictionary_job(job_id, status="failed", stage="生成失败", error=str(error.detail))
    except Exception as error:
        logger.exception("后台生成我的表达词典失败：%s", error)
        _update_dictionary_job(job_id, status="failed", stage="生成失败", error=str(error))


def _run_persona_job(job_id: str, request_data: dict[str, Any]) -> None:
    _update_persona_job(job_id, status="running", progress=2, stage="正在读取聊天记录")

    def report(progress: int, stage: str) -> None:
        _update_persona_job(job_id, progress=progress, stage=stage)

    try:
        result = _generate_persona_report(_config(), PersonRequest(**request_data), report)
        result_id = Path(result["json_path"]).name
        _update_persona_job(
            job_id,
            status="completed",
            progress=100,
            stage="人格画像已保存",
            result_persona_id=result_id,
        )
    except HTTPException as error:
        _update_persona_job(
            job_id,
            status="failed",
            stage="分析失败",
            error=str(error.detail),
        )
    except Exception as error:
        logger.exception("后台人格画像分析失败：%s", error)
        _update_persona_job(
            job_id,
            status="failed",
            stage="分析失败",
            error=str(error),
        )


def _update_persona_job(job_id: str, **changes: Any) -> None:
    with _PERSONA_JOB_LOCK:
        job = _PERSONA_JOBS.get(job_id)
        if not job:
            return
        job.update(changes)
        job["updated_at"] = datetime.now().astimezone().isoformat(timespec="seconds")


def _public_persona_job(job: dict[str, Any]) -> dict[str, Any]:
    return _public_analysis_job(job)


def _update_dictionary_job(job_id: str, **changes: Any) -> None:
    with _DICTIONARY_JOB_LOCK:
        job = _DICTIONARY_JOBS.get(job_id)
        if not job:
            return
        job.update(changes)
        job["updated_at"] = datetime.now().astimezone().isoformat(timespec="seconds")


def _public_analysis_job(job: dict[str, Any]) -> dict[str, Any]:
    return {key: value for key, value in job.items() if key != "key"}


def _persona_job_key(request_data: dict[str, Any]) -> str:
    return _analysis_job_key(request_data)


def _analysis_job_key(request_data: dict[str, Any]) -> str:
    relevant = {
        key: request_data.get(key)
        for key in ("person", "csv_path", "deep", "provider", "analysis_scope", "group_member", "source_format")
    }
    return hashlib.sha256(
        json.dumps(relevant, ensure_ascii=False, sort_keys=True).encode("utf-8")
    ).hexdigest()


def _safe_report_name(name: str) -> str:
    return "".join("_" if char in '\\/:*?"<>|' else char for char in name).strip() or "目标用户"


def _is_local_sender(sender: str | None, local_sender_name: str) -> bool:
    normalized = str(sender or "").strip().casefold()
    aliases = {
        str(local_sender_name or "").strip().casefold(),
        "我",
        "me",
        "self",
    }
    aliases.discard("")
    return normalized in aliases


def _is_session_summary(message: Any) -> bool:
    return str(getattr(message, "type", "") or "").strip() in {
        "会话摘要", "session_summary",
    }


def _conversation_person_messages(messages: list, local_sender_name: str) -> list:
    """Remove synthetic session summaries and room-name system senders."""

    candidates = [
        message
        for message in messages
        if not _is_session_summary(message)
        and message.sender not in {"系统消息", "未知发送者", "未知群成员", "身份未确认"}
        and "[身份未确认]" not in message.sender
        and str(message.type).lower() not in SYSTEM_TYPE_VALUES
        and not (message.sender == message.conversation and _is_group_message(message))
    ]
    senders = {
        str(message.sender or "").strip()
        for message in candidates
        if message.sender and not _is_local_sender(message.sender, local_sender_name)
    }
    # In a group, the exporter sometimes writes the room name as sender for
    # system rows. It is not a person and must not become a persona member.
    if len(senders) > 1:
        candidates = [
            message
            for message in candidates
            if message.sender != message.conversation or message.sender == "系统消息"
        ]
    return candidates


def _conversation_display_messages(messages: list) -> list:
    """Keep every captured summary not yet covered by a real database row."""

    latest_real: dict[str, Any] = {}
    for message in messages:
        if _is_session_summary(message):
            continue
        conversation = str(message.conversation or message.sender or "").strip()
        previous = latest_real.get(conversation)
        if previous is None or message_time_sort_key(message.time) >= message_time_sort_key(previous.time):
            latest_real[conversation] = message

    preferred_summaries: dict[tuple[str, str, str], Any] = {}
    for message in messages:
        if not _is_session_summary(message):
            continue
        conversation = str(message.conversation or message.sender or "").strip()
        identity = (str(message.time or ""), str(message.content or ""), conversation)
        previous = preferred_summaries.get(identity)
        if previous is None or (
            _is_local_sender(message.sender, "我")
            and not _is_local_sender(previous.sender, "我")
        ):
            preferred_summaries[identity] = message

    result = []
    seen_summaries: set[tuple[str, str, str]] = set()
    for message in messages:
        if not _is_session_summary(message):
            result.append(message)
            continue
        conversation = str(message.conversation or message.sender or "").strip()
        identity = (str(message.time or ""), str(message.content or ""), conversation)
        if identity in seen_summaries:
            continue
        if preferred_summaries.get(identity) is not message:
            continue
        seen_summaries.add(identity)
        real = latest_real.get(conversation)
        if real is None or message_time_sort_key(message.time) > message_time_sort_key(real.time):
            result.append(message)
    return result


def _message_page_keys(messages: list) -> list[str]:
    """Build stable, opaque pagination keys without exposing message content."""

    occurrences: dict[str, int] = {}
    keys: list[str] = []
    for message in messages:
        source_id = str(getattr(message, "message_id", "") or "").strip()
        identity = source_id or "\x1f".join(
            str(value or "")
            for value in (
                message.time, message.sender, message.type,
                message.content, message.conversation,
            )
        )
        digest = hashlib.sha256(identity.encode("utf-8")).hexdigest()[:24]
        occurrence = occurrences.get(digest, 0)
        occurrences[digest] = occurrence + 1
        keys.append(f"{digest}.{occurrence}")
    return keys


def _conversation_page(store: dict, person: str) -> tuple[list, list[str]]:
    with _MESSAGE_CACHE_LOCK:
        cache = store.setdefault("page_cache", {})
        if person not in cache:
            messages = _conversation_display_messages(store["by_conversation"].get(person, []))
            cache[person] = (messages, _message_page_keys(messages))
        return cache[person]


def _assistant_context_from_store(store: dict, local_sender_name: str) -> dict:
    with _MESSAGE_CACHE_LOCK:
        if "assistant_cache" not in store:
            store["assistant_cache"] = _compute_assistant_context(store, local_sender_name)
        result = dict(store["assistant_cache"])
    if result.get("received_at"):
        key = message_time_sort_key(result["received_at"])
        age = max(0, datetime.now().timestamp() - key[1]) if key[0] == 1 else None
        result.update(age_seconds=round(age) if age is not None else None,
                      is_recent=age is not None and age <= 6 * 3600)
    return result


def _store_message_id(message: Any) -> str:
    source_id = str(getattr(message, "message_id", "") or "")
    conversation = getattr(message, "conversation_id", "") or message.conversation
    return f"{conversation}\x1f{source_id}" if source_id else ""


def _insert_ordered(messages: list, message: Any) -> None:
    key = message_time_sort_key(message.time)
    if not messages or key >= message_time_sort_key(messages[-1].time):
        messages.append(message)
    else:
        index = bisect_right(messages, key, key=lambda item: message_time_sort_key(item.time))
        messages.insert(index, message)


def _public_message_dict(message: Any, config: dict[str, Any]) -> dict[str, Any]:
    data = message_to_dict(message)
    media_path = str(getattr(message, "media_path", "") or "").strip()
    resolved = _resolve_media_path(config, media_path) if media_path else None
    if resolved is not None:
        data["media_url"] = f"/api/media?path={quote(media_path, safe='')}"
        data["media_available"] = True
    elif _is_media_message(message):
        data["media_available"] = False
        data["media_resolvable"] = False
    return data


def _session_summary_voice(message: Any) -> tuple[str, float] | None:
    """Recognize WeChat's session-index voice duration summaries such as 6\"."""

    if not _is_session_summary(message):
        return None
    match = re.fullmatch(r"\s*(\d+(?:\.\d+)?)\s*[\"”]\s*", str(getattr(message, "content", "") or ""))
    if match is None:
        return None
    message_id = str(getattr(message, "message_id", "") or "")
    username_match = re.match(r"^session_(.+)_[0-9a-f]{12}$", message_id)
    if username_match is None:
        return None
    return username_match.group(1), float(match.group(1))


def _is_media_message(message: Any) -> bool:
    value = str(getattr(message, "type", "") or "").strip().casefold()
    return value in {"image", "图片", "video", "视频", "voice", "语音", "audio"}


def _resolve_media_path(config: dict[str, Any], value: str | Path) -> Path | None:
    raw = str(value or "").strip()
    if not raw:
        return None
    candidate = Path(raw)
    roots = _media_roots(config)
    candidates = [candidate] if candidate.is_absolute() else [Path.cwd() / candidate, *[root / candidate for root in roots]]
    allowed_extensions = {
        ".jpg", ".jpeg", ".png", ".gif", ".webp", ".bmp", ".avif",
        ".mp4", ".webm", ".mov", ".m4v", ".mp3", ".wav", ".ogg",
        ".m4a", ".aac", ".flac",
    }
    for item in candidates:
        try:
            resolved = item.resolve(strict=True)
        except OSError:
            continue
        if not resolved.is_file() or resolved.suffix.casefold() not in allowed_extensions:
            continue
        if any(_is_relative_to(resolved, root) for root in roots):
            return resolved
    return None


def _retained_asset_items(config: dict[str, Any]) -> list[dict[str, Any]]:
    root = Path.cwd()
    captured_root = root / "output" / "captured_media"
    retracted_root = root / "output" / "retracted_voice_capture"
    items: list[dict[str, Any]] = []
    seen: set[str] = set()
    message_metadata, image_metadata = _retained_message_metadata(config)

    retracted_voice_stems = {
        path.stem for path in retracted_root.glob("*.wav") if path.is_file()
    }
    voice_paths = list((captured_root / "voice").glob("*.wav"))
    voice_paths.extend(retracted_root.glob("*.wav"))
    for path in voice_paths:
        try:
            resolved = path.resolve(strict=True)
            stat = resolved.stat()
        except OSError:
            continue
        key = f"voice:{resolved.stem}"
        if key in seen:
            continue
        seen.add(key)
        captured_at = _captured_filename_time(resolved.stem, stat.st_mtime)
        metadata = _match_retained_message(message_metadata, "voice", resolved.stem, captured_at)
        items.append(
            {
                "id": key,
                "kind": "voice",
                "title": "撤回语音" if resolved.stem in retracted_voice_stems else "留存语音",
                "captured_at": captured_at,
                "withdrawn": resolved.stem in retracted_voice_stems,
                "state": "ready",
                "size": stat.st_size,
                "filename": resolved.name,
                "conversation": metadata.get("conversation", "待识别会话"),
                "sender": metadata.get("sender", "待识别"),
                "message_time": metadata.get("time", captured_at),
                "text": metadata.get("transcript", ""),
                "media_url": f"/api/media?path={quote(str(resolved), safe='')}",
            }
        )

    manifest = captured_root / "images" / "manifest.jsonl"
    try:
        manifest_lines = manifest.read_text(encoding="utf-8").splitlines()
    except OSError:
        manifest_lines = []
    for line in manifest_lines[-3000:]:
        try:
            record = json.loads(line)
        except json.JSONDecodeError:
            continue
        source_relative = str(record.get("source_relative") or "").strip()
        if not source_relative:
            continue
        source_path = Path(source_relative)
        media_stem = source_path.stem.removesuffix("_t").removesuffix("_h")
        key = f"image:{source_path.parent}:{media_stem}"
        if key in seen:
            continue
        seen.add(key)
        decoded = _resolve_media_path(config, str(record.get("decoded_path") or ""))
        if decoded is None:
            decoded = _archived_decoded_image(captured_root, source_relative)
        encrypted = Path(str(record.get("encrypted_path") or ""))
        metadata = image_metadata.get(media_stem.casefold(), {})
        items.append(
            {
                "id": key,
                "kind": "image",
                "title": "留存图片" if decoded else "加密图片附件",
                "captured_at": str(record.get("captured_at") or ""),
                "withdrawn": False,
                "state": "ready" if decoded else "encrypted",
                "size": int(record.get("size") or 0),
                "filename": decoded.name if decoded else encrypted.name,
                "source_relative": str(record.get("source_relative") or ""),
                "conversation": metadata.get("conversation", "待识别会话"),
                "sender": metadata.get("sender", "待识别"),
                "message_time": metadata.get("time", str(record.get("captured_at") or "")),
                "message_id": metadata.get("message_id", ""),
                "media_url": (
                    f"/api/media?path={quote(str(decoded), safe='')}" if decoded else ""
                ),
            }
        )

    video_extensions = {".mp4", ".webm", ".mov", ".m4v"}
    video_roots = [captured_root / "video", root / "output" / "media_cache"]
    for video_root in video_roots:
        if not video_root.exists():
            continue
        for path in video_root.rglob("*"):
            if not path.is_file() or path.suffix.casefold() not in video_extensions:
                continue
            try:
                resolved = path.resolve(strict=True)
                stat = resolved.stat()
            except OSError:
                continue
            key = f"video:{resolved}"
            if key in seen:
                continue
            seen.add(key)
            captured_at = datetime.fromtimestamp(stat.st_mtime).astimezone().isoformat(timespec="seconds")
            media_stem = resolved.stem.removesuffix("_t").removesuffix("_h")
            metadata = image_metadata.get(media_stem.casefold()) or _match_retained_message(
                message_metadata, "video", resolved.stem, captured_at
            )
            items.append(
                {
                    "id": key,
                    "kind": "video",
                    "title": "留存视频",
                    "captured_at": captured_at,
                    "withdrawn": False,
                    "state": "ready",
                    "size": stat.st_size,
                    "filename": resolved.name,
                    "conversation": metadata.get("conversation", "待识别会话"),
                    "sender": metadata.get("sender", "待识别"),
                    "message_time": metadata.get("time", captured_at),
                    "media_url": f"/api/media?path={quote(str(resolved), safe='')}",
                }
            )

    live_path = Path(str(config.get("live_notifications_path", "data/live_notifications.jsonl")))
    try:
        live_lines = live_path.read_text(encoding="utf-8").splitlines()
    except OSError:
        live_lines = []
    for line in live_lines[-5000:]:
        try:
            event = json.loads(line)
        except json.JSONDecodeError:
            continue
        text = str(event.get("text") or "")
        if "撤回" not in text:
            continue
        event_id = str(event.get("id") or hashlib.sha256(line.encode("utf-8")).hexdigest()[:16])
        key = f"withdrawn:{event_id}"
        if key in seen:
            continue
        seen.add(key)
        items.append(
            {
                "id": key,
                "kind": "withdrawn",
                "title": "撤回事件",
                "captured_at": str(event.get("occurredAt") or ""),
                "withdrawn": True,
                "state": "event",
                "size": 0,
                "filename": "",
                "conversation": str(event.get("conversation") or ""),
                "sender": str(event.get("sender") or ""),
                "text": text,
                "media_url": "",
            }
        )
    return items


def _retained_message_metadata(
    config: dict[str, Any],
) -> tuple[dict[str, list[dict[str, str]]], dict[str, dict[str, str]]]:
    global _RETAINED_METADATA_CACHE
    input_path = Path(str(config.get("input_csv", "data/chat.csv")))
    if not input_path.is_absolute():
        input_path = Path.cwd() / input_path
    input_stat = input_path.stat() if input_path.exists() else None
    signature = (
        int(input_stat.st_mtime_ns if input_stat else 0),
        int(input_stat.st_size if input_stat else 0),
    )
    with _MESSAGE_CACHE_LOCK:
        if _RETAINED_METADATA_CACHE and _RETAINED_METADATA_CACHE[0] == signature:
            return _RETAINED_METADATA_CACHE[1]

    store = _message_store(
        config,
        None,
        text_only=False,
        source_format=get_input_format(config),
    )
    by_identity: dict[tuple[str, str], dict[str, str]] = {}
    by_kind: dict[str, list[dict[str, str]]] = {"voice": [], "image": [], "video": []}
    type_names = {
        "voice": {"voice", "audio", "语音"},
        "image": {"image", "图片"},
        "video": {"video", "视频"},
    }
    for message in store.get("messages", []):
        normalized_type = str(message.type or "").strip().casefold()
        kind = next((name for name, values in type_names.items() if normalized_type in values), "")
        if not kind:
            continue
        username, separator, source_id = str(message.message_id or "").partition(":")
        metadata = {
            "conversation": str(message.conversation or "待识别会话"),
            "sender": str(message.sender or "待识别"),
            "time": str(message.time or ""),
            "message_id": str(message.message_id or ""),
            "username": username,
            "source_id": source_id if separator else "",
            "transcript": str(message.transcript or ""),
        }
        by_kind[kind].append(metadata)
        if separator and username and source_id:
            by_identity[(username, source_id)] = metadata

    image_by_md5: dict[str, dict[str, str]] = {}
    result = (by_kind, image_by_md5)
    with _MESSAGE_CACHE_LOCK:
        _RETAINED_METADATA_CACHE = (signature, result)
    return result


def _packed_info_md5(value: Any) -> str:
    if not isinstance(value, bytes):
        return ""
    match = re.search(rb"(?<![0-9a-f])[0-9a-f]{32}(?![0-9a-f])", value)
    return match.group(0).decode("ascii") if match else ""


def _match_retained_message(
    by_kind: dict[str, list[dict[str, str]]],
    kind: str,
    stem: str,
    captured_at: str,
) -> dict[str, str]:
    identity_match = re.match(r"^\d{8}_\d{6}_([^_]+)_", stem)
    identity = identity_match.group(1) if identity_match else ""
    candidates = by_kind.get(kind, [])
    if identity:
        exact = [item for item in candidates if item.get("source_id") == identity]
        if len(exact) == 1:
            return exact[0]
    try:
        target = datetime.fromisoformat(str(captured_at).replace("Z", "+00:00"))
    except ValueError:
        return {}
    ranked: list[tuple[float, dict[str, str]]] = []
    for item in candidates:
        try:
            current = datetime.fromisoformat(str(item.get("time") or "").replace("Z", "+00:00"))
        except ValueError:
            continue
        if current.tzinfo is None:
            current = current.astimezone()
        if target.tzinfo is None:
            target = target.astimezone()
        distance = abs((current - target).total_seconds())
        if distance <= 3:
            ranked.append((distance, item))
    ranked.sort(key=lambda pair: pair[0])
    return ranked[0][1] if len(ranked) == 1 or (len(ranked) > 1 and ranked[0][0] < ranked[1][0]) else {}


def _captured_filename_time(stem: str, fallback_epoch: float) -> str:
    match = re.match(r"^(\d{8})_(\d{6})_", stem)
    if match:
        try:
            value = datetime.strptime("".join(match.groups()), "%Y%m%d%H%M%S")
            return value.astimezone().isoformat(timespec="seconds")
        except ValueError:
            pass
    return datetime.fromtimestamp(fallback_epoch).astimezone().isoformat(timespec="seconds")


def _archived_decoded_image(captured_root: Path, source_relative: str) -> Path | None:
    relative = Path(str(source_relative or ""))
    if not relative.name:
        return None
    candidate_base = captured_root / "images" / "decoded" / relative
    allowed = {".jpg", ".jpeg", ".png", ".gif", ".bmp", ".webp", ".tif", ".tiff"}
    for candidate in candidate_base.parent.glob(f"{candidate_base.stem}.*"):
        try:
            resolved = candidate.resolve(strict=True)
        except OSError:
            continue
        if resolved.is_file() and resolved.suffix.casefold() in allowed:
            return resolved
    return None


def _retained_item_time(item: dict[str, Any]) -> str:
    return str(item.get("message_time") or item.get("captured_at") or "")


def _media_roots(config: dict[str, Any]) -> list[Path]:
    export = config.get("wechat_export") if isinstance(config.get("wechat_export"), dict) else {}
    configured = [
        Path.cwd() / "data",
        Path.cwd() / "exports",
        Path.cwd() / "output",
    ]
    configured.extend(Path(str(export[key])) for key in ("wechat_data_dir", "export_output_dir") if export.get(key))
    roots: list[Path] = []
    for root in configured:
        if not str(root).strip():
            continue
        try:
            resolved = root.resolve()
        except OSError:
            continue
        if resolved not in roots:
            roots.append(resolved)
    return roots


def _is_relative_to(path: Path, root: Path) -> bool:
    try:
        path.relative_to(root)
        return True
    except ValueError:
        return False


def _display_sender(message: Any, conversation_messages: list, local_sender_name: str) -> str:
    if message.sender == "系统消息":
        return "系统消息"
    if message.sender == message.conversation and _is_group_message(message):
        senders = {
            str(item.sender or "").strip()
            for item in conversation_messages
            if item.sender and not _is_local_sender(item.sender, local_sender_name)
        }
        if len(senders) > 1:
            return "系统消息"
    return message.sender


def _is_group_message(message: Any) -> bool:
    if getattr(message, "conversation_type", "") == "group" or str(getattr(message, "conversation_id", "")).endswith("@chatroom"):
        return True
    message_id = str(getattr(message, "message_id", "") or "").strip()
    if message_id.startswith("session_"):
        match = re.match(r"^session_(.+)_[0-9a-f]{12}$", message_id)
        return bool(match and match.group(1).endswith("@chatroom"))
    username, separator, _source_id = message_id.partition(":")
    return bool(separator and username.endswith("@chatroom"))


def _chat_target_name(request: PersonRequest) -> str:
    member = (request.group_member or "").strip()
    return f"{request.person}_{member}" if member else request.person


def _live_alert_context(
    config: dict[str, Any],
    conversation: str,
    *,
    max_messages: int = 12,
) -> list[dict[str, Any]]:
    """Return recent meaningful messages for one real-time alert decision."""

    store = _message_store(
        config,
        text_only=False,
        source_format=get_input_format(config),
    )
    local_sender_name = str(config.get("local_sender_name", "我"))
    messages = [
        item
        for item in _conversation_display_messages(
            store.get("by_conversation", {}).get(conversation, [])
        )
        if not _is_assistant_system_message(item)
    ][-max_messages:]
    return [
        {
            "id": str(getattr(item, "message_id", "") or ""),
            "time": str(getattr(item, "time", "") or ""),
            "sender": str(getattr(item, "sender", "") or ""),
            "content": str(getattr(item, "content", "") or ""),
            "is_mine": _is_local_sender(getattr(item, "sender", ""), local_sender_name),
            "is_partial": _is_session_summary(item),
            "is_group": _is_group_message(item),
        }
        for item in messages
    ]


def _compute_assistant_context(
    store: dict[str, Any],
    local_sender_name: str,
) -> dict[str, Any]:
    """Build a compact context around the newest meaningful conversation."""

    candidates = []
    for messages in store.get("by_conversation", {}).values():
        display_messages = _conversation_display_messages(messages)
        if _is_one_way_broadcast(display_messages, local_sender_name):
            continue
        for message in display_messages:
            if _is_assistant_system_message(message):
                continue
            candidates.append(message)
    if not candidates:
        return {"available": False, "reason": "还没有可分析的会话消息"}

    latest = max(candidates, key=lambda item: message_time_sort_key(item.time))
    conversation = str(latest.conversation or latest.sender or "").strip()
    conversation_messages = [
        item
        for item in _conversation_display_messages(
            store.get("by_conversation", {}).get(conversation, [])
        )
        if not _is_assistant_system_message(item)
    ]
    remote_senders = {
        str(item.sender or "").strip()
        for item in conversation_messages
        if item.sender and not _is_local_sender(item.sender, local_sender_name)
    }
    is_group = (
        len(remote_senders) > 1
        or any(_is_group_message(item) for item in conversation_messages[-12:])
    )
    latest_is_mine = _is_local_sender(latest.sender, local_sender_name)
    target = next(
        (
            item for item in reversed(conversation_messages)
            if not _is_local_sender(item.sender, local_sender_name)
        ),
        None,
    )
    if target is None:
        return {
            "available": True,
            "conversation": conversation,
            "awaiting_reply": False,
            "latest_is_mine": latest_is_mine,
            "reason": "当前会话没有可分析的对方消息",
        }

    target_sender = str(target.sender or conversation).strip()
    block = []
    target_sort_key = message_time_sort_key(target.time)
    for item in reversed(conversation_messages):
        item_sort_key = message_time_sort_key(item.time)
        if item_sort_key > target_sort_key:
            continue
        if (
            target_sort_key[0] == 1
            and item_sort_key[0] == 1
            and target_sort_key[1] - item_sort_key[1] > 15 * 60
        ):
            break
        sender = str(item.sender or "").strip()
        if _is_local_sender(sender, local_sender_name):
            break
        if is_group and sender != target_sender:
            if block:
                break
            continue
        block.append(item)
        if len(block) >= 6:
            break
    block.reverse()
    context_text = "\n".join(
        (
            f"{item.sender} · {item.time}\n{item.content}"
            if len(block) > 1 or is_group
            else str(item.content)
        )
        for item in block
    ).strip()
    identity = "\x1f".join(
        str(value or "")
        for value in (
            conversation,
            latest.time,
            latest.sender,
            latest.content,
            target.time,
            target.sender,
            target.content,
        )
    )
    target_key = message_time_sort_key(target.time)
    target_epoch = target_key[1] if target_key[0] == 1 else 0
    age_seconds = max(0, datetime.now().timestamp() - target_epoch) if target_epoch else None
    is_partial = any(_is_session_summary(item) for item in block)
    return {
        "available": True,
        "fingerprint": hashlib.sha256(identity.encode("utf-8")).hexdigest()[:24],
        "conversation": conversation,
        "speaker": target_sender,
        "group_member": target_sender if is_group else None,
        "is_group": is_group,
        "awaiting_reply": not latest_is_mine,
        "latest_is_mine": latest_is_mine,
        "received_at": str(target.time or ""),
        "text": context_text,
        "is_partial": is_partial,
        "source": "session_summary" if is_partial else "synced_history",
        "completeness": "partial" if is_partial else "complete",
        "is_recent": age_seconds is not None and age_seconds <= 6 * 3600,
        "age_seconds": round(age_seconds) if age_seconds is not None else None,
        "messages": [
            {
                "time": str(item.time or ""),
                "sender": str(item.sender or ""),
                "content": str(item.content or ""),
                "is_mine": _is_local_sender(item.sender, local_sender_name),
                "is_partial": _is_session_summary(item),
            }
            for item in conversation_messages[-8:]
        ],
    }


def _is_assistant_system_message(message: Any) -> bool:
    sender = str(getattr(message, "sender", "") or "").strip()
    conversation = str(getattr(message, "conversation", "") or "").strip()
    content = str(getattr(message, "content", "") or "").strip()
    message_type = str(getattr(message, "type", "") or "").strip().casefold()
    if _is_technical_conversation_name(sender) or _is_technical_conversation_name(conversation):
        return True
    if not content or sender == "系统消息" or message_type in SYSTEM_TYPE_VALUES:
        return True
    if sender == conversation and _is_group_message(message):
        return True
    system_patterns = (
        "撤回了一条消息",
        "发起了语音通话",
        "语音通话已经结束",
        "语音通话已结束",
        "拍了拍",
        "邀请你加入",
    )
    if any(pattern in content for pattern in system_patterns):
        return True
    return bool(re.fullmatch(r"\d+(?:\.\d+)?[\"”秒]", content))


def _is_technical_conversation_name(value: str) -> bool:
    normalized = str(value or "").strip().casefold()
    if normalized in {"brandsessionholder", "brandservicesessionholder"}:
        return True
    return bool(re.match(r"^(?:gh_|wxid_|room_|chatroom_)[a-z0-9_-]+$", normalized))


def _is_one_way_broadcast(messages: list, local_sender_name: str) -> bool:
    meaningful = [item for item in messages if not _is_assistant_system_message(item)]
    if any(_is_local_sender(item.sender, local_sender_name) for item in meaningful):
        return False
    remote = [item for item in meaningful if not _is_local_sender(item.sender, local_sender_name)]
    if len(remote) < 4:
        return False
    senders = {str(item.sender or "").strip() for item in remote}
    if len(senders) > 1 or any(_is_group_message(item) for item in remote):
        return False
    timestamps = [message_time_sort_key(item.time) for item in remote]
    epochs = [key[1] for key in timestamps if key[0] == 1]
    return len(epochs) >= 4 and max(epochs) - min(epochs) >= 12 * 3600


def _accepted_reply_feedback(
    output_dir: Path,
    conversation: str,
    speaker: str | None,
    *,
    limit: int = 20,
    binding: dict | None = None,
) -> list[str]:
    path = output_dir / "reply_feedback.jsonl"
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except OSError:
        return []
    selected: list[str] = []
    target_speaker = str(speaker or "").strip()
    for line in reversed(lines):
        try:
            item = json.loads(line)
        except (json.JSONDecodeError, TypeError):
            continue
        if not _binding_matches(item.get("binding"), binding):
            continue
        if str(item.get("conversation") or "").strip() != conversation:
            continue
        item_speaker = str(item.get("speaker") or "").strip()
        if target_speaker and item_speaker and item_speaker != target_speaker:
            continue
        reply = str(item.get("reply_text") or "").strip()
        if reply and reply not in selected:
            selected.append(reply)
        if len(selected) >= limit:
            break
    return list(reversed(selected))


def _targeted_reply_samples(
    messages: list,
    local_sender_name: str,
    target_sender: str | None,
    *,
    limit: int = 80,
) -> list:
    own_messages = [
        message for message in messages
        if _message_is_self(message, local_sender_name)
    ]
    target = str(target_sender or "").strip()
    if not target:
        return own_messages[-limit:]

    replies = []
    target_is_active = False
    for message in messages:
        sender = str(getattr(message, "sender", "") or "").strip()
        if sender == target:
            target_is_active = True
            continue
        if _message_is_self(message, local_sender_name):
            if target_is_active:
                replies.append(message)
            continue
        if sender and sender != "系统消息":
            target_is_active = False
    return replies[-limit:]


def _resolve_analysis_target(
    text: str,
    messages: list,
    local_sender_name: str,
) -> dict[str, Any]:
    normalized_input = _normalize_analysis_match_text(text)
    if len(normalized_input) < 2:
        return {"matched": False, "reason": "内容太短，无法可靠识别角色"}

    candidates: dict[tuple[str, str], dict[str, Any]] = {}
    by_conversation: dict[str, set[str]] = {}
    for message in messages:
        conversation = str(getattr(message, "conversation", "") or "").strip()
        sender = str(getattr(message, "sender", "") or "").strip()
        if not conversation or not sender or _is_local_sender(sender, local_sender_name):
            continue
        if sender in {"系统消息", conversation} and str(getattr(message, "type", "")) in {
            "系统消息", "system", "session_summary", "会话摘要",
        }:
            continue
        by_conversation.setdefault(conversation, set()).add(sender)
        content = _normalize_analysis_match_text(getattr(message, "content", ""))
        if len(content) < 2:
            continue
        score = 0
        if content == normalized_input:
            score = 1000 + min(len(content), 200)
        elif len(content) >= 4 and content in normalized_input:
            score = 300 + min(len(content), 200)
        elif len(normalized_input) >= 4 and normalized_input in content:
            score = 220 + min(len(normalized_input), 200)
        if not score:
            continue
        key = (conversation, sender)
        item = candidates.setdefault(
            key,
            {"conversation": conversation, "sender": sender, "score": 0, "matches": 0},
        )
        item["score"] += score
        item["matches"] += 1

    if not candidates:
        return {"matched": False, "reason": "没有在已同步消息中找到可靠匹配"}
    ranked = sorted(
        candidates.values(),
        key=lambda item: (int(item["score"]), int(item["matches"])),
        reverse=True,
    )
    best = ranked[0]
    if len(ranked) > 1 and (
        ranked[1]["score"] == best["score"]
        and ranked[1]["matches"] == best["matches"]
    ):
        return {
            "matched": False,
            "reason": "这段内容在多个会话中重复出现，请手动选择角色",
            "candidates": ranked[:5],
        }
    members = by_conversation.get(str(best["conversation"]), set())
    is_group = len(members) > 1
    return {
        "matched": True,
        "person": best["conversation"],
        "group_member": best["sender"] if is_group else None,
        "speaker": best["sender"],
        "is_group": is_group,
        "confidence": "高" if best["score"] >= 1000 else "中",
        "matched_messages": best["matches"],
    }


def _normalize_analysis_match_text(value: Any) -> str:
    text = clean_message_text(str(value or ""))
    text = re.sub(r"\*\*|·\s*实时摘要|\[实时摘要\]", "", text)
    text = re.sub(r"(?m)^\s*(?:\d{1,2}:\d{2}|\d{4}年\d{1,2}月\d{1,2}日)\s*$", "", text)
    return re.sub(r"\s+", "", text).strip()


def _sample_messages_across_timeline(messages: list, limit: int) -> list:
    """Return a stable sample that represents the whole available timeline."""

    limit = max(1, int(limit))
    if len(messages) <= limit:
        return list(messages)
    if limit == 1:
        return [messages[-1]]
    last_index = len(messages) - 1
    indexes = [round(index * last_index / (limit - 1)) for index in range(limit)]
    return [messages[index] for index in indexes]


_PERSONA_WORK_KEYWORDS = (
    "项目", "会议", "需求", "客户", "同事", "领导", "汇报", "排期", "交付",
    "合同", "发票", "报销", "加班", "上线", "部署", "接口", "数据库", "代码",
    "测试", "版本", "服务器", "文档", "审批", "工单", "运营", "销售", "采购",
    "招聘", "简历",
)
_PERSONA_LIFE_KEYWORDS = (
    "吃饭", "晚饭", "午饭", "早餐", "睡觉", "起床", "回家", "妈妈", "爸爸",
    "爸妈", "家里", "快递", "外卖", "电影", "游戏", "周末", "生日", "旅游",
    "旅行", "买菜", "衣服", "房租", "搬家", "恋爱", "对象", "孩子", "宠物",
    "聚会", "喝酒",
)


def _build_my_persona_records(
    own_messages: list,
    store: dict[str, Any],
    local_sender_name: str,
) -> tuple[list[StratifiedPersonaMessage], dict[str, Any]]:
    chat_types = _persona_conversation_types(store.get("by_conversation", {}), local_sender_name)
    conversation_scores: dict[str, tuple[int, int]] = {}
    for message in own_messages:
        conversation = (message.conversation or "未知联系人").strip() or "未知联系人"
        work, life = _persona_scene_scores(message.content)
        old_work, old_life = conversation_scores.get(conversation, (0, 0))
        conversation_scores[conversation] = (old_work + work, old_life + life)

    conversation_fallbacks = {
        conversation: _persona_scene_from_scores(work, life, require_strong=True)
        for conversation, (work, life) in conversation_scores.items()
    }
    records = []
    for message in own_messages:
        conversation = (message.conversation or "未知联系人").strip() or "未知联系人"
        direct_scene = _persona_scene_from_scores(*_persona_scene_scores(message.content))
        scene = direct_scene if direct_scene != "未分类" else conversation_fallbacks[conversation]
        records.append(
            StratifiedPersonaMessage(
                message=message,
                time_period=_persona_time_period(message.time),
                contact=conversation,
                chat_type=chat_types.get(conversation, "私聊"),
                scene=scene,
            )
        )

    records.sort(key=lambda item: message_time_sort_key(item.message.time))
    coverage = {
        "total_messages": len(records),
        "first_message_time": records[0].message.time if records else "",
        "last_message_time": records[-1].message.time if records else "",
        "time_periods": _persona_dimension_counts(records, "time_period"),
        "contacts": _persona_dimension_counts(records, "contact"),
        "chat_types": _persona_dimension_counts(records, "chat_type"),
        "scenes": _persona_dimension_counts(records, "scene"),
    }
    return records, coverage


def _persona_dimension_counts(records: list[StratifiedPersonaMessage], field: str) -> dict[str, int]:
    counts = Counter(str(getattr(record, field)) for record in records)
    return dict(sorted(counts.items(), key=lambda item: (-item[1], item[0])))


def _persona_time_period(value: str | None) -> str:
    match = re.search(r"(?P<year>20\d{2})[-/.年](?P<month>\d{1,2})", str(value or ""))
    if not match:
        return "未知时间"
    month = int(match.group("month"))
    if month < 1 or month > 12:
        return "未知时间"
    return f"{match.group('year')}-Q{(month - 1) // 3 + 1}"


def _persona_conversation_types(
    conversations: dict[str, list],
    local_sender_name: str,
) -> dict[str, str]:
    result = {}
    group_name_markers = ("群", "组织", "项目组", "部门", "委员会", "交流群")
    for conversation, messages in conversations.items():
        person_messages = _conversation_person_messages(messages, local_sender_name)
        remote_senders = {
            str(message.sender or "").strip()
            for message in person_messages
            if message.sender and not _is_local_sender(message.sender, local_sender_name)
        }
        explicit_room = str(conversation).casefold().endswith("@chatroom")
        named_like_group = any(marker in conversation for marker in group_name_markers)
        result[conversation] = (
            "群聊" if len(remote_senders) > 1 or explicit_room or named_like_group else "私聊"
        )
    return result


def _persona_scene_scores(text: str | None) -> tuple[int, int]:
    normalized = str(text or "").casefold()
    return (
        sum(1 for keyword in _PERSONA_WORK_KEYWORDS if keyword in normalized),
        sum(1 for keyword in _PERSONA_LIFE_KEYWORDS if keyword in normalized),
    )


def _persona_scene_from_scores(work: int, life: int, *, require_strong: bool = False) -> str:
    if require_strong and max(work, life) < 3:
        return "未分类"
    if work and life:
        if work >= life * 2:
            return "工作"
        if life >= work * 2:
            return "生活"
        return "工作/生活混合"
    if work:
        return "工作"
    if life:
        return "生活"
    return "未分类"


def _build_message_store(
    messages: list,
    *,
    exclude: str | None = None,
    live_messages: list | None = None,
) -> dict[str, Any]:
    messages = sorted(messages, key=lambda item: message_time_sort_key(item.time))
    raw_messages = messages
    messages, identities = resolve_identities(messages, str(exclude or "我"))
    by_conversation: dict[str, list] = {}
    by_sender: dict[str, list] = {}
    for message in messages:
        conversation = (message.conversation or message.sender or "").strip()
        sender = (message.sender or "").strip()
        if conversation:
            by_conversation.setdefault(conversation, []).append(message)
        if sender:
            by_sender.setdefault(sender, []).append(message)

    return {
        "messages": messages,
        "raw_messages": raw_messages,
        "identities": identities,
        "self_sender_ids": {item.sender_id for item in messages
                            if item.sender_id and _message_is_self(item, str(exclude or "我"))},
        "revision": 0,
        "by_conversation": by_conversation,
        "by_sender": by_sender,
        "overview": _conversation_overview(messages, exclude=exclude),
        "message_ids": {
            _store_message_id(message)
            for message in messages
            if str(getattr(message, "message_id", "") or "").strip()
        },
        "exclude": exclude,
        "live_message_count": len(live_messages or []),
        "live_last_message_time": max(
            (str(message.time or "") for message in (live_messages or [])),
            key=message_time_sort_key,
            default="",
        ),
    }


def _append_message_to_store(store: dict[str, Any], message: Any) -> bool:
    """Append one current message without rebuilding historical indexes."""

    raw_message = message
    message_id = _store_message_id(message)
    known_ids = store.setdefault("message_ids", set())
    # Replays may now contain a sender ID that was missing on first capture.
    # Check the source identity before interpreting that as a new participant.
    if message_id and message_id in known_ids:
        return False
    identities = store.get("identities")
    if identities:
        # A newly encountered identity can reveal a nickname collision. Rebuild
        # only for that structural change, never for an ordinary new message.
        if not extend_identities(message, identities, str(store.get("exclude") or "我")):
            raw = [*store.get("raw_messages", store["messages"]), message]
            rebuilt = _build_message_store(raw, exclude=store.get("exclude"), live_messages=[item for item in raw if _is_persisted_live_message(item)])
            rebuilt["revision"] = store.get("revision", 0) + 1
            store.clear()
            store.update(rebuilt)
            return True
        message = resolve_message(message, identities, str(store.get("exclude") or "我"))
    message_id = _store_message_id(message)
    known_ids = store.setdefault("message_ids", set())
    if message_id and message_id in known_ids:
        return False

    conversation = str(getattr(message, "conversation", "") or getattr(message, "sender", "") or "").strip()
    sender = str(getattr(message, "sender", "") or "").strip()
    conversation_messages = store.setdefault("by_conversation", {}).setdefault(conversation, [])
    if not message_id:
        identity = (
            str(getattr(message, "time", "") or ""),
            sender,
            str(getattr(message, "content", "") or ""),
            conversation,
        )
        if any(
            (
                str(getattr(item, "time", "") or ""),
                str(getattr(item, "sender", "") or ""),
                str(getattr(item, "content", "") or ""),
                str(getattr(item, "conversation", "") or ""),
            ) == identity
            for item in conversation_messages[-20:]
        ):
            return False

    _insert_ordered(store.setdefault("raw_messages", []), raw_message)
    _insert_ordered(store.setdefault("messages", []), message)
    if "_retention_next_expiry" in store:
        # A late backfill can become the oldest row in an already warmed index.
        instant = utc_datetime(raw_message.time)
        expiry = instant.timestamp() + 7 * 86400 if instant else 0
        store["_retention_next_expiry"] = min(store["_retention_next_expiry"], expiry)
    if message.sender_id and _message_is_self(message, str(store.get("exclude") or "我")):
        store.setdefault("self_sender_ids", set()).add(message.sender_id)
    _insert_ordered(conversation_messages, message)
    store["revision"] = store.get("revision", 0) + 1
    store.setdefault("page_cache", {}).pop(conversation, None)
    store.pop("assistant_cache", None)
    if sender:
        _insert_ordered(store.setdefault("by_sender", {}).setdefault(sender, []), message)
    if message_id:
        known_ids.add(message_id)

    if _is_persisted_live_message(message):
        store["live_message_count"] = int(store.get("live_message_count", 0)) + 1
        if message_time_sort_key(getattr(message, "time", "")) >= message_time_sort_key(
            store.get("live_last_message_time", "")
        ):
            store["live_last_message_time"] = str(getattr(message, "time", "") or "")

    exclude = store.get("exclude")
    if conversation and conversation != exclude and conversation != "未知发送者":
        overview = store.setdefault("overview", {})
        current = overview.get(conversation)
        if current is None:
            overview[conversation] = {
                "time": getattr(message, "time", ""),
                "content": getattr(message, "content", ""),
                "count": 1,
                "incoming_count": 0 if _is_local_sender(sender, str(exclude or "我")) else 1,
            }
        else:
            if not _is_session_summary(message):
                current["count"] = int(current.get("count", 0)) + 1
            if not _is_local_sender(sender, str(exclude or "我")):
                current["incoming_count"] = int(current.get("incoming_count", 0)) + 1
            if message_time_sort_key(getattr(message, "time", "")) >= message_time_sort_key(
                current.get("time", "")
            ):
                current["time"] = getattr(message, "time", "")
                current["content"] = getattr(message, "content", "")
        store["overview"] = dict(
            sorted(
                overview.items(),
                key=lambda item: (message_time_sort_key(item[1].get("time")), item[0]),
                reverse=True,
            )
        )
    return True


def _conversation_overview(messages: list, *, exclude: str | None = None) -> dict[str, dict[str, Any]]:
    overview: dict[str, dict[str, Any]] = {}
    conversation_has_real_message: dict[str, bool] = {}
    for message in messages:
        conversation = (message.conversation or message.sender or "").strip()
        if conversation and not _is_session_summary(message):
            conversation_has_real_message[conversation] = True
    for message in messages:
        conversation = (message.conversation or message.sender or "").strip()
        if not conversation or conversation == exclude or conversation == "未知发送者":
            continue
        if (
            _is_session_summary(message)
            and not conversation_has_real_message.get(conversation, False)
            and not _is_recent_session_summary(message)
        ):
            continue
        current = overview.get(conversation)
        is_incoming = not _is_local_sender(str(message.sender or ""), str(exclude or "我"))
        if current is None:
            overview[conversation] = {
                "time": message.time,
                "content": message.content,
                "count": 1,
                "incoming_count": 1 if is_incoming else 0,
            }
            continue

        if not _is_session_summary(message):
            current["count"] += 1
        if is_incoming:
            current["incoming_count"] = int(current.get("incoming_count", 0)) + 1
        if message_time_sort_key(message.time) >= message_time_sort_key(current.get("time", "")):
            current["time"] = message.time
            current["content"] = message.content

    return dict(
        sorted(
            overview.items(),
            key=lambda item: (message_time_sort_key(item[1].get("time")), item[0]),
            reverse=True,
        )
    )


def _is_recent_session_summary(message: Any, *, days: int = 7) -> bool:
    if not _is_session_summary(message):
        return False
    key = message_time_sort_key(getattr(message, "time", ""))
    return key[0] == 1 and key[1] >= datetime.now().timestamp() - days * 86400


def _load_contact_records(csv_path: Path) -> list[dict[str, str]]:
    contacts_path = csv_path.with_suffix(".contacts.json")
    if not contacts_path.exists():
        return []
    try:
        contacts = json.loads(contacts_path.read_text(encoding="utf-8"))
    except Exception:
        return []
    if not isinstance(contacts, list):
        return []
    return [{"id": str(contact.get("wxid") or contact.get("username") or "").strip(),
             "name": str(contact.get("remark") or contact.get("nickname") or contact.get("name") or "").strip()}
            for contact in contacts if isinstance(contact, dict)]


def _sender_aliases(config: dict[str, Any], source_path: Path) -> dict[str, str]:
    export = config.get("wechat_export") or {}
    paths = [source_path.with_suffix(".contacts.json")]
    if isinstance(export, dict):
        paths.extend([
            Path(export.get("export_output_dir", "exports/wechatmsg")) / f"{source_path.stem}.latest.contacts.json",
        ])
    signature = []
    for path in paths:
        try:
            stat = path.stat()
            signature.append((str(path.resolve()), stat.st_mtime_ns, stat.st_size))
        except OSError:
            signature.append((str(path.resolve()), 0, 0))
    key = tuple(signature)
    with _MESSAGE_CACHE_LOCK:
        if key not in _ALIAS_CACHE:
            _ALIAS_CACHE.clear()
            _ALIAS_CACHE[key] = _read_sender_aliases(config, source_path)
        return _ALIAS_CACHE[key]


def _read_sender_aliases(config: dict[str, Any], source_path: Path) -> dict[str, str]:
    """Load display names from exporter metadata without changing source data."""

    aliases: dict[str, str] = {}
    json_candidates = [source_path.with_suffix(".contacts.json")]
    export_config = config.get("wechat_export")
    if isinstance(export_config, dict):
        export_dir = Path(export_config.get("export_output_dir", "exports/wechatmsg"))
        json_candidates.append(export_dir / f"{source_path.stem}.latest.contacts.json")
    for contacts_path in json_candidates:
        if not contacts_path.exists():
            continue
        try:
            values = json.loads(contacts_path.read_text(encoding="utf-8"))
        except Exception:
            continue
        if not isinstance(values, list):
            continue
        for contact in values:
            if not isinstance(contact, dict):
                continue
            username = str(contact.get("wxid") or contact.get("username") or "").strip()
            display = str(
                contact.get("remark")
                or contact.get("nickname")
                or contact.get("name")
                or ""
            ).strip()
            if username and display and username != display:
                aliases[username] = display

    return aliases


def _apply_sender_aliases(
    messages: list,
    *,
    aliases: dict[str, str],
    local_sender_name: str,
) -> list:
    normalized = []
    for message in messages:
        sender = message.sender
        if _message_is_self(message, local_sender_name):
            sender = local_sender_name
        else:
            sender = aliases.get(getattr(message, "sender_id", ""), aliases.get(sender, sender))
        conversation = aliases.get(getattr(message, "conversation_id", ""), aliases.get(message.conversation, message.conversation))
        content = clean_message_text(message.content, message.sender)
        content = clean_message_text(content, sender)
        if (
            sender != message.sender
            or conversation != message.conversation
            or content != message.content
        ):
            message = replace(
                message,
                sender=sender,
                conversation=conversation,
                content=content,
            )
        normalized.append(message)
    return normalized
