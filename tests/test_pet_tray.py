"""Tray behavior using fake Qt objects only: no QApplication or visible window."""
from __future__ import annotations

import sys
import threading
import types

import pytest

from src.pet_desktop import PetDesktopApi
from src.pet_surface_qt import QtSurfaceError
from src.pet_tray_qt import create_qt_tray


class Signal:
    def __init__(self):
        self.callbacks = []

    def connect(self, callback):
        self.callbacks.append(callback)

    def emit(self, *args):
        return [callback(*args) for callback in list(self.callbacks)]

    def __iadd__(self, callback):
        self.connect(callback)
        return self


@pytest.fixture
def qt(monkeypatch):
    gui_thread = threading.get_ident()
    flags = types.SimpleNamespace(Window=1, Tool=11, WindowType_Mask=255,
                                  FramelessWindowHint=256, WindowStaysOnTopHint=512)

    class Object:
        def __init__(self, parent=None):
            self.parent = parent
            self.owner_thread = parent.thread() if parent else gui_thread

        def thread(self):
            return self.owner_thread

    application = Object()
    application.aboutToQuit = Signal()
    application.quit_on_last_window_closed = True
    application.setQuitOnLastWindowClosed = lambda enabled: setattr(application, 'quit_on_last_window_closed', enabled)

    class Icon:
        def __init__(self):
            self.pixmaps = []

        def addPixmap(self, pixmap):
            self.pixmaps.append(pixmap)

        def isNull(self):
            return not self.pixmaps

    class Pixmap:
        def __init__(self, width, height):
            self.size = (width, height)

        def fill(self, color):
            self.background = color

    class Painter:
        def __init__(self, pixmap):
            self.pixmap = pixmap

        def scale(self, *args):
            pass

        def fillRect(self, *args):
            pass

        def end(self):
            self.pixmap.finished = True

    class Action:
        def __init__(self, label, callback):
            self.label, self.callback, self.enabled = label, callback, True

        def setEnabled(self, value):
            self.enabled = value

        def trigger(self):
            if self.enabled:
                return self.callback()

    class Menu(Object):
        def __init__(self, parent=None):
            super().__init__(parent)
            self.actions = []
            self.aboutToShow = Signal()

        def addAction(self, label, callback):
            action = Action(label, callback)
            self.actions.append(action)
            return action

        def addSeparator(self):
            pass

    class TrayIcon(Object):
        supported = True
        created = []
        ActivationReason = types.SimpleNamespace(Trigger=1, DoubleClick=2, Context=3)
        MessageIcon = types.SimpleNamespace(Information=1)

        def __init__(self, parent=None):
            super().__init__(parent)
            self.visible = False
            self.activated = Signal()
            self.messageClicked = Signal()
            self.notices = []
            self.created.append(self)

        @classmethod
        def supportsMessages(cls):
            return cls.supported

        def showMessage(self, title, text, icon, duration):
            self.notices.append((title, text, icon, duration))

        @classmethod
        def isSystemTrayAvailable(cls):
            return cls.supported

        def setIcon(self, icon):
            self.icon = icon

        def setToolTip(self, tooltip):
            self.tooltip = tooltip

        def setContextMenu(self, menu):
            self.menu = menu

        def show(self):
            self.visible = True

        def hide(self):
            self.visible = False

        def isVisible(self):
            return self.visible

    class Native(Object):
        created = []

        def __init__(self):
            super().__init__()
            self.flags = flags.Window | flags.FramelessWindowHint | flags.WindowStaysOnTopHint
            self.rectangle = (-520, 230, 430, 640)
            self.region = (294, 484, 136, 156)
            self.attributes = {'translucent': True}
            self.visible = False  # create_qt_tray is called before the first show.
            self.minimized = False
            self.reject_tool = False
            self.calls = []
            self.scripts = []
            self.webview = types.SimpleNamespace(page=lambda: types.SimpleNamespace(
                runJavaScript=self.scripts.append))
            self.created.append(self)

        def windowFlags(self):
            return self.flags

        def setWindowFlags(self, value):
            self.calls.append(('flags', value))
            if not (self.reject_tool and value & flags.WindowType_Mask == flags.Tool):
                self.flags = value
            # Model the destructive effects the caller must explicitly preserve.
            self.visible = False
            self.rectangle = (0, 0, 430, 640)
            self.region = None

        def geometry(self):
            return self.rectangle

        def setGeometry(self, value):
            self.rectangle = value

        def mask(self):
            return self.region

        def setMask(self, value):
            self.region = value

        def setWindowIcon(self, icon):
            self.icon = icon

        def isVisible(self):
            return self.visible

        def isMinimized(self):
            return self.minimized

        def show(self):
            self.calls.append(('show',))
            self.visible = True

        def showNormal(self):
            self.calls.append(('showNormal',))
            self.minimized = False
            self.visible = True

        def hide(self):
            self.calls.append(('hide',))
            self.visible = False

        def raise_(self):
            self.calls.append(('raise',))

        def activateWindow(self):
            self.calls.append(('activate',))

    core = types.SimpleNamespace(QObject=Object,
        QCoreApplication=types.SimpleNamespace(instance=lambda: application),
        QThread=types.SimpleNamespace(currentThread=threading.get_ident),
        Qt=types.SimpleNamespace(WindowType=flags, GlobalColor=types.SimpleNamespace(transparent='alpha')))
    gui = types.SimpleNamespace(QIcon=Icon, QPixmap=Pixmap, QPainter=Painter, QColor=lambda value: value)
    widgets = types.SimpleNamespace(QSystemTrayIcon=TrayIcon, QMenu=Menu,
        QApplication=types.SimpleNamespace(instance=lambda: application))
    module = types.ModuleType('qtpy')
    module.QtCore, module.QtGui, module.QtWidgets = core, gui, widgets
    monkeypatch.setitem(sys.modules, 'qtpy', module)
    # Artwork is independently verified; keep lifecycle tests independent of
    # bundled resource paths and the selected desktop character.
    icon = Icon()
    icon.addPixmap(Pixmap(16, 16))
    monkeypatch.setattr('src.pet_tray_qt._tray_icon', lambda *args, **kwargs: icon)
    return types.SimpleNamespace(Native=Native, TrayIcon=TrayIcon, flags=flags,
                                 application=application, core=core)


