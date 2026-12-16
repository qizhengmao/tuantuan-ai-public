"""Windows offscreen pywebview smoke with a synthetic database and fake file picker."""
from __future__ import annotations

import os
import sys
from pathlib import Path
import tempfile
import time
from types import SimpleNamespace

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
os.environ.setdefault("QT_API","pyside6")
os.environ.setdefault("QT_QPA_PLATFORM","offscreen")
os.environ.setdefault("QTWEBENGINE_CHROMIUM_FLAGS","--disable-gpu")
import webview
import qtpy.QtWebEngineWidgets
from src import native_reader
import mac_app
from test_database_source import new_snapshot


def main():
    if sys.platform!="win32" or os.environ.get("QT_QPA_PLATFORM")!="offscreen":
        raise SystemExit("Use an isolated Windows Qt offscreen environment")
    with tempfile.TemporaryDirectory(prefix="tt-qt-synthetic-") as folder:
        root=Path(folder).resolve()
        import secrets
        password=secrets.token_urlsafe(28)
        source=new_snapshot(root/"sample.db",n=126,password=password)
        bulk=new_snapshot(root/"bulk.db",n=3250,password=password)
        # Hold the first import after one write batch until cancelled via the real bridge.
        real_import=native_reader.data.import_sources
        def exercise_cancel(lib, sources, *args, **kwargs):
            if sources[0].path != bulk.path:
                return real_import(lib,sources,*args,**kwargs)
            def after_batch(n):
                kwargs["progress"](n)
                if n>=1536:
                    until=time.monotonic()+9
                    while time.monotonic()<until and not kwargs["cancelled"]():
                        time.sleep(.02)
                    if not kwargs["cancelled"]():
                        raise TimeoutError
            return real_import(lib,sources,*args,**dict(kwargs,progress=after_batch))
        native_reader.data.import_sources=exercise_cancel
        native_reader._ask=lambda *args:password
        mac_app.prepare(root)
        server=mac_app.LocalServer()
        url=server.start()
        win=webview.create_window("Test",url+"/pet",hidden=True)
        owner=SimpleNamespace(_reader_origin=url,_window=win)
        done=[]
        def exercise():
            try:
                win.events.loaded.wait(10)
                assert native_reader.open_reader(owner)["ok"]
                view=owner._reader._window
                view.create_file_dialog=lambda *a,**kw:[str(bulk.path)]
                assert view.events.loaded.wait(12)
                assert view.get_current_url()==url+"/reader?desktop=1"
                def check(expr,wait=7):
                    end=time.monotonic()+wait
                    while time.monotonic()<end:
                        if view.evaluate_js(expr):
                            return
                        time.sleep(.1)
                    raise RuntimeError("Qt reader state did not match "+expr)
                check("typeof window.pywebview?.api?.pick_databases==='function'")
                check("!document.getElementById('pickDb').disabled")
                view.run_js("document.getElementById('pickDb').click()")
                check("!document.getElementById('reviewDb').hidden")
                view.run_js("document.getElementById('own').click();document.getElementById('importDb').click()")
                check("document.getElementById('importMeter').value===1536")
                check("!document.getElementById('stopImport').disabled")
                view.run_js("document.getElementById('stopImport').click()")
                check("document.getElementById('bulkStatus').textContent.includes('已取消本次导入')")
                check("document.getElementById('historyCount').textContent==='0'")
                assert not owner._reader._active
                view.create_file_dialog=lambda *a,**kw:[str(source.path)]
                view.run_js("document.getElementById('pickDb').click()")
                check("!document.getElementById('reviewDb').hidden")
                view.run_js("document.getElementById('own').click();document.getElementById('importDb').click()")
                check("document.getElementById('historyCount').textContent==='126'")
                done.append(True)
            except Exception:
                import traceback
                traceback.print_exc()
            finally:
                native_reader.close_reader(owner)
                win.destroy()
        try:
            webview.start(exercise,gui="qt",debug=False,private_mode=True)
        finally:
            native_reader.data.import_sources=real_import
            server.stop()
            os.chdir(ROOT)
        if not done:
            raise SystemExit(1)
        print("PASS Qt offscreen, cancelled at 1536 of 3250, rollback verified, then imported 126 rows")


if __name__=="__main__":
    main()
