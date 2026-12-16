"""Synthetic-only tests for the daily inbox and its native/app boundaries."""
from dataclasses import replace
from datetime import datetime
import io
import json
from pathlib import Path
import threading

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from src.followup_api import Action, Inbox, create_router
from src.followups import (AUTO_LIFETIME, WEEK, FollowUpLedger, automatic_candidates,
                           collect_candidates, digest, manual_candidate, present, quiet_now)
from src.parse import Message
from src.pet_reminders import ReminderWorker, public_notice
from src.pet_settings import PetSettingsStore

NOW = int(datetime(2026, 4, 2, 17).timestamp())
SCOPE = digest("sample", "owner")


def row(text="这周五方便吗？", *, ago=12, identity="peer", group="", mid="id1", mine=False,
        kind="text", transcript=""):
    return Message(time=str(NOW-ago), sender="我" if mine else "小橙", type=kind, content=text,
                   conversation="设计组" if group else "小橙", message_id=mid, transcript=transcript,
                   conversation_id=group or identity, sender_id=identity, is_self=mine,
                   conversation_type="group" if group else "direct")


@pytest.mark.parametrize("text", ["好的", "收到！", "谢谢啦", "没事了", "不用再回复", "我马上到",
                                  "我刚刚已经找到了", "验证码 001，尽快确认", "请看一下，算了吧",
                                  "不着急", "自动回复：有什么事吗", "我今天下班就走了"])
def test_filters_noise(text):
    assert not automatic_candidates(SCOPE, [row(text)], NOW)


@pytest.mark.parametrize("text", ["解决了吗？", "文档找到了没", "确定不用回复吗", "搞定了？"])
def test_status_questions_are_not_cancellations(text):
    assert automatic_candidates(SCOPE, [row(text)], NOW)
    assert not automatic_candidates(SCOPE, [row(text+" 算了吧")], NOW)


def test_snooze_waits_through_followup_but_never_an_intervening_reply(tmp_path):
    ledger = FollowUpLedger(tmp_path, lambda: NOW)
    first = row(ago=60)
    more = row("几点到？", mid="new", ago=8)
    original = automatic_candidates(SCOPE, [first], NOW)[0]
    ledger.update(original, "later", delay=10)
    record = ledger.records()
    items = collect_candidates(SCOPE, [[first, more]], NOW, records=record)
    assert items[0].token != original.token and items[0].message_ids == ("new",)
    assert present(items, record, NOW)[0]["status"] == "later"
    assert not ledger.take_notice(items, {})["signal"]
    for interruption in [row("好的", mine=True), row("没事了"), row("谢谢你"), row(mine=None)]:
        new = collect_candidates(SCOPE, [[first, interruption, more]], NOW, records=record)
        assert present(new, record, NOW)[0]["status"] == "open"
    assert ledger.take_notice(items, {}, now=NOW+600)["signal"]["kind"] == "due"
    assert not ledger.take_notice(items, {}, now=NOW+601)["signal"]


@pytest.mark.parametrize("newer", [row("行", mine=True), row("我找到了"), row("谢谢你"),
                                    row(kind="session_summary"), row(mine=None),
                                    row("撤回了一条消息", kind="系统"), row(identity="")])
def test_newer_reply_or_uncertainty_suppresses_prior_prompt(newer):
    assert not automatic_candidates(SCOPE, [row(), replace(newer, message_id="last")], NOW)


def test_busy_group_keeps_mentions_from_before_other_speakers():
    group = "busy@chatroom"
    items = [row("@小宇 周六有空吗？", group=group, ago=300)]
    items.extend(row("路线记录", group=group, mid=f"other{i}", identity=f"user{i}", ago=120-i)
                 for i in range(110))
    found = automatic_candidates(SCOPE, items, NOW, aliases=["小宇"])
    assert [item.message_ids for item in found] == [("id1",)]
    for i in range(20):
        items.append(row("说起另外一件事", group=group, mid=f"chat{i}", ago=10))
    found = automatic_candidates(SCOPE, items, NOW, aliases=["小宇"])
    assert [item.message_ids for item in found] == [("id1",)]
    items.append(row("@小宇 没事了，我找到了", group=group, mid="cancel", ago=1))
    assert not automatic_candidates(SCOPE, items, NOW, aliases=["小宇"])


