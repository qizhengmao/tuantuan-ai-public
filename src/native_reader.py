"""Desktop-only bridge for the owner-selected data source.

All file paths come from the OS picker. The password prompt is a native
control: neither the browser page nor the web service receives a secret.
"""
from __future__ import annotations

from collections import deque
from pathlib import Path
import secrets
import threading
import sys
import time
from urllib.parse import urlsplit

from src import database_source as data
from src.chat_library import ForeignAccount

_PREVIEW_TTL = 180
_LIST_NAMES = {"消息列表","消息","聊天记录","聊天消息","Messages","Chat history","Chat History"}
_CLOSED = "请在团团的本机读取窗口中操作。"
_UNSUPPORTED = "微信未提供可读的消息列表。可以导入数据库或粘贴从微信复制的原文。"


def _windows_prompt(title, prompt, secret):
    import win32api
    import win32con as w
    import win32gui as gui
    child = w.WS_CHILD | w.WS_VISIBLE
    interactive = child | w.WS_TABSTOP
    style = w.WS_POPUP | w.WS_CAPTION | w.WS_SYSMENU | w.DS_MODALFRAME | w.DS_SETFONT | w.DS_CENTER
    template = [
        [title, (0,0,294,109), style, None, (9, "Microsoft YaHei UI")],
        [130, prompt, 200, (12,9,270,34), child | w.SS_LEFT | w.SS_NOPREFIX],
        ["EDIT", "", 201, (12,45,270,19),
         interactive | w.WS_BORDER | w.ES_AUTOHSCROLL | (w.ES_PASSWORD if secret else 0)],
        [128, "继续", w.IDOK, (150,78,62,20), interactive | w.BS_DEFPUSHBUTTON],
        [128, "取消", w.IDCANCEL, (220,78,62,20), interactive],
    ]
    answer = []
    def init(hwnd, *_):
        control = gui.GetDlgItem(hwnd,201)
        gui.SendMessage(control, w.EM_SETLIMITTEXT, 2048 if secret else 512, 0)
        gui.SetForegroundWindow(hwnd)
        gui.SetFocus(control)
        return 0
    def command(hwnd, msg, wp, lp):
        code = wp & 65535
        if code not in (w.IDOK,w.IDCANCEL):
            return 0
        if code == w.IDOK:
            answer.append(gui.GetDlgItemText(hwnd,201))
        gui.SetDlgItemText(hwnd,201,"")
        gui.EndDialog(hwnd,code)
        return 1
    gui.DialogBoxIndirect(win32api.GetModuleHandle(None), template, 0,
                          {w.WM_INITDIALOG:init,w.WM_COMMAND:command})
    return answer[0] if answer else None


def _mac_prompt(title, prompt, secret):
    import AppKit as A
    from Foundation import NSThread
    from PyObjCTools import AppHelper
    event, reply = threading.Event(), []
    def ask():
        try:
            alert = A.NSAlert.alloc().init()
            alert.setMessageText_(title)
            alert.setInformativeText_(prompt)
            alert.addButtonWithTitle_("继续")
            alert.addButtonWithTitle_("取消")
            field = (A.NSSecureTextField if secret else A.NSTextField).alloc().initWithFrame_(((0,0),(340,26)))
            alert.setAccessoryView_(field)
            alert.window().setInitialFirstResponder_(field)
            if alert.runModal()==A.NSAlertFirstButtonReturn:
                reply.append(str(field.stringValue()))
            field.setStringValue_("")
        finally:
            event.set()
    if NSThread.isMainThread():
        ask()
    else:
        AppHelper.callAfter(ask)
        event.wait()
    return reply[0] if reply else None


def _ask(title, prompt, secret=False):
    if sys.platform == "win32":
        return _windows_prompt(title,prompt,secret)
    if sys.platform == "darwin":
        return _mac_prompt(title,prompt,secret)
    raise data.SourceError("当前系统不支持原生输入。请导入已有的聊天文件。")


