"""System tray for the pet's existing Qt window; no second browser/window."""
from __future__ import annotations

import json

from src.pet_surface_qt import _enum, _require_gui_thread


def _tray_icon(gui, core):
    from src.app_branding import app_icon_path
    return gui.QIcon(str(app_icon_path()))


def create_qt_tray(window, api):
    """Create on before_show; preserve transparency, geometry and hit mask."""
    from qtpy import QtCore, QtGui, QtWidgets
    native = window.native
    _require_gui_thread(QtCore, native)

    class PetTray(QtCore.QObject):
        def __init__(self):
            super().__init__(native)
            self.closed = False
            self.ready = False
            self.icon = QtWidgets.QSystemTrayIcon(self)
            icon = _tray_icon(QtGui, QtCore)
            if icon.isNull():
                raise RuntimeError('Unable to create the pet tray icon')
            self.icon.setIcon(icon)
            from src.app_branding import APP_TITLE
            self.icon.setToolTip(APP_TITLE)
            native.setWindowIcon(icon)
            self.menu = QtWidgets.QMenu(native)
            self.menu.addAction('显示桌宠', self.show_pet)
            self.hide_action = self.menu.addAction('隐藏桌宠', self.hide_pet)
            self.menu.addSeparator()
            self.panel_action = self.menu.addAction('打开面板', self.open_panel)
            if getattr(api, '_workbench_opener', None):
                self.menu.addAction('打开完整工作台', api.open_workbench)
            self.settings_action = self.menu.addAction('设置', self.open_settings)
            self.panel_action.setEnabled(False)
            self.settings_action.setEnabled(False)
            self.menu.addSeparator()
            self.menu.addAction('退出桌宠', api.close_pet)
            self.menu.aboutToShow.connect(self.update_menu)
            self.icon.setContextMenu(self.menu)
            self.icon.activated.connect(self.activated)
            self.notice_target = ""
            self.preview = False
            if hasattr(self.icon, "messageClicked"):
                self.icon.messageClicked.connect(self.open_reminder)
            QtWidgets.QApplication.instance().aboutToQuit.connect(self.dispose)
            QtWidgets.QApplication.instance().setQuitOnLastWindowClosed(False)
            # QSystemTrayIcon re-registers when Explorer/the tray becomes available.
            # Do not promote the icon or change the user's overflow preferences.
            self.icon.show()
            flags = native.windowFlags()
            geometry, region, was_visible = native.geometry(), native.mask(), native.isVisible()
            try:
                tool = _enum(QtCore.Qt, 'WindowType', 'Tool')
                mask = _enum(QtCore.Qt, 'WindowType', 'WindowType_Mask')
                native.setWindowFlags((flags & ~mask) | tool)
                native.setGeometry(geometry)
                native.setMask(region)
                if native.windowFlags() & mask != tool:
                    raise RuntimeError('Qt did not accept the tray window type')
            except Exception:
                self.dispose()
                native.setWindowFlags(flags)
                native.setGeometry(geometry)
                native.setMask(region)
                if was_visible:
                    native.show()
                raise

        def available(self):
            return not self.closed and self.icon.isVisible() and QtWidgets.QSystemTrayIcon.isSystemTrayAvailable()

        def status(self):
            _require_gui_thread(QtCore, native)
            state = {'taskbar_hidden': native.windowType() == _enum(QtCore.Qt, 'WindowType', 'Tool'),
                     'tray_registered': self.icon.isVisible(), 'tray_available': self.available()}
            try:
                import win32con
                import win32gui
                style = win32gui.GetWindowLong(int(native.winId()), win32con.GWL_EXSTYLE)
                state['win32_tool_window'] = bool(style & win32con.WS_EX_TOOLWINDOW)
                state['win32_app_window'] = bool(style & win32con.WS_EX_APPWINDOW)
            except Exception:
                pass
            return state

        def update_menu(self):
            self.hide_action.setEnabled(native.isVisible() and self.available())

        def show_pet(self):
            if self.closed:
                return
            # Show first: hidden WebEngine pages can pause requestAnimationFrame.
            if native.isMinimized():
                native.showNormal()
            else:
                native.show()
            native.raise_()
            native.activateWindow()

        def hide_pet(self):
            if not self.available():
                return False  # Keep an escape route if the system tray is absent.
            native.hide()
            return True

        def activated(self, reason):
            activation = QtWidgets.QSystemTrayIcon.ActivationReason
            if reason in (activation.Trigger, activation.DoubleClick):
                self.show_pet()

        def command(self, command):
            if self.closed or not self.ready:
                return
            self.show_pet()
            native.webview.page().runJavaScript(
                "window.dispatchEvent(new CustomEvent('pet-tray-command',{detail:"
                + json.dumps(command) + "}));")

        def open_panel(self):
            self.command('panel')

        def open_settings(self):
            self.command('settings')

        def present_notice(self, notice):
            """A passive signal must not show, activate, resize, or move the pet."""
            from src.app_branding import APP_TITLE
            from src.pet_reminders import notice_text
            _require_gui_thread(QtCore, native)
            if self.closed or not self.ready:
                return False
            if not notice.get("preview"):
                count = notice["count"]
                self.icon.setToolTip(APP_TITLE + (f" · {count} 项待跟进" if count and not notice["quiet"] else ""))
            signal = notice.get("signal")
            if not signal or not signal["windows"] or not self.available():
                return False
            tray_type = QtWidgets.QSystemTrayIcon
            if not tray_type.supportsMessages():
                return False
            self.notice_target = signal.get("key", "")
            self.preview = bool(notice.get("preview"))
            self.icon.showMessage(APP_TITLE, notice_text(signal),
                                  _enum(tray_type, "MessageIcon", "Information"), 9000)
            return True

        def open_reminder(self):
            self.command({"action": "followup", "key": self.notice_target, "preview": self.preview})

        def mark_ready(self):
            if self.closed:
                return
            self.ready = True
            self.panel_action.setEnabled(True)
            self.settings_action.setEnabled(True)

        def apply_on_top(self, enabled):
            _require_gui_thread(QtCore, native)
            top = _enum(QtCore.Qt, 'WindowType', 'WindowStaysOnTopHint')
            flags = native.windowFlags()
            if bool(flags & top) == enabled:
                return
            was_visible, geometry, region = native.isVisible(), native.geometry(), native.mask()
            native.setWindowFlags(flags | top if enabled else flags & ~top)
            native.setGeometry(geometry)
            native.setMask(region)
            if was_visible:
                native.show()

        def dispose(self):
            self.closed = True
            self.icon.hide()

    return PetTray()
