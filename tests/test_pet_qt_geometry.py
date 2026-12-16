"""Actual QtCore geometry/signals, with no QApplication or native windows."""
from __future__ import annotations

import ast
from importlib.metadata import distribution
import sys
import threading
import time
import types

import pytest
from webview.window import FixPoint

from src.pet_desktop import COLLAPSED, EXPANDED, MENU, PetDesktopApi
from src.pet_surface_qt import (
    QtSurfaceError, _create_dispatcher, qt_window_rect, set_qt_window_rect, set_qt_window_mask,
)


@pytest.fixture(scope="module")
def qt():
    core = pytest.importorskip("PySide6.QtCore")
    application = core.QCoreApplication.instance() or core.QCoreApplication([])
    yield core, application


@pytest.fixture
def native_window(qt, monkeypatch):
    core, _application = qt
    gui = pytest.importorskip("PySide6.QtGui")

    class Native(core.QObject):
        """Model QWidget's documented min/max constraint using real QRect."""
        def __init__(self):
            super().__init__()
            self.rectangle = core.QRect(1368, 724, *COLLAPSED)
            self.minimum = core.QSize(*COLLAPSED)
            self.maximum = core.QSize(*COLLAPSED)
            self.changes = []
            self.calls = []
            self.reject = False
            self.reject_mask = False
            self.region = gui.QRegion()
            self._scale = 1.25  # Deliberately irrelevant to Qt DIP coordinates.

        def geometry(self): return core.QRect(self.rectangle)
        def size(self): return self.rectangle.size()
        def _apply(self, rectangle):
            width = max(self.minimum.width(), min(rectangle.width(), self.maximum.width()))
            height = max(self.minimum.height(), min(rectangle.height(), self.maximum.height()))
            rectangle.setSize(core.QSize(width, height))
            if rectangle != self.rectangle:
                self.rectangle = rectangle
                self.changes.append(rectangle.getRect())
        def setMinimumSize(self, width, height):
            self.calls.append("minimum")
            self.minimum = core.QSize(width, height)
            self._apply(self.geometry())
        def setMaximumSize(self, width, height):
            self.calls.append("maximum")
            self.maximum = core.QSize(width, height)
            self._apply(self.geometry())
        def setFixedSize(self, *size):
            self.calls.append("fixed")
            size = core.QSize(*size)
            self.minimum = self.maximum = size
            self._apply(self.geometry())
        def setGeometry(self, rectangle):
            self.calls.append("geometry")
            if not self.reject: self._apply(core.QRect(rectangle))
        def move(self, x, y):
            self.calls.append("move")
            if not self.reject:
                rectangle = self.geometry()
                rectangle.moveTo(x, y)
                self._apply(rectangle)
        def mask(self): return gui.QRegion(self.region)
        def setMask(self, region):
            self.calls.append("mask")
            if not self.reject_mask: self.region = gui.QRegion(region)

    class Window:
        def __init__(self):
            self.native = Native()
            self.native.pywebview_window = types.SimpleNamespace(resizable=False)
        def __getattr__(self, name):
            if name in {"x", "y", "width", "height", "resize", "move"}:
                raise AssertionError("Qt must bypass pywebview geometry wrappers")
            raise AttributeError(name)

    # Match the real qtpy choice, without importing any Widgets module.
    monkeypatch.setitem(sys.modules, "qtpy", types.SimpleNamespace(QtCore=core, QtGui=gui))
    frame = types.SimpleNamespace(availableGeometry=lambda: core.QRect(0, 0, 1536, 912))
    screen = types.SimpleNamespace(x=0, y=0, width=1536, height=960, scale=1.25, frame=frame)
    webview = types.SimpleNamespace(screens=[screen])
    monkeypatch.setitem(sys.modules, "webview", webview)
    return Window(), webview


def test_installed_pywebview_resize_has_intermediate_old_fixed_geometry(qt, native_window):
    window, _ = native_window
    source = distribution("pywebview").locate_file("webview/platforms/qt.py").read_text(encoding="utf-8")
    parsed = ast.parse(source)
    browser = next(node for node in parsed.body if isinstance(node, ast.ClassDef) and node.name == "BrowserView")
    method = next(node for node in browser.body if isinstance(node, ast.FunctionDef) and node.name == "on_window_size")
    namespace = {"FixPoint": FixPoint}
    exec(compile(ast.Module(body=[method], type_ignores=[]), "installed-qt-resize", "exec"), namespace)
    namespace["on_window_size"](window.native, *MENU, FixPoint.SOUTH | FixPoint.EAST)
    # First relocation is still constrained by the old 136x156 fixed size.
    assert window.native.changes == [(1280, 440, 136, 156), (1280, 440, *MENU)]


