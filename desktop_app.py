from __future__ import annotations

import argparse
import atexit
import ctypes
from ctypes import wintypes
import json
import hashlib
import ipaddress
import os
import runpy
import shutil
import subprocess
import sys
import threading
import time
import traceback
import urllib.request
import uuid
from urllib.parse import urlparse
from pathlib import Path
from typing import Any

from src.wechat_sender import SendTarget, VerifiedTextSender, comparable_text, resolve_send_target
from src.wechat_reader import VerifiedReadMarker
from src.login_start import LoginPreferences

import psutil
import win32api
import win32clipboard
import win32con
import win32gui
import win32process


RESOURCE_ROOT = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent))
IS_FROZEN = bool(getattr(sys, "frozen", False))


USER_ROOT = Path(os.environ.get("LOCALAPPDATA", Path.home() / "AppData" / "Local")) / "TuantuanPublic"
RUNTIME_ROOT = USER_ROOT if IS_FROZEN else RESOURCE_ROOT
ROOT = RESOURCE_ROOT
DEFAULT_URL = "http://127.0.0.1:8766"
HOST_TITLE = "工作台"
WECHAT_PROCESS_NAMES = {"weixin.exe", "wechat.exe"}
WECHAT_EMBED_CROP_TOP = 39
WECHAT_EMBED_CROP_RIGHT = 15
WECHAT_EMBED_CROP_BOTTOM = 7


def _env_flag(name: str, default: bool = False) -> bool:
    value = os.environ.get(name)
    if value is None:
        return default
    return str(value).strip().lower() in {"1", "true", "yes", "on"}


# Qt 5.15 WeChat can deadlock a WebView host when SetParent joins their
# cross-process input queues. Keep the experiment opt-in and fall back to the
# existing top-level docking path when it fails.
WECHAT_CROSS_PROCESS_EMBED = _env_flag("WORKBENCH_WECHAT_EMBED")
EVENT_SYSTEM_MOVESIZESTART = 0x000A
EVENT_SYSTEM_MOVESIZEEND = 0x000B
WINEVENT_OUTOFCONTEXT = 0x0000
WIN_EVENT_PROC = ctypes.WINFUNCTYPE(
    None,
    wintypes.HANDLE,
    wintypes.DWORD,
    wintypes.HWND,
    wintypes.LONG,
    wintypes.LONG,
    wintypes.DWORD,
    wintypes.DWORD,
)


def _set_dpi_awareness() -> None:
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(2)
    except Exception:
        try:
            ctypes.windll.user32.SetProcessDPIAware()
        except Exception:
            pass


def _url_available(url: str, timeout: float = 1.0) -> bool:
    # Never load a remote site, a redirect, or an older private instance as our UI.
    if not LocalWebServerMonitor._is_local_url(url):
        return False
    try:
        from http.client import HTTPConnection
        host,port = server_bind_address(url)
        connection = HTTPConnection(host, port, timeout=timeout)
        try:
            connection.request("GET", "/api/health")
            with connection.getresponse() as response:
                if response.status != 200:
                    return False
                body = json.loads(response.read(2049))
                return (isinstance(body, dict) and body.get("ok") is True and
                        body.get("application") == "tuantuan-ai-public" and body.get("revision") == 3)
        finally:
            connection.close()
    except Exception:
        return False


def server_bind_address(url: str) -> tuple[str, int]:
    parsed = urlparse(url)
    return parsed.hostname or "127.0.0.1", parsed.port or 8000


def _prepare_runtime() -> None:
    RUNTIME_ROOT.mkdir(parents=True, exist_ok=True)
    for directory in ("data", "output", "exports"):
        (RUNTIME_ROOT / directory).mkdir(parents=True, exist_ok=True)
    config_path = RUNTIME_ROOT / "config.yaml"
    if not config_path.exists():
        template = RESOURCE_ROOT / "config.example.yaml"
        shutil.copy2(template if template.exists() else RESOURCE_ROOT / "config.yaml", config_path)
    chat_path = RUNTIME_ROOT / "data" / "chat.csv"
    if not chat_path.exists():
        chat_path.write_text(
            "时间,发送人,类型,内容,会话,wxid,message_id,media_path,duration_seconds,transcript\n",
            encoding="utf-8-sig",
        )
    os.chdir(RUNTIME_ROOT)
    if not IS_FROZEN:
        return
    runtime_tools = RUNTIME_ROOT / "tools"
    tool_files = (
        "multimodal_windows.ps1",
        "multimodal_asr.py",
        "requirements-asr.txt",
        "ffmpeg.exe",
        "check_history_runtime.py",
    )
    for relative in tool_files:
        source = RESOURCE_ROOT / "tools" / relative
        target = runtime_tools / relative
        refresh_code = source.suffix.lower() in {".py", ".ps1"}
        if source.exists() and source.resolve() != target.resolve() and (
            not target.exists() or (refresh_code and source.read_bytes() != target.read_bytes())
        ):
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(source, target)


def _run_internal_worker() -> bool:
    if len(sys.argv) < 3 or sys.argv[1] != "--internal-worker":
        return False
    script = Path(sys.argv[2]).resolve()
    tools_root = (RUNTIME_ROOT / "tools").resolve()
    if tools_root not in script.parents or not script.is_file():
        raise RuntimeError("无效的内部工作进程")
    sys.argv = [str(script), *sys.argv[3:]]
    sys.path.insert(0, str(script.parent))
    try:
        runpy.run_path(str(script), run_name="__main__")
    except Exception:
        error_path = RUNTIME_ROOT / "internal_worker.error.log"
        with error_path.open("a", encoding="utf-8") as error_file:
            error_file.write(
                f"\n[{time.strftime('%Y-%m-%d %H:%M:%S')}] {script}\n"
                + traceback.format_exc()
            )
        raise SystemExit(1)
    return True


class EmbeddedWebServer:
    def __init__(self, url: str) -> None:
        import uvicorn
        from web_app import app

        host, port = server_bind_address(url)
        self._server = uvicorn.Server(
            uvicorn.Config(
                app,
                host=host,
                port=port,
                log_level="warning",
                log_config=None,
                access_log=False,
                timeout_graceful_shutdown=2,
            )
        )
        self._thread = threading.Thread(
            target=self._server.run,
            name="workbench-web-server",
            daemon=True,
        )
        self._thread.start()

    def poll(self) -> int | None:
        return None if self._thread.is_alive() else 1

    def terminate(self) -> None:
        self._server.should_exit = True
        try:
            # Uvicorn closes its listening socket before waiting for active
            # requests/SSE and sending lifespan shutdown. Reap our indefinite
            # media workers now, before this daemon thread can outlive the UI.
            import web_app
            capture = getattr(web_app, "_LIVE_MEDIA_CAPTURE", None)
            if capture is not None:
                capture.stop()
        finally:
            self._thread.join(timeout=5)


