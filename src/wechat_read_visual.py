"""Bounded visible-list navigation for explicit WeChat read acknowledgement.

No keyboard input, clipboard operation, search text or compose-area click is
performed. A row is actionable only after exact OCR plus independent pixel-line
classification; source identity is checked by VerifiedReadMarker's guard.
"""
from __future__ import annotations

import hashlib
import math
from pathlib import Path
import tempfile
import time

from src.wechat_reader import ReadNotSupported, ReadNotVisible, ReadTargetChanged
from src.wechat_visual_sender import WindowsVisualBackend
import unicodedata
from src.wechat_sender import comparable_title
from src.windows_focus import WindowActivationError


def normalize_native_label(value):
    text = unicodedata.normalize("NFKC", str(value or ""))
    return comparable_title("".join(char for char in text if unicodedata.category(char) != "Cf"))


class ReadVisualRepaint(ReadTargetChanged):
    """Pixels repainted while window geometry remained unchanged."""


def _geometry_key(geometry: dict) -> tuple:
    return (tuple(geometry['window_id']), geometry['width'], geometry['height'],
            geometry['dpi'], geometry['left'], geometry['top'])


def _layout(image, geometry: dict) -> dict:
    """Recognize the long vertical session/chat boundary before using the pane.

    DPI dimensions only bound the detector; they never become a click target.
    An unsupported layout fails closed instead of accepting a guessed pane.
    """
    width, height = image.size
    scale = geometry['dpi'] / 96
    if width < 700 or height < 500:
        raise ReadNotSupported('微信窗口太小，无法可靠核对会话列表')
    rgb = image.convert('RGB')
    ys = range(round(100 * scale), min(height - round(90 * scale), round(height * .8)), max(2, round(3 * scale)))
    ys = list(ys)
    def edge_score(x):
        return sum(max(abs(a - b) for a, b in zip(rgb.getpixel((x - 1, y)), rgb.getpixel((x + 1, y)))) >= 8 for y in ys) / max(1, len(ys))
    candidates = range(round(max(200 * scale, width * .20)), min(round(440 * scale), round(width * .55)))
    right = max(candidates, key=edge_score)
    if edge_score(right) < .70:
        raise ReadNotSupported('当前微信列表边界无法核验，请使用普通聊天窗口')
    rail_candidates = range(round(45 * scale), round(85 * scale))
    left = max(rail_candidates, key=edge_score)
    if edge_score(left) < .65 or not 200 * scale <= right - left <= 360 * scale:
        raise ReadNotSupported('当前微信侧栏布局不受支持')
    top = round(80 * scale)
    return {'left': left, 'right': right, 'top': top, 'bottom': height - round(8 * scale),
            'text_left': left + round(58 * scale), 'text_right': right - round(9 * scale), 'scale': scale}


def _ink_spans(image, layout: dict) -> list[tuple[int, int]]:
    """Find actual text baselines, including words that OCR failed to read."""
    rgb = image.convert('RGB')
    left, right = layout['text_left'], layout['right'] - round(55 * layout['scale'])
    active = []
    for y in range(layout['top'], layout['bottom']):
        background = rgb.getpixel((layout['left'] + round(4 * layout['scale']), y))
        pixels = sum(max(abs(a - b) for a, b in zip(rgb.getpixel((x, y)), background)) >= 45 for x in range(left, right))
        if pixels >= 3:
            active.append(y)
    spans = []
    for y in active:
        if spans and y <= spans[-1][1] + 2:
            spans[-1] = (spans[-1][0], y)
        else:
            spans.append((y, y))
    return spans


def _avatar_spans(image, layout: dict) -> list[tuple[int, int]]:
    """Independently locate square avatar blocks to distinguish title/preview.

    A narrow or unreadable name must not promote its preview into a title.
    Low-contrast/missing/occluded avatars simply make that row unsupported.
    """
    rgb = image.convert('RGB')
    scale = layout['scale']
    left = layout['left'] + round(12 * scale)
    right = left + round(36 * scale)
    active = []
    for y in range(layout['top'], layout['bottom']):
        background = rgb.getpixel((layout['left'] + round(4 * scale), y))
        difference = sum(max(abs(a - b) for a, b in zip(rgb.getpixel((x, y)), background)) >= 18 for x in range(left, right))
        if difference >= (right - left) * .35:
            active.append(y)
    spans = []
    for y in active:
        if spans and y <= spans[-1][1] + max(1, round(2 * scale)):
            spans[-1] = (spans[-1][0], y)
        else:
            spans.append((y, y))
    return [span for span in spans if 28 * scale <= span[1] - span[0] + 1 <= 43 * scale]


