"""macOS desktop entry. Importable on other platforms for offline smoke tests."""
from __future__ import annotations

import json
import math
import os
from pathlib import Path
import socket
import sys
import tempfile
import threading
import time

APP = Path(__file__).resolve().parent
sys.path.insert(0, str(APP))
from src.login_start import LoginPreferences
from src.pet_desktop import PetDesktopApi, EXPANDED, MODE_SIZES, pet_region

TITLE = "团团 AI 公开版"


def prepare(root):
    from src.retention import safe_managed_path
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    for folder in ("data", "output", "exports"):
        safe_managed_path(root, root / folder).mkdir(mode=0o700, exist_ok=True)
    config = safe_managed_path(root, root / "config.yaml")
    if not config.exists():
        import yaml
        data = yaml.safe_load((APP / "config.example.yaml").read_text(encoding="utf-8"))
        data["live_notifications_enabled"] = False
        data["live_alerts"] = {"enabled": False, "ai_enabled": False}
        config.write_text(yaml.safe_dump(data, allow_unicode=True, sort_keys=False), encoding="utf-8")
    chat = safe_managed_path(root, root / "data/chat.csv")
    if not chat.exists():
        chat.write_text("时间,发送人,类型,内容,会话,wxid,message_id,sender_id,is_sender,conversation_type\n", encoding="utf-8-sig")
    os.chdir(root)


class LocalServer:
    def __init__(self):
        import uvicorn
        from web_app import app
        self.socket = socket.socket(socket.AF_INET,socket.SOCK_STREAM)
        self.socket.bind(("127.0.0.1",0))
        self.url = "http://127.0.0.1:" + str(self.socket.getsockname()[1])
        self.server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", access_log=False, log_level="warning",
                                                   log_config=None, loop="asyncio", http="h11", ws="none"))
        self.thread = threading.Thread(target=self.server.run, kwargs={"sockets":[self.socket]},
                                       daemon=True, name="tuantuan-backend")

    def start(self):
        self.thread.start()
        for _ in range(600):
            if self.server.started:
                return self.url
            if not self.thread.is_alive():
                break
            time.sleep(.05)
        raise RuntimeError("无法启动团团的本机服务")

    def stop(self):
        self.server.should_exit = True
        self.thread.join(timeout=10)
        self.socket.close()


def _clipboard(value):
    import subprocess
    subprocess.run(["/usr/bin/pbcopy"], input=value.encode(), check=True, timeout=4,
                   env={**os.environ, "LANG":"en_US.UTF-8", "LC_ALL":"en_US.UTF-8"})


def _later(fn, *args):
    from PyObjCTools import AppHelper
    from Foundation import NSThread
    if NSThread.isMainThread():
        fn(*args)
    else:
        AppHelper.callAfter(fn,*args)


def visible_region(mode, scale, size):
    width,height = pet_region(mode, scale)
    return max(0,size[0]-width),0,width,height


def constrain(x,y,area,mode,scale):
    """Constrain only the visible rectangle of the fixed, transparent canvas."""
    dx,_,width,height = visible_region(mode,scale,EXPANDED)
    left,bottom,w,h = area
    return max(left-dx, min(x,left+w-width-dx)), max(bottom,min(y,bottom+h-height))


class Desk(LoginPreferences):
    def __init__(self, pet):
        self._pet=pet
        self._reader_origin=pet._url
        self._window=None

    def copy_text(self, text):
        return self._pet.copy_text(text)

    def get_pet_settings(self):
        return self._pet.get_pet_settings()

    def save_pet_settings(self, settings):
        return self._pet.save_pet_settings(settings)

    def import_pet_skin(self):
        if not self._window:
            return {"ok":False}
        import webview
        files=self._window.create_file_dialog(webview.FileDialog.OPEN,allow_multiple=False,
                                               file_types=("Pet (*.png;*.webp;*.gif)",))
        return self._pet._store.import_skin(files[0]) if files else {"ok":False,"cancelled":True}

    def preview_reminder(self):
        return self._pet.preview_reminder()