def _windows_text():
    """Read only one visible, explicitly named message list. Never click or scroll."""
    import win32gui
    from desktop_app import WeChatUIAutomationAdapter
    try:
        adapter = WeChatUIAutomationAdapter()
    except Exception:
        raise data.SourceError("请打开一个微信主窗口并停在自己的聊天中。") from None
    try:
        if win32gui.IsIconic(adapter.hwnd):
            raise data.SourceError("请先将电脑微信窗口恢复到桌面。")
        controls = [c for c in adapter._controls() if c.ControlTypeName in ("ListControl","DocumentControl")
                    and adapter._visible(c) and c.Name.strip() in _LIST_NAMES]
        if len(controls)!=1:
            raise data.SourceError(_UNSUPPORTED)
        container = controls[0]
        bounds = container.BoundingRectangle
        pid = container.ProcessId
        result = []
        if container.ControlTypeName=="DocumentControl":
            control = container.GetPattern(adapter.uia.PatternId.TextPattern)
            if control:
                for span in control.GetVisibleRanges()[:128]:
                    result.append(span.GetText(12001))
            return result
        node = container.GetFirstChildControl()
        deadline = time.monotonic()+4
        n = 0
        while node and n<1000 and time.monotonic()<deadline:
            n += 1
            if (node.ControlTypeName in ("ListItemControl","TextControl","GroupControl")
                    and node.ProcessId==pid and not node.IsPassword and adapter._visible(node)):
                rect = node.BoundingRectangle
                if (rect.top>=bounds.top and rect.bottom<=bounds.bottom and rect.left>=bounds.left
                        and rect.right<=bounds.right):
                    value = node.Name
                    if value and value.strip():
                        result.append(value)
            node = node.GetNextSiblingControl()
        return result
    finally:
        adapter.close()


def _mac_text():
    import ApplicationServices as AX
    import AppKit as A
    from objc import autorelease_pool
    with autorelease_pool():
        if not AX.AXIsProcessTrusted():
            raise data.SourceError("如需从当前窗口读原文，请先在 macOS「隐私与安全性 → 辅助功能」授权团团。")
        apps = A.NSRunningApplication.runningApplicationsWithBundleIdentifier_("com.tencent.xinWeChat")
        if len(apps)!=1:
            raise data.SourceError("请先打开电脑微信，停在自己的聊天中。")
        app = AX.AXUIElementCreateApplication(apps[0].processIdentifier())
        AX.AXUIElementSetMessagingTimeout(app, 1.0)
        def attr(node, key):
            status, value = AX.AXUIElementCopyAttributeValue(node,key,None)
            return value if status==0 else None
        window = attr(app,"AXMainWindow")
        if not window or attr(window,"AXMinimized"):
            raise data.SourceError("请将微信主窗口恢复到桌面。")
        todo = deque([(window,0)])
        remaining = 500
        result = []
        while todo and remaining>0:
            node, level = todo.popleft()
            remaining -= 1
            role = attr(node,"AXRole")
            if role in ("AXList","AXTable","AXOutline"):
                if any(attr(node, key) in _LIST_NAMES for key in ("AXTitle","AXDescription")):
                    result.append(node)
                continue
            if level<12 and role in ("AXWindow","AXGroup","AXSplitGroup","AXScrollArea","AXTabGroup"):
                todo.extend((child, level+1) for child in (attr(node,"AXChildren") or [])[:80])
        if todo or len(result)!=1:
            raise data.SourceError(_UNSUPPORTED)
        lines = []
        visible = attr(result[0],"AXVisibleRows") or attr(result[0],"AXVisibleChildren") or []
        for row in visible[:128]:
            if attr(row, "AXRole") not in ("AXRow","AXGroup","AXStaticText","AXCell"):
                continue
            values = []
            queue = deque([(row,0)])
            budget = 30
            while queue and budget:
                budget -= 1
                child, level = queue.popleft()
                role = attr(child,"AXRole")
                if role == "AXStaticText":
                    text = attr(child,"AXValue")
                    if isinstance(text,str) and text.strip():
                        values.append(str(text))
                elif level<4 and role in ("AXRow","AXGroup","AXCell"):
                    queue.extend((x,level+1) for x in (attr(child,"AXChildren") or [])[:25])
            if values:
                lines.append("\n".join(values))
        return lines


def _access_text():
    if sys.platform == "win32":
        items = _windows_text()
    elif sys.platform == "darwin":
        items = _mac_text()
    else:
        raise data.SourceError(_UNSUPPORTED)
    lines = [v.strip() for v in items if isinstance(v,str) and v.strip()]
    if not lines:
        raise data.SourceError(_UNSUPPORTED)
    if max(map(len,lines))>12000 or len(lines)>300 or sum(map(len,lines))>350000:
        raise data.SourceError("当前内容过长，请改用批量导入。")
    return lines