def _match_title(lines: list, label: str, layout: dict, spans: list, avatar_spans: list) -> tuple[int, int]:
    matches = []
    scale = layout['scale']
    for line in lines:
        text = normalize_native_label(line.get('text'))
        if text != normalize_native_label(label) or any(mark in text for mark in ('…', '...')):
            continue
        x, y, width, height = (float(line.get(key, 0)) for key in ('x', 'y', 'width', 'height'))
        center_y = y + height / 2
        if sum(1 * scale <= center_y - top <= 16 * scale for top, bottom in avatar_spans) != 1:
            continue
        if not (layout['text_left'] - 5 * scale <= x <= layout['text_left'] + 10 * scale):
            continue
        # Complete short titles only. A title extending into the timestamp or
        # clipping zone is not actionable even if OCR happens to read a prefix.
        if x + width >= layout['right'] - 55 * scale:
            continue
        hit = next((index for index, span in enumerate(spans) if span[0] - 3 * scale <= center_y <= span[1] + 3 * scale), None)
        if hit is None:
            continue
        span = spans[hit]
        if not 6 * scale <= span[1] - span[0] + 1 <= 22 * scale:
            continue  # clipped text, merged lines, or a transient hover overlay
        # Preview text follows the first line closely. Reject it using pixels,
        # even when OCR failed to recognize the actual name above the preview.
        if hit and span[0] - spans[hit - 1][1] < 16 * scale:
            continue
        if not hit and span[0] - layout['top'] < 8 * scale:
            continue  # partially scrolled/clipped first row
        matches.append((round(x + width / 2), round(center_y)))
    if len(matches) != 1:
        raise ReadNotVisible('当前微信列表未找到可完整核验的唯一会话标题')
    return matches[0]


