"""Offline smoke test for the shipped Qt renderer, timer and local API.

Run with EXE --internal-worker tools/check_daily_runtime.py output/daily-runtime.json
or python -m tools.check_daily_runtime output/daily-runtime.json. Uses a temporary
folder and ephemeral port, no production startup, model, tray or desktop window.
"""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import re
import socket
import sys
import tempfile
import threading
import time
from types import SimpleNamespace


def require(value, description):
    if not value:
        raise RuntimeError(description)


def main():
    path = Path(sys.argv[1]).resolve()
    path.parent.mkdir(parents=True, exist_ok=True)
    root = Path.cwd()
    os.environ["QT_API"] = "pyside6"
    use_native = "--native-hidden" in sys.argv and sys.platform == "win32"
    if not use_native:
        os.environ["QT_QPA_PLATFORM"] = "offscreen"
        # The offscreen plugin does not own a Windows D3D swap chain.
        os.environ["QTWEBENGINE_CHROMIUM_FLAGS"] = "--disable-gpu"
    from qtpy import QtCore, QtWidgets, QtWebEngineWidgets
    import uvicorn
    import web_app
    from src.followup_api import Action
    from src.followups import digest
    from src.parse import Message
    from src.pet_desktop import PetDesktopApi, EXPANDED
    from src.pet_reminders import ReminderWorker
    from src.desktop_instance import DesktopInstance

    checked = []
    html = (web_app.WEB_DIR / "pet.html").read_text(encoding="utf-8")
    assets = re.findall(r'/static/([\w./-]+)\?v=([0-9a-f]{16})', html)
    require(len(assets) >= 11, "missing asset references")
    for asset, revision in assets:
        require(hashlib.sha256((web_app.WEB_DIR / asset).read_bytes()).hexdigest()[:16] == revision, asset)
    checked.append("versioned assets")
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication(["check_daily_runtime"])
    with tempfile.TemporaryDirectory(prefix="tuantuan-qt-") as dirname:
        os.chdir(dirname)
        try:
            now = int(time.time())
            sample = Message(str(now - 12), "测试助手", "text", "明天几点到？", "测试会话",
                             "synthetic-mid", sender_id="sample", conversation_id="sample", is_self=False)
            store = web_app._build_message_store([sample])
            scope = digest("runtime", "temporary")
            def context():
                return store, scope, "我", (), {}
            inbox = web_app._INBOX
            inbox.context = context
            inbox.started = 0
            web_app._WECHAT_CONVERSATIONS = SimpleNamespace(snapshot=lambda: {}, reminder_binding=lambda: {})
            web_app._base_config = lambda: {"input_csv":"data/chat.csv", "wechat_export":{"enabled":False}}
            web_app._config = web_app._base_config
            src = Path("data/chat.csv")
            src.parent.mkdir(exist_ok=True)
            src.write_text("time,sender,type,content\n", encoding="utf-8")
            # The only network listener and native renderer belong to this temporary fixture.
            sock = socket.socket()
            sock.bind(("127.0.0.1", 0))
            url = "http://127.0.0.1:" + str(sock.getsockname()[1])
            primary = DesktopInstance(Path(dirname), url, "pet")
            secondary = DesktopInstance(Path(dirname), url, "pet")
            raised = threading.Event()
            try:
                require(primary.claim() and not secondary.claim(), "one pet")
                primary.listen(raised.set)
                require(raised.wait(2), "wake existing pet")
                checked.append("duplicate launch reuses the existing instance")
            finally:
                primary.close()
            config = uvicorn.Config(web_app.app, lifespan="off", access_log=False, log_config=None, log_level="error")
            server = uvicorn.Server(config)
            thread = threading.Thread(target=server.run, kwargs={"sockets": [sock]}, daemon=True)
            thread.start()
            try:
                def until(fn, label, seconds=8):
                    start = time.monotonic()
                    while time.monotonic() - start < seconds:
                        app.processEvents()
                        ready = fn()
                        if ready:
                            return ready
                        time.sleep(.01)
                    raise TimeoutError(label)
                until(lambda: server.started, "local server")
                view = QtWebEngineWidgets.QWebEngineView()
                view.setWindowFlags(QtCore.Qt.WindowType.FramelessWindowHint)
                if use_native:
                    # Render through the native Qt platform without putting a
                    # window on the desktop or interacting with the live pet.
                    view.setAttribute(QtCore.Qt.WidgetAttribute.WA_DontShowOnScreen)
                    view.setAttribute(QtCore.Qt.WidgetAttribute.WA_ShowWithoutActivating)
                view.resize(*EXPANDED)
                view.webview = view
                api = PetDesktopApi(dirname)
                api.attach(SimpleNamespace(native=view))
                state = api._initialize_surface()
                require(state["applied"] and view.page().backgroundColor().alpha() == 0, "alpha")
                api._placed = True
                before = view.geometry()
                for mode, size in [("menu", (224,440)), ("panel", EXPANDED), ("collapsed", (136,156))]:
                    api.set_pet_mode(mode)
                    region = view.mask().boundingRect()
                    require((region.width(), region.height()) == size and view.geometry() == before, "fixed canvas")
                checked.append("fixed Qt alpha and masks")
                def evaluate(script):
                    answers = []
                    view.page().runJavaScript(script, lambda value: answers.append(value))
                    until(lambda: answers, "Qt callback", 4)
                    return answers[0]
                loaded = []
                view.loadFinished.connect(lambda value: loaded.append(value))
                view.show()  # Offscreen plugin or explicit WA_DontShowOnScreen.
                view.load(QtCore.QUrl(url + "/pet"))
                until(lambda: loaded, "render time", 20)
                require(loaded[0], "pet.html")
                until(lambda: evaluate("!!document.querySelector('.pet-art .friend-tuan .tt-head')"), "default sprite")
                require(evaluate("getComputedStyle(document.querySelector('.pet-art .tt-head')).animationName") == "tt-bob", "idle")
                require(evaluate("getComputedStyle(document.querySelector('.pet-art .bot-eyes')).animationName") == "tt-blink", "blink")
                until(lambda: evaluate("document.querySelector('.pet-art .resting .idle-loop')?.naturalWidth === 264"), "idle pose")
                require(evaluate("document.querySelector('.pet-button').getAnimations({subtree:true}).length") == 0, "idle work")
                for pose in ("look", "stretch", "look"):
                    play_pose(evaluate, pose)
                    until(lambda: evaluate("!!document.querySelector('.pet-art .posing .automatic-pose')?.offsetWidth"), "pose")
                    require(evaluate("document.querySelector('.pet-button').getAnimations({subtree:true}).length") == 0, "pose work")
                    require(evaluate("document.querySelector('.pet-art .automatic-pose').src").split("/")[-1].startswith(pose+"-"), "pose name")
                play_pose(evaluate, "idle")
                until(lambda: evaluate("!!document.querySelector('.pet-art .resting .idle-loop')?.offsetWidth"), "idle resumed")
                checked.append("QtWebEngine cached idle, look, stretch and animated fallback")
                if "--sample" in sys.argv:
                    sample_idle(app, path, evaluate)
                notices = []
                def deliver(notice):
                    notices.append(notice)
                    api._deliver_notice(notice)
                worker = ReminderWorker(url, deliver)
                worker.check_once()
                require(len(notices)==1 and notices[0]["signal"]["kind"]=="reply", "normal sign")
                require(not notices[0]["signal"]["windows"], "unexpected OS signal")
                worker.check_once()
                require(len(notices)==1, "duplicate sign")
                until(lambda: evaluate("!!document.querySelector('.pet-sign')"), "board")
                require(evaluate("document.querySelector('.pet-sign').textContent") == "1 条可能要回", "board count")
                require(evaluate("!!document.querySelector('.mode-collapsed .pet-art .act-sign')"), "non-activating sign")
                require(view.geometry() == before, "sign moved native surface")
                checked.append("native loopback sign without focus or duplicate")
                # Reload a second skin through the persisted settings path.
                api.save_pet_settings({"skin_id":"builtin-ling", "scale":1.6})
                loaded.clear()
                view.reload()
                until(lambda: loaded, "second renderer load", 20)
                until(lambda: evaluate("!!document.querySelector('.pet-art .friend-ling')"), "saved skin")
                require(evaluate("document.querySelector('.pet-zone').offsetHeight") == 219, "large mask")
                require(view.mask().boundingRect().height() == 219, "large Qt mask")
                checked.append("switch persisted at 160 percent")
                # Advance a local test clock without altering the Windows clock.
                initial = inbox.listing()
                item = initial["items"][0]
                inbox.change(Action(scope=scope, action="later", delay=1, key=item["key"], token=item["token"]))
                worker.check_once()
                require(notices[-1]["count"]==0, "snooze")
                inbox.clock = lambda: time.time()+65
                worker.check_once()
                require(notices[-1]["signal"]["kind"]=="due" and notices[-1]["signal"]["windows"], "due")
                require("测试" not in json.dumps(notices, ensure_ascii=False) and "sample" not in str(notices), "private text")
                require("明天" not in Path("data/pet/followups.json").read_text(encoding="utf-8"), "ledger")
                worker.close()
                checked.append("due Windows request, privacy")
                view.close()
                view.deleteLater()
                app.sendPostedEvents(None, QtCore.QEvent.Type.DeferredDelete)
                # Let the renderer release its inherited temporary working
                # directory before Windows attempts to delete the fixture.
                loop = QtCore.QEventLoop()
                QtCore.QTimer.singleShot(650, loop.quit)
                loop.exec()
            finally:
                server.should_exit = True
                thread.join(5)
        finally:
            os.chdir(root)
    path.write_text(json.dumps(dict(ok=True, frozen=bool(getattr(sys, "frozen", False)),
        checks=checked, real_ai_or_chat_used=False, real_toast_sent=False)), encoding="utf-8")


