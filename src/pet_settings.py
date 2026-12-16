"""Small desktop preferences and user-selected skins, separate from chat retention."""
from __future__ import annotations

import hashlib
from io import BytesIO
import json
import math
from pathlib import Path
import re
import threading

from PIL import Image
from src.retention import safe_managed_path


DEFAULTS = {"skin_id": "builtin-tuan", "context_days": 3, "always_on_top": True, "scale": 1.0}
BUILTIN_SKINS = (
    ("builtin", "小蓝 · 像素伙伴", "pixel-bot"),
    ("builtin-cat", "奶糖 · 像素猫", "pixel-cat"),
    ("builtin-orb", "云团 · 云朵伙伴", "cloud-orb"),
    ("builtin-tuan", "团团 · 云朵帽衫", "mint-friend"),
    ("builtin-ling", "铃音 · 青绿双马尾", "mint-ling"),
)
_BUILTIN_IDS = frozenset(skin_id for skin_id, _name, _symbol in BUILTIN_SKINS)
_LOCK = threading.RLock()
_SKIN_ID = re.compile(r"[a-f0-9]{24}")
_EXTENSIONS = {"PNG": ".png", "GIF": ".gif", "WEBP": ".webp"}


class PetSettingsStore:
    def __init__(self, root: str | Path):
        self.root = Path(root).resolve()
        self.directory = self.root / "data" / "pet"
        self.path = self.directory / "settings.json"
        self.skins = self.directory / "skins"

    def _safe(self, path: Path) -> Path:
        try:
            return safe_managed_path(self.directory, path, allow_root=True)
        except ValueError:
            raise ValueError("桌宠文件路径越界或包含链接") from None

    def load(self) -> dict:
        with _LOCK:
            result = dict(DEFAULTS)
            try:
                raw = json.loads(self._safe(self.path).read_text(encoding="utf-8"))
                if isinstance(raw, dict):
                    result.update(self._validate(raw, strict=False))
            except (OSError, ValueError, TypeError):
                pass
            if result["skin_id"] not in _BUILTIN_IDS and self.asset(result["skin_id"]) is None:
                result["skin_id"] = DEFAULTS["skin_id"]
            return result

    def revision(self) -> str:
        """Opaque invalidation value shared by native and browser clients."""
        try:
            return str(self._safe(self.path).stat().st_mtime_ns)
        except (OSError, ValueError):
            return "0"

    def _validate(self, value: dict, *, strict: bool = True) -> dict:
        result = {}
        if not isinstance(value, dict):
            raise ValueError("桌宠设置格式错误")
        for key, item in value.items():
            try:
                if key == "skin_id":
                    if (not isinstance(item, str) or (item not in _BUILTIN_IDS
                            and (not _SKIN_ID.fullmatch(item) or self.asset(item) is None))):
                        raise ValueError("未找到这个桌宠外观")
                elif key == "context_days":
                    if isinstance(item, bool) or not isinstance(item, int) or not 1 <= item <= 7:
                        raise ValueError("上下文天数必须为 1 到 7")
                elif key == "sync_read":
                    if not isinstance(item, bool):
                        raise ValueError("已读同步设置格式错误")
                elif key == "always_on_top":
                    if not isinstance(item, bool):
                        raise ValueError("置顶设置格式错误")
                elif key == "reminder_mode":
                    if item not in ("important", "sign", "all", "off"):
                        raise ValueError("提醒方式不正确")
                elif key in {"quiet_start", "quiet_end"}:
                    if not isinstance(item, str) or not re.fullmatch(r"(?:[01]\d|2[0-3]):[0-5]\d", item):
                        raise ValueError("请使用 24 小时制设置提醒时间")
                elif key == "quiet_enabled":
                    if not isinstance(item, bool):
                        raise ValueError("免打扰设置格式错误")
                elif key == "pause_until":
                    if type(item) is not int or not 0 <= item <= 4102444800:
                        raise ValueError("暂停提醒时间不正确")
                elif key == "mention_name":
                    if not isinstance(item, str) or len(item) > 40 or any(ord(c) < 32 for c in item):
                        raise ValueError("群昵称最多 40 个字符")
                    item = item.strip().lstrip("@＠").strip()
                elif key == "reply_tone":
                    if item not in ("natural", "short", "warm", "formal"):
                        raise ValueError("请选择有效的默认语气")
                elif key == "scale":
                    if isinstance(item, bool) or not isinstance(item, (int, float)) or not math.isfinite(item) or not .8 <= item <= 1.6:
                        raise ValueError("桌宠大小范围为 0.8 到 1.6")
                else:
                    continue
                result[key] = item
            except ValueError:
                if strict:
                    raise
        return result

    def save(self, value: dict) -> dict:
        with _LOCK:
            settings = self.load()
            settings.update(self._validate(value))
            self._safe(self.directory).mkdir(parents=True, exist_ok=True)
            pending = self._safe(self.path.with_suffix(".tmp"))
            pending.write_text(json.dumps(settings, ensure_ascii=False, indent=2), encoding="utf-8")
            pending.replace(self._safe(self.path))
            return self.public()

    def asset(self, skin_id: str) -> Path | None:
        if not isinstance(skin_id, str) or not _SKIN_ID.fullmatch(skin_id):
            return None
        for ext in _EXTENSIONS.values():
            try:
                path = self._safe(self.skins / (skin_id + ext))
                if path.is_file():
                    return path
            except (OSError,ValueError):
                return None
        return None

    def public(self) -> dict:
        with _LOCK:
            settings = self.load()
            skins = [{"id": skin_id, "name": name, "url": "", "builtin": True, "symbol": symbol}
                     for skin_id, name, symbol in BUILTIN_SKINS]
            try:
                has_skins = self._safe(self.skins).is_dir()
            except (OSError,ValueError):
                has_skins = False
            if has_skins:
                for path in sorted(self.skins.glob("*.json")):
                    if not _SKIN_ID.fullmatch(path.stem) or self.asset(path.stem) is None:
                        continue
                    try:
                        meta = json.loads(self._safe(path).read_text(encoding="utf-8"))
                        if not isinstance(meta,dict):
                            continue
                        skins.append({"id": path.stem, "name": str(meta.get("name") or "自定义外观")[:100],
                                      "url": f"/api/pet/skins/{path.stem}/asset"})
                    except (OSError, ValueError, TypeError):
                        continue
            selected = next((item for item in skins if item["id"] == settings["skin_id"]), skins[0])
            settings.update(skin_name=selected["name"], skin_url=selected["url"])
            return {"ok": True, "settings": settings, "skins": skins}

    def import_skin(self, source: str | Path) -> dict:
        source = Path(source)
        maximum = 20 * 1024 * 1024
        if not source.is_file():
            raise ValueError("请选择不超过 20 MB 的 PNG、GIF 或 WebP 图片")
        # Read once: validation and storage must refer to exactly the same bytes.
        with source.open('rb') as file:
            content = file.read(maximum + 1)
        if not 0 < len(content) <= maximum:
            raise ValueError("请选择不超过 20 MB 的 PNG、GIF 或 WebP 图片")
        # A file extension alone is not trusted. SVG/HTML never enter the asset route.
        try:
            with Image.open(BytesIO(content)) as img:
                ext = _EXTENSIONS.get(img.format)
                frames = getattr(img, 'n_frames', 1)
                if not ext or img.width > 4096 or img.height > 4096 or frames > 300:
                    raise ValueError("图片格式或尺寸不支持（最大 4096 × 4096、300 帧）")
                if img.width * img.height * frames > 64 * 1024 * 1024:
                    raise ValueError('动画像素总量过大，请选择较小的桌宠图片')
                img.verify()
            # verify() alone does not decode GIF pixel data. Check every frame
            # before publishing the immutable byte buffer as a browser asset.
            with Image.open(BytesIO(content)) as img:
                for frame in range(frames):
                    img.seek(frame)
                    img.load()
        except (OSError, EOFError, SyntaxError, Image.DecompressionBombError) as error:
            raise ValueError('图片无法完整解码，请选择有效的 PNG、GIF 或 WebP') from error
        skin_id = hashlib.sha256(content).hexdigest()[:24]
        with _LOCK:
            self._safe(self.skins).mkdir(parents=True, exist_ok=True)
            self._safe(self.skins / (skin_id + ext)).write_bytes(content)
            self._safe(self.skins / (skin_id + ".json")).write_text(
                json.dumps({"name": source.stem[:100]}, ensure_ascii=False), encoding="utf-8")
            return self.save({"skin_id": skin_id})
