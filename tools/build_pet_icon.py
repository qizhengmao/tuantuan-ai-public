"""Render the original pet SVG and a review sheet; never reads or changes app state."""
from __future__ import annotations

import argparse
from io import BytesIO
import os
from pathlib import Path
import struct

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PIL import Image, ImageDraw, ImageFont
from PySide6.QtCore import QBuffer, QIODevice, QRectF
from PySide6.QtGui import QGuiApplication, QImage, QPainter
from PySide6.QtSvg import QSvgRenderer

ROOT = Path(__file__).resolve().parents[1]
SIZES = (16, 20, 24, 32, 48, 64, 128, 256)


def render(renderer: QSvgRenderer, size: int) -> Image.Image:
    factor = 4
    canvas = QImage(size * factor, size * factor, QImage.Format.Format_ARGB32_Premultiplied)
    canvas.fill(0)
    painter = QPainter(canvas)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    renderer.render(painter, QRectF(0, 0, canvas.width(), canvas.height()))
    painter.end()
    buffer = QBuffer()
    buffer.open(QIODevice.OpenModeFlag.WriteOnly)
    if not canvas.save(buffer, "PNG"):
        raise RuntimeError("Qt could not encode the rendered SVG")
    image = Image.open(BytesIO(bytes(buffer.data()))).convert("RGBA")
    result = image.resize((size, size), Image.Resampling.LANCZOS)
    # The SVG's four corners are outside the rounded background. Remove tiny
    # Lanczos ringing at those exact corners so every ICO size stays transparent.
    for point in ((0, 0), (size - 1, 0), (0, size - 1), (size - 1, size - 1)):
        result.putpixel(point, (0, 0, 0, 0))
    return result


def write_ico(path: Path, frames: dict[int, Image.Image]) -> None:
    payloads = []
    entries = []
    offset = 6 + 16 * len(frames)
    for size, image in frames.items():
        buffer = BytesIO()
        image.save(buffer, format="PNG", optimize=True)
        data = buffer.getvalue()
        entries.append(struct.pack("<BBBBHHII", size % 256, size % 256, 0, 0, 1, 32, len(data), offset))
        payloads.append(data)
        offset += len(data)
    path.write_bytes(struct.pack("<HHH", 0, 1, len(frames)) + b"".join(entries) + b"".join(payloads))


def font(size: int, bold: bool = False):
    fonts = Path(os.environ.get("WINDIR", r"C:\Windows")) / "Fonts"
    for filename in ("msyhbd.ttc" if bold else "msyh.ttc", "segoeui.ttf"):
        try:
            return ImageFont.truetype(str(fonts / filename), size)
        except OSError:
            pass
    return ImageFont.load_default(size=size)


def design_sheet(icon: Image.Image, frames: dict[int, Image.Image], output: Path) -> None:
    sheet = Image.new("RGBA", (1280, 860), "#f2f5f3")
    draw = ImageDraw.Draw(sheet)
    draw.text((48, 34), "团团 AI · 图标设计 03", font=font(34, True), fill="#20392b")
    draw.text((49, 87), "统一圆角笔画 · AI 收紧字距 · 团团与字标整体居中", font=font(18), fill="#6d8175")
    draw.rounded_rectangle((40, 140, 675, 785), radius=28, fill="white")
    sheet.alpha_composite(icon, (102, 194))
    draw.text((73, 733), "主图 512 × 512  ·  圆角外部透明", font=font(18), fill="#738578")
    for top, background, foreground, caption in (
        (140, "#ffffff", "#52685a", "浅色桌面 · 实际像素尺寸"),
        (468, "#202a25", "#b4c3b9", "深色桌面 · 实际像素尺寸"),
    ):
        draw.rounded_rectangle((705, top, 1240, top + 300), radius=28, fill=background)
        draw.text((731, top + 24), caption, font=font(19, True), fill=foreground)
        for index, size in enumerate((16, 20, 24, 32, 48, 64)):
            center_x = 750 + index * 87
            sheet.alpha_composite(frames[size], (center_x - size // 2, top + 130 - size // 2))
            label = str(size)
            box = draw.textbbox((0, 0), label, font=font(16))
            draw.text((center_x - (box[2] - box[0]) / 2, top + 183), label, font=font(16), fill=foreground)
        draw.text((731, top + 244), "ICO 同时包含 128 / 256 像素版本", font=font(15), fill=foreground)
    output.parent.mkdir(parents=True, exist_ok=True)
    sheet.convert("RGB").save(output, optimize=True)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--svg", type=Path, default=ROOT / "assets/pet-icon.svg")
    parser.add_argument("--design", type=Path, default=ROOT / "output/icon-design/pet-icon-design.png")
    args = parser.parse_args()
    application = QGuiApplication.instance() or QGuiApplication([])
    renderer = QSvgRenderer(str(args.svg))
    if not renderer.isValid():
        raise ValueError("Invalid SVG icon")
    destination = ROOT / "assets"
    destination.mkdir(exist_ok=True)
    icon = render(renderer, 512)
    frames = {size: render(renderer, size) for size in SIZES}
    icon.save(destination / "pet-icon.png", optimize=True)
    write_ico(destination / "pet-icon.ico", frames)
    design_sheet(icon, frames, args.design)
    with Image.open(destination / "pet-icon.ico") as saved:
        assert saved.ico.sizes() == {(size, size) for size in SIZES}
        for size in SIZES:
            assert saved.ico.getimage((size, size)).getpixel((0, 0))[3] == 0
    print(f"Rendered original SVG: {destination / 'pet-icon.png'}")
    print(f"ICO sizes: {', '.join(map(str, SIZES))}")
    print(f"Design preview: {args.design}")
    _ = application


if __name__ == "__main__":
    main()
