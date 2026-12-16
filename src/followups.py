"""Local reply triage. The on-disk ledger only contains opaque references and times."""
from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import datetime, timedelta
import hashlib
import json
import os
from pathlib import Path
import re
import threading
import time

from src.display_names import friendly_name
from src.identity import is_self
from src.multimodal import media_kind
from src.parse import SYSTEM_TYPE_VALUES
from src.retention import safe_managed_path, utc_datetime

WEEK = 7 * 86400
# Keep the automatic list short-lived. Explicit reminders can span the full week.
AUTO_LIFETIME = 48 * 3600
_QUESTION = re.compile(r"[?？]|(?:吗|嘛|么|呢|没|没有|行不行|可不可以|能不能|要不要|怎么样|咋样|好不好|对不对)[呀啊啦哦哈呢嘛吧~～。！!\s]*$|(?:几点|什么时候|哪天|在哪儿|怎么走|要多久|多少[钱个份]|有空没|方便不)")
_REQUEST = re.compile(r"麻烦(?:你|帮|把|发|确认|给)|帮我|帮忙|请(?:你|把|帮|发|确认|提供|查收|看|处理|回复|尽快)|你(?:能|帮|来|把|记得|方便|看下|看一[下眼])|能否|可否|发我|给我发|回我|等你(?:确认|回复|答复)|别忘(?:了|记)|记得(?:发|给|带|去|回|把|确认)|(?:确认|看|回复|处理|核对|提交|跟进)一下|辛苦(?:你|发|帮|看|确认)|有空(?:回|看|聊)|抽空(?:回|看)|尽快(?:回|确认|发|处理|提交)")
_URGENT = re.compile(r"紧急|急用|急需|加急|抓紧|马上|立刻|尽快|来不及|等你(?:回复|确认)|今天.{0,12}(?:之前|截止|给我|发我|交|确认)|[0-9一二三四五六七八九十两]{1,3}[点时:：]\d{0,2}(?:分)?(?:前|之前)|截止")
_CANCEL = re.compile(r"(?:不用|不必|无需|别)(?:再|特意|给我|着急)?(?:回(?:复)?|管|发了|处理|找了|帮忙)|(?:已经|我)?(?:搞定了|解决了|找到了|弄好了|自己来吧)|算了[吧哈]?|取消了|撤回了一条消息")
_ACK = re.compile(r"^(?:[嗯哦噢好行对是哈啊呀噜啦的哒滴呢吧了]+|ok(?:ay)?|收到(?:了)?|谢谢(?:你|啦|了)?|多谢|感谢|辛苦(?:了|啦)?|没事(?:了)?|不用谢|不客气|晚安|拜拜|明白(?:了)?|知道了|没问题|再见|赞|[👍🙏❤]+)[\s~～。!！,，.]*$", re.I)
_BROADCAST = re.compile(r"^(?:gh_|weixin$|filehelper$|newsapp$|fmessage$|weixinreminder$|weixinteam$|weixincontacts$|notification_messages$|brandsessionholder$|folded_chats$|notifymessage$|qqmail$|weixinweiyun$|weixinclub$|serviceofficialaccounts$|medianote$|msg_)", re.I)
_NOISE = re.compile(r"(?:验证码|退订回[Tt]|自动回复|订阅通知|服务通知|点击(?:此处|链接)领取|发起了群聊|邀请你加入群聊|已添加你为朋友|通过了你的朋友验证|拍了拍|撤回了一条消息)|^<\??(?:xml|msg|sysmsg|appmsg)\b", re.I)
_MEDIA = {"image": "[图片]", "voice": "[语音]", "video": "[视频]"}
_HASH = re.compile(r"^[0-9a-f]{32}$")
_LOCK = threading.RLock()


def digest(*parts) -> str:
    return hashlib.sha256(json.dumps(parts, separators=(",", ":"), ensure_ascii=False).encode()).hexdigest()[:32]


def _epoch(item):
    stamp = utc_datetime(item.time)
    return int(stamp.timestamp()) if stamp else 0


def _mentioned(text, aliases):
    # Only an actual @name token qualifies, not an arbitrary occurrence of 我.
    if "@" not in text and "＠" not in text:
        return False
    return any(name and name not in {"我", "me", "self", "所有人", "全体成员"}
               and re.search(r"(?<![A-Za-z0-9_.+-])[@＠]" + re.escape(name) + r"(?=$|[\s，,。.!！?？：:、])", text, re.I)
               for name in aliases)


