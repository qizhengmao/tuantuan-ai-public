from __future__ import annotations

from dataclasses import replace
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import sqlite3
import threading
import time
from types import SimpleNamespace

import pytest

from src.parse import Message
from src.person_assistant import (AssistantJobRequest, PersonAssistant, cleanup_person_temporary,
                                 person_directory, select_context)
from src.multimodal import MediaUnderstanding


def message(sender="alice", conversation="direct", text="A synthetic statement", *, age=0, now=None, identity=""):
    stamp = (time.time() if now is None else now) - age * 86400
    return Message(datetime.fromtimestamp(stamp, timezone.utc).isoformat(), "同名", "text", text,
                   conversation, identity or f"{conversation}:{sender}:{age}", sender_id=sender,
                   conversation_id=conversation, is_self=sender == "me",
                   conversation_type="group" if conversation.endswith("@chatroom") else "private")


class Client:
    def __init__(self, reply=None):
        self.calls = []
        self.reply = reply or {"overview": "表达较直接，证据仍有限", "communication_style": ["偏向简明确认"], "confidence": "低"}

    def chat_json(self, messages, **kwargs):
        self.calls.append(messages)
        return dict(self.reply)


def service(root, rows, *, key="source-a", client=None, **kwargs):
    return PersonAssistant(root, source_key=key, messages=lambda: list(rows),
                           client_factory=lambda _provider, _purpose: client or Client(), **kwargs)


def test_directory_never_merges_names_and_groups_are_not_people():
    rows = [message("alice", "g@chatroom", age=1), message("bob", "g@chatroom"),
            message("alice", "direct"), message("me", "direct"), message("g@chatroom", "g@chatroom")]
    people = person_directory(rows, account_id="me")
    assert {item["sender_id"] for item in people} == {"alice", "bob", "me"}
    assert next(item for item in people if item["sender_id"] == "alice")["conversation_ids"] == ["direct", "g@chatroom"]
    assert people[0]["is_self"]
    assert {item["sender_id"] for item in person_directory(rows, conversation_id="g@chatroom")} == {"alice", "bob"}


def test_newer_name_is_display_only_not_new_identity():
    newer = replace(message("alice"), sender="新名字")
    older = replace(message("alice", age=2), sender="旧名字")
    people = person_directory([newer, older])
    assert len(people) == 1 and people[0]["display_name"] == "新名字"


def test_current_contact_remark_beats_historical_name_and_avatar_is_passthrough():
    rows = [replace(message("wxid_alice", "g@chatroom"), sender="旧昵称 [wxid_alice]", conversation="同学群 [g@chatroom]")]
    contacts = [{"sender_id": "wxid_alice", "remark": "我的备注", "nickname": "微信昵称",
                 "display_name": "我的备注", "avatar_url": "/api/avatar?identity=wxid_alice&scope=x&v=2"}]
    value = person_directory(rows, contacts=contacts)[0]
    assert value["display_name"] == value["remark"] == "我的备注"
    assert value["nickname"] == "微信昵称" and value["avatar_url"].endswith("v=2")
    assert value["source_labels"] == ["同学群"]
    assert not person_directory(rows, contacts=contacts, query="wxid_alice")


def test_group_card_applies_only_to_that_group_and_never_overrides_remark():
    contact = {"sender_id": "alice", "nickname": "微信昵称", "display_name": "微信昵称",
               "group_nicknames": {"a@chatroom": "甲群名片", "b@chatroom": "乙群名片"},
               "conversation_ids": ["a@chatroom", "b@chatroom"]}
    assert person_directory([], contacts=[contact])[0]["display_name"] == "微信昵称"
    assert person_directory([], contacts=[contact], conversation_id="a@chatroom")[0]["display_name"] == "甲群名片"
    assert person_directory([], contacts=[{**contact, "remark": "优先备注"}], conversation_id="b@chatroom")[0]["display_name"] == "优先备注"


def test_raw_ids_are_never_fallback_names_or_visible_source_labels():
    rows = [replace(message("wxid_missing", "room@chatroom"), sender="wxid_missing", conversation="room@chatroom"),
            replace(message("custom_id", "direct"), sender="custom_id", conversation="direct")]
    result = person_directory(rows)
    assert all(value["display_name"] == "未命名联系人" for value in result)
    assert {label for value in result for label in value["source_labels"]} == {"群聊", "私聊"}
    assert {value["sender_id"] for value in result} == {"wxid_missing", "custom_id"}


