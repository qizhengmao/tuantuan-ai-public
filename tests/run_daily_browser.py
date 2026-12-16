"""Exercise the actual FastAPI/Vue loopback app with synthetic data and no live workers."""
from __future__ import annotations

import csv
from datetime import datetime, timedelta
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
import threading
import time
from types import SimpleNamespace

import uvicorn

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import web_app
from src import person_assistant, quick_drafts
from src.followups import FollowUpLedger, automatic_candidates
from src.pet_settings import PetSettingsStore


class Client:
    def chat_json(self, messages, **options):
        time.sleep(.10)
        prompt = "\n".join(m["content"] for m in messages[1:])
        if '中文沟通翻译助手' in messages[0]["content"]:
            return {"likely_meaning": "她想先确认周六的安排，方便决定是否订位。",
                    "alternative_readings": ["也可能只是在分享周末的想法。"],
                    "expected_action": "确认你有没有空，或商量另一个时间。",
                    "suggested_replies": ["我先看下周六的安排，你几点方便？"]}
        if "明天下午我们几点碰头" in prompt:
            assert "用户想委婉拒绝" in prompt and "下午要上课" in prompt
            assert "咖啡馆" not in prompt and "wxid_" not in prompt
            return {"suggested_reply": "明天下午有课，碰不了面啦"}
        if "咖啡馆" in prompt:
            assert '"suggested_reply": "笑死\\n你先给我留个座"' in prompt and "wxid_" not in prompt
            if "上次生成的草稿" in prompt:
                assert "我先确认下时间" not in prompt
                assert "先把会费交了" in prompt
                return {"suggested_reply":"你先把会费交了！",
                        "alternative_replies":[{"label":"回敬一句","text":"哈哈 会长你亲自来请我啊"}]}
            return {"suggested_reply":"好的，我先确认一下。",
                    "alternative_replies":[{"label":"顺着梗聊","text":"你先把会费交了"},
                                            {"label":"接住邀请","text":"哈哈 这次拿铁得给我留一杯"}],
                    "style_notes":"你们之前爱拿咖啡协会打趣，时间还没定，先接住玩笑。","confidence":"中"}
        if "海报" in prompt:
            return {"suggested_reply":"我会尽快处理。",
                    "alternative_replies":["文案核完了 还差主图"], "confidence":"中"}
        return {"suggested_reply": "还差一个人啊，在哪儿集合？"}