def _closed(text):
    if _NOISE.search(text) or _ACK.fullmatch(text):
        return True
    cancellations = list(_CANCEL.finditer(text))
    # “搞定了吗” is a question. “几点到？算了吧” cancels the question.
    return bool(cancellations and not _QUESTION.search(text[cancellations[-1].start():]))


def _row_text(item):
    kind = media_kind(item)
    text = (item.transcript if kind in _MEDIA else item.content) or _MEDIA.get(kind, "")
    return " ".join(str(text).split())[:2000]


def _partial(item):
    return media_kind(item) in {"会话摘要", "session_summary", "notification"} or str(item.message_id).startswith(("session_", "notification_"))


@dataclass(frozen=True)
class Candidate:
    key: str
    token: str
    conversation_id: str
    sender_id: str
    sender: str
    message_ids: tuple[str, ...]
    excerpt: str
    occurred: int
    reason: str
    priority: str
    private: bool
    manual: bool = False
    snoozed_token: str = ""

    def public(self, status, due):
        return {"key": self.key, "token": self.token, "conversation_id": self.conversation_id,
                "sender_id": self.sender_id, "sender": self.sender, "message_ids": list(self.message_ids),
                "excerpt": self.excerpt, "occurred": self.occurred, "reason": self.reason,
                "priority": self.priority, "private": self.private, "manual": self.manual,
                "status": status, "due": due}


def _candidate(source, item, turn, *, reason, priority, manual=False):
    conversation = item.conversation_id
    group = conversation.endswith("@chatroom") or item.conversation_type == "group"
    key = digest(source, conversation, item.sender_id, item.message_id if manual else "reply", manual)
    token = digest(key, item.message_id, item.time)
    return Candidate(key, token, conversation, item.sender_id, friendly_name(item.sender, identity=item.sender_id),
                     tuple(row.message_id for row in turn if row.message_id)[:8], _row_text(item)[:220],
                     _epoch(item), reason, priority, not group, manual)


def manual_candidate(source, item):
    return _candidate(source, item, [item], reason="我标记的消息", priority="normal", manual=True)


def automatic_candidates(source, messages, now, *, local_name="我", aliases=(), group_names=None):
    """Read only the unanswered tail, with a separate target for each mentioned group member."""
    turns, closed = {}, set()
    if not messages:
        return []
    group_names = group_names or {}
    for item in reversed(messages):
        occurred = _epoch(item)
        if not occurred or occurred > now:
            continue
        if occurred < now - WEEK:
            break
        if _partial(item):
            # A newer unverified summary may be our own reply. Never guess.
            break
        if str(item.type).lower() in SYSTEM_TYPE_VALUES or media_kind(item) == "system":
            if "撤回" in str(item.content):
                break
            continue
        if (not item.conversation_id or _BROADCAST.search(item.conversation_id)
                or not item.sender_id or not item.message_id or item.sender_id.endswith("@chatroom")
                or is_self(item, local_name) or item.is_self is not False):
            break
        group = item.conversation_id.endswith("@chatroom") or item.conversation_type == "group"
        if not group and turns and item.sender_id not in turns:
            break
        if group:
            # A busy member can post dozens of unrelated comments after
            # mentioning us. Only select the actual mention for the reply.
            if item.sender_id in turns or item.sender_id in closed:
                continue
            text = _row_text(item)
            if _closed(text):
                closed.add(item.sender_id)
                continue
            if (media_kind(item) not in {"text", "普通消息", "消息", "1.0", "voice"}
                    or not _mentioned(text, (*aliases, local_name, group_names.get(item.conversation_id, "")))):
                continue
        turn = turns.setdefault(item.sender_id, [])
        if len(turn) < 8:
            turn.append(item)
        if not group and len(turn) == 8:
            break
    result = []
    for turn in turns.values():
        latest = turn[0]
        group = latest.conversation_id.endswith("@chatroom") or latest.conversation_type == "group"
        for index, item in enumerate(turn):
            text = _row_text(item)
            if _closed(text):
                break
            if not text or media_kind(item) not in {"text", "普通消息", "消息", "1.0", "voice"}:
                continue
            question, request = bool(_QUESTION.search(text)), bool(_REQUEST.search(text))
            urgent = bool(_URGENT.search(text)) and not re.search(r"不(?:着急|急|用急|用着急|紧急)|慢慢来|有空再", text)
            if not (question or request or group or (urgent and re.search("急用|急需|加急|紧急|截止", text))):
                continue
            reason = "群里提到了你" if group else "有时间要求" if urgent else "请你帮个忙" if request else "对方在等答复"
            excerpt_turn = [entry for entry in reversed(turn[:index + 1]) if _epoch(entry) - _epoch(item) <= 3600]
            result.append(_candidate(source, item, excerpt_turn, reason=reason,
                                     priority="important" if urgent or group else "normal"))
            break
    return result