def ensure_web_server(url: str, timeout: float = 60.0, *, stop_event=None) -> Any:
    def cancelled() -> bool:
        return stop_event is not None and stop_event.is_set()

    if cancelled():
        raise RuntimeError("Web 服务启动已取消")
    if _url_available(url):
        return None
    if cancelled():
        raise RuntimeError("Web 服务启动已取消")

    if IS_FROZEN:
        process: Any = EmbeddedWebServer(url)
        error_path = RUNTIME_ROOT / "desktop_server.error.log"
    else:
        host, port = server_bind_address(url)
        log_path = ROOT / "desktop_server.log"
        error_path = ROOT / "desktop_server.error.log"
        log_file = log_path.open("a", encoding="utf-8")
        error_file = error_path.open("a", encoding="utf-8")
        creation_flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        try:
            process = subprocess.Popen(
                [
                    sys.executable,
                    "-m",
                    "uvicorn",
                    "web_app:app",
                    "--host",
                    host,
                    "--port",
                    str(port),
                ],
                cwd=ROOT,
                stdout=log_file,
                stderr=error_file,
                creationflags=creation_flags,
            )
        finally:
            log_file.close()
            error_file.close()

    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if cancelled():
            process.terminate()
            raise RuntimeError("Web 服务启动已取消")
        if process.poll() is not None:
            raise RuntimeError(f"Web 服务启动失败，请查看 {error_path}")
        if _url_available(url):
            return process
        if stop_event is None:
            time.sleep(0.25)
        else:
            stop_event.wait(0.25)
    process.terminate()
    raise RuntimeError(f"Web 服务启动超时，请查看 {error_path}")


class LocalWebServerMonitor:
    """Recover a vanished local backend without taking ownership of reused ones."""

    def __init__(self, url: str, owned_process=None, *, health_check=None,
                 starter=None, clock=None, interval=5.0, failure_threshold=3,
                 max_backoff=60.0):
        self.url = url
        self.enabled = self._is_local_url(url)
        self._owned = owned_process
        self._health = health_check or _url_available
        self._clock = clock or time.monotonic
        self._stop = threading.Event()
        self._starter = starter or (lambda address: ensure_web_server(address, stop_event=self._stop))
        self._interval = max(0.01, float(interval))
        self._threshold = max(1, int(failure_threshold))
        self._max_backoff = max(self._interval, float(max_backoff))
        self._retry_delay = self._interval
        self._next_retry = 0.0
        self._failures = 0
        self._lock = threading.Lock()
        self._checking = threading.Lock()
        self._thread = None

    @staticmethod
    def _is_local_url(url: str) -> bool:
        try:
            parsed = urlparse(url)
            host, _ = server_bind_address(url)
            if (parsed.scheme != "http" or not parsed.hostname or parsed.username
                    or parsed.password or parsed.path not in ("", "/")
                    or parsed.query or parsed.fragment):
                return False
            return host.lower() == "localhost" or ipaddress.ip_address(host).is_loopback
        except (ValueError, TypeError):
            return False

    def start(self) -> None:
        with self._lock:
            if not self.enabled or self._stop.is_set() or self._thread is not None:
                return
            self._thread = threading.Thread(target=self._run, name="workbench-server-monitor", daemon=True)
            self._thread.start()

    def _run(self) -> None:
        while not self._stop.wait(self._interval):
            self.check_once()

    def check_once(self) -> None:
        if not self.enabled or self._stop.is_set() or not self._checking.acquire(blocking=False):
            return
        try:
            try:
                healthy = self._health(self.url)
            except Exception:
                healthy = False
            with self._lock:
                if self._stop.is_set():
                    return
                if healthy:
                    self._failures = 0
                    self._retry_delay = self._interval
                    self._next_retry = 0.0
                    return
                self._failures += 1
                if self._failures < self._threshold or self._clock() < self._next_retry:
                    return
                if self._owned is not None:
                    try:
                        if self._owned.poll() is None:
                            return  # An alive but busy server must not get a duplicate.
                    except Exception:
                        return  # Unknown process state does not authorize a duplicate.
                    self._owned = None
            try:
                process = self._starter(self.url)
            except Exception:
                with self._lock:
                    self._next_retry = self._clock() + self._retry_delay
                    self._retry_delay = min(self._max_backoff, self._retry_delay * 2)
                return
            with self._lock:
                closing = self._stop.is_set()
                if not closing:
                    self._owned = process  # None means ensure_web_server reused an external server.
                    self._failures = 0
                    self._next_retry = 0.0
                    self._retry_delay = self._interval
            if closing:
                self._terminate_owned(process)
        finally:
            self._checking.release()

    @staticmethod
    def _terminate_owned(process) -> None:
        if process is not None:
            try:
                if process.poll() is None:
                    process.terminate()
            except Exception:
                pass

    def close(self) -> None:
        self._stop.set()
        with self._lock:
            process, self._owned = self._owned, None
            thread = self._thread
        self._terminate_owned(process)
        # A pending startup observes the stop event; if it returns concurrently,
        # check_once reaps its new handle instead of publishing it after exit.
        if thread is not None and thread is not threading.current_thread():
            thread.join(timeout=1.0)


def _process_name_for_window(hwnd: int) -> str:
    try:
        _, pid = win32process.GetWindowThreadProcessId(hwnd)
        return psutil.Process(pid).name().lower()
    except (psutil.Error, OSError):
        return ""


def find_wechat_window(*, require_unique: bool = False) -> int | None:
    candidates: list[tuple[int, int]] = []

    def visit(hwnd: int, _extra: Any) -> bool:
        if not win32gui.IsWindow(hwnd):
            return True
        process_name = _process_name_for_window(hwnd)
        if process_name not in WECHAT_PROCESS_NAMES:
            return True
        if not win32gui.IsWindowVisible(hwnd):
            return True
        title = win32gui.GetWindowText(hwnd).strip()
        class_name = win32gui.GetClassName(hwnd)
        # WeChat creates several Qt top-level windows for login, OCR, media,
        # and the screenshot overlay. Only the titled shell is embeddable.
        if class_name not in {"Qt51514QWindowIcon", "mmui::MainWindow", "WeChatMainWndForPC"} or title not in {"微信", "Weixin", "WeChat"}:
            return True
        left, top, right, bottom = win32gui.GetWindowRect(hwnd)
        # A minimized Qt window reports a small off-screen restore proxy rect.
        # Its class/title are still reliable, so only apply the size guard to
        # normal top-level windows.
        if (
            not win32gui.IsIconic(hwnd)
            and (right - left < 400 or bottom - top < 400)
        ):
            return True
        score = 0
        if title == "微信":
            score += 100
        if title:
            score += 20
        if class_name.startswith("Qt"):
            score += 15
        score += 10
        candidates.append((score, hwnd))
        return True

    win32gui.EnumWindows(visit, None)
    if not candidates or (require_unique and len(candidates) != 1):
        return None
    return max(candidates)[1]


def has_visible_wechat_window() -> bool:
    found = False

    def visit(hwnd: int, _extra: Any) -> bool:
        nonlocal found
        if _process_name_for_window(hwnd) not in WECHAT_PROCESS_NAMES:
            return True
        if not win32gui.IsWindowVisible(hwnd):
            return True
        left, top, right, bottom = win32gui.GetWindowRect(hwnd)
        if right - left >= 200 and bottom - top >= 280:
            found = True
            return False
        return True

    win32gui.EnumWindows(visit, None)
    return found


def launch_wechat_window(timeout: float = 12.0) -> int | None:
    existing = find_wechat_window()
    if existing:
        return existing
    candidates: list[Path] = []
    for process in psutil.process_iter(("name", "exe")):
        try:
            if str(process.info.get("name") or "").lower() in WECHAT_PROCESS_NAMES:
                executable = process.info.get("exe")
                if executable:
                    candidates.append(Path(str(executable)))
        except (psutil.AccessDenied, psutil.NoSuchProcess):
            continue
    for base in (
        os.environ.get("ProgramFiles(x86)"),
        os.environ.get("ProgramFiles"),
        os.environ.get("LOCALAPPDATA"),
    ):
        if not base:
            continue
        candidates.extend(
            (
                Path(base) / "Tencent" / "Weixin" / "Weixin.exe",
                Path(base) / "Tencent" / "WeChat" / "WeChat.exe",
            )
        )
    executable = next((path for path in candidates if path.is_file()), None)
    if executable is None:
        return None
    subprocess.Popen([str(executable)], cwd=executable.parent)
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        hwnd = find_wechat_window()
        if hwnd:
            return hwnd
        time.sleep(0.2)
    return None