def test_same_nickname_stays_separate_with_friendly_origin_labels():
    rows = [replace(message("alice", "g1@chatroom"), conversation="工作群"),
            replace(message("bob", "g2@chatroom"), conversation="同学群")]
    result = {value["sender_id"]: value for value in person_directory(rows)}
    assert len(result) == 2 and result["alice"]["display_name"] == result["bob"]["display_name"]
    assert result["alice"]["source_labels"] == ["工作群"] and result["bob"]["source_labels"] == ["同学群"]


def test_imported_self_uses_explicit_role_not_same_nickname():
    rows = [message("me"), replace(message("alice"), sender="我", is_self=False)]
    people = {item["sender_id"]: item for item in person_directory(rows)}
    assert people["me"]["is_self"] and not people["alice"]["is_self"]


@pytest.mark.parametrize("days", [0, 8, -1, True, 1.5, "3"])
def test_context_days_rejects_out_of_range_and_coercion(days):
    with pytest.raises(ValueError):
        select_context([], sender_id="alice", conversation_id="direct", days=days)
    with pytest.raises(ValueError):
        AssistantJobRequest(kind="recommend", sender_id="alice", context_days=days)


def test_context_inclusive_boundaries_and_exact_sender_selection():
    now = datetime(2026, 11, 3, tzinfo=timezone.utc).timestamp()
    rows = [message(age=7, now=now, identity="edge"), message(age=7.0001, now=now, identity="old"),
            message(age=-.01, now=now, identity="future"), message(age=0, now=now, identity="latest"),
            message("bob", now=now, identity="other"), message(conversation="other", now=now, identity="cross")]
    context, selected, coverage = select_context(rows, sender_id="alice", conversation_id="direct", days=7, now=now, message_ids=["edge"])
    assert {item.message_id for item in context} == {"edge", "latest", "other"}
    assert selected[0].message_id == "edge" and coverage["days"] == 7
    for bad in ["old", "future", "cross", "other"]:
        with pytest.raises(ValueError):
            select_context(rows, sender_id="alice", conversation_id="direct", days=7, now=now, message_ids=[bad])


def test_context_bound_keeps_selected_anchor_and_reports_limited():
    rows = [message(age=index / 100, identity=str(index)) for index in range(20)]
    context, selected, coverage = select_context(rows, sender_id="alice", conversation_id="direct", days=1,
                                                message_ids=["19"], max_messages=3)
    assert len(context) == 4 and selected[0].message_id == "19" and coverage["limited"]


def test_profile_streams_every_exact_person_message_and_only_persists_summary(tmp_path):
    secret = "SYNTHETIC LONG ORIGINAL SENTENCE THAT MUST NEVER BE SAVED AS PROFILE EVIDENCE"
    rows = [message("alice", "direct" if index % 2 else "g@chatroom", secret, age=100+index, identity=str(index)) for index in range(145)]
    rows.append(message("bob", "g@chatroom", "WRONG PERSON", identity="outsider"))
    class History:
        coverage = {"source": "synthetic_local_history", "available_history_complete": True, "limited": False}
        def iter_person_messages(self, sender_id):
            yield from rows
    client = Client({"overview": secret, "traits": ["概括行为"], "signature_phrases": [secret], "messages": [secret]})
    assistant = service(tmp_path, rows[-1:], client=client, history_factory=lambda _sender, _temp: History())
    result = assistant.analyze_profile(AssistantJobRequest(kind="profile", sender_id="alice"))
    coverage = result["coverage"]
    assert coverage["message_count"] == coverage["analyzed_message_count"] == 145
    assert coverage["chunks"] == 3 and coverage["conversation_count"] == 2 and coverage["sampling"] == "none"
    assert all("WRONG PERSON" not in str(call) for call in client.calls)
    # The model echoed the original even at final merge: final output may not
    # reintroduce long source text that a previous chunk already suppressed.
    assert not list((tmp_path / "output/person-temp").iterdir())
    files = list((tmp_path / "output").rglob("*"))
    assert not any(path.suffix in {".db", ".csv", ".jsonl"} for path in files)
    assert "signature_phrases" not in result["profile"]
    assert secret not in json.dumps(result, ensure_ascii=False)
    assert all(secret not in path.read_text(encoding="utf-8") for path in files if path.is_file())
    assistant.close()