class Window:
    def __init__(self, native):
        self.native = native
        self.events = types.SimpleNamespace(closing=Signal())
        self.destroyed = 0

    @property
    def on_top(self):
        raise AssertionError('Tray-backed settings must not use pywebview on_top')

    @on_top.setter
    def on_top(self, value):
        raise AssertionError('pywebview on_top would unexpectedly show the hidden window')

    def destroy(self):
        assert False not in self.events.closing.emit()
        self.destroyed += 1


def make_tray(qt):
    native = qt.Native()
    window = Window(native)
    exits = []
    tray = create_qt_tray(window, types.SimpleNamespace(close_pet=lambda: exits.append('exit')))
    return native, tray, exits


def make_api(qt, tmp_path):
    native = qt.Native()
    window = Window(native)
    api = PetDesktopApi(tmp_path)
    api.attach(window)
    api._initialize_tray()
    return api, window, native


def test_tool_window_preserves_alpha_top_geometry_and_mask_before_show(qt):
    native, tray, _ = make_tray(qt)
    assert native.flags & qt.flags.WindowType_Mask == qt.flags.Tool
    assert native.flags & qt.flags.FramelessWindowHint
    assert native.flags & qt.flags.WindowStaysOnTopHint
    assert native.attributes['translucent']
    assert native.geometry() == (-520, 230, 430, 640)
    assert native.mask() == (294, 484, 136, 156)
    assert not native.isVisible() and ('show',) not in native.calls
    assert tray.available()
    assert tray.parent is native and tray.icon.parent is tray
    assert not native.icon.isNull()
    assert qt.application.quit_on_last_window_closed is False


@pytest.mark.parametrize('minimized', [False, True])
def test_hide_restore_reuses_same_window_and_keeps_geometry_mask(qt, minimized):
    native, tray, _ = make_tray(qt)
    native.show()
    before = (native.geometry(), native.mask())
    assert tray.hide_pet() is True
    native.minimized = minimized
    tray.show_pet()
    assert native.visible and not native.minimized
    assert (native.geometry(), native.mask()) == before
    assert len(qt.Native.created) == 1
    assert native.calls[-3:] == [('showNormal' if minimized else 'show',), ('raise',), ('activate',)]