def test_voice_replies_group_mentions_and_identity():
    a = row(kind="voice", transcript="请尽快回复", identity="p")
    b = row("后天有空吗？", identity="q")
    c = row("你明天来吗？", identity="r", group="work@chatroom")
    d = row("@小宇\u2005看看这个", group="work@chatroom", identity="s", mid="two")
    e = row("@小宇航 过来吗？", group="work@chatroom", identity="t")
    result = collect_candidates(SCOPE, [[a], [b], [c, d, e]], NOW, aliases=("小宇",))
    assert [item.sender_id for item in result] == ["p", "q", "s"]
    assert len({i.key for i in result}) == 3
    assert [i.priority for i in result] == ["important", "normal", "important"]
    assert result[0].excerpt == a.transcript
    assert result[2].message_ids == ("two",)
    assert not collect_candidates(SCOPE, [[row(identity="filehelper")], [row(identity="gh_ad")]], NOW)
    assert not collect_candidates(SCOPE, [[c, d, e]], NOW)
    assert automatic_candidates(SCOPE, [d], NOW, group_names={"work@chatroom": "小宇"})
    assert automatic_candidates(SCOPE, [row("请尽快回复，不急")], NOW)[0].priority == "normal"


def test_done_is_bound_to_one_turn_and_remains_private(tmp_path):
    ledger = FollowUpLedger(tmp_path, lambda: NOW)
    old = row(identity="other", mid="personal-id")
    task = automatic_candidates(SCOPE, [old], NOW)[0]
    ledger.update(task, "done")
    records = FollowUpLedger(tmp_path, lambda: NOW).records()
    assert present([task], records, NOW)[0]["status"] == "done"
    new = automatic_candidates(SCOPE, [old, row("几点到？", identity="other", mid="new")], NOW)[0]
    assert task.key == new.key and task.token != new.token
    assert present([new], records, NOW)[0]["status"] == "open"
    assert not any(value in ledger.path.read_text() for value in ("小橙", "personal-id", "other", "方便"))
    ledger.update(task, "restore")
    assert ledger.take_notice([task], {})["signal"] is None
    assert not FollowUpLedger(tmp_path, lambda: NOW+WEEK).records()
    FollowUpLedger(tmp_path, lambda: NOW+WEEK).prune()
    assert json.loads(ledger.path.read_text()) == {}


def test_reminder_modes_catchup_restart_and_merging(tmp_path):
    now = [NOW]
    ledger = FollowUpLedger(tmp_path, lambda: now[0])
    items = collect_candidates(SCOPE, [[row()], [row("能否尽快回复？", identity="second")]], NOW)
    silent = ledger.take_notice(items, {"reminder_mode": "off"})
    assert silent["quiet"] and not silent["signal"] and not ledger.records()
    assert not ledger.take_notice(items, {}, since=NOW-10)["signal"]
    assert ledger.take_notice(items, {})["signal"] == {
        "kind": "important", "count": 2, "key": "", "windows": True}
    assert not FollowUpLedger(tmp_path, lambda: NOW).take_notice(items, {})["signal"]
    new = automatic_candidates(SCOPE, [row("明天来吗？", mid="new", ago=4)], NOW)
    now[0] += 126
    assert not ledger.take_notice(new, {})["signal"]  # one fast burst, not a delayed duplicate
    assert not collect_candidates(SCOPE, [[row()]], NOW+AUTO_LIFETIME, records=ledger.records())
    now[0] = NOW
    ledger.update(items[0], "later", delay=10)
    assert ledger.take_notice(items, {})["count"] == 1
    now[0] += 600
    assert not ledger.take_notice(items, {"pause_until": NOW+700})["signal"]
    now[0] += 1400
    assert ledger.take_notice(items, {}, since=now[0])["signal"] == {
        "kind": "due", "count": 1, "key": items[0].key, "windows": True}
    assert not ledger.take_notice(items, {})["signal"]
    assert not collect_candidates(SCOPE, [[row(), row(mine=True)]], NOW, records=ledger.records())