class MacPet(PetDesktopApi):
    def __init__(self, root, url):
        super().__init__(root,clipboard_writer=_clipboard,workbench_opener=self._open_desk)
        self._url=url
        self._reader_origin=url
        self._desk=Desk(self)
        self._status_item=None
        self._target=None
        self._timer=None
        self._surface={"mode":"macos_alpha","applied":True}

    def _native_frame(self):
        from AppKit import NSScreen
        window=self._window.native
        area=(window.screen() or NSScreen.mainScreen()).visibleFrame()
        return (area.origin.x,area.origin.y,area.size.width,area.size.height)

    def _place(self,dx=0,dy=0,reset=False):
        import Foundation
        win=self._window.native
        area=self._native_frame()
        frame=win.frame()
        x,y=frame.origin.x+dx,frame.origin.y-dy
        if reset:
            x=area[0]+area[2]-EXPANDED[0]-18
            y=area[1]+20
        x,y=constrain(x,y,area,self._mode,self._art_scale)
        if (x,y)!=(frame.origin.x,frame.origin.y):
            win.setFrameOrigin_(Foundation.NSMakePoint(round(x),round(y)))
        self._mask()

    def _mask(self):
        import AppKit
        native=self._window.native
        if self._quitting or not native or not native.isVisible():
            return
        frame=native.frame()
        mx,my=AppKit.NSEvent.mouseLocation()
        x,y,w,h=visible_region(self._mode,self._art_scale,(frame.size.width,frame.size.height))
        inside=x<=mx-frame.origin.x<x+w and y<=my-frame.origin.y<y+h
        # A drag that began inside the pet must keep its final mouse-up.
        if not inside and AppKit.NSEvent.pressedMouseButtons() and not native.ignoresMouseEvents():
            return
        if bool(native.ignoresMouseEvents()) == inside:
            native.setIgnoresMouseEvents_(not inside)

    def _apply_appearance(self, result):
        self._art_scale=result["settings"]["scale"]
        if self._window and self._window.native:
            self._window.on_top=result["settings"]["always_on_top"]

    def set_pet_mode(self, mode):
        if mode not in MODE_SIZES or not self._window:
            return {"ok":False}
        self._mode=mode
        self._expanded=mode!="collapsed"
        _later(self._place)
        return {"ok":True,"mode":mode,"expanded":self._expanded}

    def move_pet(self, dx, dy):
        if not all(type(n) in (float,int) and math.isfinite(n) and abs(n)<=10000 for n in (dx,dy)):
            return {"ok":False}
        _later(self._place,dx,dy)
        return {"ok":True}

    def _open_desk(self):
        import webview
        with self._lock:
            if self._desk._window:
                self._desk._window.show()
            else:
                self._desk._window=webview.create_window(TITLE,self._url+"/",js_api=self._desk,
                    width=1200,height=800,min_size=(730,540),background_color="#F6F9F6")
                self._desk._window.events.closed += self._desk_closed
        return "已打开完整工作台"

    def _desk_closed(self):
        from src.native_reader import close_reader
        close_reader(self._desk)
        self._desk._window=None

    def _dispatch(self, name, detail):
        if not self._quitting and self._window:
            self._window.run_js("window.dispatchEvent(new CustomEvent("+json.dumps(name)+",{detail:"+
                                json.dumps(detail)+"}));")

    def _deliver_notice(self, notice):
        self._dispatch("tuantuan-notice", notice)
        signal=notice.get("signal") or {}
        if signal.get("windows"):
            _later(self._os_notice,signal)
        return True

    def _os_notice(self,signal):
        # Generic text only. The in-app sign is available even if macOS has
        # disabled banner permission for this application.
        try:
            import Foundation as F
            from src.pet_reminders import notice_text
            item=F.NSUserNotification.alloc().init()
            item.setTitle_(TITLE)
            item.setInformativeText_(notice_text(signal))
            F.NSUserNotificationCenter.defaultUserNotificationCenter().deliverNotification_(item)
        except (AttributeError,RuntimeError,TypeError):
            pass

    def preview_reminder(self):
        mode=self._store.load().get("reminder_mode","important")
        self._deliver_notice({"preview":True,"count":1,"quiet":False,
            "signal":{"kind":"important","key":"","count":1,"preview":True,"windows":mode in ("important","all")}})
        return {"ok":True,"requested":True}

    def _show(self):
        self._window.show()
        self._place()

    def _quit(self):
        from src.native_reader import close_reader
        self._quitting=True
        close_reader(self)
        close_reader(self._desk)
        if self._timer:
            self._timer.invalidate()
        if self._desk._window:
            self._desk._window.destroy()
        self._window.destroy()

    def close_pet(self):
        _later(self._quit)
        return {"ok":True}

    def _init_native(self):
        # WKWebView can fire loaded again after navigation or a renderer
        # restart. PyObjC classes are registered process-wide on definition.
        if self._target is not None or self._quitting:
            return
        import AppKit as A
        import Foundation as F
        from src.pet_reminders import ReminderWorker
        pet=self

        class TuantuanMenuTarget(A.NSObject):
            def showPet_(self, sender):
                pet._show()

            def hidePet_(self, sender):
                pet._window.hide()

            def openDesk_(self, sender):
                threading.Thread(target=pet._open_desk,daemon=True).start()

            def preferences_(self, sender):
                pet._show()
                threading.Thread(target=pet._dispatch,args=("pet-tray-command","settings"),daemon=True).start()

            def hitTestTimer_(self, timer):
                pet._mask()

            def quitPet_(self, sender):
                pet._quit()

        A.NSApplication.sharedApplication().setActivationPolicy_(A.NSApplicationActivationPolicyAccessory)
        self._target=TuantuanMenuTarget.alloc().init()
        bar=A.NSStatusBar.systemStatusBar()
        self._status_item=bar.statusItemWithLength_(A.NSVariableStatusItemLength)
        icon=A.NSImage.alloc().initWithContentsOfFile_(str(APP/"assets/pet-icon.png"))
        if icon:
            icon.setSize_(F.NSMakeSize(18,18))
            self._status_item.button().setImage_(icon)
        else:
            self._status_item.button().setTitle_(TITLE)
        self._status_item.button().setToolTip_(TITLE)
        menu=A.NSMenu.alloc().init()
        for label,action in (("显示团团","showPet:"),("隐藏团团","hidePet:"),("打开工作台","openDesk:"),
                             ("设置","preferences:"),("退出团团","quitPet:")):
            item=A.NSMenuItem.alloc().initWithTitle_action_keyEquivalent_(label,action,"")
            item.setTarget_(self._target)
            menu.addItem_(item)
        self._status_item.setMenu_(menu)
        self._place(reset=True)
        self._window.native.orderFrontRegardless()
        self._timer=F.NSTimer.scheduledTimerWithTimeInterval_target_selector_userInfo_repeats_(
            .04,self._target,"hitTestTimer:",None,True)
        self._reminders=ReminderWorker(self._url,self._deliver_notice)
        self._reminders.start()

    def _ready(self):
        _later(self._init_native)