def prepare(directory):
    path = directory / "data/chat.csv"
    path.parent.mkdir(exist_ok=True)
    config = {"input_csv": str(path), "input_format": "csv", "local_sender_name": "我",
              "live_notifications_path": str(directory / "none.jsonl"), "ai": {}, "multimodal": {}}
    owner = "wxid_example_owner"
    conversations = {"wxid_lu": "小鹿", "wxid_tao": "桃子", "wxid_shan": "青山",
                     "wxid_zhi": "阿芝", "studio@chatroom": "周末徒步小分队"}
    now = datetime.now().replace(microsecond=0)
    def msg(ago, identity, content, mid, sender=None):
        author = sender or identity
        return [(now-timedelta(seconds=ago)).isoformat(" "), "我" if author==owner else conversations[author],
                "text", content, conversations[identity], mid, author, identity, int(author == owner),
                "group" if identity.endswith("@chatroom") else "direct"]
    items = [
        msg(24000, "wxid_lu", "哈哈 你这咖啡协会会长又翘班了", "early1"),
        msg(23970, "wxid_lu", "笑死", "early2", owner),
        msg(23950, "wxid_lu", "你先给我留个座", "early3", owner),
        msg(19800, "wxid_lu", "哈哈 又想让我请咖啡是吧", "early4"),
        msg(19700, "wxid_lu", "哈哈哈 记得交会费", "early5", owner),
        msg(12000, "wxid_lu", "我周六看看有没有空。", "mine0", owner),
        msg(11300, "wxid_tao", "明天的清单能顺手发我一份吗？", "t1"),
        msg(10700, "wxid_lu", "听说河边开了一家新咖啡馆。", "l1"),
        msg(10300, "wxid_lu", "那家有露台的店吗？", "mine1", owner),
        msg(8600, "studio@chatroom", "@小宇\u2005周六徒步还差一个人，你来吗？", "g1", "wxid_zhi"),
        msg(3200, "wxid_shan", "帮我看下排版吗？", "s1"),
        msg(2900, "wxid_shan", "没问题，已经发你了。", "mine2", owner),
        msg(2310, "wxid_lu", "对呀，听说那里的拿铁很不错。", "l2"),
        msg(1010, "wxid_lu", "哈哈 咖啡协会会长，周六下午来新店开会不？", "l3"),
        msg(600, "wxid_zhi", "文案核完了，还差主图。", "mine3", owner),
        msg(260, "wxid_zhi", "海报进度怎么样？今天五点前能确认吗？", "z1"),
    ]
    items.extend(msg(7900-i, "studio@chatroom", "路线记录 "+str(i), "r"+str(i), "wxid_shan") for i in range(110))
    with path.open("w",encoding="utf-8-sig",newline="") as f:
        writer=csv.writer(f)
        writer.writerow(["time","sender","type","content","conversation","message_id","sender_id",
                         "conversation_id","is_self","conversation_type"])
        writer.writerows(items)
    web_app._base_config = lambda: config
    web_app._config = lambda: config
    no_contacts = lambda *a,**k: []
    web_app.backfill_message_identities = lambda values, **kw: values
    web_app._load_contact_records = no_contacts
    web_app._sender_aliases = lambda *a,**k: {}
    web_app._capture_status = lambda: {"mode":"full_messages","running":True,"freshness_state":"live",
                                      "observed_message_latest_at":now.isoformat(),"last_error":""}
    web_app._WECHAT_CONVERSATIONS = SimpleNamespace(snapshot=lambda:{}, reminder_binding=lambda:{})
    web_app._native_metadata = lambda *a,**k: ({"available":True,"source_confirmed":True,"scope":"test",
        "revision":1,"conversations":{key:dict(unread_valid=True,unread_count=i,pinned_valid=True,is_pinned=i==1)
                                     for i,key in enumerate(conversations)}}, {})
    web_app._enrich_for_analysis = lambda config, rows, **kw: (rows, [])
    for module in (quick_drafts, person_assistant):
        module.provider_model = lambda *a,**kw: "mock"
        module.create_ai_client = lambda *a,**kw: Client()
    PetSettingsStore(directory).save({"skin_id":"builtin-tuan","mention_name":"小宇","context_days":3})
    data = web_app._INBOX.listing()
    assert len(data["items"]) == 4, [(item["sender"],item["reason"]) for item in data["items"]]
    store, scope, *_ = web_app._followup_context()
    follow = automatic_candidates(scope,store["by_conversation"]["桃子"],int(time.time()))[0]
    FollowUpLedger(directory).update(follow,"later",delay=60)
    # The native test requests a synthetic new signal even though these are older fixture messages.
    web_app._INBOX.started=0


def main():
    with tempfile.TemporaryDirectory(prefix="tuantuan-ui-") as directory:
        os.chdir(directory)
        prepare(Path(directory))
        sock = socket.socket()
        sock.bind(("127.0.0.1",0))
        port = sock.getsockname()[1]
        server = uvicorn.Server(uvicorn.Config(web_app.app,lifespan="off",log_level="warning",access_log=False))
        thread = threading.Thread(target=server.run,kwargs={"sockets":[sock]},daemon=True)
        thread.start()
        try:
            for _ in range(100):
                if server.started:
                    break
                time.sleep(.02)
            if not server.started:
                raise RuntimeError("Test server failed to start")
            return subprocess.run(["node",str(ROOT/"tests/test_daily_browser.cjs"),str(port)],cwd=ROOT,timeout=160).returncode
        finally:
            server.should_exit=True
            thread.join(4)
            for service in web_app._PERSON_ASSISTANTS.values():
                service.close()
            os.chdir(ROOT)


if __name__ == "__main__":
    raise SystemExit(main())
