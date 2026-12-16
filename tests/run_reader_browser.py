"""Use a disposable local server and real desktop API with simulated native pickers."""
from __future__ import annotations

import os
from pathlib import Path
import secrets
import subprocess
import sys
import tempfile
import time

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import mac_app
import webview  # initialize the desktop runtime before changing the fixture directory
from src import native_reader
from test_database_source import named_snapshot


def main():
    with tempfile.TemporaryDirectory(prefix="tt-reader-demo-") as folder:
        root = Path(folder).resolve()
        mac_app.prepare(root)
        server = mac_app.LocalServer()
        url = server.start()
        import web_app
        secret = secrets.token_urlsafe(34)
        path = root/"synthetic.db"
        named_snapshot(path, number=320, pwd=secret)
        native_reader._ask = lambda title, text, hidden=False: secret if hidden else "owner"
        class Dialog:
            def get_current_url(self):
                return url+"/reader"
            def create_file_dialog(self, *args, **kwargs):
                return [str(path)]
            def create_confirmation_dialog(self,*args):
                return True
        native_reader._access_text = lambda: ["小河 2024-03-01 09:15\n明天见吗？","我 2024-03-01 09:16\n好，十点见"]
        reader = native_reader.ReaderBridge(url+"/reader",root)
        reader._window = Dialog()
        try:
            for _ in range(100):
                if web_app._HISTORY and web_app._HISTORY.library():
                    break
                time.sleep(.025)
            proc = subprocess.Popen(["node", str(ROOT/"tests/test_reader_browser.cjs"), url.split(":")[-1]],
                cwd=ROOT, text=True,encoding="utf-8",stdin=subprocess.PIPE,stdout=subprocess.PIPE)
            import json
            operations = {k:getattr(reader,k) for k in ("current_messages","pick_databases","confirm_databases","discard_databases","database_progress","cancel_database_import")}
            import threading
            timer=threading.Timer(130,proc.kill)
            timer.start()
            try:
                for line in proc.stdout:
                    if not line.startswith("bridge "):
                        print(line,end="",flush=True)
                        continue
                    call = json.loads(line[7:])
                    value = operations[call[0]](*call[1:])
                    assert secret not in str(value) and path.name not in str(value)
                    proc.stdin.write(json.dumps(value)+"\n")
                    proc.stdin.flush()
                return proc.wait(timeout=12)
            finally:
                timer.cancel()
                if proc.poll() is None:
                    proc.kill()
                    proc.wait()
        finally:
            reader._close()
            server.stop()
            os.chdir(ROOT)


if __name__=="__main__":
    raise SystemExit(main())
