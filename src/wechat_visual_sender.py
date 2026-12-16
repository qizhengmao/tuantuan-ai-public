"""Local OCR fallback with user-calibrated input and a verified current chat.

No coordinates are guessed for typing or sending. The user calibrates the input
point with F8, and each send button rectangle comes from the current screenshot.
This module performs native actions only when called by an explicit desktop UI
operation. Tests inject a fake backend and never interact with real WeChat.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass
from pathlib import Path
import hashlib
import base64
import io
import json
import math
import os
import tempfile
import time
from typing import Any

from src.wechat_sender import SendTarget, comparable_text, comparable_title


@dataclass(frozen=True)
class InputCalibration:
    window_id: tuple
    width: int
    height: int
    dpi: int
    x: int
    y: int


def parse_input_calibration(value: Any) -> InputCalibration:
    if not isinstance(value, dict) or value.get("version") != 1:
        raise ValueError("输入框校准格式无效")
    identity = value.get("window_id")
    if (not isinstance(identity, (list, tuple)) or len(identity) != 4
            or any(type(identity[index]) is not int or identity[index] <= 0 for index in [0, 1])
            or type(identity[2]) not in {int, float} or not math.isfinite(identity[2]) or identity[2] <= 0
            or not isinstance(identity[3], str) or not identity[3] or len(identity[3]) > 160):
        raise ValueError("输入框校准缺少有效的微信进程身份")
    if any(type(value.get(key)) is not int for key in ["width", "height", "dpi", "x", "y"]):
        raise ValueError("输入框校准坐标类型无效")
    width, height, dpi, x, y = (value[key] for key in ["width", "height", "dpi", "x", "y"])
    if not (700 <= width <= 32768 and 500 <= height <= 32768 and 72 <= dpi <= 768
            and width * .30 < x < width - 30 and height * .50 < y < height - 65):
        raise ValueError("输入框校准位置不在有效输入区域")
    return InputCalibration(tuple(identity), width, height, dpi, x, y)


def load_input_calibration(path: Path) -> InputCalibration | None:
    try:
        if path.stat().st_size > 4096:
            return None
        return parse_input_calibration(json.loads(path.read_text(encoding="utf-8")))
    except (OSError, ValueError, TypeError):
        return None


def save_input_calibration(path: Path, calibration: InputCalibration) -> None:
    value = {"version": 1, **asdict(calibration)}
    parse_input_calibration(value)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(f".{os.getpid()}.tmp")
    temporary.write_text(json.dumps(value, ensure_ascii=False), encoding="utf-8")
    os.replace(temporary, path)


class ClipboardTransaction:
    """Preserve every safely copyable format, or refuse before clearing anything.

    GDI handles (bitmap/palette/metafile) are not byte snapshots and cannot be
    restored after EmptyClipboard. Unsupported formats therefore fail closed.
    A concurrently changed clipboard is always left with its new owner's data.
    """
    def __init__(self, api: Any, unicode_format: int, accepted_owner: Any):
        self.api, self.unicode_format, self.accepted_owner = api, unicode_format, accepted_owner
        self.original = []
        self.owned_sequence = None
        api.OpenClipboard()
        try:
            current = 0
            while True:
                current = api.EnumClipboardFormats(current)
                if not current:
                    break
                value = api.GetClipboardData(current)
                if not isinstance(value, (str, bytes)):
                    raise ValueError("剪贴板包含无法安全保存的图片或文件对象，请先保存剪贴板内容再使用视觉输入")
                self.original.append((current, value))
            self.sequence = api.GetClipboardSequenceNumber()
        finally:
            api.CloseClipboard()

    def set_text(self, value: str) -> None:
        api = self.api
        changed = False
        api.OpenClipboard()
        try:
            if api.GetClipboardSequenceNumber() != self.sequence:
                raise ValueError("剪贴板被其他操作修改，已停止输入")
            api.EmptyClipboard()
            self.owned_sequence = api.GetClipboardSequenceNumber()
            api.SetClipboardData(self.unicode_format, value)
            self.sequence = self.owned_sequence = api.GetClipboardSequenceNumber()
            changed = True
        finally:
            api.CloseClipboard()
            # Windows may publish synthesized text formats only when the
            # clipboard closes, which advances its sequence after SetData.
            if changed:
                self.sequence = self.owned_sequence = api.GetClipboardSequenceNumber()

    def copied_text(self) -> str:
        api = self.api
        api.OpenClipboard()
        try:
            sequence = api.GetClipboardSequenceNumber()
            if sequence != self.sequence:
                try:
                    owner = api.GetClipboardOwner()
                except Exception:
                    owner = 0
                if not self.accepted_owner(owner):
                    raise ValueError("无法确认草稿剪贴板的复制来源，已停止操作")
            value = api.GetClipboardData(self.unicode_format)
            if not isinstance(value, str):
                raise ValueError("草稿未返回可核验的文字")
            self.sequence = self.owned_sequence = sequence
            return value
        finally:
            api.CloseClipboard()

    def restore(self) -> None:
        if self.owned_sequence is None:
            return
        api = self.api
        api.OpenClipboard()
        try:
            if api.GetClipboardSequenceNumber() != self.owned_sequence:
                return
            api.EmptyClipboard()
            for format_id, value in self.original:
                api.SetClipboardData(format_id, value)
        finally:
            api.CloseClipboard()


def verify_ocr_observation(observation: dict[str, Any], target: SendTarget, *, require_send: bool = True) -> tuple[int, int] | None:
    if observation.get("status") != "ready":
        raise ValueError("无法读取当前微信标题，未写入或发送")
    titles = observation.get("titles") or []
    if len(titles) != 1 or comparable_title(str(titles[0])) != comparable_title(target.display_name):
        raise ValueError("当前微信标题与所选会话不一致或识别不唯一，请在微信打开对应聊天")
    buttons = observation.get("send_buttons") or []
    if not require_send:
        return None
    if len(buttons) != 1:
        raise ValueError("无法唯一识别微信发送按钮，未使用固定位置替代")
    button = buttons[0]
    if button.get("width", 0) <= 0 or button.get("height", 0) <= 0:
        raise ValueError("微信发送按钮位置无效")
    return round(button["x"] + button["width"] / 2), round(button["y"] + button["height"] / 2)


class VisualTextAdapter:
    def __init__(self, backend: Any, calibration: InputCalibration):
        self.backend, self.calibration = backend, calibration

    def close(self) -> None:
        pass

    def capabilities(self) -> dict[str, Any]:
        self._verify_geometry()
        return {"desktop_bridge": True, "supports_draft": True, "supports_send": True,
                "requires_current_chat": True, "mode": "verified_visual",
                "message": "已记录输入框位置；每次操作仍需核验当前微信标题，窗口尺寸变化后须重新校准"}

    def _verify_geometry(self) -> dict[str, Any]:
        geometry = self.backend.geometry()
        calibration = self.calibration
        if (tuple(geometry["window_id"]) != calibration.window_id
                or geometry["width"] != calibration.width or geometry["height"] != calibration.height
                or geometry["dpi"] != calibration.dpi):
            raise ValueError("微信窗口、大小或缩放已变化，请重新校准输入框")
        return geometry

    def inspect(self, target: SendTarget) -> dict[str, Any]:
        self.backend.focus()
        self._verify_geometry()
        observation = self.backend.observe(target)
        send_point = verify_ocr_observation(observation, target, require_send=False)
        self.backend.assert_observation(observation["token"])
        return {"target": target, "send_point": send_point, "token": observation["token"]}

    def verify_target(self, witness: dict[str, Any], target: SendTarget) -> None:
        self._verify_geometry()
        self.backend.require_foreground()
        if getattr(self, "_preview_guard", None):
            self._preview_guard()
        if witness.get("token") is not None and witness.get("target") == target:
            self.backend.assert_observation(witness["token"])
            return
        observation = self.backend.observe(target)
        verify_ocr_observation(observation, target, require_send=False)
        self.backend.assert_observation(observation["token"])
        witness["token"] = observation["token"]

    def read_draft(self, witness: dict[str, Any]) -> str:
        self.verify_target(witness, witness["target"])
        return self.backend.read_input((self.calibration.x, self.calibration.y), witness["token"])

    def write_draft(self, witness: dict[str, Any], target: SendTarget, text: str) -> None:
        self.verify_target(witness, target)
        self.backend.write_input((self.calibration.x, self.calibration.y), text, witness["token"])
        witness["expected_text"] = text

    def submit(self, witness: dict[str, Any], target: SendTarget) -> None:
        self.verify_target(witness, target)
        current = self.backend.read_input((self.calibration.x, self.calibration.y), witness["token"])
        if comparable_text(current) != comparable_text(witness.get("expected_text", "")):
            raise ValueError("发送前草稿已变化，未点击发送")
        # An empty editor may render a grey, unreadable disabled button. The
        # button is required only now, after text exists, using a fresh OCR box.
        observation = self.backend.observe(target)
        witness["send_point"] = verify_ocr_observation(observation, target)
        self.backend.assert_observation(observation["token"])
        self.backend.assert_observation(witness["token"])
        if getattr(self, "_preview_guard", None):
            self._preview_guard()
        self.backend.click(witness["send_point"], witness["token"])


class WindowsVisualBackend:
    def __init__(self, hwnd: int, root: Path):
        import win32gui
        self.hwnd, self.root = hwnd, Path(root)
        if not win32gui.IsWindow(hwnd):
            raise ValueError("微信窗口不可用")

    def geometry(self) -> dict[str, Any]:
        import ctypes
        import psutil
        import win32gui
        import win32process
        if not win32gui.IsWindow(self.hwnd):
            raise ValueError("微信窗口已关闭")
        _, pid = win32process.GetWindowThreadProcessId(self.hwnd)
        process = psutil.Process(pid)
        if process.name().lower() not in {"wechat.exe", "weixin.exe"}:
            raise ValueError("窗口不再属于微信")
        left, top, right, bottom = win32gui.GetWindowRect(self.hwnd)
        return {"window_id": (self.hwnd, pid, process.create_time(), win32gui.GetClassName(self.hwnd)),
                "width": right - left, "height": bottom - top,
                "dpi": int(ctypes.windll.user32.GetDpiForWindow(self.hwnd)) or 96,
                "left": left, "top": top}

    def focus(self) -> None:
        import win32con
        import win32gui
        from src.windows_focus import activate_window
        if win32gui.IsIconic(self.hwnd):
            win32gui.ShowWindow(self.hwnd, win32con.SW_RESTORE)
        activate_window(self.hwnd)
        time.sleep(0.15)
        self.require_foreground()

    def require_foreground(self) -> None:
        import win32gui
        if win32gui.GetAncestor(win32gui.GetForegroundWindow(), 2) != win32gui.GetAncestor(self.hwnd, 2):
            raise ValueError("微信没有保持前台，已停止操作")

    def observe(self, target: SendTarget) -> dict[str, Any]:
        from PIL import Image, ImageGrab, ImageOps
        from src.multimodal import recognize_image_local
        self.require_foreground()
        geometry = self.geometry()
        width, height = geometry["width"], geometry["height"]
        if width < 700 or height < 500:
            raise ValueError("微信窗口过小，无法可靠核验标题和发送区域")
        # Only title and compose/footer regions are OCR'd. Message bodies are omitted.
        header_height = min(round(90 * geometry["dpi"] / 96), round(height * .13))
        footer_height = min(round(110 * geometry["dpi"] / 96), round(height * .18))
        left, top = geometry["left"], geometry["top"]
        screenshot = ImageGrab.grab(bbox=(left, top, left + width, top + height), all_screens=True)
        token = self._image_token(screenshot, geometry)
        crop_left = round(width * .30)
        crop_width = width - crop_left
        image = Image.new("RGB", (crop_width, header_height + footer_height), "white")
        image.paste(screenshot.crop((crop_left, 0, width, header_height)), (0, 0))
        image.paste(screenshot.crop((crop_left, height - footer_height, width, height)), (0, header_height))
        # High-DPI title glyphs are often split into radicals at native size.
        # Upscaling preserves the actual glyphs, and all boxes are mapped back.
        scale = min(2.0, 2500 / crop_width)
        button_left = max(0, round(width * .72) - crop_left)
        footer = image.crop((button_left, header_height, crop_width, header_height + footer_height))
        image.paste(ImageOps.autocontrast(footer.convert("L")).convert("RGB"), (button_left, header_height))
        image = image.resize((round(crop_width * scale), round(image.height * scale)), Image.Resampling.LANCZOS)
        with tempfile.TemporaryDirectory(prefix="wechat-verify-") as temporary:
            source = Path(temporary) / "controls.png"
            image.save(source)
            result = recognize_image_local(source, root=self.root, language="zh-Hans-CN")
        self.assert_observation(token)
        if result.get("status") != "ready":
            return {"status": "error"}
        title_candidates, sends = [], []
        for line in result.get("lines") or []:
            text = str(line.get("text") or "").strip()
            x, y = float(line.get("x", 0)) / scale + crop_left, float(line.get("y", 0)) / scale
            # Header must be within the chat column and match the complete name.
            if y < header_height and x >= width * .30 and comparable_title(text) == comparable_title(target.display_name):
                title_candidates.append(text)
            if y >= header_height:
                words = line.get("words") or [line]
                index = 0
                while index < len(words):
                    match = None
                    for size in range(min(4, len(words) - index), 0, -1):
                        group = words[index:index + size]
                        label = "".join(str(word.get("text") or "").strip() for word in group)
                        if label in {"发送", "发送(S)", "发送（S）", "Send", "Send(S)"}:
                            match = group
                            break
                    index += len(match) if match else 1
                    if not match:
                        continue
                    original_x = min(float(word["x"]) for word in match) / scale + crop_left
                    original_y = min(float(word["y"]) for word in match) / scale - header_height + height - footer_height
                    if original_x < width * .55:
                        continue
                    # A draft may itself contain "发送". Only accept the bottom
                    # action row, never the text area above it.
                    if original_y < height - round(65 * geometry["dpi"] / 96):
                        continue
                    right = max(float(word["x"]) + float(word["width"]) for word in match) / scale + crop_left
                    bottom = max(float(word["y"]) + float(word["height"]) for word in match) / scale - header_height + height - footer_height
                    sends.append({"x": original_x, "y": original_y, "width": right - original_x, "height": bottom - original_y})
        return {"status": "ready", "titles": title_candidates, "send_buttons": sends, "token": token}

    @staticmethod
    def _image_token(image: Any, geometry: dict[str, Any]) -> tuple:
        width, height = geometry["width"], geometry["height"]
        # Exclude the conversation list, message bodies, caret, and send-button
        # hover. Any title/header change invalidates the expensive OCR result.
        header = image.crop((round(width * .30), 0, width, min(round(90 * geometry["dpi"] / 96), round(height * .13))))
        return (tuple(geometry["window_id"]), width, height, geometry["dpi"],
                geometry["left"], geometry["top"], hashlib.sha256(header.tobytes()).digest())

    def assert_observation(self, token: tuple) -> None:
        from PIL import ImageGrab
        self.require_foreground()
        geometry = self.geometry()
        left, top = geometry["left"], geometry["top"]
        image = ImageGrab.grab(bbox=(left, top, left + geometry["width"], top + geometry["height"]), all_screens=True)
        if self._image_token(image, geometry) != token:
            raise ValueError("微信标题或窗口在核验后发生变化，已停止操作")
        self.require_foreground()

    def preview(self) -> tuple[str, tuple]:
        """Local-only recipient preview; never persist the screenshot to disk."""
        from PIL import ImageGrab
        self.require_foreground()
        geometry = self.geometry()
        left, top = geometry["left"], geometry["top"]
        screenshot = ImageGrab.grab(bbox=(left, top, left + geometry["width"], top + geometry["height"]), all_screens=True)
        token = self._image_token(screenshot, geometry)
        self.assert_observation(token)
        stream = io.BytesIO()
        screenshot.save(stream, format="PNG")
        return "data:image/png;base64," + base64.b64encode(stream.getvalue()).decode("ascii"), token

    def click(self, relative: tuple[int, int], token: tuple) -> None:
        import win32api
        import win32con
        self.require_foreground()
        geometry = self.geometry()
        win32api.SetCursorPos((geometry["left"] + relative[0], geometry["top"] + relative[1]))
        self.assert_observation(token)
        win32api.mouse_event(win32con.MOUSEEVENTF_LEFTDOWN, 0, 0, 0, 0)
        win32api.mouse_event(win32con.MOUSEEVENTF_LEFTUP, 0, 0, 0, 0)
        time.sleep(.08)

    def _clipboard_transaction(self) -> ClipboardTransaction:
        import win32clipboard
        import win32con
        import win32process
        _, pid = win32process.GetWindowThreadProcessId(self.hwnd)
        def accepted_owner(hwnd: int) -> bool:
            return bool(hwnd) and win32process.GetWindowThreadProcessId(hwnd)[1] == pid
        return ClipboardTransaction(win32clipboard, win32con.CF_UNICODETEXT, accepted_owner)

    def _chord(self, key: str, token: tuple) -> None:
        import win32api
        import win32con
        self.assert_observation(token)
        try:
            win32api.keybd_event(win32con.VK_CONTROL, 0, 0, 0)
            win32api.keybd_event(ord(key), 0, 0, 0)
        finally:
            win32api.keybd_event(ord(key), 0, win32con.KEYEVENTF_KEYUP, 0)
            win32api.keybd_event(win32con.VK_CONTROL, 0, win32con.KEYEVENTF_KEYUP, 0)
        time.sleep(.08)

    def read_input(self, relative: tuple[int, int], token: tuple) -> str:
        transaction = self._clipboard_transaction()
        try:
            self.click(relative, token)
            transaction.set_text("")
            self._chord("A", token)
            self._chord("C", token)
            value = transaction.copied_text()
            self.assert_observation(token)
            return value
        finally:
            transaction.restore()

    def write_input(self, relative: tuple[int, int], text: str, token: tuple) -> None:
        transaction = self._clipboard_transaction()
        try:
            self.click(relative, token)
            self._chord("A", token)
            transaction.set_text(text)
            self._chord("V", token)
            self.assert_observation(token)
        finally:
            transaction.restore()


def calibrate_input(backend: WindowsVisualBackend, target: SendTarget, timeout: float = 40) -> InputCalibration:
    import win32api
    import win32con
    deadline = time.monotonic() + timeout
    released = not bool(win32api.GetAsyncKeyState(win32con.VK_F8) & 0x8000)
    while time.monotonic() < deadline:
        # A quick physical/automated tap can finish between 50 ms polls. The
        # transition bit preserves that tap; the initial read above drains any
        # old transition before calibration begins.
        pressed = bool(win32api.GetAsyncKeyState(win32con.VK_F8) & 0x8001)
        if not pressed:
            released = True
        if pressed and released:
            backend.require_foreground()
            geometry = backend.geometry()
            cursor = win32api.GetCursorPos()
            x, y = cursor[0] - geometry["left"], cursor[1] - geometry["top"]
            if not (geometry["width"] * .30 < x < geometry["width"] - 30 and geometry["height"] * .50 < y < geometry["height"] - 65):
                raise ValueError("鼠标不在可校准的聊天输入区域，请重新把鼠标移到输入框内")
            verify_ocr_observation(backend.observe(target), target, require_send=False)
            return InputCalibration(tuple(geometry["window_id"]), geometry["width"], geometry["height"], geometry["dpi"], x, y)
        time.sleep(.05)
    raise ValueError("校准超时，未记录输入位置；未写入或发送任何内容")