@pytest.mark.parametrize('visible', [False, True])
def test_changing_topmost_keeps_visibility_and_other_window_state(qt, visible):
    native, tray, _ = make_tray(qt)
    if visible:
        native.show()
    before = (native.geometry(), native.mask())
    for enabled in (False, True):
        tray.apply_on_top(enabled)
        assert native.visible is visible
        assert bool(native.flags & qt.flags.WindowStaysOnTopHint) is enabled
        assert native.flags & qt.flags.WindowType_Mask == qt.flags.Tool
        assert native.flags & qt.flags.FramelessWindowHint
        assert native.attributes['translucent']
        assert (native.geometry(), native.mask()) == before
    native.calls.clear()
    tray.apply_on_top(True)
    assert native.calls == []  # Saving unrelated settings must not recreate HWND state.


def test_settings_save_dispatches_topmost_without_showing_hidden_window(qt, tmp_path):
    api, window, native = make_api(qt, tmp_path)
    dispatched = []
    api._gui_dispatcher = types.SimpleNamespace(call=lambda fn: dispatched.append('gui') or fn())
    result = api.save_pet_settings({'always_on_top': False})
    assert result['ok'] and result['settings']['always_on_top'] is False
    assert dispatched == ['gui']
    assert not native.visible and not native.flags & qt.flags.WindowStaysOnTopHint
    assert window.destroyed == 0


def test_normal_close_hides_but_explicit_exit_disposes_and_destroys(qt, tmp_path):
    api, window, native = make_api(qt, tmp_path)
    native.show()
    assert window.events.closing.emit() == [False]
    assert not native.visible and window.destroyed == 0
    assert api._tray.available()
    assert api.close_pet() == {'ok': True}
    assert api._quitting and window.destroyed == 1
    assert api._tray.closed and not api._tray.icon.isVisible()
    assert api._on_native_closing() is True


def test_no_tray_keeps_visible_escape_route_and_allows_real_close(qt, tmp_path):
    qt.TrayIcon.supported = False
    api, window, native = make_api(qt, tmp_path)
    native.show()
    assert api._tray.hide_pet() is False
    assert native.visible
    api._tray.menu.aboutToShow.emit()
    assert not api._tray.hide_action.enabled
    assert window.events.closing.emit() == [True]
    assert native.visible


def test_tray_availability_changes_are_checked_at_each_hide(qt):
    native, tray, _ = make_tray(qt)
    native.show()
    qt.TrayIcon.supported = False
    assert not tray.hide_pet() and native.visible
    qt.TrayIcon.supported = True
    assert tray.hide_pet() and not native.visible


def test_sign_and_native_notice_are_passive_until_user_clicks(qt, tmp_path):
    api, _, native = make_api(qt, tmp_path)
    api._gui_dispatcher = types.SimpleNamespace(call=lambda operation: operation())
    api._mark_tray_ready()
    native.hide()
    initial = native.geometry(), native.mask()
    detail = {"kind": "reply", "count": 1, "key": "a" * 32, "windows": False}
    assert not api._deliver_notice({"count": 1, "quiet": False, "signal": detail})
    assert not native.visible and not api._tray.icon.notices
    assert "tuantuan-notice" in native.scripts[-1]
    assert api._deliver_notice({"count": 1, "quiet": False,
                                "signal": {**detail, "kind": "due", "windows": True}})
    assert not native.visible and (native.geometry(), native.mask()) == initial
    assert "提醒到时间" in api._tray.icon.notices[0][1]
    assert "a" * 32 not in api._tray.icon.notices[0][1]
    api._tray.icon.messageClicked.emit()
    assert native.visible and "followup" in native.scripts[-1] and "a" * 32 in native.scripts[-1]
    assert api.preview_reminder() == {"ok": True, "requested": True}
    assert "试提醒" in api._tray.icon.notices[-1][1]