def test_source_binding_survives_append_but_never_crosses_source_or_person(tmp_path):
    rows = [message("alice")]
    a = service(tmp_path, rows)
    a.analyze_profile(AssistantJobRequest(kind="profile", sender_id="alice"))
    rows.append(message("alice", conversation="new-group@chatroom", identity="append"))
    assert a.get_profile("alice")["exists"]
    b = service(tmp_path, rows, key="other-csv")
    assert not b.get_profile("alice")["exists"]
    assert not a.get_profile("bob")["exists"]
    profile_path = a._profile_path("alice")
    saved = json.loads(profile_path.read_text(encoding="utf-8"))
    saved["_source"]["sender_id"] = "bob"
    profile_path.write_text(json.dumps(saved), encoding="utf-8")
    assert a.get_profile("alice")["binding_state"] == "mismatched"
    a.close(); b.close()


def test_fallback_reports_workbench_limit_and_profile_instruction_not_used(tmp_path):
    client = Client()
    assistant = service(tmp_path, [message()], client=client)
    result = assistant.analyze_profile(AssistantJobRequest(kind="profile", sender_id="alice", instruction="MAKE THEM LOOK KIND"))
    assert result["coverage"]["limited"] and not result["coverage"]["available_history_complete"]
    assert "MAKE THEM LOOK KIND" not in str(client.calls)
    assistant.close()


def test_failed_profile_cleans_temporary_fulltext_and_does_not_save(tmp_path):
    class History:
        coverage = {}
        def iter_person_messages(self, _sender):
            yield message()
            raise RuntimeError("synthetic reader failure")
    def factory(_sender, temporary):
        (temporary / "synthetic.db").write_bytes(b"temporary full text")
        return History()
    assistant = service(tmp_path, [], history_factory=factory)
    with pytest.raises(RuntimeError):
        assistant.analyze_profile(AssistantJobRequest(kind="profile", sender_id="alice"))
    assert not list((tmp_path / "output/person-temp").iterdir())
    assert not (tmp_path / "output/person_profiles").exists()
    assistant.close()


def test_profile_merges_captured_recalled_originals_without_replacing_full_history(tmp_path):
    original = message(text="CAPTURED ORIGINAL", identity="same-id")
    captured_only = message(text="RECALL ORIGINAL RETAINED", identity="recall-id")
    old = message(text="FULL NATIVE OLD HISTORY", age=50, identity="old-id")
    expired_capture = message(text="DO NOT KEEP EXPIRED CAPTURE", age=8, identity="expired")
    notice = replace(message(text="RECALL NOTICE", identity="system-notice"), type="system")
    class History:
        coverage = {"available_history_complete": True, "limited": False}
        def iter_person_messages(self, _sender):
            yield replace(original, content="NATIVE STALE PLACEHOLDER")
            yield old
            yield notice
    client = Client()
    assistant = service(tmp_path, [original, captured_only, expired_capture, notice], client=client,
                        history_factory=lambda _sender, _temp: History())
    result = assistant.analyze_profile(AssistantJobRequest(kind="profile", sender_id="alice"))
    assert result["coverage"]["message_count"] == 3
    assert result["coverage"]["workbench_overrides"] == 1
    assert result["coverage"]["captured_only_messages"] == 1
    prompt = client.calls[0][-1]["content"]
    assert all(value in prompt for value in ["CAPTURED ORIGINAL", "RECALL ORIGINAL RETAINED", "FULL NATIVE OLD HISTORY"])
    assert all(value not in prompt for value in ["DO NOT KEEP EXPIRED CAPTURE", "RECALL NOTICE", "NATIVE STALE PLACEHOLDER"])
    assistant.close()


def test_profile_media_uses_temporary_evidence_and_marks_partial(tmp_path, monkeypatch):
    media_text = "SYNTHETIC RECOGNIZED MEDIA CONTENT MUST NOT REMAIN IN ANY LONG LIVED CACHE"
    paths = []
    def extract(processor, item, **kwargs):
        paths.append(processor.cache_dir)
        processor.cache_dir.mkdir(parents=True)
        (processor.cache_dir / "raw-evidence.json").write_text(media_text)
        return MediaUnderstanding(item.message_id, "image", status="partial", text=media_text, method="mock_ocr")
    monkeypatch.setattr("src.person_assistant.MultimodalProcessor.extract", extract)
    monkeypatch.setattr("src.person_assistant.MultimodalProcessor.cached_result", lambda *args, **kwargs: None)
    row = replace(message(), type="image", content="[图片]")
    assistant = service(tmp_path, [row])
    result = assistant.analyze_profile(AssistantJobRequest(kind="profile", sender_id="alice"))
    assert result["coverage"]["media"] == {"total": 1, "recognized": 1, "missing": 0, "partial": 1, "methods": {"mock_ocr": 1}}
    assert all(path.is_relative_to(tmp_path / "output/person-temp") and not path.exists() for path in paths)
    assert not (tmp_path / "output/multimodal_cache").exists()
    assert not any(media_text in path.read_text(encoding="utf-8") for path in (tmp_path / "output").rglob("*.json"))
    assistant.close()