def _still_waiting(item, messages, record, local_name):
    """Carry a pending alarm into a new question only within the same unanswered turn."""
    original_time = record["expires"] - WEEK
    for row in reversed(messages):
        if _epoch(row) < original_time or _partial(row):
            return False
        if str(row.type).lower() in SYSTEM_TYPE_VALUES or media_kind(row) == "system":
            if "撤回" in str(row.content):
                return False
            continue
        if row.is_self is not False or is_self(row, local_name):
            return False
        if row.sender_id != item.sender_id:
            if item.private:
                return False
            continue
        if _closed(_row_text(row)):
            return False
        if digest(item.key, row.message_id, row.time) == record["token"]:
            return True
    return False


def collect_candidates(source, conversations, now, *, local_name="我", aliases=(), group_names=None, records=None):
    """Unrelated conversations cannot contribute to a reminder, even with duplicate names."""
    result = []
    records = records or {}
    saved = {key for key, rec in records.items() if rec.get("manual")}
    locations = {records[key].get("location") for key in saved}
    for messages in conversations:
        if not messages:
            continue
        manual = []
        if saved and digest(messages[-1].conversation_id) in locations:
            for row in reversed(messages):
                if not row.message_id or not row.conversation_id or not row.sender_id or _partial(row):
                    continue
                key = digest(source, row.conversation_id, row.sender_id, row.message_id, True)
                if key in saved and now - WEEK < _epoch(row) <= now:
                    candidate = manual_candidate(source, row)
                    if candidate.token == records[key]["token"]:
                        manual.append(candidate)
                        saved.discard(key)
                    if not saved:
                        break
        result.extend(manual)
        for item in automatic_candidates(source, messages, now, local_name=local_name,
                                         aliases=aliases, group_names=group_names):
            if any(saved_item.sender_id == item.sender_id and saved_item.message_ids[0] in item.message_ids
                   for saved_item in manual):
                continue
            record = records.get(item.key, {})
            if (record.get("due") and not record.get("notified") and item.token != record["token"]
                    and _still_waiting(item, messages, record, local_name)):
                item = replace(item, snoozed_token=record["token"])
            if item.snoozed_token or item.occurred >= now - AUTO_LIFETIME or (
                    item.token == record.get("token") and (record.get("due") or record.get("done"))):
                result.append(item)
    return result


