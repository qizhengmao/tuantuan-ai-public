"""Restore Windows OCR rectangles to the original image's pixel coordinates."""
from __future__ import annotations

from copy import deepcopy
import math
from typing import Any


_BOX_FIELDS = ('x', 'y', 'width', 'height')


def _number(value: Any, name: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f'{name} must be a finite number')
    try:
        number = float(value)
    except (OverflowError, ValueError) as error:
        raise ValueError(f'{name} must be a finite number') from error
    if not math.isfinite(number):
        raise ValueError(f'{name} must be a finite number')
    return number


def _bounds(box: dict) -> tuple[float, float, float, float]:
    if not isinstance(box, dict):
        raise ValueError('OCR rectangle must be an object')
    x, y, width, height = (_number(box.get(field), field) for field in _BOX_FIELDS)
    if width < 0 or height < 0:
        raise ValueError('OCR rectangle dimensions must be nonnegative')
    right, bottom = x + width, y + height
    if not math.isfinite(right) or not math.isfinite(bottom):
        raise ValueError('OCR rectangle exceeds finite coordinates')
    return x, y, right, bottom


def _set_bounds(box: dict, bounds: tuple[float, float, float, float]) -> None:
    left, top, right, bottom = bounds
    values = left, top, right - left, bottom - top
    if not all(math.isfinite(value) for value in values):
        raise ValueError('Restored OCR rectangle exceeds finite coordinates')
    box.update(zip(_BOX_FIELDS, values))


def restore_ocr_geometry(result: dict, width: float, height: float) -> dict:
    """Deep-copy an OCR result and restore its line/word rectangles.

    Windows TextAngle rotates recognized boxes clockwise around the image
    center to overlay the original. In image coordinates y increases downward,
    so positive angles map a point right of center toward the bottom.

    Every word's four corners are rotated before computing its axis-aligned
    bounds. Line bounds are the union of restored words, avoiding the extra
    empty corners introduced by rotating a large line rectangle. Coordinates
    are not clipped or rounded: an off-image box must not become a false valid
    target at the image edge. Invalid numbers/containers raise ValueError.
    """
    if not isinstance(result, dict):
        raise ValueError('OCR result must be an object')
    image_width, image_height = _number(width, 'width'), _number(height, 'height')
    if image_width <= 0 or image_height <= 0:
        raise ValueError('Image dimensions must be positive')
    angle = result.get('text_angle')
    degrees = 0.0 if angle is None else _number(angle, 'text_angle')
    # Reduction also prevents overflow when converting finite degrees to radians.
    degrees = math.remainder(degrees, 360.0)
    rotate = degrees != 0 and result.get('boxes_coordinate_space') != 'source'
    radians = math.radians(degrees)
    cosine, sine = math.cos(radians), math.sin(radians)
    center_x, center_y = image_width / 2, image_height / 2
    restored = deepcopy(result)

    def restore_box(box: dict) -> None:
        left, top, right, bottom = _bounds(box)
        if not rotate:
            return
        corners = []
        for x, y in ((left, top), (right, top), (right, bottom), (left, bottom)):
            dx, dy = x - center_x, y - center_y
            corners.append((center_x + cosine * dx - sine * dy,
                            center_y + sine * dx + cosine * dy))
        if not all(math.isfinite(value) for point in corners for value in point):
            raise ValueError('Restored OCR corners exceed finite coordinates')
        _set_bounds(box, (min(x for x, _ in corners), min(y for _, y in corners),
                          max(x for x, _ in corners), max(y for _, y in corners)))

    lines = restored.get('lines', [])
    if not isinstance(lines, list):
        raise ValueError('OCR lines must be an array')
    for line in lines:
        if not isinstance(line, dict):
            raise ValueError('OCR line must be an object')
        words = line.get('words', [])
        if words is None:
            words = []
        if not isinstance(words, list):
            raise ValueError('OCR words must be an array')
        if words:
            if any(field in line for field in _BOX_FIELDS):
                _bounds(line)
            for word in words:
                restore_box(word)
            bounds = [_bounds(word) for word in words]
            _set_bounds(line, (min(box[0] for box in bounds), min(box[1] for box in bounds),
                               max(box[2] for box in bounds), max(box[3] for box in bounds)))
        else:
            restore_box(line)
    restored.setdefault('text_angle', None)
    restored['boxes_coordinate_space'] = 'source'
    return restored
