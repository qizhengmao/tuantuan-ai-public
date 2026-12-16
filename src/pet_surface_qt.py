"""Qt alpha surface and bounded GUI-thread calls; importing this starts no GUI."""
from __future__ import annotations

from dataclasses import dataclass, field
import math
import threading
from typing import Any, Callable


class QtSurfaceError(RuntimeError):
    """The native Qt surface cannot meet the required alpha/thread contract."""


class QtDispatchTimeout(TimeoutError):
    """The GUI did not finish a requested operation within the bounded wait."""


@dataclass
class _Request:
    function: Callable[[], Any] | None
    done: threading.Event = field(default_factory=threading.Event)
    lock: Any = field(default_factory=threading.Lock)
    started: bool = False
    cancelled: bool = False
    result: Any = None
    error: BaseException | None = None


def _enum(qt, group: str, name: str):
    return getattr(getattr(qt, group, qt), name)


def _require_gui_thread(core, native):
    application = core.QCoreApplication.instance()
    if (native is None or application is None
            or core.QThread.currentThread() != application.thread()
            or native.thread() != application.thread()):
        raise QtSurfaceError('Qt window operations require the GUI thread')


def qt_window_rect(window):
    """Read one native DIP rectangle, without pywebview's shown-event waits."""
    from qtpy import QtCore
    native = getattr(window, 'native', None)
    _require_gui_thread(QtCore, native)
    rectangle = native.geometry()
    return rectangle.x(), rectangle.y(), rectangle.width(), rectangle.height()


def set_qt_window_rect(window, rectangle):
    """Apply one exact DIP rectangle before restoring the fixed-size lock.

    pywebview 6.2 calls setGeometry while the previous fixed size is active.
    Temporarily relax those constraints without changing the current geometry,
    then move and resize together. No queued resize/move signals are involved.
    """
    from qtpy import QtCore
    native = getattr(window, 'native', None)
    _require_gui_thread(QtCore, native)
    x, y, width, height = rectangle
    if (any(isinstance(value, bool) or not isinstance(value, int) for value in rectangle)
            or width <= 0 or height <= 0 or max(width, height) > 16777215):
        raise ValueError('Invalid Qt window rectangle')
    target = QtCore.QRect(x, y, width, height)
    if native.geometry() == target:
        return
    old_size = native.size()
    if old_size == target.size():
        # Dragging must not emit fresh size constraints/layout notifications.
        native.move(x, y)
        if native.geometry() != target:
            raise QtSurfaceError('Qt did not accept the requested window rectangle')
        return
    native.setMinimumSize(0, 0)
    native.setMaximumSize(16777215, 16777215)
    try:
        native.setGeometry(target)
    except BaseException:
        native.setFixedSize(old_size)
        raise
    native.setFixedSize(width, height)
    if native.geometry() != target:
        raise QtSurfaceError('Qt did not accept the requested window rectangle')


def set_qt_window_mask(window, rectangle):
    """Limit rendering and pointer hit-testing without moving the canvas."""
    from qtpy import QtCore, QtGui
    native = getattr(window, 'native', None)
    _require_gui_thread(QtCore, native)
    x, y, width, height = rectangle
    if (any(isinstance(value, bool) or not isinstance(value, int) for value in rectangle)
            or width <= 0 or height <= 0):
        raise ValueError('Invalid Qt window mask')
    target = QtCore.QRect(x, y, width, height)
    canvas = QtCore.QRect(QtCore.QPoint(0, 0), native.size())
    if not canvas.contains(target):
        raise ValueError('Qt window mask must stay inside its canvas')
    region = QtGui.QRegion(target)
    if native.mask() != region:
        native.setMask(region)
        if native.mask() != region:
            raise QtSurfaceError('Qt did not accept the requested window mask')


def _create_dispatcher(core, parent, *, timeout_seconds: float = 10.0):
    timeout_seconds = float(timeout_seconds)
    if not math.isfinite(timeout_seconds) or timeout_seconds <= 0:
        raise ValueError('GUI timeout must be finite and positive')

    class GuiDispatcher(core.QObject):
        requested = core.Signal(object)

        def __init__(self):
            super().__init__(parent)
            self.requested.connect(self._execute,
                _enum(core.Qt, 'ConnectionType', 'QueuedConnection'))

        def is_gui_thread(self) -> bool:
            application = core.QCoreApplication.instance()
            return (application is not None and self.thread() == application.thread()
                    and core.QThread.currentThread() == self.thread())

        @core.Slot(object)
        def _execute(self, request):
            with request.lock:
                if request.cancelled or request.done.is_set():
                    return
                request.started = True
                function = request.function
            result = None
            error = None
            try:
                if not self.is_gui_thread():
                    raise QtSurfaceError('GUI operation reached the wrong thread')
                result = function()
            except BaseException as caught:
                # A Python exception must not escape through a Qt slot.
                error = caught
            finally:
                with request.lock:
                    request.function = None
                    request.result = result
                    request.error = error
                    request.done.set()

        def call(self, function):
            if not callable(function):
                raise TypeError('GUI operation must be callable')
            if self.is_gui_thread():
                return function()
            request = _Request(function)
            self.requested.emit(request)
            if not request.done.wait(timeout_seconds):
                with request.lock:
                    if not request.done.is_set():
                        request.cancelled = True
                        # A timed-out queued move must not execute much later.
                        # Already-running functions cannot safely be interrupted.
                        if not request.started:
                            request.function = None
                        raise QtDispatchTimeout('桌宠窗口响应超时，请稍后重试')
            if request.error is not None:
                raise request.error
            return request.result

    return GuiDispatcher()


def initialize_qt_surface(window, *, timeout_seconds: float = 10.0):
    """Called by Qt before_show on the GUI thread; returns an owned QObject.

    This verifies configuration, not rendered pixels. The caller must retain the
    dispatcher and dispatch whole geometry operations before acquiring its lock.
    No WinForms color key or native window-style manipulation is used.
    """
    from qtpy import QtCore, QtGui

    native = getattr(window, 'native', None)
    application = QtCore.QCoreApplication.instance()
    if native is None or application is None:
        raise QtSurfaceError('Qt window is not ready')
    if (QtCore.QThread.currentThread() != application.thread()
            or native.thread() != application.thread()):
        raise QtSurfaceError('Qt surface initialization requires the GUI thread')

    frameless = _enum(QtCore.Qt, 'WindowType', 'FramelessWindowHint')
    if not native.windowFlags() & frameless:
        raise QtSurfaceError('A translucent Qt window must be frameless')
    translucent = _enum(QtCore.Qt, 'WidgetAttribute', 'WA_TranslucentBackground')
    native.setAttribute(translucent, True)
    page = native.webview.page()
    page.setBackgroundColor(QtGui.QColor(0, 0, 0, 0))
    if not native.testAttribute(translucent) or page.backgroundColor().alpha() != 0:
        raise QtSurfaceError('Qt alpha surface configuration was not accepted')
    return _create_dispatcher(QtCore, native, timeout_seconds=timeout_seconds)
