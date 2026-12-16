"""One pet and one full workbench per local workspace and Windows session."""
from __future__ import annotations

import hashlib
import threading
from pathlib import Path

import win32api
import win32con
import win32event
import winerror


class DesktopInstance:
    """A named, auto-reset wake signal carries no arguments or chat content.

    A second launch can ask the primary to show itself, even if the primary is
    between starting its server and loading its view. A dying primary releases
    its kernel handles without leaving a stale file or a polling timer.
    """

    def __init__(self, root: Path, url: str, role: str):
        scope = f"{str(root.resolve()).casefold()}\0{url.rstrip('/')}\0{role}"
        self._name = "Local\\TuanTuan-" + hashlib.sha256(scope.encode()).hexdigest()[:32]
        self._wake = None
        self._stop = None
        self._thread = None

    def raise_existing(self) -> bool:
        try:
            handle = win32event.OpenEvent(win32con.EVENT_MODIFY_STATE, False, self._name)
        except win32api.error as error:
            if error.winerror == winerror.ERROR_FILE_NOT_FOUND:
                return False
            raise
        try:
            win32event.SetEvent(handle)
            return True
        finally:
            handle.Close()

    def claim(self) -> bool:
        wake = win32event.CreateEvent(None, False, False, self._name)
        if win32api.GetLastError() == winerror.ERROR_ALREADY_EXISTS:
            try:
                win32event.SetEvent(wake)
            finally:
                wake.Close()
            return False
        self._wake = wake
        return True

    def listen(self, show) -> None:
        if self._wake is None or self._thread is not None:
            return
        self._stop = win32event.CreateEvent(None, True, False, None)
        handles = self._stop, self._wake

        def wait():
            try:
                while win32event.WaitForMultipleObjects(handles, False, win32event.INFINITE) == win32event.WAIT_OBJECT_0 + 1:
                    try:
                        show()
                    except Exception:
                        # Window shutdown can race a second shortcut click.
                        continue
            finally:
                for handle in handles:
                    handle.Close()

        self._thread = threading.Thread(target=wait, name="desktop-raise", daemon=True)
        self._thread.start()

    def close(self):
        if self._wake is None:
            return
        if self._thread is None:
            self._wake.Close()
        else:
            win32event.SetEvent(self._stop)
            self._thread.join(timeout=.4)
        self._wake = None
