"""Run a synthetic, offline reply job through the configured-client path.

python -m tools.check_reply_runtime output/reply-runtime.json
Or run the packaged app with --internal-worker tools/check_reply_runtime.py output/reply-runtime.json.
"""
from __future__ import annotations

from http.server import BaseHTTPRequestHandler, HTTPServer
import json
import os
from pathlib import Path
import sys
import tempfile
from threading import Thread
import time

from src.parse import Message
from src.person_assistant import AssistantJobRequest, PersonAssistant
from src.quick_drafts import PasteRequest, draft_once


def check(condition, message):
    if not condition:
        raise RuntimeError(message)


def main():
    target = Path(sys.argv[1]).resolve()
    server_calls = []
    provider = "saved_api_fixture"
    my_id, peer_id = "fixture_me", "fixture_peer"
    responses = [
        {"suggested_reply": "好的，我先确认一下。", "alternative_replies": ["今天只开午市", "今天只开午市！"]},
        {"suggested_reply": "今天只开午市！", "alternative_replies": ["本会已改午班"]},
        {"suggested_reply": "接口全部搞定，今天可以上线。", "alternative_replies": ["登录测完了 导出还卡权限 今天不上"]},
        {"likely_meaning": "可能是问上线进度。", "reply_options": [{"text":"还差导出"}]},
        {"suggested_reply": "这次我就不去啦"},
    ]

    class Gateway(BaseHTTPRequestHandler):
        def do_POST(self):
            payload = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            index = len(server_calls)
            server_calls.append((self.path, payload))
            if index >= len(responses):
                self.send_error(400)
                return
            message = {"role":"assistant", "content":json.dumps(responses[index], ensure_ascii=False)}
            body = json.dumps({"id":"test", "model":"offline", "choices":[{"index":0, "message":message,
                                                                        "finish_reason":"stop"}]}).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args):
            pass

    os.environ["NO_PROXY"] = "localhost,127.0.0.1"
    with HTTPServer(("127.0.0.1", 0), Gateway) as gateway, tempfile.TemporaryDirectory(prefix="voice-check-") as folder:
        runner = Thread(target=gateway.serve_forever, daemon=True)
        runner.start()
        endpoint = "http://127.0.0.1:%d/v1" % gateway.server_port
        config = {"ai":{"default_provider":provider,"providers":{provider:{
            "model":"offline", "managed_service":True, "base_url":endpoint,
        }}}}
        samples = [
            (peer_id,"哈哈 早餐协会今天又没开门"), (my_id,"本会今日休业"),
            (peer_id,"哈哈 会长又睡过头了"), (my_id,"改去午餐部了"),
            (peer_id,"接口联调呢"), (my_id,"导出还差点"),
            (peer_id,"早餐协会今天营业吗"),
        ]
        started = time.time()
        rows = [Message(str(started-900+i*90),"我" if who == my_id else "示例小陆","text",body,
                        conversation_id="mock",sender_id=who,is_self=who==my_id,message_id=str(i))
                for i,(who,body) in enumerate(samples)]
        assistant = PersonAssistant(Path(folder),source_key="synthetic",account_id=my_id,config=config,messages=lambda:rows)

        def submit(kind="recommend", **extra):
            job = assistant.start_job(AssistantJobRequest(kind=kind,sender_id=peer_id,conversation_id="mock",**extra))
            deadline = time.monotonic()+10
            while job["status"] in {"queued","running"} and time.monotonic() < deadline:
                time.sleep(.02)
                job = assistant.get_job(job["id"])
            check(job["status"] == "completed", str(job.get("error_code", "job timeout")))
            return job["result"]

        try:
            playful = submit()
            check(playful["reply_voice"]["scene"] == "playful" and playful["suggested_reply"] == "今天只开午市", "voice")
            check(not playful["alternative_replies"], "filler")
            another = submit(reply_style="playful", avoid_replies=[playful["suggested_reply"]])
            check(another["suggested_reply"] == "本会已改午班", "rewrite")
            rows.append(Message(str(started-5),"示例小陆","text","接口能上线了么？",conversation_id="mock",
                                sender_id=peer_id,is_self=False,message_id="7"))
            work = submit(instruction="登录测完，导出还卡在权限，今天先不上")
            check(work["reply_voice"]["scene"] == "work" and work["suggested_reply"].startswith("登录测完了"), "work")
            check(submit("interpret")["suggested_reply"] == "还差导出", "interpret")
            pasted = draft_once(PasteRequest(kind="recommend",text="一起去书店吗",reply_style="decline"),config)
            check(pasted["paste_only"] and pasted["reply_voice"]["pairs"] == 0, "paste")
            check(len(server_calls) == len(responses), "request count")
            check(all(path == "/v1/chat/completions" and "temperature" not in body for path,body in server_calls),
                  "gateway contract")
            prompts = [json.dumps(body["messages"],ensure_ascii=False) for _,body in server_calls]
            check(all(my_id not in p and peer_id not in p for p in prompts), "identifier leak")
            check("导出还差点" not in prompts[0] and "本会今日休业" in prompts[0], "unrelated subject")
            check("改去午餐部" not in prompts[2] and "导出还差点" in prompts[2], "work style")
            check("书店" in prompts[-1] and all(word not in prompts[-1] for word in ("接口","午餐部","协会")), "paste leak")
            check(not list(Path(folder).rglob("*")), "unexpected persistent history")
        finally:
            assistant.close()
            gateway.shutdown()
            runner.join(3)
    target.parent.mkdir(exist_ok=True,parents=True)
    target.write_text(json.dumps({"ok":True, "frozen":bool(getattr(sys,"frozen",False)),
        "synthetic":True,"loopback_only":True, "calls":len(server_calls),
        "checks":["playful","work","interpret","no repeated answer","source isolation","no stored examples"]}),"utf-8")


if __name__ == "__main__":
    main()