def calculate_dock_rect(
    client_rect: tuple[int, int, int, int],
    *,
    left_ratio: float = 0.58,
    toolbar_height: int = 52,
    gap: int = 4,
) -> tuple[int, int, int, int]:
    left, top, right, bottom = client_rect
    width = max(1, right - left)
    height = max(1, bottom - top)
    dock_left = left + round(width * left_ratio) + gap
    dock_top = top + toolbar_height
    dock_width = max(420, right - dock_left - gap)
    dock_height = max(360, height - toolbar_height - gap)
    return dock_left, dock_top, dock_width, dock_height


def scale_css_rect(
    rect: tuple[int, int, int, int], dpi: int = 96
) -> tuple[int, int, int, int]:
    scale = max(1, int(dpi)) / 96
    return tuple(int(round(value * scale)) for value in rect)


def _window_dpi(hwnd: int) -> int:
    try:
        return int(ctypes.windll.user32.GetDpiForWindow(hwnd)) or 96
    except Exception:
        return 96


def _write_clipboard_text(text: str) -> None:
    last_error: Exception | None = None
    for _attempt in range(5):
        try:
            win32clipboard.OpenClipboard()
            try:
                win32clipboard.EmptyClipboard()
                win32clipboard.SetClipboardData(win32con.CF_UNICODETEXT, text)
            finally:
                win32clipboard.CloseClipboard()
            return
        except Exception as error:
            last_error = error
            time.sleep(0.04)
    if last_error:
        raise last_error


def normalize_insert_request(request: Any) -> tuple[str, str]:
    """Normalize a desktop draft request without trusting browser payloads."""

    if isinstance(request, dict):
        text = str(request.get("text") or "").strip()
        conversation = str(request.get("conversation") or "").strip()
    else:
        text = str(request or "").strip()
        conversation = ""
    if len(text) > 10_000:
        raise ValueError("回复内容过长，请改用复制")
    return text, conversation[:120]


class WeChatUIAutomationAdapter:
    """Operate named native controls only; unsupported Qt trees fail closed."""

    MESSAGE_LIST_NAMES = {"消息", "消息列表", "聊天记录", "Messages"}
    SEND_NAMES = {"发送", "发送(S)", "发送(S) ", "Send", "Send(S)"}

    def __init__(self) -> None:
        import uiautomation as uia

        self.uia = uia
        self._initializer = uia.UIAutomationInitializerInThread()
        self._initializer.__enter__()
        self.hwnd = find_wechat_window(require_unique=True)
        if not self.hwnd:
            self.close()
            raise RuntimeError("未找到已登录的微信主窗口")
        self.root = uia.ControlFromHandle(self.hwnd)

    def close(self) -> None:
        initializer, self._initializer = getattr(self, "_initializer", None), None
        if initializer is not None:
            initializer.__exit__(None, None, None)

    def _controls(self) -> list[Any]:
        queue = [(self.root, 0)]
        controls = []
        deadline = time.monotonic() + 3.0
        while queue and len(controls) < 800 and time.monotonic() < deadline:
            control, depth = queue.pop(0)
            if control is None:
                continue
            controls.append(control)
            # No need to inspect message bodies or enumerate long session lists.
            if depth < 14 and control.ControlTypeName != "ListControl":
                queue.extend((child, depth + 1) for child in control.GetChildren())
        return controls

    @staticmethod
    def _visible(control: Any) -> bool:
        rect = control.BoundingRectangle
        return not control.IsOffscreen and rect.right > rect.left and rect.bottom > rect.top

    def capabilities(self) -> dict[str, Any]:
        controls = self._controls()
        visible = [control for control in controls if self._visible(control)]
        lists = [control for control in visible if control.ControlTypeName == "ListControl" and control.Name in self.MESSAGE_LIST_NAMES]
        edits = [control for control in visible if control.ControlTypeName == "EditControl"]
        buttons = [control for control in visible if control.ControlTypeName == "ButtonControl" and control.Name.strip() in self.SEND_NAMES]
        available = len(lists) == 1 and bool(edits)
        return {
            "desktop_bridge": True, "supports_draft": available,
            "supports_send": available and len(buttons) == 1,
            "requires_current_chat": True,
            "mode": "verify_current_chat" if available else "copy_only",
            "message": "填入或发送前会核验当前微信会话，请先在微信打开对应聊天" if available else "当前微信未提供可核验的输入控件；可复制草稿到微信手动发送",
            "control_counts": {"message_lists": len(lists), "editors": len(edits), "send_buttons": len(buttons)},
        }

    def inspect(self, target: SendTarget) -> dict[str, Any]:
        if not win32gui.IsWindow(self.hwnd) or _process_name_for_window(self.hwnd) not in WECHAT_PROCESS_NAMES:
            raise RuntimeError("微信窗口已经变化，请重新核验")
        controls = [control for control in self._controls() if self._visible(control)]
        lists = [control for control in controls if control.ControlTypeName == "ListControl" and control.Name in self.MESSAGE_LIST_NAMES]
        if len(lists) != 1:
            raise RuntimeError("当前微信没有唯一可核验的消息区域，未写入或发送")
        messages = lists[0]
        bounds = messages.BoundingRectangle
        headers = [control for control in controls if control.ControlTypeName in {"TextControl", "ButtonControl"}
                   and control.Name == target.display_name
                   and control.BoundingRectangle.bottom <= bounds.top + 4
                   and control.BoundingRectangle.left >= bounds.left - 16
                   and control.BoundingRectangle.right <= bounds.right + 16]
        if len(headers) != 1:
            raise RuntimeError("当前微信会话与所选对象不一致或身份无法核验；请在微信打开对应聊天")
        editors = [control for control in controls if control.ControlTypeName == "EditControl"
                   and control.BoundingRectangle.top >= bounds.bottom - 24
                   and control.BoundingRectangle.left >= bounds.left - 24
                   and control.BoundingRectangle.right <= bounds.right + 24]
        if len(editors) != 1:
            raise RuntimeError("无法唯一定位微信草稿输入框，未写入或发送")
        editor = editors[0]
        sends = [control for control in controls if control.ControlTypeName == "ButtonControl"
                 and control.Name.strip() in self.SEND_NAMES
                 and control.BoundingRectangle.top >= bounds.bottom - 24
                 and control.BoundingRectangle.left >= bounds.left - 24
                 and control.BoundingRectangle.right <= bounds.right + 24]
        return {"header": headers[0], "editor": editor, "messages": messages,
                "send": sends[0] if len(sends) == 1 else None,
                "identity": (self.hwnd, tuple(headers[0].GetRuntimeId()), tuple(editor.GetRuntimeId()), tuple(messages.GetRuntimeId()))}

    def verify_target(self, witness: dict[str, Any], target: SendTarget) -> None:
        current = self.inspect(target)
        if current["identity"] != witness["identity"]:
            raise RuntimeError("微信会话或输入框已变化，已停止操作")
        if current["send"] is not None and witness["send"] is not None:
            if current["send"].GetRuntimeId() != witness["send"].GetRuntimeId():
                raise RuntimeError("微信发送控件已变化，已停止操作")

    def read_draft(self, witness: dict[str, Any]) -> str:
        pattern = witness["editor"].GetValuePattern()
        if pattern is None:
            raise RuntimeError("当前微信输入框不支持可靠回读，请复制草稿后手动发送")
        return str(pattern.Value or "")

    def write_draft(self, witness: dict[str, Any], target: SendTarget, text: str) -> None:
        self.verify_target(witness, target)
        pattern = witness["editor"].GetValuePattern()
        if pattern is None or pattern.IsReadOnly:
            raise RuntimeError("当前微信输入框不支持安全填入，未使用键盘或坐标替代")
        if getattr(self, "_preview_guard", None):
            self._preview_guard()
        if pattern.SetValue(text, waitTime=0) is False:
            raise RuntimeError("微信输入框拒绝填入草稿")

    def submit(self, witness: dict[str, Any], target: SendTarget) -> None:
        self.verify_target(witness, target)
        if comparable_text(self.read_draft(witness)) != comparable_text(witness.get("expected_text", "")):
            raise RuntimeError("发送前草稿已变化，未点击发送")
        button = witness["send"]
        if button is None or not button.IsEnabled:
            raise RuntimeError("当前没有可用的微信发送按钮，草稿尚未发送")
        pattern = button.GetInvokePattern()
        if pattern is None:
            raise RuntimeError("微信发送按钮不支持可核验调用，未使用回车或坐标替代")
        self.verify_target(witness, target)
        if getattr(self, "_preview_guard", None):
            self._preview_guard()
        if pattern.Invoke(waitTime=0) is False:
            raise RuntimeError("微信未确认接受发送按钮调用")


