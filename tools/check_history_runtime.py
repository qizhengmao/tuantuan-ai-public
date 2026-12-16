"""Self-contained archive, profile and query check. Only synthetic records."""
from __future__ import annotations
import csv
from datetime import datetime, timezone
from io import StringIO
import json
from pathlib import Path
import sys
import tempfile
import time


def require(condition, stage):
    if not condition:
        raise RuntimeError("History self-test failed: " + stage)


def encrypted_check(root):
    import hashlib
    import secrets
    from contextlib import closing
    import sqlcipher3
    from src import database_source
    from src.history_sync import HistorySync
    from src.native_reader import local_url
    require(local_url("http://127.0.0.1:8766").endswith("/reader"), "desktop")
    example=root/"own.db"
    password=secrets.token_urlsafe(28)
    with closing(sqlcipher3.connect(str(example))) as db:
        db.set_key(password)
        version=db.execute("PRAGMA cipher_version").fetchone()[0]
        db.execute("CREATE TABLE messages(time,sender,type,content,conversation,message_id,"
                   "sender_id,conversation_id,is_sender)")
        db.executemany("INSERT INTO messages VALUES (?,?,?,?,?,?,?,?,?)",[
            ("2025-03-04 12:40:00","同学","text","今天去哪","同学","1","peer","peer",0),
            ("2025-03-04 12:40:10","我","text","图书馆","同学","2","demo","peer",1)])
        db.commit()
    signature=hashlib.sha256(example.read_bytes()).digest()
    require(database_source.requires_password(example), "encrypted")
    sync=HistorySync(root/"clean",{})
    sync.run()
    try:
        lib=sync.library()
        sources=[database_source.Source(example,password)]
        me,stats,mark=database_source.probe(lib,sources)
        require(stats["count"]==2 and me=="demo", "preview")
        require(not lib.stats()["total"], "confirmation required")
        done=database_source.import_sources(lib,sources,me,mark)
        require(done["added"]==2 and len(lib.query(query="图书馆")["rows"])==1,"data import")
        require(not database_source.import_sources(lib,sources,me,mark)["processed"],"dedupe")
        require(signature==hashlib.sha256(example.read_bytes()).digest(),"read-only")
    finally:
        sync.close()
    return str(version)


def check():
    from src.history_sync import HistorySync
    from src.history_api import create_router
    from src.person_assistant import PersonAssistant, AssistantJobRequest
    from src.login_start import LoginPreferences
    from src.chat_library import ChatLibrary
    with tempfile.TemporaryDirectory(prefix="tt-test-history-") as directory:
        root=Path(directory).resolve()
        source=root/"data/chat.csv"
        source.parent.mkdir()
        data=StringIO(newline="")
        writer=csv.writer(data)
        writer.writerow(["时间","发送人","内容","类型","会话","sender_id","is_sender","conversation_id","message_id"])
        for i in range(22):
            owner=i%2==0
            sent=datetime.fromtimestamp(time.time()-(i+1)*86400*20,timezone.utc).isoformat()
            writer.writerow([sent,"我" if owner else "可可","好嘞" if owner else "这是一条本机历史测试",
                "文本","可可","owner1" if owner else "friend",int(owner),"private1",f"private1:{i}"])
        source.write_text(data.getvalue(),encoding="utf-8-sig")
        first=HistorySync(root,{})
        status=first.run()
        require(status["total"]==22 and status["voice"]["samples"]==11 and status["stage"]=="ready", "seed")
        writer.writerow([datetime.now(timezone.utc).isoformat(),"可可","今晚几点？","文本",
                         "可可","friend",0,"private1","private1:new"])
        source.write_text(data.getvalue(),encoding="utf-8-sig")
        second=HistorySync(root,{})
        recent=second.run()
        require(recent["total"]==23 and second.run()["scanned"]==0, "restart")
        library=second.library()
        require(library and first.library().scope==library.scope, "owner")
        found=library.query(query="本机历史",limit=6)
        require(len(found["rows"])==6 and found["before"], "first page")
        require(len(library.query(query="本机历史",before=found["before"])["rows"])==5, "next page")
        require(len(library.around(found["rows"][0]["seq"]))>=10, "context")
        require(not ChatLibrary(root,owner="second",source="second").query()["rows"], "isolation")
        live=second.recent(library,[])
        require(len(live)==1, "recent")
        calls=[]
        class Fake:
            def chat_json(self,messages,**kwargs):
                calls.append(messages)
                return {"suggested_reply":"我先看下","alternative_readings":["解释一","解释二"]}
        assistant=PersonAssistant(root,source_key="local-demo",messages=lambda:live,
            library=library,account_id=library.owner,client_factory=lambda *_: Fake())
        try:
            value=assistant.analyze_context(AssistantJobRequest(kind="interpret",sender_id="friend",
                conversation_id="private1",message_ids=["private1:new"]))
            require(value["style_context"]["history_voice"] and
                    value["style_context"]["voice_scope"]=="和这个人私聊", "style")
            require(calls and "本机历史测试" not in json.dumps(calls,ensure_ascii=False), "privacy")
        finally:
            assistant.close()
        require(create_router(lambda:second) and hasattr(LoginPreferences,"get_login_start"), "routes")
        return {"ok":True,"total":recent["total"],"samples":recent["voice"]["samples"],
                "sqlcipher":encrypted_check(root),
                "incremental":True,"style_in_request":True,"fts":library.fts}


if __name__=="__main__":
    if not getattr(sys,"frozen",False):
        sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
    result=check()
    if len(sys.argv)>1:
        Path(sys.argv[1]).write_text(json.dumps(result),encoding="utf-8")
    else:
        print(json.dumps(result))