class ReaderBridge:
    """Give a short-lived, fixed-origin reader window a minimal native API."""

    def __init__(self, url, root):
        self._url = url
        self._root = Path(root).resolve()
        self._window = None
        self._lock = threading.RLock()
        self._busy = threading.Lock()
        self._pending = None
        self._active = None
        self._timer = None
        self._closed = threading.Event()

    def _trusted(self):
        try:
            return bool(not self._closed.is_set() and self._window
                        and self._window.get_current_url() == self._url)
        except Exception:
            return False

    def _clear(self, preview=None):
        with self._lock:
            if preview is not None and (not self._pending or self._pending[5] != preview):
                return
            if self._timer:
                self._timer.cancel()
            self._timer = self._pending = None

    def _close(self):
        self._closed.set()
        self._clear()

    def _library(self, scope):
        from src.history_sync import file_library
        return file_library(self._root,scope)

    def _run(self, action):
        if not self._trusted():
            return {"ok": False,"error":_CLOSED}
        if not self._busy.acquire(blocking=False):
            return {"ok":False,"error":"已有一个操作正在进行。"}
        try:
            return action()
        except data.SourceError as error:
            return {"ok":False,"error":str(error)}
        except ForeignAccount:
            return {"ok":False,"error":data.MIXED}
        except InterruptedError:
            return {"ok":False,"cancelled":True}
        except Exception:
            return {"ok":False,"error":"本机读取未完成。请检查所选文件、权限和可用磁盘空间。"}
        finally:
            self._busy.release()

    def choose_history_folder(self, scope, remove=False):
        def action():
            from src.login_start import LoginPreferences
            self._library(scope)
            if type(remove) is not bool:
                return {"ok":False}
            if not remove and not self._window.create_confirmation_dialog(
                    "选择自动补齐目录","仅选择存放本人同一账号导出记录的专用文件夹。"
                    "团团将在启动时和运行中导入其中的历史包、CSV 和 JSON 等文件。"):
                raise InterruptedError
            prefs = LoginPreferences()
            prefs._window = self._window
            return prefs.choose_history_folder(scope,remove)
        return self._run(action)

    def pick_databases(self, scope):
        """Do not expose paths, credentials, keys or raw records to JavaScript."""
        def action():
            import webview
            self._clear()
            lib = self._library(scope)
            selected = self._window.create_file_dialog(webview.FileDialog.OPEN,allow_multiple=True,
                file_types=("聊天数据库 (*.db;*.sqlite;*.sqlite3;*.db3;*.sqlcipher)",))
            if not selected:
                raise InterruptedError
            if isinstance(selected,str):
                selected = [selected]
            if len(selected)>data.MAX_FILES:
                raise data.SourceError("请每次选择不超过 64 份快照。")
            files = [Path(p) for p in selected]
            locked = [p for p in files if data.requires_password(p)]
            secret = ""
            if locked:
                secret = _ask("打开加密数据库",f"有 {len(locked)} 份文件可能已加密。仅输入你已持有的数据库口令。"
                              "密码不同的快照请分批选择。不要输入微信登录密码。",True)
                if not secret:
                    raise InterruptedError
            sources = [data.Source(p,secret if p in locked else "") for p in files]
            current = lib.get("import_owner") or ""
            try:
                me, stats, mark = data.probe(lib,sources,current,cancelled=self._closed.is_set)
            except data.SourceError as err:
                if str(err)!=data.UNBOUND:
                    raise
                current = _ask("核对本人身份","来源未标注发送方向。请填入你在这份数据中的本人账号标识，不要填写昵称或密码。")
                if not current or not current.strip():
                    raise InterruptedError
                me, stats, mark = data.probe(lib,sources,current.strip(),cancelled=self._closed.is_set)
            if not self._trusted():
                raise InterruptedError
            preview = secrets.token_hex(16)
            with self._lock:
                if self._closed.is_set():
                    raise InterruptedError
                self._pending = (scope,sources,me,mark,time.monotonic()+_PREVIEW_TTL,preview)
                self._timer = threading.Timer(_PREVIEW_TTL,self._clear,args=(preview,))
                self._timer.daemon = True
                self._timer.start()
            return {"ok":True,"review":{**stats,"preview":preview}}
        return self._run(action)

    def confirm_databases(self, scope, remember, preview):
        def action():
            if type(remember) is not bool:
                raise data.SourceError("请确认是否要在本机记住此来源。")
            cancel = threading.Event()
            with self._lock:
                pending = self._pending
                if (not pending or pending[0]!=scope or pending[4]<=time.monotonic()
                        or pending[5]!=preview):
                    raise data.SourceError("预览已过期，请重新选择快照。")
                self._clear()
                self._active = {"preview":preview, "cancel":cancel, "scanned":0, "committing":False}
            def cancelled():
                return cancel.is_set() or self._closed.is_set()
            def progress(count):
                with self._lock:
                    self._active["scanned"] = count
            def committing():
                # Refuse late cancel requests once SQLite is ready to commit.
                with self._lock:
                    if cancelled():
                        raise InterruptedError
                    self._active["committing"] = True
            try:
                _, sources, me, mark, _, _ = pending
                lib = self._library(scope)
                if not self._trusted() or cancelled():
                    raise InterruptedError
                result = data.import_sources(lib,sources,me,mark,remember=remember,
                    cancelled=cancelled,progress=progress,committing=committing)
                return {"ok":True,**result}
            finally:
                with self._lock:
                    self._active = None
        return self._run(action)

    def database_progress(self, preview):
        if not self._trusted():
            return {"ok":False}
        with self._lock:
            active = self._active
            if not active or active["preview"] != preview:
                return {"ok":False}
            return {"ok":True, "scanned":active["scanned"], "committing":active["committing"],
                    "cancelling":active["cancel"].is_set()}

    def cancel_database_import(self, preview):
        if not self._trusted():
            return {"ok":False}
        with self._lock:
            active = self._active
            if not active or active["preview"] != preview or active["committing"]:
                return {"ok":False}
            active["cancel"].set()
            return {"ok":True}

    def discard_databases(self, preview):
        if not self._trusted():
            return {"ok":False}
        if isinstance(preview, str):
            self._clear(preview)
        return {"ok":True}

    def forget_databases(self, scope):
        def action():
            self._library(scope)
            data.forget(self._root,scope)
            self._clear()
            return {"ok":True}
        return self._run(action)

    def current_messages(self):
        def action():
            if not self._window.create_confirmation_dialog("读取当前聊天原文",
                    "请确认电脑微信停在你要读取的会话。团团只读取本次可见消息列表中提供的文字，核对后才保存。"):
                raise InterruptedError
            if not self._trusted():
                raise InterruptedError
            try:
                items = _access_text()
            except data.SourceError:
                raise
            except Exception:
                raise data.SourceError(_UNSUPPORTED) from None
            if not self._trusted():
                raise InterruptedError
            return {"ok":True, "items":items}
        return self._run(action)


