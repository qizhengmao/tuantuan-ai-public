"""One foreground request for an explicit desktop action, without queue sharing.

Foreground activation can finish asynchronously. Wait briefly for the real
window state instead of attaching input queues, which can make it synchronous:
https://devblogs.microsoft.com/oldnewthing/20161118-00/?p=94745
"""
from __future__ import annotations

import time


class WindowActivationError(RuntimeError):
    """The target could not be activated safely; no caller input should follow."""


class _WindowsAPI:
    def __init__(self) -> None:
        import ctypes
        from ctypes import wintypes
        import os
        import win32gui
        import win32process

        self.win32gui, self.win32process = win32gui, win32process
        self.pid = os.getpid()
        # WinDLL releases the GIL during the call. This is not a workaround for
        # attached-queue deadlocks: this module never attaches any input queue.
        self.user32 = ctypes.WinDLL('user32', use_last_error=True)
        self.user32.SetForegroundWindow.argtypes = (wintypes.HWND,)
        self.user32.SetForegroundWindow.restype = wintypes.BOOL

    def foreground(self) -> int:
        return self.win32gui.GetForegroundWindow()

    def root(self, hwnd: int) -> int:
        if not hwnd or not self.win32gui.IsWindow(hwnd):
            return 0
        return self.win32gui.GetAncestor(hwnd, 2) or hwnd  # GA_ROOT

    def thread_process(self, hwnd: int) -> tuple[int, int]:
        return self.win32process.GetWindowThreadProcessId(hwnd)

    def owns_process(self, pid: int) -> bool:
        if pid == self.pid:
            return True
        import psutil
        return any(child.pid == pid for child in psutil.Process(self.pid).children(recursive=True))

    def activate(self, hwnd: int) -> bool:
        return bool(self.user32.SetForegroundWindow(hwnd))


def _identity(api, hwnd: int) -> tuple[int, int, int, int] | None:
    root = api.root(hwnd)
    if not root:
        return None
    thread, process = api.thread_process(hwnd)
    if not thread or not process:
        return None
    return hwnd, root, thread, process


def activate_window(hwnd: int) -> None:
    """Request activation once, then verify it for at most half a second.

    Wait only while the original foreground still belongs to this app or a
    current child. A user focus change, target replacement, timeout or Windows
    refusal raises a fixed actionable error. There is no second activation,
    input-queue attachment, keyboard input, or mouse input.
    """
    try:
        api = _WindowsAPI()
        target_root = api.root(hwnd)
        target = _identity(api, target_root)
        if target is None:
            raise WindowActivationError('微信窗口已关闭，请先打开微信后重试')
        initial = _identity(api, api.foreground())

        def observed(*, allow_transition: bool = False) -> bool:
            if _identity(api, target_root) != target:
                raise WindowActivationError('微信窗口已经变化，请先打开微信后重试')
            foreground = api.foreground()
            current = _identity(api, foreground)
            if current is not None and current[1] == target_root:
                return True
            # GetForegroundWindow can return NULL while the previous window
            # loses activation. Only after our one request may this be waited
            # out; it never authorizes a click, typing, or another activation.
            if not foreground and allow_transition:
                return False
            if current != initial or (foreground and current is None):
                raise WindowActivationError('前台窗口已经变化，已停止切换；请先打开微信后重试')
            return False

        if observed():
            return
        try:
            api.activate(target_root)
        except Exception:
            # An API error is not proof that activation did not take effect.
            pass
        if observed(allow_transition=True):
            return
        deadline = time.monotonic() + 0.5
        if initial is None or not api.owns_process(initial[3]):
            raise WindowActivationError('无法切换到微信窗口，请先手动打开微信后重试')
        while True:
            if observed(allow_transition=True):
                return
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise WindowActivationError('微信尚未成为前台窗口，请先手动打开微信后重试')
            time.sleep(min(0.01, remaining))
    except WindowActivationError:
        raise
    except Exception as error:
        raise WindowActivationError('无法安全切换到微信窗口，请先手动打开微信后重试') from error
