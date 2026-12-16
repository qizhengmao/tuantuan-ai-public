"""Local API for the shared inbox. The desktop notifier gets only a count and a hash."""
from __future__ import annotations

from contextlib import contextmanager
from pathlib import Path
import threading
import time
from typing import Literal

from fastapi import APIRouter, HTTPException, Request, Response
from pydantic import BaseModel, ConfigDict, Field

from src.ai_service_api import _guard
from src.followups import (FollowUpLedger, collect_candidates, digest, manual_candidate,
                           present, quiet_now, _partial)
from src.parse import SYSTEM_TYPE_VALUES
from src.pet_settings import PetSettingsStore
from src.quick_drafts import PasteRequest, draft_once

_ACTION_LOCK = threading.RLock()


class Action(BaseModel):
    model_config = ConfigDict(extra="forbid")
    action: Literal["done", "restore", "later", "save", "remove"]
    scope: str = Field(pattern=r"^[a-f0-9]{32}$")
    key: str = Field(default="", max_length=32)
    token: str = Field(default="", max_length=32)
    delay: int = Field(default=0, strict=True)
    due_at: int = Field(default=0, ge=0, le=4102444800, strict=True)
    conversation_id: str = Field(default="", max_length=256)
    message_id: str = Field(default="", max_length=512)
    sender_id: str = Field(default="", max_length=256)


class Inbox:
    """Keep an index on the current message store, invalidated by appends and retention."""
    def __init__(self, context, *, clock=time.time):
        self.context = context
        self.clock = clock
        self.started = int(clock())

    def _snapshot(self, ledger, settings):
        now = int(self.clock())
        records = ledger.records()
        store, scope, local_name, aliases, groups = self.context()
        aliases = tuple(sorted(set(aliases) | {settings.get("mention_name", "")}))
        # A successful notification doesn't change the underlying message list.
        tracked = frozenset((key, rec["token"]) for key, rec in records.items()
                            if rec.get("manual") or rec.get("due") or rec.get("done"))
        stamp = (scope, store.get("revision"), aliases, groups, tracked, now // 60)
        cached = store.get("_reply_candidates")
        if cached and cached[0] == stamp:
            items = cached[1]
        else:
            items = collect_candidates(scope, store["by_conversation"].values(), now, records=records,
                                       local_name=local_name, aliases=aliases, group_names=groups)
            store["_reply_candidates"] = (stamp, items)
        return store, scope, items, records, now

    @contextmanager
    def transaction(self):
        try:
            with _ACTION_LOCK:
                ledger = FollowUpLedger(Path.cwd(), self.clock)
                settings = PetSettingsStore(Path.cwd()).load()
                yield ledger, settings, self._snapshot(ledger, settings)
        except (ValueError, OSError):
            raise HTTPException(503, "暂时读不到本地消息或提醒记录，可以先粘贴消息起草。") from None

    def listing(self):
        with self.transaction() as (_, settings, snapshot):
            _, scope, items, records, now = snapshot
            return dict(scope=scope, items=present(items, records, now), now=now,
                        quiet=settings.get("reminder_mode") == "off" or quiet_now(settings, now))

    def pulse(self):
        with self.transaction() as (ledger, settings, snapshot):
            _, _, items, _, now = snapshot
            return ledger.take_notice(items, settings, now=now, since=self.started)

    @staticmethod
    def _resolve(target, store, scope, candidates):
        if target.scope != scope:
            raise HTTPException(409, "消息来源已变化，请刷新后重新选择。")
        if target.key:
            found = next((item for item in candidates if item.key == target.key and item.token == target.token), None)
            if found is None:
                raise HTTPException(409, "这段对话有了变化，请看一下最新消息。")
            return found
        if not (target.action in {"later", "save"} and target.message_id and target.sender_id
                and target.conversation_id and not target.sender_id.endswith("@chatroom")):
            raise HTTPException(400, "请先选择一条有完整内容的消息。")
        name = store["identities"]["conversation"]["keys"].get(target.conversation_id)
        matches = [item for item in store["by_conversation"].get(name, ())
                   if item.conversation_id == target.conversation_id and item.message_id == target.message_id
                   and item.sender_id == target.sender_id and not _partial(item)
                   and str(item.type).lower() not in SYSTEM_TYPE_VALUES and item.is_self is not None]
        if len(matches) != 1:
            raise HTTPException(409, "无法确认原消息，请刷新后重试。")
        return manual_candidate(scope, matches[0])

    def change(self, target):
        with self.transaction() as (ledger, _, snapshot):
            store, scope, items, _, _ = snapshot
            found = self._resolve(target, store, scope, items)
            try:
                ledger.update(found, target.action, delay=target.delay, due_at=target.due_at)
            except ValueError as error:
                raise HTTPException(400, str(error)) from None
            return {"ok": True, "key": found.key, "token": found.token}


def create_router(inbox, config, publish, lock):
    router = APIRouter()

    @router.get("/api/followups")
    def listing(request: Request, response: Response):
        _guard(request)
        response.headers["Cache-Control"] = "no-store"
        with lock:
            return inbox.listing()

    @router.post("/api/followups/pulse")
    def pulse(request: Request):
        _guard(request)
        with lock:
            return inbox.pulse()

    @router.post("/api/followups")
    def change(target: Action, request: Request):
        _guard(request)
        with lock:
            result = inbox.change(target)
        publish("followups")
        return result

    @router.patch("/api/pet/settings")
    def preferences(values: dict, request: Request):
        _guard(request)
        allowed = {"context_days", "reply_tone", "reminder_mode", "quiet_enabled", "quiet_start",
                   "quiet_end", "pause_until", "mention_name", "skin_id", "scale", "always_on_top", "sync_read"}
        if not values or set(values).difference(allowed):
            raise HTTPException(400, "此设置需要在桌宠中修改。")
        try:
            result = PetSettingsStore(Path.cwd()).save(values)
        except ValueError as error:
            raise HTTPException(400, str(error)) from None
        except OSError:
            raise HTTPException(503, "暂时无法保存设置。") from None
        publish("pet_settings")
        return result

    @router.post("/api/assistant/paste")
    def paste(draft: PasteRequest, request: Request, response: Response):
        _guard(request)
        response.headers["Cache-Control"] = "no-store"
        return draft_once(draft, config())

    return router
