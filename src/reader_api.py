"""Import *reviewed* text. Never read another program's files, secrets or memory."""
from __future__ import annotations

from collections import Counter
from datetime import datetime
import hashlib
import json
import re
import time

from fastapi import APIRouter, HTTPException, Request
from starlette.concurrency import run_in_threadpool

from src.ai_service_api import _guard
from src.chat_library import ForeignAccount
from src.parse import Message

MAX_ROWS = 2000
MAX_JSON = 2 * 1024 * 1024
_ROOM = re.compile(r"visible-[a-f0-9]{24}(?:@chatroom)?\Z")
_BAD_LABEL = re.compile(r"[\x00-\x1f\x7f\u202a-\u202e\u2066-\u2069]")
_BAD_TEXT = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")
_MEDIA = {"[图片]": "image", "[语音]": "voice", "[视频]": "video", "[表情]": "emoji"}


def _label(value):
    if not isinstance(value, str) or not 0 < len(value.strip()) <= 100 or _BAD_LABEL.search(value):
        raise ValueError("请填写会话名和必要的发言人名称，每项不超过 100 个字")
    return value.strip()


def _stamp(value):
    if not isinstance(value, str) or not re.fullmatch(r"\d{4}-\d{2}-\d{2}[ T]\d{2}:\d{2}(:\d{2})?", value):
        raise ValueError("有消息缺少时间，请先核对日期和时间")
    try:
        date = datetime.fromisoformat(value)
        if date.year < 2011 or date.timestamp() > time.time() + 600:
            raise ValueError
        return date.isoformat(sep=" ", timespec="seconds")
    except (OverflowError, ValueError, OSError):
        raise ValueError("请检查日期和时间，不能导入未来的消息") from None


def _digest(*values):
    return hashlib.sha256(json.dumps(values, ensure_ascii=False, separators=(",", ":")).encode()).hexdigest()


def previous_rooms(lib):
    """Room tokens are random. Never link a name to a person in another room."""
    with lib.connection() as db:
        rows = db.execute("""SELECT room,title,chat_type,MAX(ts),count(*) FROM messages
                           WHERE room LIKE 'visible-%' AND mid LIKE 'visible:%'
                           GROUP BY room ORDER BY MAX(ts) DESC""")
        return [{"id": r[0], "name": r[1], "group": r[2] == "group",
                 "last": r[3], "count": r[4]} for r in rows if _ROOM.fullmatch(r[0])]


def _rows(lib, payload):
    group = payload.get("group")
    room = payload.get("room", "")
    title = _label(payload.get("name"))
    data = payload.get("rows")
    if not isinstance(room, str) or type(group) is not bool or payload.get("reviewed") is not True:
        raise ValueError("请确认会话、发言人和时间无误")
    if not isinstance(data, list) or not 1 <= len(data) <= MAX_ROWS:
        raise ValueError(f"请每次核对 1 到 {MAX_ROWS} 条消息")
    if room:
        if not _ROOM.fullmatch(room) or not any(r["id"] == room and r["group"] == group
                and r["name"] == title for r in previous_rooms(lib)):
            raise ValueError("找不到上次选择的会话，请重新选择")
    else:
        # Resubmitting the same explicit action must not create a second room.
        token = payload.get("batch")
        if not isinstance(token, str) or not re.fullmatch(r"[a-f0-9]{32}", token):
            raise ValueError("本次导入标识过期，请刷新后重试")
        room = "visible-" + _digest(lib.scope, title, group, token)[:24] + ("@chatroom" if group else "")
    messages, counters = [], Counter()
    for i, row in enumerate(data, 1):
        if not isinstance(row, dict) or type(row.get("mine")) is not bool:
            raise ValueError(f"请确认第 {i} 条是谁发的")
        body = row.get("text")
        if not isinstance(body, str) or not body.strip() or len(body) > 12000 or _BAD_TEXT.search(body):
            raise ValueError(f"第 {i} 条正文为空、过长或含特殊控制字符")
        body = body.strip().replace("\r\n", "\n")
        date = _stamp(row.get("time"))
        mine = row["mine"]
        if messages and date < messages[-1].time:
            raise ValueError(f"第 {i} 条比上一条早，请按从旧到新排列并核对时间")
        if mine:
            sender, sid = "我", lib.owner
        elif group:
            sender = _label(row.get("sender"))
            if sender in {"我", "自己", "未确认", "对方", "群成员"}:
                raise ValueError(f"请核对第 {i} 条的群成员名，同名成员请手动区分")
            sid = "speaker-" + _digest(room, sender)[:24]
        else:
            sender, sid = title, room
        key = _digest(room, date, sid, body)
        counters[key] += 1
        # Visible text has no original message identifier. Preserve legitimate
        # repetitions in the same batch. Replays into the chosen room dedupe.
        messages.append(Message(time=date, sender=sender, type=_MEDIA.get(body, "text"), content=body,
                                conversation=title, sender_id=sid, conversation_id=room,
                                conversation_type="group" if group else "private", is_self=mine,
                                message_id="visible:" + key + ":" + str(counters[key])))
    return messages


def save_review(sync, scope, payload):
    """Validate the entire preview before committing one bounded transaction."""
    with sync._running:
        lib = sync.library(scope)
        if not lib:
            raise ForeignAccount
        messages = _rows(lib, payload)
        room = messages[0].conversation_id
        def count():
            with lib.connection() as db:
                return db.execute("SELECT COUNT(*) FROM messages WHERE room=?", (room,)).fetchone()[0]
        before = count()
        lib.add(messages, rank=1, cancelled=lambda: sync.library(scope) is not lib)
        added = count() - before
        if added:
            sync._publish(lib, stage="profiling")
            sync.request()
        return {"added": added, "skipped": len(messages) - added, "room": room, "count": len(messages)}


async def _limited(request, content_type, limit):
    _guard(request)
    if request.headers.get("content-type", "").split(";", 1)[0].lower() != content_type:
        raise HTTPException(415, detail="格式不正确，请重新选择")
    body = bytearray()
    async for part in request.stream():
        if len(body) + len(part) > limit:
            raise HTTPException(413, detail="内容过大，请分批导入")
        body.extend(part)
    return body


def make_router(resolve):
    router = APIRouter(prefix="/api/reader")

    def current(request):
        _guard(request)
        sync = resolve()
        scope = request.headers.get("x-history-scope", "")
        lib = sync.library(scope) if sync and scope else None
        if not lib:
            raise HTTPException(409, detail="历史库已变化，请重新打开读取工具")
        return sync, lib

    @router.get("/rooms")
    def rooms(request: Request):
        _, lib = current(request)
        return {"rooms": previous_rooms(lib)}

    @router.post("/save")
    async def save(request: Request):
        sync, lib = current(request)
        raw = await _limited(request, "application/json", MAX_JSON)
        try:
            payload = json.loads(raw)
            if not isinstance(payload, dict):
                raise ValueError
        except (UnicodeError, ValueError, RecursionError):
            raise HTTPException(400, detail="预览格式不正确，请重新读取") from None
        try:
            return await run_in_threadpool(save_review, sync, lib.scope, payload)
        except (ForeignAccount, InterruptedError):
            raise HTTPException(409, detail="历史库已变化，已取消导入") from None
        except UnicodeError:
            raise HTTPException(400, detail="正文中有无法识别的字符") from None
        except ValueError as exc:
            raise HTTPException(400, detail=str(exc)) from None

    return router
