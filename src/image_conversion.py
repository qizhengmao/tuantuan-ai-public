"""Convert local WeChat WXGF/HEVC images into verified browser PNG files."""
from __future__ import annotations

import io
import os
from pathlib import Path
import shutil
import subprocess
import sys
import time


def _verified_png(data: bytes) -> bool:
    from PIL import Image
    if not data.startswith(b'\x89PNG\r\n\x1a\n'):
        return False
    try:
        with Image.open(io.BytesIO(data)) as image:
            if image.format != 'PNG' or image.width <= 0 or image.height <= 0:
                return False
            image.verify()
        with Image.open(io.BytesIO(data)) as image:
            image.load()
    except (OSError, ValueError, SyntaxError):
        return False
    return True


def _ffmpeg(root: Path) -> Path | None:
    candidates = [root / 'tools/ffmpeg.exe',
        root / 'tools/WeChatMsg_fix-main/exporter/resources/ffmpeg.exe',
        Path(getattr(sys, '_MEIPASS', root)) / 'tools/ffmpeg.exe']
    located = shutil.which('ffmpeg')
    if located:
        candidates.append(Path(located))
    return next((path for path in candidates if path.is_file()), None)


def convert_wechat_image(source: Path, output: Path, *, root: Path) -> Path | None:
    """Decode one complete frame without modifying the attachment source."""
    executable = _ffmpeg(Path(root))
    if executable is None:
        return None
    try:
        data = Path(source).read_bytes()
    except OSError:
        return None
    # WXGF wraps an Annex B HEVC stream with metadata and an ICC profile.
    start = data.find(b'\x00\x00\x00\x01\x40\x01')
    if start < 0:
        start = data.find(b'\x00\x00\x00\x01\x42\x01')
    if start < 0:
        return None
    try:
        completed = subprocess.run([str(executable), '-hide_banner', '-loglevel', 'error',
            '-xerror', '-err_detect', 'explode', '-f', 'hevc', '-i', 'pipe:0',
            '-frames:v', '1', '-f', 'image2pipe', '-vcodec', 'png', 'pipe:1'],
            input=data[start:], capture_output=True, timeout=20,
            creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
    except (OSError, subprocess.TimeoutExpired):
        return None
    if completed.returncode != 0 or not _verified_png(completed.stdout):
        return None
    output = Path(output)
    output.parent.mkdir(parents=True, exist_ok=True)
    temporary = output.with_name(f'.{output.name}.{os.getpid()}-{time.time_ns()}.tmp')
    try:
        temporary.write_bytes(completed.stdout)
        os.replace(temporary, output)
    finally:
        temporary.unlink(missing_ok=True)
    return output