class StandaloneDesktopApi(LoginPreferences):
    """Desktop bridge for the independent workbench, without window docking."""

    def copy_text(self, text: str) -> dict:
        if not isinstance(text, str) or not text.strip() or len(text) > 20000 or "\0" in text:
            return {"ok": False}
        try:
            _write_clipboard_text(text)
            return {"ok": True}
        except Exception:
            return {"ok": False}

    def __init__(self, server_url: str = DEFAULT_URL, *, catalogue_loader=None, adapter_factory=None,
                 read_context_loader=None, read_adapter_factory=None) -> None:
        parsed = urlparse(server_url)
        if parsed.scheme != "http" or parsed.hostname not in {"127.0.0.1", "localhost", "::1"}:
            raise ValueError("桌面消息桥接只允许本机服务")
        self.server_url = server_url.rstrip("/")
        from src.wechat_visual_sender import load_input_calibration
        self._calibration_path = RUNTIME_ROOT / "output" / "wechat_input_calibration.json"
        self._visual_calibration = load_input_calibration(self._calibration_path)
        self._send_preview = None
        self._active_preview = None
        self._native_lock = threading.Lock()
        self._adapter_factory = adapter_factory or self._choose_adapter
        self._catalogue_loader = catalogue_loader or self._load_catalogue
        self._sender = VerifiedTextSender(self._catalogue_loader, self._create_send_adapter,
                                          prepare_send=self._prepare_send, observe_send=self._observe_send)
        self._read_marker = VerifiedReadMarker(read_context_loader or self._load_read_target,
                                               read_adapter_factory or self._create_read_adapter)

    def _load_read_target(self, request: dict) -> dict:
        payload = {key: request.get(key) for key in ('conversation_id', 'conversation', 'scope', 'csv_path', 'source_format')}
        native_request = urllib.request.Request(f"{self.server_url}/api/wechat/read-target",
            data=json.dumps(payload).encode('utf-8'), headers={'Content-Type': 'application/json'}, method='POST')
        with urllib.request.urlopen(native_request, timeout=10) as response:
            return json.load(response)

    def _create_read_adapter(self):
        from src.wechat_read_visual import WindowsVisibleReadAdapter
        hwnd = find_wechat_window(require_unique=True)
        if not hwnd:
            from src.wechat_reader import ReadNotSupported
            raise ReadNotSupported('未找到唯一可核验的微信主窗口')
        return WindowsVisibleReadAdapter(hwnd, ROOT)

    def get_read_capabilities(self) -> dict[str, Any]:
        return {'desktop_bridge': True, 'supports_mark_read': True, 'visible_only': False,
                'mode': 'visual_unique_label', 'navigation': 'bounded_session_list',
                'requires_source_scope': True,
                'message': '对完整联系人表中名称唯一的会话，在微信列表中有界查找并核验后同步已读，最终以微信未读归零为准'}

    def mark_wechat_read(self, request: Any) -> dict[str, Any]:
        if not self._native_lock.acquire(blocking=False):
            return {'ok': False, 'status': 'busy', 'confirmed': False, 'message': '微信校准、发送或已读操作尚未结束'}
        try:
            return self._read_marker.perform(request)
        finally:
            self._native_lock.release()

    def _create_send_adapter(self):
        adapter = self._adapter_factory()
        adapter._preview_guard = None
        if self._active_preview is not None:
            backend, token = self._active_preview
            adapter._preview_guard = lambda: backend.assert_observation(token)
        return adapter

    def _choose_adapter(self):
        adapter = None
        try:
            adapter = WeChatUIAutomationAdapter()
            if adapter.capabilities()["supports_draft"]:
                return adapter
        except Exception:
            if adapter is not None:
                adapter.close()
            if self._visual_calibration is None:
                raise
        else:
            adapter.close()
        if self._visual_calibration is None:
            raise RuntimeError("当前微信未暴露输入控件，请先校准输入框以启用本机截图核验")
        from src.wechat_visual_sender import VisualTextAdapter, WindowsVisualBackend
        hwnd = find_wechat_window(require_unique=True)
        if not hwnd:
            raise RuntimeError("未找到唯一可核验的微信主窗口")
        return VisualTextAdapter(WindowsVisualBackend(hwnd, ROOT), self._visual_calibration)

    def calibrate_wechat_input(self, request: Any) -> dict[str, Any]:
        if not isinstance(request, dict) or not self._native_lock.acquire(blocking=False):
            return {"ok": False, "message": "另一个微信操作正在执行，请稍候"}
        try:
            target = resolve_send_target(request, self._catalogue_loader())
            from src.wechat_visual_sender import WindowsVisualBackend, calibrate_input, save_input_calibration
            hwnd = find_wechat_window(require_unique=True)
            if not hwnd:
                raise ValueError("未找到唯一微信窗口，请先打开已登录的微信")
            calibration = calibrate_input(WindowsVisualBackend(hwnd, ROOT), target)
            save_input_calibration(self._calibration_path, calibration)
            self._visual_calibration = calibration
            return {"ok": True, "message": "输入位置已记录，未发送消息；窗口大小、缩放或进程变化后需要重新校准"}
        except Exception as error:
            return {"ok": False, "message": str(error)}
        finally:
            self._native_lock.release()

    def preview_wechat_send(self, request: Any) -> dict[str, Any]:
        """Return a local recipient preview; this never edits or submits a draft."""
        if not isinstance(request, dict) or not self._native_lock.acquire(blocking=False):
            return {"ok": False, "message": "另一个微信操作正在执行，请稍候"}
        adapter = None
        previous_foreground = win32gui.GetForegroundWindow()
        hwnd = None
        try:
            self._send_preview = None
            target = resolve_send_target(request, self._catalogue_loader())
            text = request.get("text")
            if not isinstance(text, str) or not text.strip() or len(text) > 10_000 or "\0" in text:
                raise ValueError("草稿为空或包含不支持的内容")
            from src.wechat_visual_sender import WindowsVisualBackend
            hwnd = find_wechat_window(require_unique=True)
            if not hwnd:
                raise ValueError("未找到唯一微信窗口")
            backend = WindowsVisualBackend(hwnd, ROOT)
            backend.focus()
            adapter = self._adapter_factory()
            witness = adapter.inspect(target)
            adapter.verify_target(witness, target)
            screenshot, token = backend.preview()
            # A changed title between accessible/OCR inspection and screenshot
            # invalidates the preview before the user can approve it.
            adapter.verify_target(witness, target)
            backend.assert_observation(token)
            preview_id = uuid.uuid4().hex
            self._send_preview = {"id": preview_id, "conversation_id": target.conversation_id,
                "key": target.key, "text_hash": hashlib.sha256(text.encode()).hexdigest(),
                "token": token, "hwnd": hwnd, "created_at": time.monotonic()}
            return {"ok": True, "preview_id": preview_id, "conversation_id": target.conversation_id,
                    "conversation": target.key, "display_name": target.display_name, "image": screenshot,
                    "message": "软件只核对当前微信会话标题，微信界面未提供稳定身份标识。请核对截图中的聊天对象，再确认发送。"}
        except Exception as error:
            return {"ok": False, "message": str(error)}
        finally:
            try:
                if adapter is not None:
                    adapter.close()
            finally:
                # Return the local preview dialog to the user's foreground only
                # if our own capture left WeChat active; do not steal focus from
                # another app the user switched to during capture.
                try:
                    if hwnd and previous_foreground != hwnd and win32gui.IsWindow(previous_foreground) and win32gui.GetForegroundWindow() == hwnd:
                        win32gui.SetForegroundWindow(previous_foreground)
                except Exception:
                    pass
                self._native_lock.release()

    def _prepare_send(self, target: SendTarget, text: str) -> dict[str, Any]:
        request = urllib.request.Request(f"{self.server_url}/api/send-attempts",
                  data=json.dumps({"conversation_id": target.conversation_id, "text": text}).encode("utf-8"),
                  headers={"Content-Type": "application/json"}, method="POST")
        with urllib.request.urlopen(request, timeout=10) as response:
            return json.load(response)

    def _observe_send(self, attempt_id: str) -> dict[str, Any]:
        from urllib.parse import quote
        deadline = time.monotonic() + 15
        result = {"state": "pending"}
        while time.monotonic() < deadline:
            with urllib.request.urlopen(f"{self.server_url}/api/send-attempts/{quote(attempt_id, safe='')}", timeout=3) as response:
                result = json.load(response)
            if result.get("state") in {"observed", "expired"}:
                return result
            time.sleep(.5)
        return result

    def _load_catalogue(self) -> dict[str, Any]:
        with urllib.request.urlopen(f"{self.server_url}/api/people", timeout=10) as response:
            return json.load(response)

    def get_send_capabilities(self) -> dict[str, Any]:
        adapter = None
        try:
            adapter = self._adapter_factory()
            return {**adapter.capabilities(), 'supports_mark_read': True,
                    'mark_read_mode': 'visual_unique_label', 'mark_read_visible_only': False,
                    'mark_read_navigation': 'bounded_session_list'}
        except Exception as error:
            return {"desktop_bridge": True, "mode": "copy_only", "supports_draft": False,
                    "supports_send": False, "supports_mark_read": True,
                    "mark_read_mode": "visual_unique_label", "mark_read_visible_only": False,
                    "mark_read_navigation": "bounded_session_list",
                    "message": f"暂不可直接操作微信：{error}。可复制草稿手动发送"}
        finally:
            if adapter is not None:
                adapter.close()

    def insert_wechat_text(self, request: Any) -> dict[str, Any]:
        return self._perform("draft", request)

    def send_wechat_text(self, request: Any) -> dict[str, Any]:
        return self._perform("send", request)

    def _perform(self, action: str, request: Any) -> dict[str, Any]:
        if not self._native_lock.acquire(blocking=False):
            return {"ok": False, "status": "busy", "message": "微信校准或发送操作仍在执行，请稍候"}
        try:
            if action == "send":
                preview, self._send_preview = self._send_preview, None
                if not isinstance(request, dict) or not preview or request.get("preview_id") != preview["id"]:
                    raise ValueError("请先查看当前微信会话预览，再点击确认发送")
                if (time.monotonic() - preview["created_at"] > 60
                        or request.get("conversation_id") != preview["conversation_id"]
                        or request.get("conversation") != preview["key"]
                        or not isinstance(request.get("text"), str)
                        or hashlib.sha256(request["text"].encode()).hexdigest() != preview["text_hash"]):
                    raise ValueError("会话预览已过期或草稿发生变化，请重新核对后发送")
                from src.wechat_visual_sender import WindowsVisualBackend
                backend = WindowsVisualBackend(preview["hwnd"], ROOT)
                backend.focus()
                backend.assert_observation(preview["token"])
                self._active_preview = (backend, preview["token"])
            return self._sender.perform(action, request)
        except Exception as error:
            return {"ok": False, "status": "rejected", "message": str(error)}
        finally:
            self._active_preview = None
            self._native_lock.release()


