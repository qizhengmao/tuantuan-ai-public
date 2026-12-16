"""Synthetic encrypted and ordinary SQLite snapshots. Never use live user data."""
from __future__ import annotations

from contextlib import closing
import hashlib
import json
from pathlib import Path
import secrets
import sqlite3
import time
from types import SimpleNamespace

import pytest
import zstandard

from src import database_source as source
from src import native_reader as bridge
from src.history_sync import HistorySync
from src.chat_library import ForeignAccount


def new_snapshot(path, n=10, password="", owner="owner", mixed=False, first=0):
    if password:
        driver=pytest.importorskip("sqlcipher3")
    else:
        driver=sqlite3
    with closing(driver.connect(str(path))) as db:
        if password:
            db.set_key(password)
        db.execute("CREATE TABLE IF NOT EXISTS messages(time,sender,type,content,conversation,"
                   "message_id,sender_id,conversation_id,is_sender,conversation_type,transcript)")
        def row(i):
            peer = "peer" + str(i%17)
            mine = i%2 == 0
            who = owner if mine or (mixed and i==first+n-1) else peer
            return (1641000000+i,"本人" if mine else "小河",1,"这是一条测试消息 "+str(i),"小河",
                    str(i),who,peer,int(mine),"private","")
        db.executemany("INSERT INTO messages VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                       (row(i) for i in range(first, first+n)))
        db.commit()
    return source.Source(path,password)


def named_snapshot(path, number=10, *, pwd="", with_names=True):
    driver=pytest.importorskip("sqlcipher3") if pwd else sqlite3
    with closing(driver.connect(str(path))) as db:
        if pwd:
            db.set_key(pwd)
        db.execute("CREATE TABLE Name2Id(user_name TEXT)")
        db.executemany("INSERT INTO Name2Id VALUES(?)", [(x,) for x in ["alice","owner","g@chatroom","bob"]])
        if with_names:
            db.execute("CREATE TABLE contact(username TEXT,remark TEXT,nick_name TEXT,alias TEXT)")
            db.executemany("INSERT INTO contact VALUES(?,?,?,?)",
                           [("alice","小河","",""),("owner","","小月",""),("bob","小河","",""),
                            ("g@chatroom","周末小组","","")])
        for chat in ("alice","g@chatroom"):
            name = "Msg_"+hashlib.md5(chat.encode(),usedforsecurity=False).hexdigest()
            db.execute(f'CREATE TABLE "{name}"(local_id INTEGER,server_id INTEGER,real_sender_id INTEGER,'
                       'create_time INTEGER,local_type INTEGER,message_content TEXT,compress_content BLOB)')
            def record(i):
                who = i%2+1
                text = "一起去远足吗 "+str(i)
                if chat.endswith("@chatroom") and i==0:
                    who=4
                    text="bob:\n"+text
                payload = zstandard.ZstdCompressor().compress(text.encode()) if i%3==0 else None
                return (i+1,i+70,who,1654000000+i,3 if i==2 else 1,None if payload else text,payload)
            db.executemany(f'INSERT INTO "{name}" VALUES(?,?,?,?,?,?,?)',(record(i) for i in range(number)))
        db.commit()
    return source.Source(path,pwd)


@pytest.fixture()
def local(tmp_path):
    sync=HistorySync(tmp_path/"app",{})
    assert sync.run()["stage"]=="empty"
    yield sync
    sync.close()


def load(lib,sources,owner="",**kw):
    me,stats,mark=source.probe(lib,sources,owner)
    return stats,source.import_sources(lib,sources,me,mark,**kw)


def test_sqlcipher_real_read_only_and_wrong_secret(local,tmp_path):
    secret=secrets.token_urlsafe(36)+"'汉字"
    p=tmp_path/"私有样例 #1.db"
    s=new_snapshot(p,12,secret)
    assert source.requires_password(p) and secret not in repr(s)
    assert b"messages" not in p.read_bytes()
    before=hashlib.sha256(p.read_bytes()).digest()
    bad=source.Source(p,secrets.token_hex(22))
    for other in (source.Source(p),bad):
        with pytest.raises(source.SourceError) as exc:
            source.probe(local.library(),[other])
        assert secret not in str(exc.value) and p.name not in str(exc.value)
    assert local.library().stats()["total"]==0
    with source.readonly(s) as db:
        assert db.execute("select count(*) from messages").fetchone()[0]==12
        for sql in ("DELETE FROM messages","CREATE TABLE nope(x)", "ATTACH ':memory:' AS a",
                    "PRAGMA writable_schema=ON","SELECT load_extension('no')"):
            with pytest.raises(Exception):
                db.execute(sql)
    stats,result=load(local.library(),[s])
    assert stats["encrypted"]==1 and result["added"]==12
    assert not source.check_scope(local.root,local.library().scope).exists()
    assert before==hashlib.sha256(p.read_bytes()).digest()
    assert not list(tmp_path.glob("*.db-*"))
    assert all(secret.encode() not in f.read_bytes() for f in local.root.rglob("*") if f.is_file())


@pytest.mark.parametrize("locked",[False,True])
def test_message_tables_contact_names_and_explicit_owner(local,tmp_path,locked):
    secret=secrets.token_urlsafe(32) if locked else ""
    s=named_snapshot(tmp_path/"messages.db",pwd=secret)
    lib=local.library()
    with pytest.raises(source.SourceError,match="本人"):
        source.probe(lib,[s])
    with pytest.raises(ForeignAccount):
        source.probe(lib,[s],"not-mine")
    stats,res=load(lib,[s],"owner")
    assert stats["conversations"]==2 and stats["contacts"]==4 and stats["owner_label"]=="小月"
    assert res=={"read":20,"added":20,"total":20,"processed":20}
    rows=list(lib.rows(room="g@chatroom"))
    assert all(m.conversation=="周末小组" for m in rows)
    assert rows[0].content=="一起去远足吗 0" and rows[0].sender_id=="bob"
    assert rows[2].type=="image" and rows[2].content=="[图片]" and not rows[2].media_path
    assert {m.sender_id for m in rows if m.sender=="小河"}=={"alice","bob"}
    assert load(lib,[s],"owner")[1]["added"]==0
    assert local.run()["voice"]["samples"]==10


def test_multi_file_atomic_and_late_conflict(local,tmp_path):
    lib=local.library()
    first=new_snapshot(tmp_path/"one.sqlite",2200)
    other=new_snapshot(tmp_path/"two.db",102,first=2200,mixed=True)
    with pytest.raises(ForeignAccount):
        load(lib,[first,other])
    assert lib.stats()["total"]==0 and lib.get("import_owner") is None
    assert lib.query(query="测试消息")["rows"] == []
    with pytest.raises(InterruptedError):
        seen=[]
        load(lib,[first],progress=seen.append,cancelled=lambda:bool(seen))
    assert not lib.stats()["total"]
    assert load(lib,[first])[1]["added"]==2200
    foreign=new_snapshot(tmp_path/"three.db",11,owner="another")
    with pytest.raises(ForeignAccount):
        source.probe(lib,[foreign])
    assert lib.stats()["total"]==2200


def test_switch_snapshot_after_preview_and_during_import(local,tmp_path):
    lib=local.library()
    s=new_snapshot(tmp_path/"one.db",1050)
    me,_,mark=source.probe(lib,[s])
    new_snapshot(s.path,n=2,first=1050)
    with pytest.raises(source.SourceError,match="变化"):
        source.import_sources(lib,[s],me,mark)
    def change(_):
        p=s.path
        import os
        os.utime(p,(p.stat().st_atime,p.stat().st_mtime+10))
    with pytest.raises(source.SourceError,match="变化"):
        load(lib,[s],progress=change)
    assert not lib.stats()["total"]


def test_incomplete_journal_view_and_invalid_source(local,tmp_path):
    lib=local.library()
    s=new_snapshot(tmp_path/"example.db")
    Path(str(s.path)+"-wal").write_bytes(b"test")
    with pytest.raises(source.SourceError,match="日志"):
        source.probe(lib,[s])
    b=tmp_path/"view.db"
    with closing(sqlite3.connect(b)) as con:
        con.execute("CREATE VIEW messages AS SELECT 1 AS time")
    with pytest.raises(source.SourceError,match="消息表"):
        source.probe(lib,[source.Source(b)])
    with pytest.raises(source.SourceError):
        source.probe(lib,[])
    with pytest.raises(source.SourceError):
        source.probe(lib,[source.Source(b),source.Source(b)])
    assert not lib.stats()["total"]


def test_opt_in_source_restart_and_forget(local,tmp_path,monkeypatch):
    cache={}
    def protect(x):
        token=secrets.token_hex(32)
        cache[token]=x
        return token
    protector=SimpleNamespace(protect=protect,unprotect=cache.__getitem__)
    monkeypatch.setattr(source,"_protector",lambda:protector)
    lib=local.library()
    p=tmp_path/"private.db"
    secret=secrets.token_urlsafe(25)
    item=new_snapshot(p,14,secret)
    assert load(lib,[item],remember=True)[1]["remembered"]
    cfg=source.check_scope(local.root,lib.scope)
    assert secret not in cfg.read_text() and p.name not in cfg.read_text()
    second=HistorySync(local.root,{})
    try:
        first=second.run()
        assert first["database"]=={"selected":True,"files":1,"read":0}
        new_snapshot(p,n=4,first=14,password=secret)
        next_=second.run()
        assert next_["database"]["added"]==4 and next_["total"]==18
        assert second.run()["scanned"]==0
        assert not any(v in json.dumps(next_,ensure_ascii=False) for v in (p.name,secret))
        cfg.write_text("corrupt")
        assert second.run()["database"]["error"]
        source.forget(local.root,lib.scope)
        assert not cfg.exists()
        new_snapshot(p,n=2,first=18,password=secret)
        assert second.run()["total"]==18
    finally:
        second.close()


def window(url,files):
    return SimpleNamespace(get_current_url=lambda:url,create_file_dialog=lambda *a,**k:files,
                           create_confirmation_dialog=lambda *a:True)


def test_bridge_trusted_preview_once_expiry_no_credentials(local,tmp_path,monkeypatch):
    url=bridge.local_url("http://127.0.0.1:8766")
    api=bridge.ReaderBridge(url,local.root)
    secret=secrets.token_urlsafe(20)
    p=tmp_path/"private.db"
    new_snapshot(p,4,secret)
    api._window=window("https://other.invalid/",[str(p)])
    scope=local.library().scope
    assert not api.pick_databases(scope)["ok"]
    api._window=window(url,[str(p)])
    monkeypatch.setattr(bridge,"_ask",lambda *a:secret)
    review=api.pick_databases(scope)
    assert review["ok"] and review["review"]["count"]==4
    assert secret not in repr(review) and p.name not in repr(review)
    assert not local.library().stats()["total"]
    old=review["review"]["preview"]
    api.discard_databases(old)
    assert not api.confirm_databases(scope,False,old)["ok"]
    token=api.pick_databases(scope)["review"]["preview"]
    api._pending=(*api._pending[:4],time.monotonic()-1,token)
    assert not api.confirm_databases(scope,False,token)["ok"]
    fresh=api.pick_databases(scope)["review"]["preview"]
    api._clear(old)
    api.discard_databases(token)
    assert not api.confirm_databases(scope,False,token)["ok"]
    assert api.confirm_databases(scope,False,fresh)["added"]==4
    assert not api.confirm_databases(scope,False,fresh)["ok"]
    api._close()
    assert not api.pick_databases(scope)["ok"]


def test_windows_visible_text_user_gesture(local,monkeypatch):
    url=bridge.local_url("http://127.0.0.1:8766")
    api=bridge.ReaderBridge(url,local.root)
    hits=[]
    monkeypatch.setattr(bridge,"_access_text",lambda:hits.append(True) or ["原文测试"])
    api._window=window(url,[])
    api._window.create_confirmation_dialog=lambda *args:False
    assert api.current_messages()["cancelled"] and not hits
    api._window.create_confirmation_dialog=lambda *args:True
    assert api.current_messages()["items"]==["原文测试"] and hits==[True]
    assert local.library().stats()["total"]==0
    api._close()



def test_changed_source_reads_only_affected_blocks_and_detects_old_edit(local,tmp_path):
    path=tmp_path/"big.db"
    item=new_snapshot(path,2100)
    lib=local.library()
    assert load(lib,[item])[1]["processed"]==2100
    assert load(lib,[item])[1]["processed"]==0
    new_snapshot(path,n=1,first=2100)
    result=load(lib,[item])[1]
    assert result["read"]==2101 and result["processed"]==53 and result["added"]==1
    with closing(sqlite3.connect(path)) as db:
        db.execute("UPDATE messages SET content='对早期记录的修订' WHERE message_id='1'")
        db.commit()
    result=load(lib,[item])[1]
    assert result["processed"]==512 and result["added"]==0
    assert len(lib.query(query="早期记录的修订")["rows"])==1
    assert load(lib,[item])[1]["processed"]==0


@pytest.mark.parametrize("secret,accept", [(True, True), (True, False), (False, True)])
def test_hidden_windows_native_prompt(monkeypatch, secret, accept):
    """Create the real native controls hidden, without changing the user's focus."""
    gui = pytest.importorskip("win32gui")
    w = pytest.importorskip("win32con")
    fake = "测试" + secrets.token_hex(16)
    def hidden(module, template, owner, procedures):
        assert not (template[0][2] & w.WS_VISIBLE)
        hwnd = gui.CreateDialogIndirect(module, template, owner, {})
        try:
            assert not gui.IsWindowVisible(hwnd)
            field = gui.GetDlgItem(hwnd, 201)
            assert bool(gui.GetWindowLong(field, w.GWL_STYLE) & w.ES_PASSWORD) is secret
            procedures[w.WM_INITDIALOG](hwnd, w.WM_INITDIALOG, 0, 0)
            assert gui.SendMessage(field, w.EM_GETLIMITTEXT, 0, 0) == (2048 if secret else 512)
            gui.SetDlgItemText(hwnd, 201, fake)
            procedures[w.WM_COMMAND](hwnd, w.WM_COMMAND, w.IDOK if accept else w.IDCANCEL, 0)
            assert not gui.GetDlgItemText(hwnd, 201)
        finally:
            gui.DestroyWindow(hwnd)
    monkeypatch.setattr(gui, "DialogBoxIndirect", hidden)
    monkeypatch.setattr(gui, "SetForegroundWindow", lambda *_: None)
    monkeypatch.setattr(gui, "SetFocus", lambda *_: None)
    monkeypatch.setattr(gui, "EndDialog", lambda *_: None)
    assert bridge._windows_prompt("测试", "原生输入框", secret) == (fake if accept else None)


def test_active_preview_cancel_and_commit_are_scoped(local, tmp_path, monkeypatch):
    """An active import is interruptible from the reader without a second writer."""
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event
    lib = local.library()
    first = new_snapshot(tmp_path / "first.db", 11)
    load(lib, [first])
    starting = lib.stats()
    old = lib.query(query="测试消息")["rows"]
    path = tmp_path / "bulk.db"
    item = new_snapshot(path, n=5100, first=11)
    url = bridge.local_url("http://127.0.0.1:8766")
    api = bridge.ReaderBridge(url, local.root)
    api._window = window(url, [str(item.path)])
    token = api.pick_databases(lib.scope)["review"]["preview"]
    entered, release = Event(), Event()
    real = source.import_sources
    def delayed(*args, **kwargs):
        update = kwargs["progress"]
        def progress(n):
            update(n)
            if n == 1536:
                entered.set()
                if not release.wait(timeout=8):
                    raise TimeoutError
        return real(*args, **dict(kwargs, progress=progress))
    monkeypatch.setattr(source, "import_sources", delayed)
    with ThreadPoolExecutor(max_workers=1) as pool:
        result = pool.submit(api.confirm_databases, lib.scope, False, token)
        try:
            assert entered.wait(timeout=8)
            assert api.database_progress(token)["scanned"] == 1536
            assert not api.database_progress("old")["ok"]
            assert not api.cancel_database_import("old")["ok"]
            assert not api.pick_databases(lib.scope)["ok"]
            api._window = window("https://invalid.example/", [])
            assert not api.database_progress(token)["ok"]
            assert not api.cancel_database_import(token)["ok"]
            api._window = window(url, [str(item.path)])
            assert api.cancel_database_import(token)["ok"]
            assert api.database_progress(token)["cancelling"]
        finally:
            release.set()
        assert result.result(timeout=8) == {"ok": False, "cancelled": True}
    assert not api.database_progress(token)["ok"]
    assert not api.cancel_database_import(token)["ok"]
    assert lib.stats() == starting
    assert lib.query(query="测试消息")["rows"] == old
    assert not lib.query(query="测试消息 1401")["rows"]
    assert not lib.get(source._checkpoint([item]))
    assert not source.check_scope(local.root, lib.scope).exists()
    latest = api.pick_databases(lib.scope)["review"]["preview"]
    reached = []
    def verify_commit(*args, **kwargs):
        def locked():
            kwargs["committing"]()
            reached.append(api.database_progress(latest))
            assert not api.cancel_database_import(latest)["ok"]
        return real(*args, **dict(kwargs, committing=locked))
    monkeypatch.setattr(source, "import_sources", verify_commit)
    assert api.confirm_databases(lib.scope, False, latest)["added"] == 5100
    assert reached == [{"ok":True, "scanned":5100, "committing":True, "cancelling":False}]
    assert lib.stats()["total"]==5111
    assert lib.query(query="测试消息 1401")["rows"]
    assert not api.database_progress(latest)["ok"]
    api._close()


def test_rescan_includes_skipped_records_in_progress(local, tmp_path):
    lib=local.library()
    item=new_snapshot(tmp_path/"bulk.db", n=2049)
    load(lib,[item])
    updates=[]
    result=load(lib,[item],progress=updates.append)[1]
    assert result["processed"] == 0
    assert updates == [512,1024,1536,2048,2049]
