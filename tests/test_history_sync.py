from __future__ import annotations

from dataclasses import replace
from datetime import datetime, timezone
import csv
import hashlib
import io
import json
from pathlib import Path
import sqlite3
import time
import plistlib
import sys
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from src.chat_library import ChatLibrary, ForeignAccount
from src.chat_retention import ChatRetention
from src.events import ChatEvent
from src.history_api import create_router
from src.history_sync import HistorySync, LibraryReader
from src.login_start import LABEL, VALUE, _macos, _windows, windows_command
from src.parse import Message
from src.person_assistant import AssistantJobRequest, PersonAssistant
from src.retention import RetentionPolicy

FIELDS = ["time","sender","type","content","conversation","message_id","sender_id","conversation_id","is_sender","conversation_type"]


def stamp(age=0):
    return datetime.fromtimestamp(time.time()-86400*age-5, timezone.utc).isoformat(timespec="seconds")


def say(i, *, own=False, room="chat", age=0, text=None, sid=None):
    return Message(stamp(age), "我" if own else "晓晓", "text", text or f"消息 {i}",
                   "小组讨论" if room.endswith("@chatroom") else "晓晓", f"{room}:{i}",
                   sender_id=sid or ("my-id" if own else "her-id"), is_self=own,
                   conversation_id=room, conversation_type="group" if room.endswith("@chatroom") else "private")


def filedata(rows):
    out = io.StringIO(newline="")
    w = csv.DictWriter(out, FIELDS)
    w.writeheader()
    for m in rows:
        w.writerow({k: int(m.is_self) if k=="is_sender" else getattr(m,k) for k in FIELDS})
    return out.getvalue().encode("utf-8-sig")


def library(tmp_path):
    return ChatLibrary(tmp_path, owner="my-id", source="device-1")


def test_search_around_paging_including_two_character_and_fts(tmp_path):
    lib = library(tmp_path)
    t = stamp(95)
    data = [replace(say(i, text=f'一起去吃饭？ OK Bye " + 100% {i}'),time=t) for i in range(85)]
    lib.import_rows([*data, say(1,room="other"),say(1,room="group@chatroom")])
    stats = lib.stats()
    assert stats["total"] == 87 and stats["conversations"] == 3
    lib.import_rows(data)
    assert stats == lib.stats()
    for q in ("一起去吃饭", '？ ok', '" +', "100%", "吃饭", "Bye", "一", "一起去吃饭？ OK"):
        found = lib.query(query=q, room="chat", limit=60)
        assert len(found["rows"]) == 60 and found["before"]
        tail = lib.query(query=q, room="chat", limit=60, before=found["before"])
        assert len(tail["rows"]) == 25 and tail["before"] is None
        assert len({r["seq"] for r in tail["rows"]+found["rows"]})==85
    assert not lib.query(query='%" OR 1 = 1 --')["rows"]
    assert not lib.query(start=time.time()-86400, room="chat")["rows"]
    assert all(r["room"]=="chat" for r in lib.around(found["rows"][20]["seq"]))
    assert len(lib.conversations()) == 3
    assert not {"sid","mid","media","media_path"} & found["rows"][0].keys()
    lib.add([replace(data[0],content="真的补上了")],rank=2)
    assert lib.query(query="真的补上了")["rows"][0]["content"]=="真的补上了"
    assert len(lib.query(query="一起去吃饭",limit=80)["rows"]) == 80
    lib.add([data[0]],rank=1)
    assert lib.query(query="真的补上了")["rows"]


def test_instances_do_not_share_data_or_profile(tmp_path):
    a = library(tmp_path)
    b = ChatLibrary(tmp_path, owner="other", source="device-1")
    assert a.scope != b.scope
    a.import_rows([say(i, own=True, text="好嘞") for i in range(8)])
    p = a.refresh_voice()
    assert p["samples"] == 8 and p["ready"]
    assert a.style(a.owner,"casual",False)
    assert not a.style("","casual",False)
    assert not a.style("other","casual",False)
    assert not b.query()["rows"] and not b.refresh_voice()["ready"]
    with pytest.raises(ForeignAccount):
        a.add([say(41), say(12,own=True,sid="unrelated")])
    assert a.stats()["total"] == 8
    with pytest.raises(InterruptedError):
        a.add([say(45)],cancelled=lambda: True)
    assert a.stats()["total"] == 8


def test_keeps_identical_repeated_text_missing_message_ids(tmp_path):
    lib=library(tmp_path)
    row=replace(say(1),message_id="")
    lib.import_rows([row]*1100)
    lib.import_rows([row]*1100)
    assert lib.stats()["total"]==1100