class WeChatDockManager:
    def __init__(self, host_title: str = HOST_TITLE) -> None:
        self.host_title = host_title
        self.mode = "docked"
        self._stop = threading.Event()
        self._wake = threading.Event()
        self._thread: threading.Thread | None = None
        self._wechat_hwnd: int | None = None
        self._host_hwnd: int | None = None
        self._wechat_was_iconic = False
        self._last_rect: tuple[int, int, int, int] | None = None
        self._last_foreground: int | None = None
        self._wechat_topmost = False
        self._move_hook: int | None = None
        self._move_hook_host: int | None = None
        self._move_callback: Any = None
        self._host_in_move = False
        self._dock_client_rect: tuple[int, int, int, int] | None = None
        self._last_error = ""
        self._embedded = False
        self._container_hwnd: int | None = None
        self._original_parent: int | None = None
        self._original_style: int | None = None
        self._original_exstyle: int | None = None
        self._original_rect: tuple[int, int, int, int] | None = None
        self._embed_failed_hwnd: int | None = None

    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._stop.clear()
        self._wake.clear()
        self._thread = threading.Thread(target=self._sync_loop, name="wechat-dock", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        self._wake.set()
        if self._thread:
            self._thread.join(timeout=2)

    def dock(self, *, launch_if_missing: bool = True) -> dict[str, Any]:
        self.mode = "docked"
        self._last_error = ""
        self._embed_failed_hwnd = None
        if launch_if_missing and not find_wechat_window():
            if not has_visible_wechat_window():
                self._wechat_hwnd = launch_wechat_window()
            if not self._wechat_hwnd and has_visible_wechat_window():
                self._last_error = "请先在微信窗口完成登录，登录后会自动内嵌"
            elif not self._wechat_hwnd:
                self._last_error = "未找到微信安装程序或微信窗口启动超时"
        self._last_rect = None
        self._wake.set()
        return self.status()

    def detach(self) -> dict[str, Any]:
        self.mode = "detached"
        self._wake.set()
        return self.status()

    def hide(self) -> dict[str, Any]:
        self.mode = "hidden"
        self._wake.set()
        return self.status()

    def status(self) -> dict[str, Any]:
        hwnd = self._valid_wechat_hwnd()
        return {
            "mode": self.mode,
            "wechatFound": bool(hwnd),
            "wechatHwnd": int(hwnd or 0),
            "hostFound": bool(self._valid_host_hwnd()),
            "embedded": bool(hwnd and self._embedded),
            "embedRequested": bool(WECHAT_CROSS_PROCESS_EMBED),
            "message": self._status_message(bool(hwnd)),
            "error": self._last_error,
        }

    def set_dock_rect(self, rect: dict[str, Any]) -> dict[str, Any]:
        try:
            x = max(0, int(round(float(rect.get("x", 0)))))
            y = max(0, int(round(float(rect.get("y", 0)))))
            width = max(420, int(round(float(rect.get("width", 0)))))
            height = max(360, int(round(float(rect.get("height", 0)))))
        except (TypeError, ValueError) as error:
            self._last_error = f"停靠区域无效: {error}"
            return self.status()
        self._dock_client_rect = (x, y, width, height)
        self._last_rect = None
        self._wake.set()
        return self.status()

    def insert_text(self, request: Any) -> dict[str, Any]:
        # The legacy coordinate paste never verified the current recipient.
        return {**self.status(), "ok": False, "status": "rejected",
                "message": "旧版未核验的坐标粘贴已停用，请使用独立工作台或复制草稿手动发送"}

    def _status_message(self, found: bool) -> str:
        if not found:
            return self._last_error or "未检测到微信，请启动并完成登录"
        if self._last_error:
            return self._last_error
        if self._embedded:
            return "微信已内嵌（实验模式）"
        return {
            "docked": "微信已联动",
            "detached": "微信为独立窗口",
            "hidden": "微信已收起",
        }.get(self.mode, "微信窗口已连接")

    def _valid_host_hwnd(self) -> int | None:
        if self._host_hwnd and win32gui.IsWindow(self._host_hwnd):
            return self._host_hwnd
        hwnd = win32gui.FindWindow(None, self.host_title)
        self._host_hwnd = hwnd or None
        return self._host_hwnd

    def _valid_wechat_hwnd(self) -> int | None:
        if self._wechat_hwnd and win32gui.IsWindow(self._wechat_hwnd):
            return self._wechat_hwnd
        previous = self._wechat_hwnd
        self._wechat_hwnd = find_wechat_window()
        if self._wechat_hwnd != previous:
            self._embed_failed_hwnd = None
            self._last_error = ""
        self._last_rect = None
        return self._wechat_hwnd

    @staticmethod
    def _client_screen_rect(hwnd: int) -> tuple[int, int, int, int]:
        left, top, right, bottom = win32gui.GetClientRect(hwnd)
        screen_left, screen_top = win32gui.ClientToScreen(hwnd, (left, top))
        screen_right, screen_bottom = win32gui.ClientToScreen(hwnd, (right, bottom))
        return screen_left, screen_top, screen_right, screen_bottom

    def _sync_loop(self) -> None:
        while not self._stop.is_set():
            try:
                win32gui.PumpWaitingMessages()
                if self.mode == "docked":
                    self._sync_once()
                elif self.mode == "detached":
                    self._detach_on_worker()
                elif self.mode == "hidden":
                    self._hide_on_worker()
            except Exception as error:
                self._last_error = str(error)
            self._wake.wait(0.04)
            self._wake.clear()
        try:
            self._detach_on_worker()
        except Exception as error:
            self._last_error = f"退出时还原微信失败: {error}"
        finally:
            self._uninstall_move_hook()

    def _detach_on_worker(self) -> None:
        hwnd = self._valid_wechat_hwnd()
        if not hwnd:
            return
        if self._embedded or win32gui.GetParent(hwnd):
            self._restore_top_level(hwnd)
        elif self._wechat_topmost:
            win32gui.SetWindowPos(
                hwnd,
                win32con.HWND_NOTOPMOST,
                0,
                0,
                0,
                0,
                win32con.SWP_NOMOVE
                | win32con.SWP_NOSIZE
                | win32con.SWP_NOACTIVATE,
            )
            self._wechat_topmost = False
        if not win32gui.IsWindowVisible(hwnd):
            win32gui.ShowWindow(hwnd, win32con.SW_SHOW)
        if win32gui.IsIconic(hwnd):
            win32gui.ShowWindow(hwnd, win32con.SW_RESTORE)

    def _hide_on_worker(self) -> None:
        hwnd = self._valid_wechat_hwnd()
        if not hwnd:
            return
        if self._embedded:
            if self._container_hwnd and win32gui.IsWindow(self._container_hwnd):
                win32gui.ShowWindow(self._container_hwnd, win32con.SW_HIDE)
            win32gui.ShowWindow(hwnd, win32con.SW_HIDE)
        elif not win32gui.IsIconic(hwnd):
            win32gui.ShowWindow(hwnd, win32con.SW_MINIMIZE)

    def _sync_once(self, force: bool = False) -> None:
        if self.mode != "docked":
            return
        host = self._valid_host_hwnd()
        wechat = self._valid_wechat_hwnd()
        if not host or not wechat:
            return
        self._install_move_hook(host)
        if self._host_in_move:
            return

        embedded = (
            self._ensure_embedded(host, wechat)
            if WECHAT_CROSS_PROCESS_EMBED
            else False
        )

        if win32gui.IsIconic(host) or not win32gui.IsWindowVisible(host):
            if embedded:
                return
            if not win32gui.IsIconic(wechat):
                self._wechat_was_iconic = False
                win32gui.ShowWindow(wechat, win32con.SW_MINIMIZE)
            return

        if not embedded and win32gui.IsIconic(wechat):
            win32gui.ShowWindow(wechat, win32con.SW_RESTORE)
            self._wechat_was_iconic = True

        host_client = self._client_screen_rect(host)
        if self._dock_client_rect:
            client_x, client_y, width, height = scale_css_rect(
                self._dock_client_rect, _window_dpi(host)
            )
            dock_rect = (
                client_x if embedded else host_client[0] + client_x,
                client_y if embedded else host_client[1] + client_y,
                width,
                height,
            )
        else:
            dock_rect = calculate_dock_rect(
                (0, 0, host_client[2] - host_client[0], host_client[3] - host_client[1])
                if embedded else host_client
            )
        foreground = win32gui.GetForegroundWindow()
        foreground_root = win32gui.GetAncestor(foreground, 2) or foreground
        active_pair = foreground_root in {host, wechat}
        foreground_changed = foreground_root != self._last_foreground
        actual_topmost = bool(
            win32gui.GetWindowLong(wechat, win32con.GWL_EXSTYLE)
            & win32con.WS_EX_TOPMOST
        )
        # WeChat must never enter the system topmost band. HWND_TOP is enough
        # to keep it above the host while allowing every other activated app
        # to cover both windows normally.
        should_be_topmost = False
        topmost_changed = actual_topmost or self._wechat_topmost
        insert_after = (
            win32con.HWND_TOP
            if embedded or active_pair
            else win32con.HWND_NOTOPMOST
        )
        x, y, width, height = dock_rect
        wechat_left, wechat_top, wechat_right, wechat_bottom = win32gui.GetWindowRect(wechat)
        position_changed = not embedded and (
            wechat_left,
            wechat_top,
            wechat_right - wechat_left,
            wechat_bottom - wechat_top,
        ) != dock_rect
        # Reposition only for real geometry or activation changes. Polling
        # must never generate an endless stream of cross-thread window moves.
        if (
            force
            or dock_rect != self._last_rect
            or position_changed
            or topmost_changed
            or (not embedded and foreground_changed)
        ):
            if embedded and self._container_hwnd:
                dpi = _window_dpi(host)
                crop_top = round(WECHAT_EMBED_CROP_TOP * dpi / 96)
                crop_right = round(WECHAT_EMBED_CROP_RIGHT * dpi / 96)
                crop_bottom = round(WECHAT_EMBED_CROP_BOTTOM * dpi / 96)
                win32gui.SetWindowPos(
                    self._container_hwnd,
                    win32con.HWND_TOP,
                    x,
                    y,
                    width,
                    height,
                    win32con.SWP_SHOWWINDOW
                    | win32con.SWP_NOACTIVATE,
                )
                x, y = 0, -crop_top
                width += crop_right
                height += crop_top + crop_bottom
            elif actual_topmost:
                win32gui.SetWindowPos(
                    wechat,
                    win32con.HWND_NOTOPMOST,
                    0,
                    0,
                    0,
                    0,
                    win32con.SWP_NOMOVE
                    | win32con.SWP_NOSIZE
                    | win32con.SWP_NOACTIVATE,
                )
            try:
                win32gui.SetWindowPos(
                    wechat,
                    0 if embedded else insert_after,
                    x,
                    y,
                    width,
                    height,
                    win32con.SWP_SHOWWINDOW
                    | win32con.SWP_NOACTIVATE
                    | (win32con.SWP_NOZORDER if embedded else 0),
                )
            except Exception as error:
                self._last_error = f"调整微信窗口失败: {error}"
                raise
            self._last_rect = dock_rect
            self._wechat_topmost = False
            if (
                not should_be_topmost
                and foreground_root
                and foreground_root not in {host, wechat}
                and win32gui.IsWindow(foreground_root)
            ):
                # Removing WS_EX_TOPMOST does not change the normal-band
                # ordering. Explicitly place WeChat behind the active app.
                win32gui.SetWindowPos(
                    wechat,
                    foreground_root,
                    x,
                    y,
                    width,
                    height,
                    win32con.SWP_SHOWWINDOW | win32con.SWP_NOACTIVATE,
                )
        self._last_foreground = foreground_root

    def _install_move_hook(self, host: int) -> None:
        if self._move_hook and self._move_hook_host == host:
            return
        self._uninstall_move_hook()

        def on_window_event(
            _hook: int,
            event: int,
            hwnd: int,
            _object_id: int,
            _child_id: int,
            _event_thread: int,
            _event_time: int,
        ) -> None:
            if hwnd != host:
                return
            if event == EVENT_SYSTEM_MOVESIZESTART:
                self._host_in_move = True
                wechat = self._valid_wechat_hwnd()
                if wechat and win32gui.IsWindowVisible(wechat):
                    win32gui.ShowWindow(wechat, win32con.SW_HIDE)
            elif event == EVENT_SYSTEM_MOVESIZEEND:
                self._host_in_move = False
                self._last_rect = None
                self._wake.set()

        self._move_callback = WIN_EVENT_PROC(on_window_event)
        self._move_hook = int(
            ctypes.windll.user32.SetWinEventHook(
                EVENT_SYSTEM_MOVESIZESTART,
                EVENT_SYSTEM_MOVESIZEEND,
                0,
                self._move_callback,
                os.getpid(),
                0,
                WINEVENT_OUTOFCONTEXT,
            )
            or 0
        )
        self._move_hook_host = host if self._move_hook else None

    def _uninstall_move_hook(self) -> None:
        if self._move_hook:
            ctypes.windll.user32.UnhookWinEvent(self._move_hook)
        self._move_hook = None
        self._move_hook_host = None
        self._move_callback = None
        self._host_in_move = False

    def _ensure_embedded(self, host: int, wechat: int) -> bool:
        if self._embed_failed_hwnd == wechat:
            return False
        container = self._ensure_embed_container(host)
        if self._embedded and container and win32gui.GetParent(wechat) == container:
            win32gui.ShowWindow(container, win32con.SW_SHOW)
            if not win32gui.IsWindowVisible(wechat):
                win32gui.ShowWindow(wechat, win32con.SW_SHOW)
            return True
        try:
            if not container:
                return False
            if self._original_style is None:
                self._original_parent = win32gui.GetParent(wechat)
                self._original_style = win32gui.GetWindowLong(wechat, win32con.GWL_STYLE)
                self._original_exstyle = win32gui.GetWindowLong(wechat, win32con.GWL_EXSTYLE)
                self._original_rect = win32gui.GetWindowRect(wechat)
            child_style = (
                int(self._original_style)
                & ~(
                    win32con.WS_POPUP
                    | win32con.WS_CAPTION
                    | win32con.WS_THICKFRAME
                    | win32con.WS_MINIMIZEBOX
                    | win32con.WS_MAXIMIZEBOX
                    | win32con.WS_SYSMENU
                )
            ) | win32con.WS_CHILD | win32con.WS_VISIBLE | win32con.WS_CLIPSIBLINGS
            child_exstyle = int(self._original_exstyle) & ~(
                win32con.WS_EX_TOPMOST | win32con.WS_EX_APPWINDOW
            )
            win32gui.SetWindowLong(wechat, win32con.GWL_STYLE, child_style)
            win32gui.SetWindowLong(wechat, win32con.GWL_EXSTYLE, child_exstyle)
            previous_parent = win32gui.SetParent(wechat, container)
            win32gui.SetWindowPos(
                wechat,
                0,
                0,
                0,
                0,
                0,
                win32con.SWP_NOMOVE
                | win32con.SWP_NOSIZE
                | win32con.SWP_NOACTIVATE
                | win32con.SWP_NOZORDER
                | win32con.SWP_SHOWWINDOW
                | win32con.SWP_FRAMECHANGED,
            )
            self._embedded = win32gui.GetParent(wechat) == container
            if not self._embedded:
                raise RuntimeError(
                    f"SetParent 未生效（原父窗口: {int(previous_parent or 0)}）"
                )
            self._last_rect = None
            return self._embedded
        except Exception as error:
            # SetParent and the style changes are a single transaction from
            # the user's perspective. Restore the original top-level window
            # before switching to the safer docking path.
            self._embedded = False
            try:
                self._restore_top_level(wechat)
            except Exception as restore_error:
                self._last_error = (
                    f"微信内嵌失败且恢复窗口失败: {restore_error}; 原因: {error}"
                )
            self._embed_failed_hwnd = wechat
            if not self._last_error:
                self._last_error = f"微信内嵌失败，已使用停靠模式: {error}"
            return False

    def _ensure_embed_container(self, host: int) -> int | None:
        if (
            self._container_hwnd
            and win32gui.IsWindow(self._container_hwnd)
            and win32gui.GetParent(self._container_hwnd) == host
        ):
            return self._container_hwnd
        try:
            self._container_hwnd = win32gui.CreateWindowEx(
                0,
                "Static",
                "",
                win32con.WS_CHILD
                | win32con.WS_VISIBLE
                | win32con.WS_CLIPCHILDREN
                | win32con.WS_CLIPSIBLINGS,
                0,
                0,
                1,
                1,
                host,
                0,
                win32api.GetModuleHandle(None),
                None,
            )
            return self._container_hwnd
        except Exception as error:
            self._last_error = f"创建微信裁剪区域失败: {error}"
            self._container_hwnd = None
            return None

    def _restore_top_level(self, wechat: int) -> None:
        if self._embedded or win32gui.GetParent(wechat):
            win32gui.SetParent(wechat, self._original_parent or 0)
        if self._original_style is not None:
            win32gui.SetWindowLong(wechat, win32con.GWL_STYLE, self._original_style)
        if self._original_exstyle is not None:
            win32gui.SetWindowLong(
                wechat,
                win32con.GWL_EXSTYLE,
                self._original_exstyle,
            )
        left, top, right, bottom = self._original_rect or win32gui.GetWindowRect(wechat)
        win32gui.SetWindowPos(
            wechat,
            win32con.HWND_NOTOPMOST,
            left,
            top,
            max(480, right - left),
            max(540, bottom - top),
            win32con.SWP_SHOWWINDOW | win32con.SWP_FRAMECHANGED,
        )
        self._embedded = False
        self._wechat_topmost = False
        self._last_rect = None
        if self._container_hwnd and win32gui.IsWindow(self._container_hwnd):
            win32gui.DestroyWindow(self._container_hwnd)
        self._container_hwnd = None


class DesktopApi:
    def __init__(self, manager: WeChatDockManager) -> None:
        self.manager = manager

    def get_status(self) -> dict[str, Any]:
        return self.manager.status()

    def dock_wechat(self) -> dict[str, Any]:
        return self.manager.dock()

    def detach_wechat(self) -> dict[str, Any]:
        return self.manager.detach()

    def hide_wechat(self) -> dict[str, Any]:
        return self.manager.hide()

    def set_dock_rect(self, rect: dict[str, Any]) -> dict[str, Any]:
        return self.manager.set_dock_rect(rect)

    def insert_wechat_text(self, request: Any) -> dict[str, Any]:
        return self.manager.insert_text(request)


def _prepare_pet_renderer() -> None:
    # The pet needs composited per-pixel alpha. HWND WebView2 does not support
    # the WinForms TransparencyKey path used by the former shell.
    os.environ["QT_API"] = "pyside6"
    import qtpy.QtWebEngineWidgets  # noqa: F401
    import webview.platforms.qt  # noqa: F401; fail before any silent WinForms fallback


def _workbench_opener(url):
    """Fixed destination for the pet button. Never accept a command or URL from JavaScript."""
    from src.desktop_instance import DesktopInstance
    if not LocalWebServerMonitor._is_local_url(url):
        return None
    instance = DesktopInstance(RUNTIME_ROOT, url, "workbench")
    lock = threading.Lock()
    child = None

    def open_workbench():
        nonlocal child
        with lock:
            if instance.raise_existing():
                return "已切回完整工作台"
            if child is None or child.poll() is not None:
                command = [sys.executable]
                if not IS_FROZEN:
                    command.append(str(RESOURCE_ROOT / "desktop_app.py"))
                command.extend(["--workbench", "--url", url])
                child = subprocess.Popen(command, cwd=RUNTIME_ROOT, creationflags=subprocess.CREATE_NO_WINDOW,
                                         env={**os.environ, "PYINSTALLER_RESET_ENVIRONMENT": "1"})
            return "正在打开完整工作台"
    return open_workbench


def main() -> None:
    _prepare_runtime()
    if _run_internal_worker():
        return
    parser = argparse.ArgumentParser(description="团团 AI · 微信阅读与回复助手")
    parser.add_argument("--url", default=DEFAULT_URL, help="Web 服务地址")
    parser.add_argument("--workbench", action="store_true", help="打开完整工作台（默认桌宠）")
    parser.add_argument("--dock-wechat", action="store_true", help="启用旧版微信停靠界面（默认使用独立工作台）")
    parser.add_argument(
        "--embed-wechat",
        action="store_true",
        help="启用跨进程微信内嵌 PoC；失败时自动回退到停靠模式",
    )
    args = parser.parse_args()
    if (not LocalWebServerMonitor._is_local_url(args.url)
            or urlparse(args.url).hostname not in {"127.0.0.1", "localhost", "::1"}
            or not urlparse(args.url).port):
        parser.error("仅支持指定端口的本机团团服务地址。")

    global WECHAT_CROSS_PROCESS_EMBED
    if args.embed_wechat:
        WECHAT_CROSS_PROCESS_EMBED = True

    from src.desktop_instance import DesktopInstance
    role = "dock" if args.dock_wechat or args.embed_wechat else "workbench" if args.workbench else "pet"
    instance = DesktopInstance(RUNTIME_ROOT, args.url, role)
    if not instance.claim():
        return
    try:
        _run_window(args, instance)
    finally:
        instance.close()


def _run_window(args, instance):
    from src.app_branding import APP_TITLE, app_icon_path
    _set_dpi_awareness()
    server_process = ensure_web_server(args.url)
    server_monitor = LocalWebServerMonitor(args.url, server_process)

    try:
        try:
            import webview
        except ImportError as error:
            raise RuntimeError("缺少桌面依赖，请执行: pip install -r requirements-desktop.txt") from error

        docking = args.dock_wechat or args.embed_wechat
        manager = WeChatDockManager() if docking else None
        pet_mode = not docking and not args.workbench
        if pet_mode:
            _prepare_pet_renderer()
            from src.pet_desktop import PetDesktopApi, EXPANDED
            api = PetDesktopApi(RUNTIME_ROOT, clipboard_writer=_write_clipboard_text,
                                workbench_opener=_workbench_opener(args.url))
        else:
            api = DesktopApi(manager) if manager else StandaloneDesktopApi(args.url)
        api._reader_origin = args.url
        shell_path = ROOT / "web" / ("desktop_shell.html" if docking else "pet.html")
        shell_version = shell_path.stat().st_mtime_ns if shell_path.exists() else int(time.time())
        route = "/pet" if pet_mode else "/static/desktop_shell.html" if docking else "/"
        shell_url = f"{args.url.rstrip('/')}{route}?v={shell_version}"
        pet_options = {}
        if pet_mode:
            # Keep one fixed Qt canvas. before_show limits its visible/input region;
            # hover changes that region without moving the rendered backing store.
            pet_options = dict(transparent=True, frameless=True, easy_drag=False,
                               on_top=api.get_pet_settings()["settings"]["always_on_top"],
                               shadow=False, resizable=False)
        window = webview.create_window(
            APP_TITLE if pet_mode else HOST_TITLE,
            shell_url,
            js_api=api,
            width=EXPANDED[0] if pet_mode else 1380,
            height=EXPANDED[1] if pet_mode else 860,
            min_size=(100, 120) if pet_mode else (1040, 640),
            maximized=False,
            background_color="#FFFFFF" if pet_mode else "#f5f6f7",
            **pet_options,
        )
        if pet_mode:
            api.attach(window)
        elif isinstance(api, StandaloneDesktopApi):
            api._window = window

        def on_before_show() -> None:
            if pet_mode:
                api._initialize_surface()
                api._initialize_tray()

        def on_loaded() -> None:
            if pet_mode:
                api.place_initial()
                api._mark_tray_ready()
                if hasattr(api, "_start_reminders"):
                    api._start_reminders(args.url)
            instance.listen(api._show_existing if pet_mode else show_workbench)
            if manager:
                manager.start()
                manager.dock(launch_if_missing=False)

        def show_workbench():
            if str(getattr(window.native, "WindowState", "")) == "Minimized":
                window.restore()
            window.show()

        def on_closed() -> None:
            from src.native_reader import close_reader
            close_reader(api)
            if pet_mode and hasattr(api, "_stop_reminders"):
                api._stop_reminders()
            if manager:
                manager.stop()
            server_monitor.close()

        window.events.before_show += on_before_show
        window.events.loaded += on_loaded
        window.events.closed += on_closed
        if manager:
            atexit.register(manager.stop)
        server_monitor.start()
        webview.start(debug=False, private_mode=pet_mode, icon=str(app_icon_path()),
                      **({"gui": "qt"} if pet_mode else {}))
    finally:
        server_monitor.close()


if __name__ == "__main__":
    main()