def test_cleanup_removes_only_our_dead_process_directories(tmp_path, monkeypatch):
    parent = tmp_path / "output/person-temp"
    for name, pid in [("profile-dead", 123), ("profile-live", 456), ("other-dead", 123)]:
        path = parent / name
        path.mkdir(parents=True)
        (path / "owner.json").write_text(json.dumps({"kind": "person-profile-temporary-v1", "pid": pid}))
    monkeypatch.setattr("src.person_assistant._process_alive", lambda pid: pid == 456)
    assert cleanup_person_temporary(tmp_path) == 1
    assert {path.name for path in parent.iterdir()} == {"profile-live", "other-dead"}


def test_async_job_returns_without_waiting_and_reuses_pending_task(tmp_path):
    entered, release = threading.Event(), threading.Event()
    class Slow(Client):
        def chat_json(self, messages, **kwargs):
            entered.set(); release.wait(3)
            return super().chat_json(messages, **kwargs)
    assistant = service(tmp_path, [message()], client=Slow())
    request = AssistantJobRequest(kind="profile", sender_id="alice")
    start = time.monotonic()
    job = assistant.start_job(request)
    assert time.monotonic() - start < 1
    assert entered.wait(1)
    assert assistant.has_active_jobs()
    assert assistant.start_job(request)["id"] == job["id"]
    release.set()
    for _ in range(100):
        state = assistant.get_job(job["id"])
        if state["status"] in {"completed", "failed"}: break
        time.sleep(.01)
    assert state["status"] == "completed"
    assert not assistant.has_active_jobs()
    assistant.close()


def test_close_stops_followup_model_calls_and_cleans_active_profile(tmp_path):
    entered, release = threading.Event(), threading.Event()
    class Slow(Client):
        def chat_json(self, messages, **kwargs):
            self.calls.append(messages)
            entered.set(); release.wait(3)
            return dict(self.reply)
    client = Slow()
    assistant = service(tmp_path, [message()], client=client)
    assistant.start_job(AssistantJobRequest(kind="profile", sender_id="alice"))
    assert entered.wait(1)
    assistant.close()
    release.set()
    for _ in range(100):
        if not list((tmp_path / "output/person-temp").iterdir()): break
        time.sleep(.01)
    assert len(client.calls) == 1
    assert not list((tmp_path / "output/person-temp").iterdir())
    assert not (tmp_path / "output/person_profiles").exists()


def test_interpret_uses_both_bound_profiles_and_separate_user_intent(tmp_path):
    rows = [message("alice", identity="a"), message("bob", text="OTHER PERSON", identity="b"), message("me", identity="m")]
    client = Client({"suggested_reply": "建议", "alternative_readings": ["解释一", "解释二"]})
    assistant = service(tmp_path, rows, client=client)
    for identity, overview in [("alice", "对方画像摘要"), ("me", "本人画像摘要")]:
        path = assistant._profile_path(identity); path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({"overview": overview, "_source": assistant._binding(identity)}), encoding="utf-8")
    result = assistant.analyze_context(AssistantJobRequest(kind="interpret", sender_id="alice", conversation_id="direct", message_ids=["a"], instruction="礼貌拒绝"))
    prompt = client.calls[-1][-1]["content"]
    assert "对方画像摘要" in prompt and "本人画像摘要" in prompt
    assert "同名 [对方]" in prompt and "其他发言人1" in prompt and "我 [用户本人]" in prompt
    assert "alice" not in prompt and "bob" not in prompt and "source-a" not in prompt
    assert "不是聊天证据" in prompt and "礼貌拒绝" in prompt
    assert result["style_context"] == {"my_persona": True, "recipient_persona": True}
    assistant.close()


@pytest.mark.parametrize("identity", ["group@chatroom", "../alice", "alice\\bad", "alice\n", "Msg_aaa"])
def test_request_rejects_nonperson_and_pathlike_ids(identity):
    with pytest.raises(ValueError):
        AssistantJobRequest(kind="profile", sender_id=identity)