@pytest.mark.parametrize("target", [(1280, 440, *MENU), (1074, 240, *EXPANDED)])
def test_native_rectangle_changes_once_and_relocks_size(qt, native_window, target):
    window, _ = native_window
    set_qt_window_rect(window, target)
    assert qt_window_rect(window) == target
    assert window.native.changes == [target]
    assert window.native.calls == ["minimum", "maximum", "geometry", "fixed"]
    assert window.native.minimum == window.native.maximum == qt[0].QSize(*target[2:])
    set_qt_window_rect(window, target)
    assert len(window.native.calls) == 4


def test_position_only_uses_native_move_without_size_constraint_notifications(native_window):
    window, _ = native_window
    original_minimum = window.native.minimum
    original_maximum = window.native.maximum
    for target in [(-300, -200, *COLLAPSED), (-280, -150, *COLLAPSED)]:
        set_qt_window_rect(window, target)
        assert qt_window_rect(window) == target
    assert window.native.calls == ["move", "move"]
    assert window.native.minimum == original_minimum
    assert window.native.maximum == original_maximum


def test_position_only_rejected_move_does_not_report_success(native_window):
    window, _ = native_window
    window.native.reject = True
    with pytest.raises(QtSurfaceError):
        set_qt_window_rect(window, (-300, -200, *COLLAPSED))
    assert window.native.calls == ["move"]


def test_modes_only_change_qregion_without_moving_or_resizing_surface(tmp_path, native_window):
    window, _ = native_window
    api = PetDesktopApi(tmp_path)
    api.attach(window)
    assert api.place_initial()["ok"]
    assert api._coordinate_scale() == 1.0
    original = qt_window_rect(window)
    assert original == (1074, 240, *EXPANDED)
    window.native.calls.clear()
    changes = len(window.native.changes)
    for mode, size in [("menu", MENU), ("panel", EXPANDED), ("menu", MENU), ("collapsed", COLLAPSED)] * 3:
        result = api.set_pet_mode(mode)
        assert result["ok"] and result["surface"]["canvas_width"] == 430
        assert len(window.native.changes) == changes
        assert qt_window_rect(window) == original
        assert window.native.mask().boundingRect().getRect() == (430-size[0], 640-size[1], *size)
    assert window.native.calls == ["mask"] * 12
    api.set_pet_mode("collapsed")
    assert window.native.calls == ["mask"] * 12


def test_large_characters_keep_the_canvas_and_expand_only_the_active_region(tmp_path, native_window):
    window, _ = native_window
    api = PetDesktopApi(tmp_path)
    api.attach(window)
    api.place_initial()
    original = qt_window_rect(window)
    window.native.calls.clear()
    assert api.save_pet_settings({"scale": 1.6})["ok"]
    assert window.native.mask().boundingRect().getRect() == (252, 421, 178, 219)
    api.set_pet_mode("menu")
    assert window.native.mask().boundingRect().getRect() == (206, 137, 224, 503)
    api.set_pet_mode("collapsed")
    # A preference shared by the workbench is applied at the next native read.
    api._store.save({"scale": 1.0})
    api.get_pet_settings()
    assert window.native.mask().boundingRect().getRect() == (294, 484, *COLLAPSED)
    assert qt_window_rect(window) == original
    assert window.native.calls == ["mask"] * 4


def test_before_show_prepares_fixed_canvas_and_mask_before_initial_placement(tmp_path, native_window, qt, monkeypatch):
    window, _ = native_window
    api = PetDesktopApi(tmp_path)
    api.attach(window)
    monkeypatch.setattr("src.pet_surface_qt.initialize_qt_surface",
        lambda window: _create_dispatcher(qt[0], window.native))
    surface = api._initialize_surface()
    assert surface["applied"] and surface["canvas_width"] == 430 and surface["canvas_height"] == 640
    assert window.native.size() == qt[0].QSize(*EXPANDED)
    assert window.native.mask().boundingRect().getRect() == (294, 484, *COLLAPSED)
    window.native.calls.clear()
    api.place_initial()
    assert window.native.calls == ["move"]


def test_collapsed_mask_excludes_the_rest_of_transparent_canvas(native_window, qt):
    window, _ = native_window
    set_qt_window_rect(window, (1074, 240, *EXPANDED))
    set_qt_window_mask(window, (294, 484, *COLLAPSED))
    region = window.native.mask()
    assert region.contains(qt[0].QPoint(294, 484))
    assert region.contains(qt[0].QPoint(429, 639))
    assert not region.contains(qt[0].QPoint(293, 484))
    assert not region.contains(qt[0].QPoint(294, 483))
    assert not region.contains(qt[0].QPoint(0, 0))


@pytest.mark.parametrize("rectangle", [(-1, 0, 10, 10), (0, 0, 0, 10), (0, 0, 431, 640)])
def test_empty_or_outside_masks_cannot_unmask_entire_canvas(native_window, rectangle):
    window, _ = native_window
    set_qt_window_rect(window, (1074, 240, *EXPANDED))
    window.native.calls.clear()
    with pytest.raises(ValueError): set_qt_window_mask(window, rectangle)
    assert window.native.calls == []


