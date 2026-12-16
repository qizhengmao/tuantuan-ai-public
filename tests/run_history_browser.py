"""Exercise the shipped UI on an isolated, synthetic file-mode library."""
from __future__ import annotations
from datetime import datetime, timedelta
import csv
import os
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
import threading
import time

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import uvicorn
from src.history_sync import HistorySync
import web_app
from run_daily_browser import prepare


def main():
    with tempfile.TemporaryDirectory(prefix="tuantuan-local-library-") as folder:
        os.chdir(folder)
        prepare(Path.cwd())
        cfg=web_app._base_config()
        cfg["retention"]={"enabled":True}
        source=Path(cfg["input_csv"])
        source.write_text("time,sender,type,content,conversation,message_id,sender_id,conversation_id,is_sender,conversation_type\n",encoding="utf-8-sig")
        web_app._HISTORY=sync=HistorySync(Path.cwd(),cfg,on_change=web_app._history_changed)
        sync.run()
        sync.start()
        dest=Path(folder)/"export.csv"
        with dest.open("w",encoding="utf-8-sig",newline="") as stream:
            output=csv.writer(stream)
            output.writerow(source.read_text("utf-8-sig").strip().split(","))
            for i in range(600):
                owner=i%2==0
                room="r-"+str(i%5)
                display=["设计小组","周末徒步小分队","小鹿","阿芝","桃子"][i%5]
                if i%5<2:
                    room+="@chatroom"
                question="周六下雨就去看展吧，六点在老地方碰头？" if i%5 else "项目评审的时间定了吗"
                reply=["好嘞","行 我晚点看看","哈哈哈","今天项目的需求已完成","OK 收到"][i%5]
                date=datetime.now()-timedelta(hours=24+i*12)
                output.writerow([date.isoformat(" ",timespec="seconds"),"我" if owner else ("小溪" if i%5<2 else display),"文本",
                    reply if owner else question,display,room+":"+str(i),"owner" if owner else "peer"+str(i%5),room,
                    int(owner),"group" if i%5<2 else "private"])
        sock=socket.socket()
        sock.bind(("127.0.0.1",0))
        port=sock.getsockname()[1]
        server=uvicorn.Server(uvicorn.Config(web_app.app,lifespan="off",log_level="warning",access_log=False))
        thread=threading.Thread(target=server.run,kwargs={"sockets":[sock]},daemon=True)
        thread.start()
        try:
            for _ in range(200):
                if server.started:break
                time.sleep(.02)
            assert server.started
            return subprocess.run(["node",str(ROOT/"tests/test_history_browser.cjs"),str(port),str(dest)],
                                  cwd=ROOT,timeout=160).returncode
        finally:
            server.should_exit=True
            thread.join(5)
            sync.close()
            for service in web_app._PERSON_ASSISTANTS.values():
                service.close()
            os.chdir(ROOT)


if __name__=="__main__":
    raise SystemExit(main())
