from __future__ import annotations

import gzip
import json
import os
from pathlib import Path
import sqlite3
from types import SimpleNamespace

import pytest
from src.ai_services import MacKeychain, ServiceError
from src.chat_library import ChatLibrary
from src.history_sync import HistorySync
from src.history_transfer import export_history, transfer_rows
from src.login_start import _folder_setting, selected_folder
from src.parse import Message
from mac_app import visible_region, constrain


def test_round_trip_without_machine_specific_values(tmp_path):
    lib=ChatLibrary(tmp_path/"source",owner="wxid_1",source="wechat")
    lib.import_rows(Message("2024-05-03 20:01:20","我" if i%2==0 else "小禾","文本",
        "试试\n第 "+str(i)+" 条","合伙群",str(i),media_path="secret-media-path",sender_id="wxid_1" if i%2==0 else "friend",
        conversation_id="g@chatroom",is_self=i%2==0,conversation_type="group") for i in range(1040))
    lib.set("private","secret-key-absent")
    backup=tmp_path/"transfer.tuantuan"
    assert export_history(lib.path,backup,lib.scope)==1040
    with gzip.open(backup) as fp:
        data=fp.read()
        assert b"secret-media-path" not in data and b"secret-key-absent" not in data
    sync=HistorySync(tmp_path/"target",{})
    sync.run()
    with backup.open("rb") as stream:
        sync.import_file(sync.library().scope,".tuantuan",stream)
    state=sync.run()
    assert state["stage"]=="ready" and state["total"]==1040 and state["voice"]["samples"]==520
    assert sync.run()["scanned"]==0
    assert sync.library().get("import_owner")=="wxid_1"
    assert sync.library().query(query="试试\n第 112 条")["rows"][0]["mine"] is True
    assert len(list(sync.library().rows(sender="friend")))==520
    assert export_history(sync.library().path,tmp_path/"second.tuantuan",sync.library().scope)==1040
    with transfer_rows(tmp_path/"second.tuantuan","wxid_1","wxid_1") as (owner,rows):
        assert owner=="wxid_1" and next(rows).sender_id=="wxid_1"
    with pytest.raises(ValueError):
        with transfer_rows(backup,"wrong","wrong"):
            pytest.fail("wrong account accepted")
    with pytest.raises(ValueError):
        export_history(lib.path,backup,"wrong")
    with pytest.raises(ValueError):
        export_history(lib.path,tmp_path/"wrong.csv",lib.scope)
    assert not list(tmp_path.glob("*.part"))


def test_invalid_gzip_does_not_publish_half_a_transfer(tmp_path):
    sync=HistorySync(tmp_path,{})
    sync.run()
    path=sync.folder(sync.library())/"bad.tuantuan"
    row=["2000-01-01 01:00:00","我","文本","test","群组","1",None,"","","room",1,"group"]
    path.write_bytes(gzip.compress((json.dumps(["tuantuan-local-history-v1","source",1123])+"\n"+
                                    (json.dumps(row)+"\n")*1123).encode())[:-6])
    status=sync.run()
    assert status["total"]==0 and status["failed"]==1
    assert not sync.library().get("import_owner")


def test_selected_folder_only_immediate_regular_files_and_retry(tmp_path):
    sync=HistorySync(tmp_path/"root",{})
    sync.run()
    lib=sync.library()
    exports=tmp_path/"my files"
    path=_folder_setting(tmp_path/"root",lib.scope)
    path.write_text(json.dumps(str(exports)),encoding="utf-8")
    assert selected_folder(sync.root,lib.scope)==exports
    assert sync.run()["folder_missing"]
    (exports/"sub").mkdir(parents=True)
    entry=exports/"mine.csv"
    data="time,sender,type,content,conversation,is_sender,message_id\n2020-01-04 15:36:00,我,文本,新的消息,木子,1,a\n"
    entry.write_text(data,encoding="utf-8-sig")
    (exports/"sub"/"other.csv").write_text(data.replace(",a\n",",b\n"),encoding="utf-8")
    state=sync.run()
    assert state["total"]==1 and not state["folder_missing"]
    assert entry.read_text(encoding="utf-8-sig")==data
    assert sync.run()["scanned"]==0
    entry.write_text(data+"2021-01-02 18:32:00,木子,文本,请查收,木子,0,c\n",encoding="utf-8")
    assert sync.run()["total"]==2
    with pytest.raises(ValueError):
        _folder_setting(sync.root,"../other")


def test_keychain_protects_tamper_detects_and_no_plaintext(monkeypatch):
    store=MacKeychain()
    monkeypatch.setattr(store,"_key",lambda *a:b"a"*32)
    protected=store.protect("synthetic-local-api-test")
    assert "synthetic" not in protected
    assert store.unprotect(protected)=="synthetic-local-api-test"
    monkeypatch.setattr(store,"_key",lambda *a:b"b"*32)
    with pytest.raises(ServiceError):
        store.unprotect(protected)
    with pytest.raises(ServiceError):
        store.unprotect("not-a-mac-key")


def test_mac_hit_mask_grows_without_moving_origin_inside_bounds():
    assert visible_region("collapsed",1.0,(430,640))==(294,0,136,156)
    assert visible_region("panel",1.0,(430,640))==(0,0,430,640)
    positions={constrain(490,17,(0,0,1440,930),mode,1.0) for mode in ("collapsed","menu","panel")}
    assert positions=={(490,17)}
    assert constrain(-900,900,(0,0,1440,930),"panel",1)==(0,290)
    assert constrain(-900,900,(0,0,1440,930),"collapsed",1)==(-294,774)
