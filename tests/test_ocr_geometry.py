from copy import deepcopy
import math

import pytest

from src.ocr_geometry import restore_ocr_geometry


def rect(x=60, y=30, width=10, height=5, **extra):
    return dict(x=x, y=y, width=width, height=height, **extra)


def coordinates(box):
    return tuple(box[field] for field in ('x', 'y', 'width', 'height'))


@pytest.mark.parametrize('angle,expected', [
    (90, (115, 60, 5, 10)),
    (-90, (80, 30, 5, 10)),
])
def test_quarter_turn_is_clockwise_in_downward_y_source_pixels(angle, expected):
    # Non-square image verifies the actual center (100, 50), not the origin
    # or the rectangle center. At +90, (110,30) becomes (120,60).
    result = restore_ocr_geometry({'text_angle': angle, 'lines': [rect(110, 30)]}, 200, 100)
    assert coordinates(result['lines'][0]) == pytest.approx(expected)
    assert result['text_angle'] == angle
    assert result['boxes_coordinate_space'] == 'source'


def test_five_degree_rotation_matches_independently_computed_corner_bounds():
    result = restore_ocr_geometry({'text_angle': 5, 'lines': [rect()]}, 100, 100)
    # For +5 degrees, extrema come from different corners of this rectangle.
    cosine, sine = math.cos(math.radians(5)), math.sin(math.radians(5))
    expected = (50 + 10 * cosine + 15 * sine, 50 + 10 * sine - 20 * cosine,
                10 * cosine + 5 * sine, 10 * sine + 5 * cosine)
    assert coordinates(result['lines'][0]) == pytest.approx(expected)


def test_line_is_union_of_restored_words_and_retains_metadata_without_mutation():
    words = [rect(60, 20, text='first', confidence=.8), rect(80, 30, text='second', token=2)]
    original = {'status': 'ready', 'text_angle': 5, 'language': 'synthetic',
                'lines': [rect(60, 20, 30, 15, text='first second', words=words)],
                'metadata': {'nested': [1, 2]}}
    before = deepcopy(original)
    result = restore_ocr_geometry(original, 100, 100)
    line = result['lines'][0]
    converted = [restore_ocr_geometry({'text_angle': 5, 'lines': [word]}, 100, 100)['lines'][0] for word in words]
    assert line['words'] == converted
    left, top = min(word['x'] for word in converted), min(word['y'] for word in converted)
    right = max(word['x'] + word['width'] for word in converted)
    bottom = max(word['y'] + word['height'] for word in converted)
    assert coordinates(line) == pytest.approx((left, top, right - left, bottom - top))
    large_box = restore_ocr_geometry({'text_angle': 5, 'lines': [rect(60, 20, 30, 15)]}, 100, 100)['lines'][0]
    assert line['width'] < large_box['width']
    assert line['height'] == pytest.approx(large_box['height'])
    assert original == before
    result['metadata']['nested'].append(3)
    assert original == before
    assert line['text'] == 'first second' and line['words'][0]['confidence'] == .8


@pytest.mark.parametrize('angle', [None, 0, 0.0])
def test_absent_or_zero_angle_keeps_geometry_and_all_source_fields(angle):
    original = {'text_angle': angle, 'lines': [rect(text='unchanged', words=[])]}
    result = restore_ocr_geometry(original, 100, 100)
    assert result['lines'] == original['lines']
    assert result['text_angle'] == angle
    assert result is not original and result['lines'][0] is not original['lines'][0]


def test_source_marker_prevents_a_second_rotation_and_envelope_growth():
    original = {'text_angle': 5, 'lines': [rect(words=[rect()])]}
    first = restore_ocr_geometry(original, 100, 100)
    second = restore_ocr_geometry(first, 100, 100)
    assert second == first and second is not first


def test_rectangles_outside_image_are_not_clamped_into_actionable_edges():
    original = {'text_angle': 90, 'lines': [rect(-20, -20, 10, 10)]}
    result = restore_ocr_geometry(original, 100, 100)
    assert coordinates(result['lines'][0]) == pytest.approx((110, -20, 10, 10))


@pytest.mark.parametrize('value', [float('nan'), float('inf'), -float('inf'), True, '5'])
def test_invalid_angles_fail_closed(value):
    with pytest.raises(ValueError):
        restore_ocr_geometry({'text_angle': value, 'lines': [rect()]}, 100, 100)


@pytest.mark.parametrize('width,height', [(0, 100), (-1, 100), (100, float('inf')), (True, 100)])
def test_invalid_image_dimensions_fail_closed(width, height):
    with pytest.raises(ValueError):
        restore_ocr_geometry({'text_angle': 5, 'lines': [rect()]}, width, height)


@pytest.mark.parametrize('fields', [{'x': float('nan')}, {'y': float('inf')}, {'width': -1},
                                    {'height': -1}, {'width': '10'}, {'x': True},
                                    {'x': 1.7e308, 'width': 1.7e308}])
def test_invalid_line_or_word_rectangles_fail_closed(fields):
    bad = {**rect(), **fields}
    for line in (bad, rect(words=[bad])):
        with pytest.raises(ValueError):
            restore_ocr_geometry({'text_angle': 5, 'lines': [line]}, 100, 100)


@pytest.mark.parametrize('lines', [None, {}, [None], [rect(words={})], [rect(words=[None])]])
def test_invalid_geometry_containers_fail_closed(lines):
    with pytest.raises(ValueError):
        restore_ocr_geometry({'text_angle': 5, 'lines': lines}, 100, 100)