class WindowsVisibleReadAdapter:
    def __init__(self, hwnd: int, root: Path):
        import win32gui
        self.backend = WindowsVisualBackend(hwnd, root)
        self.root = Path(root)
        self._source_guard = None
        self._deadline = None
        self._previous_foreground = win32gui.GetForegroundWindow()
        self._search_cache = None

    def _guard(self):
        if self._deadline is not None and time.monotonic() >= self._deadline:
            raise ReadNotVisible('微信会话查找已达到时间上限，请在微信中定位后再点击工作台会话')
        if self._source_guard:
            return self._source_guard()
        raise ReadNotSupported('缺少当前账号来源核验，未操作微信')

    def _snapshot(self):
        from PIL import ImageGrab
        self.backend.require_foreground()
        geometry = self.backend.geometry()
        image = ImageGrab.grab(bbox=(geometry['left'], geometry['top'], geometry['left'] + geometry['width'], geometry['top'] + geometry['height']), all_screens=True)
        self.backend.require_foreground()
        return image, geometry

    @staticmethod
    def _token(image, geometry, layout, target_box=None):
        if target_box is None:
            pane = image.crop((layout['left'], 0, layout['right'] - round(8 * layout['scale']), layout['bottom']))
            content = pane.tobytes()
        else:
            # Other rows can repaint when a hover fades or a message arrives.
            # Bind the exact target row and navigation controls, not unrelated
            # contacts. A moved/replaced target still invalidates the witness.
            controls = image.crop((layout['left'], 0, layout['right'], layout['top']))
            content = controls.tobytes() + image.crop(target_box).tobytes()
        header = image.crop((layout['right'] + 2, 0, geometry['width'], round(85 * layout['scale'])))
        return _geometry_key(geometry), hashlib.sha256(content + header.tobytes()).digest()

    def _assert_token(self, witness):
        image, geometry = self._snapshot()
        if _geometry_key(geometry) != witness['token'][0]:
            raise ReadTargetChanged('微信窗口或位置已经变化，已停止操作')
        if self._token(image, geometry, witness['layout'], witness.get('target_box'))[1] != witness['token'][1]:
            raise ReadVisualRepaint('微信列表或标题仍在重绘，已停止本次观察')

    @staticmethod
    def _scroll_token(image, geometry, layout):
        # Scrolling selects no person. Rows may repaint from hover, animation
        # or new messages; bind navigation controls and header instead. The
        # eventual click still requires the exact target-row witness above.
        controls = image.crop((layout['left'], 0, layout['right'], layout['top']))
        header = image.crop((layout['right'] + 2, 0, geometry['width'], round(85 * layout['scale'])))
        return _geometry_key(geometry), hashlib.sha256(controls.tobytes() + header.tobytes()).digest()

    def _assert_scroll_token(self, witness):
        image, geometry = self._snapshot()
        layout = _layout(image, geometry)
        if layout != witness['layout']:
            raise ReadTargetChanged('微信列表布局已变化')
        self._verify_normal_list(image, geometry, layout)
        if self._scroll_token(image, geometry, layout) != witness['token']:
            raise ReadTargetChanged('微信导航控件、标题或窗口已经变化，已停止滚动')

    def _ocr(self, image, box, *, contrast=False):
        from PIL import Image, ImageOps
        from src.multimodal import recognize_image_local
        crop = image.crop(box)
        if contrast:
            crop = ImageOps.autocontrast(crop.convert('L')).convert('RGB')
        scale = min(4.0 if contrast else 2.0, 2500 / max(1, crop.width))
        crop = crop.resize((round(crop.width * scale), round(crop.height * scale)), Image.Resampling.LANCZOS)
        with tempfile.TemporaryDirectory(prefix='wechat-read-') as temporary:
            path = Path(temporary) / 'controls.png'
            crop.save(path)
            result = recognize_image_local(path, root=self.root, language='zh-Hans-CN')
        if result.get('status') != 'ready':
            raise ReadNotSupported('本机图像文字识别暂不可用，未切换微信会话')
        return [{**line, 'x': float(line.get('x', 0)) / scale + box[0], 'y': float(line.get('y', 0)) / scale + box[1],
                 'width': float(line.get('width', 0)) / scale, 'height': float(line.get('height', 0)) / scale} for line in result.get('lines') or []]

    def _verify_normal_list(self, image, geometry, layout):
        scale = layout['scale']
        box = (layout['left'] + round(38 * scale), round(42 * scale),
               layout['left'] + round(135 * scale), round(68 * scale))
        signature = (_geometry_key(geometry), hashlib.sha256(image.crop(box).tobytes()).digest())
        if signature == self._search_cache:
            return
        # The supported light-theme input renders its empty placeholder gray;
        # entered queries and the caret are dark. OCR routinely drops this very
        # faint placeholder, so use its actual pixels, not an absent OCR result.
        # Dark themes, populated searches, or a focused caret fail closed.
        pixels = image.crop(box).convert('L').tobytes()
        dark = sum(value < 100 for value in pixels)
        placeholder = sum(110 <= value <= 200 for value in pixels)
        background = sum(value >= 235 for value in pixels)
        if dark or placeholder < 6 or background < len(pixels) * .70:
            raise ReadNotSupported('请先退出微信搜索结果，回到普通会话列表后重试')
        self._search_cache = signature

    def _inspect_visible(self, target):
        observed_geometry, observed_layout = None, None
        for attempt in range(3):
            # Re-observe only transient paint. Every attempt starts with fresh
            # source and foreground checks, and repeats OCR/row validation.
            # A window/layout change is never adopted as a new baseline.
            self._guard()
            image, geometry = self._snapshot()
            geometry_key = _geometry_key(geometry)
            layout = _layout(image, geometry)
            if observed_geometry is not None and (geometry_key != observed_geometry or layout != observed_layout):
                raise ReadTargetChanged('微信窗口或列表布局在观察期间发生变化')
            observed_geometry, observed_layout = geometry_key, layout
            self._verify_normal_list(image, geometry, layout)
            lines = self._ocr(image, (layout['text_left'] - round(5 * layout['scale']), layout['top'], layout['text_right'], layout['bottom']))
            spans = _avatar_spans(image, layout)
            point = _match_title(lines, target['label'], layout, _ink_spans(image, layout), spans)
            avatar = next((top, bottom) for top, bottom in spans if layout['scale'] <= point[1] - top <= 16 * layout['scale'])
            target_box = (layout['left'], max(layout['top'], avatar[0] - round(8 * layout['scale'])),
                          layout['right'] - round(9 * layout['scale']), min(layout['bottom'], avatar[1] + round(9 * layout['scale'])))
            witness = {'token': self._token(image, geometry, layout, target_box), 'target_box': target_box,
                       'layout': layout, 'geometry': geometry, 'evidence': 'visual_unique_label',
                       'identity': (target['scope'], target['account_id'], target['conversation_id'], target['label'])}
            try:
                self._assert_token(witness)
            except ReadVisualRepaint:
                if attempt == 2:
                    raise
                time.sleep(.12)
                continue
            witness['point'] = point
            return witness

    def _scroll(self, witness, direction, notches=2):
        import win32api
        import win32con
        self._guard()
        self._assert_scroll_token(witness)
        geometry, layout = witness['geometry'], witness['layout']
        point = (geometry['left'] + layout['left'] + round(20 * layout['scale']), geometry['top'] + layout['top'] + round(25 * layout['scale']))
        win32api.SetCursorPos(point)
        time.sleep(.2)
        # Hover can repaint a row without changing the navigation controls.
        # Keep the original header/control witness, and recheck both source
        # and normal-list state immediately before the wheel event.
        self._guard()
        self._assert_scroll_token(witness)
        if win32api.GetCursorPos() != point:
            raise ReadTargetChanged('鼠标位置已经变化，已停止会话查找')
        win32api.mouse_event(win32con.MOUSEEVENTF_WHEEL, 0, 0, direction * 120 * notches, 0)
        time.sleep(.3)

    def inspect(self, target):
        if target.get('unique_label') is not True:
            raise ReadNotSupported('会话名称存在歧义，未操作微信')
        self._deadline = time.monotonic() + 60
        self._guard()
        try:
            self.backend.focus()
        except WindowActivationError as error:
            raise ReadNotSupported(str(error)) from error
        try:
            return self._inspect_visible(target)
        except ReadNotVisible:
            pass
        # Reach the beginning first, so a target above the starting viewport is
        # not missed. Wheel increments leave overlapping rows at normal system
        # settings; both pages and total elapsed time are bounded.
        import win32con
        import win32gui
        image, geometry = self._snapshot(); layout = _layout(image, geometry)
        visible_rows = max(2, int((layout['bottom'] - layout['top']) / (65 * layout['scale'])))
        wheel_lines = int(win32gui.SystemParametersInfo(win32con.SPI_GETWHEELSCROLLLINES))
        if not 1 <= wheel_lines <= visible_rows - 1:
            raise ReadNotSupported('当前滚轮设置无法保证逐页核验，请在微信中定位此会话')
        notches = max(1, (visible_rows - 1) // wheel_lines)
        rows_per_page = max(1, wheel_lines * notches)
        count = target.get('session_count')
        count = count if isinstance(count, int) and not isinstance(count, bool) and count > 0 else 200
        pages = min(40, max(2, math.ceil(count / rows_per_page) + 2))
        reached_top = False
        for _ in range(pages):
            image, geometry = self._snapshot(); layout = _layout(image, geometry)
            position_token = self._token(image, geometry, layout)
            witness = {'geometry': geometry, 'layout': layout, 'token': self._scroll_token(image, geometry, layout)}
            self._scroll(witness, 1, notches)
            after, current = self._snapshot()
            if self._token(after, current, layout) == position_token:
                reached_top = True
                break
        if not reached_top:
            raise ReadNotVisible('未能在有界范围内确认列表顶部，请在微信中定位此会话')
        for page in range(pages):
            self._guard()
            try:
                return self._inspect_visible(target)
            except ReadNotVisible:
                if page == pages - 1:
                    break
                image, geometry = self._snapshot(); layout = _layout(image, geometry)
                self._scroll({'geometry': geometry, 'layout': layout, 'token': self._scroll_token(image, geometry, layout)}, -1, notches)
        raise ReadNotVisible('有界查找未找到可完整核验的会话，请先在微信列表中定位此会话')

    def verify_target(self, witness, target):
        expected = (target['scope'], target['account_id'], target['conversation_id'], target['label'])
        if witness['identity'] != expected:
            raise ReadTargetChanged('会话身份已经变化')
        self._assert_token(witness)

    def _click_verified(self, witness, target):
        import win32api
        import win32con
        self._guard()
        self.verify_target(witness, target)
        geometry, point = witness['geometry'], witness['point']
        absolute = (geometry['left'] + point[0], geometry['top'] + point[1])
        win32api.SetCursorPos(absolute)
        time.sleep(.06)
        # Re-OCR after hover so a background transition cannot invalidate or
        # silently replace the original row. Its identity and position must agree.
        current = self._inspect_visible(target)
        if current['point'] != point or _geometry_key(current['geometry']) != _geometry_key(geometry):
            raise ReadTargetChanged('微信目标会话位置在点击前发生变化')
        fresh = self._guard()
        if fresh and fresh.get('unread_valid') is True and fresh.get('unread_count') == 0:
            return False
        self.verify_target(current, target)
        if win32api.GetCursorPos() != absolute:
            raise ReadTargetChanged('鼠标位置已经变化，未切换会话')
        win32api.mouse_event(win32con.MOUSEEVENTF_LEFTDOWN, 0, 0, 0, 0)
        win32api.mouse_event(win32con.MOUSEEVENTF_LEFTUP, 0, 0, 0, 0)
        time.sleep(.18)
        return True

    def _header_state(self, witness, target):
        image, geometry = self._snapshot()
        layout = witness['layout']
        if 'geometry' in witness and _geometry_key(geometry) != _geometry_key(witness['geometry']):
            raise ReadTargetChanged('点击后微信窗口位置已经变化')
        scale = layout['scale']
        # Preserve whitespace above/below the title for Windows OCR. A tight
        # 30..77-DIP strip hallucinated a leading punctuation glyph on the real
        # File Transfer Assistant header. Read the full control area, then use
        # the actual title band to exclude title-bar icons and message content.
        box = (layout['right'] + round(10 * scale), 0,
               geometry['width'] - round(100 * scale), round(95 * scale))
        header_box = (layout['right'] + 2, 0, geometry['width'], round(85 * scale))
        token = _geometry_key(geometry), hashlib.sha256(image.crop(header_box).tobytes()).digest()
        lines = self._ocr(image, box)
        # Selection and unread badges are expected to repaint after a click.
        # At this stage verify the header and window, not the old unread badge.
        current, current_geometry = self._snapshot()
        current_token = _geometry_key(current_geometry), hashlib.sha256(current.crop(header_box).tobytes()).digest()
        if token != current_token:
            raise ReadTargetChanged('点击后微信会话标题或窗口已经变化')
        title_lines = [line for line in lines if round(30 * scale) <= float(line.get('y', -1))
                       and float(line.get('y', -1)) + float(line.get('height', 0)) <= round(77 * scale)]
        labels = [normalize_native_label(line.get('text')) for line in title_lines if normalize_native_label(line.get('text'))]
        if labels == [normalize_native_label(target['label'])]:
            return 'target'
        # Clicking an already selected, manually-unread conversation can close
        # that conversation. Only a proven empty title area permits one freshly
        # inspected reopening; another person's title never permits a retry.
        # The Mica window caption ends at about 32 DIP. Its colored last pixels
        # are not chat-title ink and were making a genuinely empty pane fail.
        title_box = (box[0], round(35 * scale), box[2], round(77 * scale))
        extrema = image.crop(title_box).convert('RGB').getextrema()
        if not labels and all(high - low <= 18 for low, high in extrema):
            return 'empty'
        return 'different'

    def activate(self, witness, target):
        for attempt in range(2):
            if not self._click_verified(witness, target):
                return
            state = self._header_state(witness, target)
            if state == 'target':
                return
            if state != 'empty' or attempt:
                raise ReadTargetChanged('点击后未能确认目标聊天标题，未读状态仍以微信来源为准')
            self._guard()
            witness = self._inspect_visible(target)
        raise ReadTargetChanged('微信会话标题未能确认')

    def close(self):
        import win32gui
        previous = self._previous_foreground
        if previous and previous != self.backend.hwnd and win32gui.IsWindow(previous) and win32gui.GetForegroundWindow() == self.backend.hwnd:
            try:
                win32gui.SetForegroundWindow(previous)
            except Exception:
                pass
