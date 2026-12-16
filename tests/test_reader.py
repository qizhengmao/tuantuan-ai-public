"""Local import boundaries, using a disposable library and imaginary messages."""
from __future__ import annotations

from datetime import datetime, timedelta

from fastapi import FastAPI
from fastapi.testclient import TestClient
import pytest

from src import reader_api
from src.history_sync import HistorySync
from src.login_start import LoginPreferences

TIME = (datetime.now() - timedelta(days=3)).replace(microsecond=0).isoformat()


@pytest.fixture
def reader(tmp_path):
    sync = HistorySync(tmp_path, {})
    assert sync.run()["stage"] == "empty"
    app = FastAPI()
    app.include_router(reader_api.make_router(lambda: sync))
    with TestClient(app, base_url="http://127.0.0.1:8766") as http:
        http.headers["X-History-Scope"] = sync.library().scope
        yield sync, http
    sync.close()


def message(text="走，去散步", mine=False, **fields):
    return {"text": text, "time": TIME, "mine": mine, **fields}


def batch(*rows, **fields):
    return {"name": "小河", "group": False, "batch": "a"*32, "reviewed": True,
            "rows": list(rows or [message(), message("走", True)]), **fields}


def save(http, payload, code=200):
    r = http.post("/api/reader/save", json=payload)
    assert r.status_code == code, r.text[:200]
    return r.json()


def rooms(http):
    return http.get("/api/reader/rooms").json()["rooms"]


def test_reviewed_new_room_retry_existing_and_identical_text(reader):
    sync, client = reader
    assert not rooms(client)
    data = batch(message("好"), message("好"), message("收到", True))
    first = save(client, data)
    assert first["added"] == 3 and not first["skipped"]
    assert save(client, data)["skipped"] == 3
    old = first["room"]
    later = save(client, batch(*data["rows"], message("出发", True), room=old, batch="b"*32))
    assert later == {"added": 1, "skipped": 3, "count": 4, "room": old}
    summary = sync.run()
    assert summary["total"] == 4 and summary["conversations"] == 1
    assert rooms(client)[0]["count"] == 4
    entries = list(sync.library().rows(since=1))
    assert len([m for m in entries if m.content=="好"]) == 2
    assert {m.sender_id for m in entries if m.is_self} == {sync.library().owner}
    assert {m.sender_id for m in entries if not m.is_self} == {old}
    fresh = HistorySync(sync.root, {})
    try:
        assert fresh.run()["total"] == 4
        assert len(list(fresh.library().rows(since=1))) == 4
    finally:
        fresh.close()


def test_same_name_does_not_mean_same_person(reader):
    sync, client = reader
    first = save(client, batch())
    second = save(client, batch(batch="b"*32))
    assert first["room"] != second["room"]
    assert len(rooms(client)) == 2
    assert len({r.sender_id for r in sync.library().rows(since=1) if not r.is_self}) == 2
    save(client, batch(room=first["room"], name="另一个人"), 400)
    save(client, batch(room=first["room"], group=True), 400)
    save(client, batch(room="visible-" + "e"*24), 400)
    assert sync.library().stats()["total"] == 4


def test_group_names_scoped_to_room_and_media_placeholders(reader):
    sync, client = reader
    people = [message("[图片]", sender="小云"), message("[视频]", sender="小月"),
              message("[语音]", True), message("出发", sender="小云")]
    for letter in "ab":
        assert save(client, batch(*people, name="周末小组", group=True, batch=letter*32))["room"].endswith("@chatroom")
    rows = list(sync.library().rows(since=1))
    assert len({m.sender_id for m in rows if not m.is_self}) == 4
    assert all(m.conversation_type == "group" and not m.media_path for m in rows)
    assert {m.type for m in rows} == {"image", "text", "video", "voice"}
    for who in ("我", "", "未确认", "对方", "群成员"):
        save(client, batch(message(sender=who), group=True), 400)


@pytest.mark.parametrize("change", [
    {"reviewed": False}, {"reviewed": 1}, {"group": "yes"}, {"name": ""},
    {"name": "x\u202efoo"}, {"room": "../../"}, {"batch": "bad"}, {"rows": []},
    {"rows": [message(), message(mine=None)]}, {"rows": [message(), message(mine=0)]},
    {"rows": [message(), message("   ")]}, {"rows": [message(), message("\0")]},
    {"rows": [message(), message("x"*12001)]}, {"rows": [message(), message(time="")]},
    {"rows": [message(), message(time="2037-01-01 22:33")]},
    {"rows": [message(), message(time="2012-12-20 09:45")]},
    {"rows": [message()] * 2001},
], ids=["unchecked","numeric","group","name","bidi","path","token","empty","unknown","flag",
        "blank","control","length","missing-time","future","out-of-order","too-many"])
def test_bad_batch_writes_no_prefix(reader, change):
    sync, client = reader
    save(client, batch(**change), 400)
    assert sync.library().stats()["total"] == 0
    assert rooms(client) == []


def test_no_cross_site_or_stale_history_reads(reader):
    sync, c = reader
    for header, fail in [({"origin":"https://other.invalid"},403), ({"host":"other.invalid"},403),
                         ({"sec-fetch-site":"cross-site"},403), ({"x-history-scope":"other"},409)]:
        assert c.get("/api/reader/rooms", headers=header).status_code == fail
        assert c.post("/api/reader/save", headers=header, json=batch()).status_code == fail
    assert not rooms(c)
    c.headers.pop("X-History-Scope")
    assert c.post("/api/reader/save", json=batch()).status_code == 409


def test_body_limits(reader):
    sync, c = reader
    assert c.post("/api/reader/save", headers={"content-type":"application/json"}, content=b"[]").status_code == 400
    assert c.post("/api/reader/save", json={"x":"y"*reader_api.MAX_JSON}).status_code == 413
    assert c.post("/api/reader/save", headers={"content-type":"text/plain"}, content=b"{}").status_code == 415
    assert not rooms(c)


def test_launch_only_local_reader(monkeypatch):
    import webbrowser
    opened = []
    dummy = LoginPreferences()
    monkeypatch.setattr(webbrowser, "open_new_tab", lambda url: (opened.append(url), True)[1])
    for address in ["https://site.invalid", "http://localhost:80@other.invalid", "file:///foo", "http://127.0.0.1:80/other"]:
        dummy._reader_origin = address
        assert not dummy.open_chat_reader()["ok"]
    dummy._reader_origin = "http://127.0.0.1:8766"
    assert dummy.open_chat_reader()["ok"]
    assert opened == ["http://127.0.0.1:8766/reader"]