def local_url(origin):
    parsed = urlsplit(origin)
    if (parsed.scheme!="http" or parsed.hostname not in ("127.0.0.1","localhost")
            or not parsed.port or parsed.username or parsed.password
            or parsed.path not in ("","/") or parsed.query or parsed.fragment):
        raise ValueError
    return "http://127.0.0.1:"+str(parsed.port)+"/reader"


_OPEN = threading.Lock()


def open_reader(owner):
    import webview
    import webbrowser
    try:
        url = local_url(getattr(owner,"_reader_origin",""))
        if not getattr(owner,"_window",None):
            return {"ok":bool(webbrowser.open_new_tab(url)), "url":url, "browser":True}
        url += "?desktop=1"
        with _OPEN:
            prior = getattr(owner, "_reader", None)
            if prior and not prior._closed.is_set():
                prior._window.restore()
                prior._window.show()
                return {"ok":True}
            reader = ReaderBridge(url,Path.cwd())
            window = webview.create_window("从微信读取 · 团团 AI",url,js_api=reader,
                width=1080,height=800,min_size=(740,590), text_select=True,background_color="#F3F7F1")
            if not window:
                return {"ok":False,"url":url}
            reader._window = window
            owner._reader = reader
            window.events.closed += reader._close
        return {"ok":True}
    except (ValueError, OSError, RuntimeError, webbrowser.Error):
        return {"ok":False}


def close_reader(owner):
    reader = getattr(owner,"_reader",None)
    if reader and not reader._closed.is_set():
        reader._close()
        try:
            reader._window.destroy()
        except Exception:
            pass