class FollowUpLedger:
    """Bounded, atomic, cross-restart state. No contact IDs, snippets or message IDs on disk."""
    def __init__(self, root, clock=time.time):
        self.root = Path(root).resolve()
        self.path = self.root / "data" / "pet" / "followups.json"
        self.clock = clock

    def _load(self, now):
        try:
            state = json.loads(safe_managed_path(self.root, self.path).read_text(encoding="utf-8"))
        except FileNotFoundError:
            return {}
        if not isinstance(state, dict):
            raise ValueError("提醒记录格式错误")
        records = {}
        for key, value in state.items():
            if not (_HASH.fullmatch(key) and isinstance(value, dict)
                    and type(value.get("expires")) is int and now < value["expires"] <= now + WEEK
                    and isinstance(value.get("token"), str) and _HASH.fullmatch(value["token"])
                    and all(type(value.get(field, 0)) is int and 0 <= value.get(field, 0) < value["expires"]
                            for field in ("due", "notified", "ring"))
                    and (not value.get("manual") or _HASH.fullmatch(str(value.get("location", ""))))):
                continue
            records[key] = {k: value[k] for k in ("token", "expires", "manual", "done", "due", "notified",
                                                  "location", "ring", "important") if k in value}
        return records

    def _write(self, records):
        path = safe_managed_path(self.root, self.path)
        path.parent.mkdir(parents=True, exist_ok=True)
        temporary = safe_managed_path(self.root, path.with_suffix(".pending"))
        temporary.write_text(json.dumps(records, separators=(",", ":")), encoding="utf-8")
        os.replace(temporary, path)

    def records(self):
        with _LOCK:
            return self._load(int(self.clock()))

    def prune(self):
        with _LOCK:
            if self.path.is_file():
                records = self._load(int(self.clock()))
                if len(records) != len(json.loads(safe_managed_path(self.root, self.path).read_text(encoding="utf-8"))):
                    self._write(records)

    def update(self, candidate, action, *, delay=0, due_at=0):
        with _LOCK:
            now = int(self.clock())
            if due_at and (type(due_at) is not int or delay or action != "later" or due_at <= now):
                raise ValueError("请选择一个还没到的提醒时间。")
            records = self._load(now)
            if action == "remove" and candidate.manual:
                records.pop(candidate.key, None)
            else:
                expiry = candidate.occurred + WEEK
                if expiry <= now or candidate.occurred > now:
                    raise ValueError("这条消息已过期，请刷新。")
                due = 0
                if action == "later":
                    if not due_at and delay not in {1, 10, 30, 60, 180, 1440, -1}:
                        raise ValueError("请选择有效的提醒时间。")
                    due = due_at or now + delay * 60
                    if delay == -1:
                        tomorrow = datetime.fromtimestamp(now) + timedelta(days=1)
                        due = int(tomorrow.replace(hour=9, minute=0, second=0, microsecond=0).timestamp())
                    if due >= expiry:
                        raise ValueError("提醒时间超出原消息的 7 天保留期，请选更早的时间。")
                elif action not in {"done", "restore", "save"}:
                    raise ValueError("不支持的操作。")
                records[candidate.key] = {"token": candidate.token, "expires": expiry,
                    "manual": candidate.manual, "done": action == "done", "due": due,
                    "notified": now if action in {"save", "restore", "done"} else 0}
                if candidate.manual:
                    records[candidate.key]["location"] = digest(candidate.conversation_id)
            if len(records) > 2000:
                raise ValueError("提醒列表已满，请先清理已处理的事项。")
            self._write(records)

    def take_notice(self, candidates, settings, *, now=None, since=0):
        """Coalesce the latest turn across restarts. The renderer never receives a
        message body for a sign or Windows toast, only counts and an opaque target.
        """
        now = int(self.clock()) if now is None else now
        with _LOCK:
            records = self._load(now)
            rows = present(candidates, records, now)
            pending = [row for row in rows if row["status"] in {"open", "due"}]
            mode = settings.get("reminder_mode", "important")
            result = {"count": len(pending), "signal": None, "quiet": mode == "off" or quiet_now(settings, now)}
            if result["quiet"]:
                return result
            ready = []
            for row in pending:
                record = records.get(row["key"], {})
                previous = int(record.get("notified", 0))
                if previous and record.get("token") == row["token"]:
                    continue
                if row["status"] != "due":
                    # Do not ring for historical imports, offline catch-up or each
                    # fragment of a message typed across a few seconds.
                    if row["manual"] or row["occurred"] < since or not 5 <= now - row["occurred"] <= 15 * 60:
                        continue
                    escalated = row["priority"] == "important" and not record.get("important")
                    if previous and row["occurred"] - previous < 90 and not escalated:
                        continue
                ready.append(row)
            if not ready:
                return result
            due = any(row["status"] == "due" for row in ready)
            important = any(row["priority"] == "important" for row in ready)
            if not due and any(now - int(value.get("ring", 0)) < 25 for value in records.values()):
                return result
            for row in ready:
                key = row["key"]
                records[key] = {"token": row["token"], "expires": row["occurred"] + WEEK,
                                "done": False, "manual": row["manual"], "due": row["due"], "notified": now,
                                "ring": now, "important": row["priority"] == "important"}
                if row["manual"]:
                    records[key]["location"] = digest(row["conversation_id"])
            self._write(records)
            result["signal"] = {"kind": "due" if due else "important" if important else "reply",
                                "count": len(ready), "key": ready[0]["key"] if len(ready) == 1 else "",
                                "windows": mode == "all" or (mode == "important" and (due or important))}
            return result


def quiet_now(settings, now):
    if int(settings.get("pause_until", 0)) > now:
        return True
    if not settings.get("quiet_enabled", False):
        return False
    start, end = settings.get("quiet_start", "23:00"), settings.get("quiet_end", "08:00")
    at = datetime.fromtimestamp(now).strftime("%H:%M")
    return start <= at < end if start <= end else at >= start or at < end


def present(candidates, records, now):
    rows = []
    for item in candidates:
        record = records.get(item.key, {})
        if record.get("token") != item.token and record.get("token") != item.snoozed_token:
            if item.manual:
                continue
            record = {}
        due = int(record.get("due", 0))
        status = "done" if record.get("done") else "later" if due > now else "due" if due else "open"
        rows.append(item.public(status, due))
    rows.sort(key=lambda row: (row["status"] == "done", row["status"] == "later",
                              -int(row["status"] == "due"), -int(row["priority"] == "important"),
                              row["due"] if row["status"] == "later" else -row["occurred"]))
    return rows
