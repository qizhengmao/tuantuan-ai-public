"""Explicit, reversible, per-user login item for the desktop companion."""
from __future__ import annotations

import os
import json
import re
from pathlib import Path
import plistlib
import subprocess
import sys
import tempfile
import threading

from src.retention import safe_managed_path

VALUE = "TuantuanPublic"
RUN = r"Software\Microsoft\Windows\CurrentVersion\Run"
LABEL = "com.qizhengmao.tuantuan.public.login"
_LOCK = threading.Lock()


def windows_command(executable=None, *, frozen=None):
    path = Path(executable or sys.executable).resolve()
    packaged = getattr(sys, "frozen", False) if frozen is None else frozen
    if packaged:
        command = f'"{path}"'
    else:
        background = path.with_name("pythonw.exe")
        script = Path(__file__).resolve().parents[1] / "desktop_app.py"
        command = subprocess.list2cmdline([str(background if background.is_file() else path), str(script)])
    if len(command) > 260:
        raise ValueError("程序路径过长，请安装到较短的目录")
    return command


def _windows(value=None):
    import winreg
    command = windows_command()
    access = winreg.KEY_READ | (winreg.KEY_SET_VALUE if value is not None else 0)
    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN, 0, access) as key:
        try:
            old, kind = winreg.QueryValueEx(key, VALUE)
            if kind != winreg.REG_SZ:
                raise ValueError("存在同名登录项，未修改")
        except FileNotFoundError:
            old = ""
        if old and old != command and not (
                old.casefold().endswith(('\\工作台.exe"', '\\tuantuanai.exe"', '\\desktop_app.py"', '\\desktop_app.py'))):
            raise ValueError("存在同名登录项，未修改")
        if value is True:
            winreg.SetValueEx(key, VALUE, 0, winreg.REG_SZ, command)
        elif value is False and old:
            winreg.DeleteValue(key, VALUE)
        if value is not None:
            return _windows()
    return {"available": True, "enabled": bool(old), "current": old == command,
            "platform": "windows"}


def _mac_arguments():
    script = Path(__file__).resolve().parents[1] / "mac_app.py"
    bundle = next((p for p in script.parents if p.name.endswith(".app")), None)
    if bundle:
        if "AppTranslocation" in bundle.parts:
            raise ValueError("请先把团团 AI 拖到“应用程序”，再重新打开")
        return ["/usr/bin/open", "-g", str(bundle)]
    return [str(Path(sys.executable).resolve()), str(script)]


def _macos(value=None, *, home=None, arguments=None):
    folder = Path(home or Path.home()) / "Library/LaunchAgents"
    path = folder / (LABEL + ".plist")
    args = arguments or _mac_arguments()
    if path.is_symlink():
        raise ValueError("登录项位置异常，未修改")
    content = {}
    if path.exists():
        with path.open("rb") as source:
            content = plistlib.load(source)
        if not isinstance(content, dict) or content.get("Label") != LABEL:
            raise ValueError("存在同名登录项，未修改")
    if value is True:
        folder.mkdir(mode=0o700, parents=True, exist_ok=True)
        data = {"Label": LABEL, "ProgramArguments": args, "RunAtLoad": True, "LimitLoadToSessionType": "Aqua"}
        with tempfile.NamedTemporaryFile(dir=folder, delete=False) as handle:
            temp = Path(handle.name)
            plistlib.dump(data, handle)
        try:
            temp.replace(path)
        finally:
            temp.unlink(missing_ok=True)
    elif value is False and content:
        path.unlink()
    if value is not None:
        return _macos(home=home, arguments=args)
    return {"available": True, "enabled": bool(content.get("RunAtLoad")),
            "current": content.get("ProgramArguments") == args, "platform": "macos"}


def login_start(value=None):
    if value is not None and type(value) is not bool:
        return {"available": False, "error": "登录选项无效"}
    with _LOCK:
        try:
            if sys.platform == "win32":
                return _windows(value)
            if sys.platform == "darwin":
                return _macos(value)
        except ValueError as error:
            return {"available": False, "error": str(error)}
        except (OSError, plistlib.InvalidFileException):
            return {"available": False, "error": "无法访问登录项，请检查系统权限"}
    return {"available": False}


def _folder_setting(root, scope):
    if not isinstance(scope, str) or not re.fullmatch(r"[0-9a-f]{32}", scope):
        raise ValueError("请先打开本机历史")
    root = Path(root).resolve()
    return safe_managed_path(root, root / "data/history" / (scope + ".folder.json"))


def selected_folder(root, scope):
    try:
        selected = json.loads(_folder_setting(root, scope).read_text(encoding="utf-8"))
        folder = Path(selected)
        return folder if folder.is_absolute() else None
    except (OSError, ValueError, TypeError):
        return None


class LoginPreferences:
    def open_chat_reader(self):
        """Open the local database or text reader in a separate window."""
        from src.native_reader import open_reader
        return open_reader(self)

    def get_login_start(self):
        return login_start()

    def set_login_start(self, enabled):
        if type(enabled) is not bool:
            return {"available": False, "error": "登录选项无效"}
        return login_start(enabled)

    def _import_window(self):
        return getattr(self, "_window", None)

    def export_history(self, scope):
        """Only a native Save dialog can choose the destination."""
        import webview
        from src.history_transfer import export_history
        try:
            window = self._import_window()
            db = _folder_setting(Path.cwd(), scope).with_name(scope + ".sqlite3")
            if not window or not db.is_file():
                return {"ok": False}
            destination = window.create_file_dialog(webview.FileDialog.SAVE,
                save_filename="团团聊天记录.tuantuan", file_types=("团团历史包 (*.tuantuan)",))
            if not destination:
                return {"ok": False, "cancelled": True}
            target = Path(destination if isinstance(destination,str) else destination[0])
            if not target.suffix:
                target = target.with_suffix(".tuantuan")
                if target.exists():
                    return {"ok": False, "error": "已存在同名文件，请换一个名字"}
            return {"ok": True, "count": export_history(db, target, scope)}
        except Exception:
            return {"ok": False, "error": "导出失败，请选择可写位置并保留 .tuantuan 后缀"}

    def choose_history_folder(self, scope, remove=False):
        """Read only a native selection. Browser code cannot pass a local path."""
        try:
            dest = _folder_setting(Path.cwd(), scope)
            if not dest.with_name(scope + ".sqlite3").is_file():
                raise ValueError
            if remove is True:
                dest.unlink(missing_ok=True)
                return {"ok": True, "selected": False}
            import webview
            window = self._import_window()
            if not window:
                return {"ok": False, "error": "请从桌宠打开同步设置"}
            result = window.create_file_dialog(webview.FileDialog.FOLDER, allow_multiple=False)
            if not result:
                return {"ok": False, "cancelled": True}
            folder = Path(result[0]).resolve()
            if not folder.is_dir() or folder.parent == folder:
                raise ValueError
            temp = safe_managed_path(Path.cwd().resolve(), dest.with_suffix(".tmp"))
            temp.write_text(json.dumps(str(folder), ensure_ascii=False), encoding="utf-8")
            temp.replace(dest)
            return {"ok": True, "selected": True}
        except (OSError, ValueError, RuntimeError):
            return {"ok": False, "error": "请选择专门存放聊天导出的文件夹"}