def play_pose(evaluate, action):
    require(evaluate(f"""(() => {{
        const vm = document.querySelector('#pet-app')._vnode?.component?.proxy;
        if (!vm) return false;
        vm.act('{action}');
        return vm.friendAction === '{action}';
    }})()"""), "gesture stress fixture")


def sample_idle(app, path, evaluate):
    """Optional local diagnostic using synthetic data and a hidden Qt backend."""
    import psutil
    parent = psutil.Process()
    processes = [parent, *(child for child in parent.children() if child.name().lower().startswith("qtwebengine"))]
    measurements = []
    for process in processes:
        process.cpu_percent()
    start = time.monotonic()
    for step in range(1, 17):
        if "--stress" in sys.argv:
            play_pose(evaluate, "look" if step % 2 else "stretch")
        while time.monotonic() < start + step * 5:
            app.processEvents()
            time.sleep(.004)
        measurements.append({"time": step*5, "memory": [int(getattr(p.memory_info(),"private",p.memory_info().rss)/2**20) for p in processes],
            "cpu":[round(p.cpu_percent()/psutil.cpu_count(),1) for p in processes],
            "js_mb": evaluate("Math.round(performance.memory.usedJSHeapSize/1048576)"),
            "clock": evaluate("document.querySelector('.pet-art .resting img')?.offsetWidth ? '20' : 'action'"),
            "motions":evaluate("document.getAnimations().map(x=>x.animationName+':'+x.playState).join(',')")})
        path.with_suffix(".samples.json").write_text(json.dumps(measurements),encoding="utf-8")


if __name__ == "__main__":
    main()