def self_test():
    """Same actual frozen entry, using no user files, Keychain or network service."""
    import importlib
    from urllib.request import ProxyHandler, Request, build_opener
    if sys.platform=="darwin":
        for module in ("AppKit","Security","Foundation","WebKit","webview","webview.platforms.cocoa","sqlcipher3","ApplicationServices"):
            importlib.import_module(module)
    before=Path.cwd()
    with tempfile.TemporaryDirectory(prefix="tuantuan-selftest-") as tmp:
        prepare(Path(tmp).resolve())
        import web_app
        # Also allow the macOS file-mode smoke check on the Windows build host.
        if sys.platform != "darwin":
            web_app._FILE_ONLY = True
        server=LocalServer()
        try:
            base=server.start()
            opener=build_opener(ProxyHandler({}))
            with opener.open(base+"/pet",timeout=5) as response:
                if b"history.js" not in response.read():
                    raise RuntimeError("pet assets missing")
            def api(path, data=None):
                body = json.dumps(data).encode() if data is not None else None
                request = Request(base+path, data=body, headers={"Content-Type":"application/json"})
                with opener.open(request, timeout=5) as response:
                    return json.load(response)

            def wait_for(expected):
                for _ in range(100):
                    result = api("/api/history/status")
                    if result.get("mode") == "files" and result.get("stage") == expected:
                        return result
                    time.sleep(.05)
                raise RuntimeError("history unavailable")

            state = wait_for("empty")
            chat = Path("data/chat.csv")
            with chat.open("a", encoding="utf-8") as handle:
                handle.write("2020-01-03 11:12:13,同事,文本,桌面历史示例,同事,peer,t1,peer,0,private\n")
            api("/api/history/sync", {"scope":state["scope"]})
            state = wait_for("ready")
            found = api("/api/history/search", {"scope":state["scope"],"query":"桌面历史"})
            if len(found["rows"]) != 1 or state["total"] != 1 or not api("/api/followups").get("scope"):
                raise RuntimeError("file-mode API unavailable")
            if api("/api/recalls").get("total") or web_app._WECHAT_CONVERSATIONS:
                raise RuntimeError("unexpected native adapter")
            from tools.check_history_runtime import check
            check()
        finally:
            server.stop()
            os.chdir(before)
    print("Tuantuan AI desktop self-test passed")


def main():
    if sys.argv[1:]==["--self-test"]:
        self_test()
        return
    if sys.platform!="darwin":
        raise SystemExit("macOS only")
    import fcntl
    import webview
    import certifi
    os.umask(0o077)
    os.environ.setdefault("SSL_CERT_FILE",certifi.where())
    root=(Path.home()/"Library/Application Support/TuantuanPublic").resolve()
    prepare(root)
    with (root/"desktop.lock").open("a+b") as lock:
        try:
            fcntl.flock(lock.fileno(),fcntl.LOCK_EX|fcntl.LOCK_NB)
        except BlockingIOError:
            return
        server=LocalServer()
        try:
            url=server.start()
            pet=MacPet(root,url)
            window=webview.create_window(TITLE,url+"/pet",js_api=pet,width=EXPANDED[0],height=EXPANDED[1],
                min_size=(100,120),transparent=True,frameless=True,easy_drag=False,shadow=False,
                on_top=pet.get_pet_settings()["settings"]["always_on_top"],resizable=False,hidden=True)
            pet.attach(window)
            window.events.loaded += pet._ready
            webview.start(gui="cocoa",private_mode=True,debug=False)
        finally:
            if "pet" in locals():
                pet._stop_reminders()
            server.stop()


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        if sys.platform=="darwin" and "--self-test" not in sys.argv:
            from AppKit import NSAlert
            dialog=NSAlert.alloc().init()
            dialog.setMessageText_("团团未能启动")
            dialog.setInformativeText_("请确认安装包对应当前 Mac 的芯片，再重新打开。错误类型："+type(exc).__name__)
            dialog.runModal()
        raise
