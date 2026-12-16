"""Native shell for our own desktop pet. No WeChat window or send automation."""
from __future__ import annotations

import math
import json
import threading
from pathlib import Path

from src.pet_settings import PetSettingsStore
from src.login_start import LoginPreferences


COLLAPSED = (136, 156)
MENU = (224, 440)
EXPANDED = (430, 640)
SURFACE_SIZE = EXPANDED
MODE_SIZES = {"collapsed": COLLAPSED, "menu": MENU, "panel": EXPANDED}


def pet_region(mode, scale=1.0):
    """Keep the Qt canvas fixed, growing just the hit/paint mask for larger art."""
    width, height = MODE_SIZES[mode]
    extra = max(0, scale - 1)
    if mode != "panel":
        height += math.ceil(round(104 * extra, 6))
        if mode == "collapsed":
            width += 2 * math.ceil(round(34 * extra, 6))
    return width, height


class PetDesktopApi(LoginPreferences):
    def __init__(self, root: str | Path, *, clipboard_writer=None, workbench_opener=None):
        self._store = PetSettingsStore(root)
        self._window = None
        self._expanded = False
        self._mode = "collapsed"
        self._placed = False
        self._surface = {"mode": "qt_alpha", "applied": False}
        self._gui_dispatcher = None
        self._lock = threading.RLock()
        self._clipboard_writer = clipboard_writer
        self._workbench_opener = workbench_opener
        self._tray = None
        self._quitting = False
        self._reminders = None
        self._appearance = None
        self._art_scale = self._store.load()["scale"]

    def attach(self, window):
        self._window = window

    def _initialize_surface(self):
        """Configure Qt's real alpha surface on the GUI thread before showing."""
        try:
            from src.pet_surface_qt import initialize_qt_surface
            self._gui_dispatcher = initialize_qt_surface(self._window)
            self._surface = {"mode": "qt_alpha", "applied": True}
            self._prepare_qt_canvas()
        except Exception as error:
            self._surface = {"mode": "qt_alpha", "applied": False,
                             "error": type(error).__name__}
        return dict(self._surface)

    def _coordinate_scale(self):
        if self._uses_qt_geometry():
            # QWidget and QScreen geometry already share Qt's DIP coordinates.
            return 1.0
        # pywebview's WinForms move/get_position APIs use logical pixels, but
        # its Screen.Bounds/WorkingArea are physical in our DPI-aware process.
        # Use the window's actual conversion, never Screen.scale (often 1.0).
        try:
            scale = float(getattr(getattr(self._window, "native", None), "_scale", 1.0))
            return scale if math.isfinite(scale) and 0.5 <= scale <= 8 else 1.0
        except (TypeError, ValueError):
            return 1.0

    def _initialize_tray(self):
        if self._tray is not None:
            return
        try:
            from src.pet_tray_qt import create_qt_tray
            self._tray = create_qt_tray(self._window, self)
            self._window.events.closing += self._on_native_closing
            self._surface.update(taskbar_hidden=True, tray_registered=True)
        except Exception as error:
            self._surface.update(taskbar_hidden=False, tray_registered=False,
                                 tray_error=type(error).__name__)

    def _on_native_closing(self):
        if self._quitting or self._tray is None:
            return True
        # pywebview's closing event is synchronous on the GUI thread.
        # Returning False cancels destruction, retaining the renderer/server.
        return not self._tray.hide_pet()

    def _mark_tray_ready(self):
        if self._tray and self._gui_dispatcher:
            self._gui_dispatcher.call(self._tray.mark_ready)

    def _show_existing(self):
        if self._quitting:
            return
        if self._tray and self._gui_dispatcher:
            self._gui_dispatcher.call(self._tray.show_pet)
        elif self._window:
            self._window.show()

    def open_workbench(self):
        if not self._workbench_opener or self._quitting:
            return {"ok": False, "message": "请通过完整工作台快捷方式打开"}
        try:
            return {"ok": True, "message": self._workbench_opener()}
        except (OSError, RuntimeError):
            return {"ok": False, "message": "无法打开窗口，请使用完整工作台快捷方式"}

    def _start_reminders(self, url):
        from src.pet_reminders import ReminderWorker
        with self._lock:
            if not self._gui_dispatcher or self._reminders or self._quitting:
                return
            try:
                self._reminders = ReminderWorker(url, self._deliver_notice)
            except ValueError:
                return
            self._reminders.start()

    def _stop_reminders(self):
        if self._reminders:
            self._reminders.close()
            self._reminders = None

    def _deliver_notice(self, notice):
        def show():
            if self._quitting or not self._window:
                return False
            self._window.native.webview.page().runJavaScript(
                "window.dispatchEvent(new CustomEvent('tuantuan-notice',{detail:"
                + json.dumps(notice) + "}));")
            try:
                return bool(self._tray and self._tray.present_notice(notice))
            except (AttributeError, RuntimeError, TypeError, OSError):
                # A failed OS notification must not replay a sign already shown.
                return False
        return self._gui_dispatcher.call(show)

    def preview_reminder(self):
        """Explicit, synthetic preview only. Never read messages to create one."""
        if not self._gui_dispatcher:
            return {"ok": False, "message": "请在桌宠里试提醒"}
        mode = self._store.load().get("reminder_mode", "important")
        result = self._deliver_notice({"preview": True, "count": 1, "quiet": False,
            "signal": {"kind": "important", "key": "", "count": 1, "preview": True,
                       "windows": mode in ("important", "all")}})
        return {"ok": True, "requested": bool(result)}

    def _uses_qt_geometry(self):
        native = getattr(self._window, "native", None)
        return all(callable(getattr(native, method, None))
                   for method in ("geometry", "setGeometry", "setFixedSize"))

    def _window_rect(self):
        if self._uses_qt_geometry():
            from src.pet_surface_qt import qt_window_rect
            return qt_window_rect(self._window)
        window = self._window
        return window.x, window.y, window.width, window.height

    def _set_qt_rect(self, rectangle):
        from src.pet_surface_qt import set_qt_window_rect
        set_qt_window_rect(self._window, tuple(int(value) for value in rectangle))

    def _qt_active_rectangle(self, mode=None):
        width, height = pet_region(mode or self._mode, self._art_scale)
        return SURFACE_SIZE[0] - width, SURFACE_SIZE[1] - height, width, height

    def _set_qt_mode_mask(self, mode):
        from src.pet_surface_qt import set_qt_window_mask
        active_x, active_y, width, height = self._qt_active_rectangle(mode)
        set_qt_window_mask(self._window, (active_x, active_y, width, height))
        self._surface.update({"canvas_width": SURFACE_SIZE[0], "canvas_height": SURFACE_SIZE[1],
            "active_x": active_x, "active_y": active_y,
            "active_width": width, "active_height": height})

    def _prepare_qt_canvas(self):
        x, y, width, height = self._window_rect()
        if (width, height) != SURFACE_SIZE:
            self._set_qt_rect((x, y, *SURFACE_SIZE))
        self._set_qt_mode_mask(self._mode)

    @staticmethod
    def _clamp_rect(rectangle, area):
        x, y, width, height = rectangle
        x = max(math.ceil(area[0]), min(x, math.floor(area[2] - width)))
        y = max(math.ceil(area[1]), min(y, math.floor(area[3] - height)))
        return x, y, width, height

    def _work_areas(self):
        import webview
        scale = self._coordinate_scale()
        areas = []
        for screen in webview.screens:
            frame = getattr(screen, "frame", None)
            # Qt exposes a QScreen and already uses device-independent pixels.
            # Its availableGeometry excludes the taskbar, unlike geometry().
            if callable(getattr(frame, "availableGeometry", None)):
                area = frame.availableGeometry()
                x, y, width, height = area.x(), area.y(), area.width(), area.height()
                if width > 0 and height > 0:
                    areas.append(((x, y, x + width, y + height), screen.x == 0 and screen.y == 0))
                continue
            try:
                x, y, width, height = (float(getattr(frame, key)) for key in ("X", "Y", "Width", "Height"))
                if width <= 0 or height <= 0:
                    raise ValueError("Empty working area")
            except (AttributeError, TypeError, ValueError):
                x, y, width, height = screen.x, screen.y, screen.width, screen.height
            if width > 0 and height > 0:
                areas.append(((x / scale, y / scale, (x + width) / scale, (y + height) / scale),
                              screen.x == 0 and screen.y == 0))
        return areas

    @staticmethod
    def _nearest_area(areas, point):
        cx, cy = point
        return min((area for area, _ in areas), key=lambda r:
            max(r[0] - cx, 0, cx - r[2]) ** 2 + max(r[1] - cy, 0, cy - r[3]) ** 2)

    def place_initial(self):
        """Place after the real HWND/DPI exists; startup starts safely centered."""
        if self._gui_dispatcher and not self._gui_dispatcher.is_gui_thread():
            return self._gui_dispatcher.call(self.place_initial)
        with self._lock:
            if not self._window:
                return {"ok": False}
            if self._placed:
                return {"ok": True}
            areas = self._work_areas()
            if not areas:
                return {"ok": False}
            area = next((area for area, primary in areas if primary), areas[0][0])
            if self._uses_qt_geometry():
                self._prepare_qt_canvas()
                active_x, active_y, width, height = self._qt_active_rectangle()
                active = self._clamp_rect((math.floor(area[2] - width - 32),
                    math.floor(area[3] - height - 32), width, height), area)
                self._set_qt_rect((active[0] - active_x, active[1] - active_y, *SURFACE_SIZE))
                self._placed = True
                self._save_window_diagnostics()
                return {"ok": True}
            # WinForms changes its border style during construction, which can
            # change the final client size. Reapply our dimensions after load.
            from webview.window import FixPoint
            self._window.resize(*MODE_SIZES[self._mode], fix_point=FixPoint.NORTH | FixPoint.WEST)
            x = max(math.ceil(area[0]), math.floor(area[2] - self._window.width - 32))
            y = max(math.ceil(area[1]), math.floor(area[3] - self._window.height - 32))
            self._window.move(x, y)
            self._keep_visible()
            self._placed = True
            self._save_window_diagnostics()
            return {"ok": True}

    def _save_window_diagnostics(self):
        # Window geometry only: no screen contents, chats or account data.
        try:
            window = self._window
            if self._tray:
                self._surface.update(self._tray.status())
            output = self._store.root / "output/pet-window-state.json"
            output.parent.mkdir(parents=True, exist_ok=True)
            output.write_text(json.dumps({"coordinate_scale": self._coordinate_scale(),
                "logical_rect": list(self._window_rect()),
                "work_areas": [area for area, _ in self._work_areas()],
                "expanded": self._expanded, "mode": self._mode,
                "surface": self._surface}), encoding="utf-8")
        except (OSError, TypeError, ValueError):
            pass

    def _apply_appearance(self, result):
        settings = result["settings"]
        top, scale = settings["always_on_top"], settings["scale"]
        if not self._window or self._appearance == (top, scale):
            return

        def apply():
            if self._tray:
                self._tray.apply_on_top(top)
            elif not self._uses_qt_geometry():
                self._window.on_top = top
            if self._art_scale != scale:
                self._art_scale = scale
                if self._uses_qt_geometry() and self._mode != "panel":
                    self._set_qt_mode_mask(self._mode)
                    self._save_window_diagnostics()
            self._appearance = (top, scale)

        if self._gui_dispatcher:
            self._gui_dispatcher.call(apply)
        else:
            apply()

    def get_pet_settings(self):
        result = self._store.public()
        self._apply_appearance(result)
        return {**result, "surface": dict(self._surface)}

    def save_pet_settings(self, settings):
        try:
            result = self._store.save(settings)
            self._apply_appearance(result)
            return result
        except (ValueError, OSError) as error:
            return {"ok": False, "message": str(error)}

    def import_pet_skin(self):
        if not self._window:
            return {"ok": False, "message": "桌宠窗口尚未就绪"}
        import webview
        try:
            paths = self._window.create_file_dialog(webview.FileDialog.OPEN, allow_multiple=False,
                file_types=("桌宠图片 (*.png;*.gif;*.webp)",))
            return self._store.import_skin(paths[0]) if paths else {"ok": False, "cancelled": True}
        except (OSError, ValueError) as error:
            return {"ok": False, "message": str(error)}

    def set_pet_expanded(self, expanded):
        if not isinstance(expanded, bool):
            return {"ok": False, "message": "无效的窗口状态"}
        result = self.set_pet_mode("panel" if expanded else "collapsed")
        if not result["ok"]:
            return result
        return {"ok": True, "expanded": result["expanded"]}

    def set_pet_mode(self, mode):
        if not isinstance(mode, str) or mode not in MODE_SIZES:
            return {"ok": False, "message": "无效的窗口状态"}
        if self._gui_dispatcher and not self._gui_dispatcher.is_gui_thread():
            return self._gui_dispatcher.call(lambda: self.set_pet_mode(mode))
        with self._lock:
            if not self._window:
                return {"ok": False, "message": "桌宠窗口尚未就绪"}
            if not self._placed:
                self.place_initial()
            if self._uses_qt_geometry():
                if self._mode != mode:
                    self._set_qt_mode_mask(mode)
                    self._mode = mode
                    self._expanded = mode != "collapsed"
                    self._save_window_diagnostics()
                return {"ok": True, "mode": mode, "expanded": self._expanded,
                        "surface": dict(self._surface)}
            if self._mode != mode:
                from webview.window import FixPoint
                width, height = MODE_SIZES[mode]
                scale = self._coordinate_scale()
                # Keep a physical anchor: resizing across monitors can change
                # the DPI and therefore the meaning of logical coordinates.
                point = (self._window.x + self._window.width - 1,
                         self._window.y + self._window.height - 1)
                anchor = (point[0] * scale, point[1] * scale)
                areas = self._work_areas()
                if areas:
                    area = self._nearest_area(areas, point)
                    width = max(100, min(width, math.floor(area[2] - area[0] - 16)))
                    height = max(120, min(height, math.floor(area[3] - area[1] - 16)))
                self._window.resize(width, height, fix_point=FixPoint.SOUTH | FixPoint.EAST)
                self._mode = mode
                self._expanded = mode != "collapsed"
                self._keep_visible(anchor=anchor)
                self._save_window_diagnostics()
            return {"ok": True, "mode": self._mode, "expanded": self._expanded}

    def _keep_visible(self, *, anchor=None):
        window = self._window
        areas = self._work_areas()
        if not window or not areas:
            return
        scale = self._coordinate_scale()
        point = (anchor[0] / scale, anchor[1] / scale) if anchor else (window.x + window.width / 2, window.y + window.height / 2)
        area = self._nearest_area(areas, point)
        x = max(math.ceil(area[0]), min(window.x, math.floor(area[2] - window.width)))
        y = max(math.ceil(area[1]), min(window.y, math.floor(area[3] - window.height)))
        if (x, y) != (window.x, window.y):
            window.move(int(x), int(y))

    def move_pet(self, dx, dy):
        if any(isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v) or abs(v) > 5000 for v in (dx, dy)):
            return {"ok": False, "message": "无效的拖动距离"}
        if self._gui_dispatcher and not self._gui_dispatcher.is_gui_thread():
            return self._gui_dispatcher.call(lambda: self.move_pet(dx, dy))
        with self._lock:
            if self._window:
                if self._uses_qt_geometry():
                    x, y, width, height = self._window_rect()
                    active_x, active_y, active_width, active_height = self._qt_active_rectangle()
                    rectangle = (int(x + active_x + dx), int(y + active_y + dy),
                                 active_width, active_height)
                    areas = self._work_areas()
                    if areas:
                        point = (rectangle[0] + active_width / 2, rectangle[1] + active_height / 2)
                        rectangle = self._clamp_rect(rectangle, self._nearest_area(areas, point))
                    self._set_qt_rect((rectangle[0] - active_x, rectangle[1] - active_y,
                                       width, height))
                    return {"ok": True}
                self._window.move(int(self._window.x + dx), int(self._window.y + dy))
                self._keep_visible()
                return {"ok": True}
        return {"ok": False}

    def copy_text(self, text):
        if not isinstance(text, str) or not text.strip() or len(text) > 20_000 or "\0" in text:
            return {"ok": False, "message": "复制内容为空或过长"}
        if not self._clipboard_writer:
            return {"ok": False, "message": "剪贴板暂不可用"}
        try:
            self._clipboard_writer(text)
            return {"ok": True, "message": "已复制，前往微信粘贴发送"}
        except Exception:
            return {"ok": False, "message": "剪贴板正被使用，请重试"}

    def close_pet(self):
        if self._gui_dispatcher and not self._gui_dispatcher.is_gui_thread():
            return self._gui_dispatcher.call(self.close_pet)
        self._quitting = True
        self._stop_reminders()
        if self._tray:
            self._tray.dispose()
        if self._window:
            self._window.destroy()
        return {"ok": True}

    def report_pet_diagnostics(self, report):
        """Accept one small performance sample; never store page/user content."""
        if not isinstance(report, dict) or report.get("version") != 1:
            return {"ok": False}
        def number(value):
            return value if not isinstance(value, bool) and isinstance(value, (int, float)) and math.isfinite(value) and 0 <= value <= 2**53 else None
        def snapshot(value):
            if not isinstance(value, dict):
                return {}
            result = {key: number(value.get(key)) for key in ("nodes", "images", "animations", "running")}
            result["idle_hz"] = 20 if value.get("idle_hz") == 20 else 0
            for key in ("reduced_motion", "visible"):
                result[key] = value.get(key) if isinstance(value.get(key), bool) else None
            result["mode"] = value.get("mode") if isinstance(value.get("mode"), str) and value.get("mode") in MODE_SIZES else "unknown"
            viewport = value.get("viewport")
            result["viewport"] = [number(item) for item in viewport] if isinstance(viewport, list) and len(viewport) == 3 else None
            heap = value.get("heap")
            result["heap"] = {key: number(heap.get(key)) for key in ("used", "total", "limit")} if isinstance(heap, dict) else None
            allowed_animations = {"none", "float", "blink", "pet-idle", "pet-blink", "pet-breathe", "pet-cat-idle",
                                  "pet-orb-idle", "tt-bob", "tt-blink", "tt-nod", "tt-thinking", "tt-pat",
                                  "tt-stretch-face", "tt-land", "tt-welcome", "tt-peek"}
            for key in ("robot_animation", "eyes_animation"):
                result[key] = value.get(key) if isinstance(value.get(key), str) and value.get(key) in allowed_animations else "unknown"
            return result
        result = {key: number(report.get(key)) for key in ("frames", "elapsed_ms", "median_ms", "p95_ms", "max_ms", "over_33ms", "over_50ms")}
        result.update(version=1, reason=report.get("reason") if report.get("reason") in ("complete", "timeout") else "unknown",
                      before=snapshot(report.get("before")), after=snapshot(report.get("after")))
        try:
            output = self._store.root / "output/pet-runtime-performance.json"
            output.parent.mkdir(parents=True, exist_ok=True)
            output.write_text(json.dumps(result), encoding="utf-8")
            return {"ok": True}
        except OSError:
            return {"ok": False}