@pytest.mark.parametrize("mode,windows", [("important", False), ("sign", False), ("all", True)])
def test_regular_uses_only_sign_by_default(tmp_path, mode, windows):
    task = automatic_candidates(SCOPE, [row()], NOW)
    result = FollowUpLedger(tmp_path, lambda: NOW).take_notice(task, {"reminder_mode": mode})
    assert result["signal"]["kind"] == "reply" and result["signal"]["windows"] is windows
    assert all(x not in json.dumps(result, ensure_ascii=False) for x in ["peer", "小橙", "方便", "id1"])


def test_manual_reminder_is_independent_of_new_messages(tmp_path):
    now = [NOW]
    ledger = FollowUpLedger(tmp_path, lambda: now[0])
    message = row(ago=3*86400)
    task = manual_candidate(SCOPE, message)
    ledger.update(task, "later", delay=-1)
    items = collect_candidates(SCOPE, [[message, row(mine=True)]], NOW, records=ledger.records())
    assert items == [task]
    due = ledger.records()[task.key]["due"]
    assert datetime.fromtimestamp(due) == datetime(2026, 4, 3, 9)
    now[0] = due
    assert ledger.take_notice(items, {})["signal"]["windows"]
    assert collect_candidates(SCOPE, [[message]], due, records=ledger.records()) == items
    assert not collect_candidates("other", [[message]], due, records=ledger.records())
    ledger.update(task, "remove")
    assert not ledger.records()
    with pytest.raises(ValueError):
        ledger.update(manual_candidate(SCOPE, row(ago=WEEK-8)), "later", delay=60)


def test_quiet_hours_and_settings_validation(tmp_path):
    store = PetSettingsStore(tmp_path)
    for key, value in [("quiet_start", "25:17"), ("quiet_end", "9"), ("quiet_enabled", 1),
                       ("reminder_mode", "nope"), ("mention_name", "a\nb"), ("pause_until", True),
                       ("reply_tone", "unknown")]:
        with pytest.raises(ValueError):
            store.save({key: value})
    settings = store.save({"mention_name": "@小宇", "quiet_enabled": True, "reply_tone": "short"})["settings"]
    assert settings["mention_name"] == "小宇"
    hours = [quiet_now(settings, datetime(2026, 4, 2, h).timestamp()) for h in (22, 23, 0, 7, 8, 14)]
    assert hours == [False, True, True, True, False, False]
    assert quiet_now({**settings, "quiet_start": "12:00", "quiet_end": "19:00"}, NOW)