def test_profile_includes_distinct_work_and_private_without_quotes(tmp_path):
    lib=library(tmp_path)
    lib.import_rows([say(i,own=True,text="今天项目的需求已完成",room="g@chatroom",age=400) for i in range(6)] +
                    [say(i,own=True,text="好嘞") for i in range(9)] +
                    [say(20,own=True,text="https://private.invalid/a"),
                     say(21,own=True,text="验证码 123456"),
                     say(22,text="对方的消息"),
                     replace(say(23,own=True),type="语音",transcript="行呀"),
                     replace(say(24,own=True),type="图片",transcript="不可见")])
    voice=lib.refresh_voice()
    assert voice["samples"]==16 and voice["conversations"]==2
    assert voice["sections"]["work"]["samples"]==6 and voice["sections"]["private"]["samples"]==10
    assert "今天项目" not in json.dumps(voice, ensure_ascii=False)
    assert lib.style("my-id","work",False)["适用范围"]=="谈工作"
    assert lib.style("my-id","casual",False)["适用范围"]=="私聊"
    assert lib.style("my-id","casual",True)["适用范围"]=="群聊"
    assert lib.refresh_voice()==voice


def test_file_mode_startup_addition_recent_and_conflicts(tmp_path):
    p=tmp_path/"data/chat.csv"
    p.parent.mkdir()
    original = [say(1,age=500),say(2,age=8),say(3),say(4,own=True)]
    p.write_bytes(filedata(original))
    sync=HistorySync(tmp_path,{})
    s=sync.run()
    lib=sync.library()
    assert s["mode"]=="files" and s["stage"]=="ready" and s["total"]==4
    assert lib.get("import_owner")=="my-id"
    assert len(sync.recent(lib, []))==2
    folder=sync.folder(lib)
    (folder/"other.csv").write_bytes(filedata([say(1001)])+filedata([])[0:0])
    sync.run()
    assert sync.status()["total"]==5
    assert sync.run()["scanned"]==0
    p.write_bytes(filedata([*original,say(5,age=90)]))
    sync=HistorySync(tmp_path,{})
    assert sync.run()["total"]==6
    assert sync.library().scope==s["scope"]
    (folder/"alien.csv").write_bytes(filedata([say(8000),say(500,own=True,sid="other")]))
    result=sync.run()
    assert result["stage"]=="partial" and result["foreign"]==1 and result["total"]==6
    assert not sync.library().query(query="8000")["rows"]


def test_older_habits_are_private_to_the_verified_thread_and_scene(tmp_path):
    lib=library(tmp_path)
    for room, peer, ack in [("friend", "a", "好嘞"), ("colleague", "b", "收到"),
                             ("import-name", "c", "好的")]:
        lib.import_rows([say(i,own=True,room=room,text=ack,age=220) for i in range(12)]
                        + [say(15,room=room,sid=peer,age=110,text="私聊的另一方")])
    lib.import_rows([say(i,own=True,text="项目评审的反馈在附件里。",room="colleague",age=390)
                     for i in range(110,116)])
    lib.refresh_voice()
    def use(room, peer, scene="casual", group=False):
        return lib.style(lib.owner,scene,group,room=room,peer=peer)
    first,second=use("friend","a"),use("colleague","b")
    assert first["适用范围"]==second["适用范围"]=="和这个人私聊"
    assert "好嘞" in str(first) and "收到" not in str(first)
    assert "收到" in str(second) and "好嘞" not in str(second)
    assert "私聊的另一方" not in str(first) and "附件里" not in str(second)
    assert use("friend","a","work")["适用范围"]=="谈工作"
    assert use("colleague","b","work")["适用范围"]=="和这个人谈工作"
    assert use("friend","b")==use("import-name","c")==use("friend","a","care")
    assert use("friend","a",group=True)["适用范围"]!="和这个人私聊"
    lib.import_rows([say(99,room="friend",sid="other")])
    assert use("friend","a")["适用范围"]=="私聊"