def test_rejected_mask_does_not_commit_new_mode(tmp_path, native_window):
    window, _ = native_window
    api = PetDesktopApi(tmp_path)
    api.attach(window)
    api.place_initial()
    original = qt_window_rect(window)
    window.native.reject_mask = True
    with pytest.raises(QtSurfaceError): api.set_pet_mode("menu")
    assert api._mode == "collapsed"
    assert api.get_pet_settings()["surface"]["active_width"] == 136
    assert qt_window_rect(window) == original


def test_drag_collapsed_clamps_active_area_not_large_canvas(tmp_path, native_window):
    window, _ = native_window
    api = PetDesktopApi(tmp_path)
    api.attach(window)
    api.place_initial()
    api.move_pet(-4000, -4000)
    assert qt_window_rect(window) == (-294, -484, *EXPANDED)
    api.move_pet(4000, 4000)
    assert qt_window_rect(window) == (1106, 272, *EXPANDED)


def test_edge_modes_do_not_move_robot_to_keep_popup_inside_screen(tmp_path, native_window):
    window, _ = native_window
    # The collapsed active area is at global (20,30), while its canvas begins
    # offscreen. Expansion can be clipped, but must never jump the robot.
    original = (-274, -454, *EXPANDED)
    set_qt_window_rect(window, original)
    api = PetDesktopApi(tmp_path)
    api.attach(window)
    api._placed = True
    api.set_pet_mode("menu")
    assert qt_window_rect(window) == original
    api.set_pet_mode("panel")
    assert qt_window_rect(window) == original
    api.set_pet_mode("collapsed")
    assert qt_window_rect(window) == original
    assert window.native.mask().boundingRect().getRect() == (294, 484, *COLLAPSED)


def test_drag_uses_active_region_and_moves_fixed_canvas(tmp_path, native_window):
    window, _ = native_window
    api = PetDesktopApi(tmp_path)
    api.attach(window)
    api.place_initial()
    api.set_pet_mode("menu")
    window.native.calls.clear()
    api.move_pet(-40, -30)
    assert window.native.calls == ["move"]
    api.set_pet_mode("collapsed")
    assert qt_window_rect(window) == (1034, 210, *EXPANDED)
    assert (1034+294, 210+484) == (1328, 694)


def test_qt_monitor_geometry_with_gap_is_not_rescaled(tmp_path, native_window, qt):
    window, webview = native_window
    core, _ = qt
    webview.screens = [types.SimpleNamespace(x=-1920, y=0, width=1280, height=720, scale=1.5,
        frame=types.SimpleNamespace(availableGeometry=lambda: core.QRect(-1920, 0, 1280, 680)))]
    api = PetDesktopApi(tmp_path)
    api.attach(window)
    api.place_initial()
    assert qt_window_rect(window) == (-1102, 8, *EXPANDED)
    api.set_pet_mode("menu")
    assert qt_window_rect(window) == (-1102, 8, *EXPANDED)
    api.move_pet(-4000, -4000)
    assert qt_window_rect(window) == (-2126, -200, *EXPANDED)
    assert (-2126+206, -200+200) == (-1920, 0)


def test_real_qcore_dispatches_whole_geometry_before_lock(qt, tmp_path, native_window):
    core, application = qt
    window, _ = native_window
    api = PetDesktopApi(tmp_path)
    api.attach(window)
    api._gui_dispatcher = _create_dispatcher(core, window.native, timeout_seconds=1)
    result = []
    worker = threading.Thread(target=lambda: result.append(api.set_pet_mode("menu")))
    worker.start()
    deadline = time.monotonic() + 2
    while worker.is_alive() and time.monotonic() < deadline:
        application.processEvents()
        time.sleep(.001)
    worker.join(.1)
    assert not worker.is_alive()
    assert len(result) == 1 and result[0]["ok"] and result[0]["mode"] == "menu"
    assert result[0]["surface"]["active_x"] == 206
    assert qt_window_rect(window) == (1074, 240, *EXPANDED)


def test_unaccepted_geometry_is_not_reported_as_success(native_window):
    window, _ = native_window
    window.native.reject = True
    with pytest.raises(QtSurfaceError):
        set_qt_window_rect(window, (100, 100, *MENU))


def test_geometry_from_worker_is_rejected_before_native_change(native_window):
    window, _ = native_window
    errors = []
    def attempt():
        try: set_qt_window_rect(window, (100, 100, *MENU))
        except BaseException as error: errors.append(error)
    worker = threading.Thread(target=attempt)
    worker.start(); worker.join(1)
    assert len(errors) == 1 and isinstance(errors[0], QtSurfaceError)
    assert window.native.calls == []