@pytest.fixture
def local(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    messages = [row()]
    store = {"by_conversation": {"小橙": messages}, "revision": 0,
             "identities": {"conversation": {"keys": {"peer": "小橙"}}}}
    now = [NOW-20]
    inbox = Inbox(lambda: (store, SCOPE, "我", (), {}), clock=lambda: now[0])
    now[0] = NOW
    app = FastAPI()
    changes = []
    app.include_router(create_router(inbox, lambda: {}, changes.append, threading.RLock()))
    with TestClient(app, base_url="http://127.0.0.1:8765") as client:
        yield client, store, changes, now


def test_local_api_stale_guard_and_source_isolation(local):
    client, store, changes, now = local
    data = client.get("/api/followups").json()
    assert data["scope"] == SCOPE
    item = data["items"][0]
    target = dict(action="later", delay=10, key=item["key"], token=item["token"], scope=SCOPE)
    assert client.post("/api/followups", json=target, headers={"Origin": "https://other.invalid"}).status_code == 403
    assert client.post("/api/followups", json={**target, "scope": digest("x")}).status_code == 409
    assert client.post("/api/followups", json=target).status_code == 200
    assert client.get("/api/followups").json()["items"][0]["status"] == "later"
    assert changes == ["followups"]
    now[0] += 601
    assert client.post("/api/followups/pulse").json()["signal"]["kind"] == "due"
    assert client.post("/api/followups/pulse").json()["signal"] is None
    store["by_conversation"]["小橙"].append(row(mid="new", ago=0))
    store["revision"] += 1
    assert client.post("/api/followups", json=target).status_code == 409
    assert client.patch("/api/pet/settings", json={"skin_id": "../escape"}).status_code == 400
    assert client.patch("/api/pet/settings", json={"skin_id": "builtin-ling"}).status_code == 200
    assert client.patch("/api/pet/settings", json={"reminder_mode": "sign"}).status_code == 200
    assert changes[-1] == "pet_settings"


def test_exact_due_time_survives_a_restart_and_rejects_stale_or_conflicting_input(local):
    client, _, _, now = local
    item = client.get("/api/followups").json()["items"][0]
    target = dict(action="later", key=item["key"], token=item["token"], scope=SCOPE)
    for invalid in ({"due_at": NOW-1}, {"due_at": NOW+WEEK}, {"due_at": NOW+600, "delay": 10},
                    {"due_at": NOW+600, "action": "done"}):
        assert client.post("/api/followups", json={**target, **invalid}).status_code == 400
    stamp = NOW + 345
    assert client.post("/api/followups", json={**target, "due_at": stamp}).status_code == 200
    reopened = FollowUpLedger(Path.cwd(), lambda: now[0])
    assert reopened.records()[item["key"]]["due"] == stamp
    now[0] = stamp - 1
    assert not client.post("/api/followups/pulse").json()["signal"]
    now[0] = stamp
    assert client.post("/api/followups/pulse").json()["signal"]["windows"]
    assert not client.post("/api/followups/pulse").json()["signal"]


def test_manual_api_and_duplicate_selection(local):
    client, store, _, now = local
    target = dict(action="later", delay=10, conversation_id="peer", sender_id="peer", message_id="id1", scope=SCOPE)
    assert client.post("/api/followups", json={**target, "sender_id": "other"}).status_code == 409
    assert client.post("/api/followups", json=target).status_code == 200
    items = client.get("/api/followups").json()["items"]
    assert len(items) == 1 and items[0]["manual"] and items[0]["status"] == "later"


def test_paste_mode_no_implicit_history_and_redacted_failures(local, monkeypatch):
    from src import quick_drafts as drafts
    client = local[0]
    calls = []
    monkeypatch.setattr(drafts, "provider_model", lambda *a, **k: "dummy")
    monkeypatch.setattr(drafts, "create_ai_client", lambda *a, **k: object())
    monkeypatch.setattr(drafts, "simulate_chat_reply", lambda **k: calls.append(k) or {"reply": "试试看"})
    payload = {"kind": "recommend", "text": "   明天开会吗？   ", "instruction": "简单一点"}
    assert client.post("/api/assistant/paste", json=payload, headers={"Origin": "https://other.invalid"}).status_code == 403
    assert not calls
    result = client.post("/api/assistant/paste", json=payload)
    assert result.json() == {"reply": "试试看", "paste_only": True}
    assert calls[0]["user_message"] == "明天开会吗？"
    assert not set(calls[0]) & {"persona", "my_persona", "my_reply_samples", "recent_messages"}
    assert client.post("/api/assistant/paste", json={**payload, "text": " "}).status_code == 422
    def fail(*args, **kwargs):
        raise Exception("sensitive text")
    monkeypatch.setattr(drafts, "translate_message", fail)
    result = client.post("/api/assistant/paste", json={**payload, "kind": "interpret"})
    assert result.status_code == 502 and "sensitive" not in result.text


def test_worker_is_loopback_only_bounded_and_redacts_unknown_fields():
    for url in ("https://outside.invalid", "http://localhost.example.com", "http://user@localhost"):
        with pytest.raises(ValueError):
            ReminderWorker(url, print)
    events = []
    payload = {"count": 1, "signal": None, "secret": "discard me"}
    class Opener:
        def open(self, request, timeout):
            assert request.full_url == "http://127.0.0.1:8765/api/followups/pulse"
            assert request.get_method() == "POST" and timeout < 5
            return io.BytesIO(json.dumps(payload).encode())
    worker = ReminderWorker("http://127.0.0.1:8765/", events.append, opener=Opener())
    worker.check_once()
    worker.check_once()
    assert events == [{"count": 1, "signal": None, "quiet": False}]
    payload["signal"] = {"kind": "due", "key": SCOPE, "count": 1, "windows": True, "label": "private"}
    worker.check_once()
    assert len(events) == 2 and "private" not in str(events)
    with pytest.raises(ValueError):
        public_notice({**payload, "signal": {**payload["signal"], "key": "bad"}})
    worker.close()