def test_history_api_scoped_upload_paging_and_validation(tmp_path):
    sync=HistorySync(tmp_path,{})
    assert sync.run()["stage"]=="empty"
    scope=sync.library().scope
    app=FastAPI()
    app.include_router(create_router(lambda:sync))
    with TestClient(app,base_url="http://127.0.0.1:8123/api/history/") as client:
        assert client.get("status",headers={"Origin":"https://other.invalid"}).status_code==403
        assert client.post("search",json={"scope":"elsewhere"}).status_code==409
        assert client.post("search",json={"scope":scope,"before":[False,2]}).status_code==400
        assert client.post("search",json={"scope":scope,"query":"' OR 1"}).status_code==200
        rows=[say(i,own=i%2==0,age=100+i) for i in range(16)]
        assert client.post("import",headers={"x-history-scope":scope},
                           files={"file":("../../unsafe.csv",filedata(rows))}).status_code==200
        assert sync.run()["total"]==16 and not (tmp_path/"unsafe.csv").exists()
        assert client.post("rooms",json={"scope":scope}).json()["rooms"][0]["name"]=="晓晓"
        found=client.post("search",json={"scope":scope,"limit":10,"query":"消息"}).json()
        assert len(found["rows"])==10
        more=client.post("search",json={"scope":scope,"before":found["before"]}).json()
        assert len(more["rows"])==6
        assert len(client.post("around",json={"scope":scope,"seq":more["rows"][0]["seq"]}).json()["rows"])==16
        assert client.post("sync",json={}).json()["accepted"]
        assert not any(k in client.get("status").text for k in ("her-id","my-id","消息 3","unsafe.csv"))


def test_login_items_are_reversible_and_user_scoped(tmp_path,monkeypatch):
    args=["/usr/bin/open","-g","/Applications/团团 AI.app"]
    assert not _macos(home=tmp_path,arguments=args)["enabled"]
    assert _macos(True,home=tmp_path,arguments=args)["enabled"]
    p=tmp_path/"Library/LaunchAgents"/(LABEL+".plist")
    assert plistlib.loads(p.read_bytes())["ProgramArguments"]==args
    assert not _macos(False,home=tmp_path,arguments=args)["enabled"] and not p.exists()
    args2=windows_command(tmp_path/"program files"/"工作台.exe",frozen=True)
    assert args2.startswith('"') and args2.endswith('工作台.exe"')
    storage={}
    class Key:
        def __enter__(self):return self
        def __exit__(self,*args):return None
    def read(_,k):
        if k not in storage:raise FileNotFoundError
        return storage[k],1
    def opened(root,path,*_):
        assert root=="USER" and path.endswith("\\Run")
        return Key()
    monkeypatch.setitem(sys.modules,"winreg",SimpleNamespace(KEY_READ=1,KEY_SET_VALUE=2,HKEY_CURRENT_USER="USER",
        REG_SZ=1,OpenKey=opened,QueryValueEx=read,SetValueEx=lambda _,k,a,b,s:storage.update({k:s}),
        DeleteValue=lambda _,k:storage.pop(k)))
    assert _windows(True)["enabled"] and storage.get(VALUE)
    assert not _windows(False)["enabled"] and not storage


def test_retention_preserves_originals_and_archive(tmp_path):
    p=tmp_path/"data/chat.csv"
    p.parent.mkdir()
    p.write_bytes(filedata([say(1,age=200)]))
    pristine=p.read_bytes()
    lib=library(tmp_path)
    lib.add([say(1,age=600)])
    ChatRetention(tmp_path,{"retention":{"enabled":True},"history":{"enabled":True}}).run(execute=True)
    assert p.read_bytes()==pristine
    assert lib.stats()["total"]==1


def test_person_assistant_uses_style_without_old_chat_text(tmp_path):
    lib=library(tmp_path)
    lib.import_rows([say(i,own=True,text="好嘞",age=140) for i in range(6)] + [say(28,age=210)] +
                    [say(9,own=True,text="OLD_PRIVATE",age=140),say(10,text="收到啦",age=31,room="g@chatroom")])
    lib.refresh_voice()
    rows=[say(31,text="今晚去吗")]
    captured=[]
    class Model:
        def chat_json(self,messages,**options):
            captured.append(messages)
            return {"suggested_reply":"可能晚点到", "alternative_readings":["解释一","解释二"]}
    assistant=PersonAssistant(tmp_path,source_key="A",messages=lambda:rows,account_id="my-id",
        library=lib,client_factory=lambda *_:Model(),history_factory=lambda *_:LibraryReader(lib))
    try:
        directory=assistant.people()["people"]
        assert "g@chatroom" in next(row for row in directory if row["sender_id"]=="her-id")["conversation_ids"]
        result=assistant.analyze_context(AssistantJobRequest(kind="interpret",sender_id="her-id",
            conversation_id="chat",message_ids=["chat:31"]))
        payload=json.dumps(captured,ensure_ascii=False)
        assert "好嘞" in payload and "OLD_PRIVATE" not in payload and "本人历史表达习惯" in payload
        assert result["style_context"]["history_voice"]
        assert result["style_context"]["voice_scope"]=="和这个人私聊"
    finally:
        assistant.close()