def test_workbench_action_uses_only_local_launcher(qt,tmp_path):
    native=qt.Native()
    calls=[]
    api=PetDesktopApi(tmp_path,workbench_opener=lambda:calls.append(1))
    api.attach(Window(native))
    api._initialize_tray()
    action=next(row for row in api._tray.menu.actions if row.label=='打开完整工作台')
    action.trigger()
    assert calls==[1]
    assert not native.scripts


def test_menu_actions_and_activation_route_to_existing_window(qt):
    native, tray, exits = make_tray(qt)
    actions = {action.label: action for action in tray.menu.actions}
    assert set(actions) == {'显示桌宠', '隐藏桌宠', '打开面板', '设置', '退出桌宠'}
    actions['显示桌宠'].trigger()
    tray.menu.aboutToShow.emit()
    assert tray.hide_action.enabled
    actions['隐藏桌宠'].trigger()
    tray.menu.aboutToShow.emit()
    assert not tray.hide_action.enabled
    tray.mark_ready()
    for label, command in [('打开面板', 'panel'), ('设置', 'settings')]:
        native.hide()
        actions[label].trigger()
        assert native.visible
        assert native.scripts[-1] == (
            "window.dispatchEvent(new CustomEvent('pet-tray-command',{detail:"
            f'"{command}"' + '}));')
    for reason in (qt.TrayIcon.ActivationReason.Trigger, qt.TrayIcon.ActivationReason.DoubleClick):
        native.hide()
        tray.icon.activated.emit(reason)
        assert native.visible
    native.hide()
    tray.icon.activated.emit(qt.TrayIcon.ActivationReason.Context)
    assert not native.visible
    actions['退出桌宠'].trigger()
    assert exits == ['exit'] and len(qt.Native.created) == 1


def test_application_shutdown_removes_tray_icon_and_prevents_reopening(qt):
    native, tray, _ = make_tray(qt)
    qt.application.aboutToQuit.emit()
    assert tray.closed and not tray.available() and not tray.icon.isVisible()
    native.calls.clear()
    tray.dispose()
    tray.show_pet()
    tray.icon.activated.emit(qt.TrayIcon.ActivationReason.Trigger)
    tray.mark_ready()
    tray.open_settings()
    assert native.calls == []
    assert tray.hide_pet() is False


def test_page_commands_are_disabled_until_page_is_loaded(qt):
    native, tray, _ = make_tray(qt)
    assert not tray.panel_action.enabled and not tray.settings_action.enabled
    tray.open_settings()
    assert native.scripts == [] and not native.visible
    tray.mark_ready()
    assert tray.panel_action.enabled and tray.settings_action.enabled
    tray.open_settings()
    assert native.visible and len(native.scripts) == 1


def test_initialization_is_idempotent_and_registers_one_close_handler(qt, tmp_path):
    api, window, _ = make_api(qt, tmp_path)
    original = api._tray
    api._initialize_tray()
    assert api._tray is original
    assert len(qt.TrayIcon.created) == 1
    assert window.events.closing.callbacks == [api._on_native_closing]
    assert api._surface['taskbar_hidden'] and api._surface['tray_registered']


@pytest.mark.parametrize('visible', [False, True])
def test_failed_tool_window_setup_restores_original_hit_region_and_cleans_icon(qt, tmp_path, visible):
    native = qt.Native()
    native.reject_tool = True
    if visible:
        native.show()
    before = (native.windowFlags(), native.geometry(), native.mask())
    window = Window(native)
    api = PetDesktopApi(tmp_path)
    api.attach(window)
    api._initialize_tray()
    assert api._tray is None
    assert not api._surface['taskbar_hidden'] and not api._surface['tray_registered']
    assert window.events.closing.callbacks == []
    assert not qt.TrayIcon.created[0].isVisible()
    assert (native.windowFlags(), native.geometry(), native.mask()) == before
    assert native.isVisible() is visible


def test_wrong_thread_is_rejected_before_creating_tray_objects(qt):
    native = qt.Native()
    native.owner_thread = -1
    with pytest.raises(QtSurfaceError):
        create_qt_tray(Window(native), types.SimpleNamespace(close_pet=lambda: None))
    assert qt.TrayIcon.created == [] and native.calls == []
