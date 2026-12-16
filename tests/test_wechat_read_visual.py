from copy import deepcopy
import sys
from types import SimpleNamespace
from unittest.mock import Mock, call, patch

from PIL import Image, ImageDraw
import pytest

from src.wechat_reader import ReadNotSupported, ReadNotVisible, ReadTargetChanged
from src.wechat_read_visual import ReadVisualRepaint, WindowsVisibleReadAdapter, _avatar_spans, _ink_spans, _match_title
from src.windows_focus import WindowActivationError


LAYOUT = {'left': 60, 'right': 320, 'top': 80, 'bottom': 500,
          'text_left': 118, 'text_right': 311, 'scale': 1.0}
GEOMETRY = {'window_id': (1, 2, 123.0, 'synthetic-process'), 'width': 900,
            'height': 600, 'dpi': 96, 'left': 10, 'top': 20}
TARGET = {'scope': 'scope-a', 'account_id': 'owner-a', 'conversation_id': 'peer-a',
          'label': 'Alice', 'unique_label': True}
AVATARS = [(105, 140)]


def line(text='Alice', *, x=118, y=110, width=60, height=14):
    return dict(text=text, x=x, y=y, width=width, height=height)


def adapter():
    # Constructor and all native/OCR entry points stay unused in these tests.
    value = WindowsVisibleReadAdapter.__new__(WindowsVisibleReadAdapter)
    value._deadline = None
    value._source_guard = None
    value._search_cache = None
    return value


def test_title_requires_exact_label_but_accepts_cjk_ocr_spacing():
    assert _match_title([line()], 'Alice', LAYOUT, [(110, 123)], AVATARS) == (148, 117)
    assert _match_title([line('合 成 名')], '合成名', LAYOUT, [(110, 123)], AVATARS) == (148, 117)
    for text in ('Al1ce', 'Alic', 'alice', 'Alice team', 'prefix Alice'):
        with pytest.raises(ReadNotVisible):
            _match_title([line(text)], 'Alice', LAYOUT, [(110, 123)], AVATARS)


def test_preview_is_rejected_even_when_ocr_missed_actual_title():
    image = Image.new('RGB', (900, 600), 'white')
    draw = ImageDraw.Draw(image)
    draw.rectangle((118, 110, 145, 122), fill='black')
    draw.rectangle((118, 135, 155, 145), fill='black')
    spans = _ink_spans(image, LAYOUT)
    assert spans == [(110, 122), (135, 145)]
    with pytest.raises(ReadNotVisible):
        _match_title([line(y=135, height=11)], 'Alice', LAYOUT, spans, AVATARS)


def test_narrow_dot_title_missed_by_pixel_detector_does_not_promote_preview():
    image = Image.new('RGB', (900, 600), 'white')
    draw = ImageDraw.Draw(image)
    draw.rectangle((118, 119, 119, 121), fill='black')
    draw.rectangle((118, 135, 160, 145), fill='black')
    draw.rectangle((72, 105, 107, 140), fill='blue')
    spans = _ink_spans(image, LAYOUT)
    assert spans == [(135, 145)]  # The real two-pixel title escaped detection.
    avatars = _avatar_spans(image, LAYOUT)
    assert avatars == AVATARS
    with pytest.raises(ReadNotVisible):
        _match_title([line(y=135, width=85, height=11)], 'Alice', LAYOUT, spans, avatars)


def test_title_without_independent_avatar_row_evidence_is_rejected():
    with pytest.raises(ReadNotVisible):
        _match_title([line()], 'Alice', LAYOUT, [(110, 123)], [])


def search_placeholder_image():
    image = Image.new('RGB', (900, 600), 'white')
    ImageDraw.Draw(image).rectangle((103, 50, 113, 52), fill=(150, 150, 150))
    return image


def test_light_search_placeholder_is_supported_and_cache_is_geometry_bound():
    value = adapter()
    image = search_placeholder_image()
    value._verify_normal_list(image, GEOMETRY, LAYOUT)
    first = value._search_cache
    value._verify_normal_list(image, GEOMETRY, LAYOUT)
    assert value._search_cache == first
    value._verify_normal_list(image, {**GEOMETRY, 'left': GEOMETRY['left'] + 1}, LAYOUT)
    assert value._search_cache != first


@pytest.mark.parametrize('rectangle', [(120, 48, 140, 56), (125, 44, 125, 63)])
def test_search_query_or_caret_invalidates_previously_verified_pixel_cache(rectangle):
    value = adapter()
    image = search_placeholder_image()
    value._verify_normal_list(image, GEOMETRY, LAYOUT)
    verified = value._search_cache
    ImageDraw.Draw(image).rectangle(rectangle, fill='black')
    with pytest.raises(ReadNotSupported):
        value._verify_normal_list(image, GEOMETRY, LAYOUT)
    assert value._search_cache == verified


@pytest.mark.parametrize('background', ['black', 'white'])
def test_dark_or_blank_search_without_placeholder_is_unsupported(background):
    value = adapter()
    with pytest.raises(ReadNotSupported):
        value._verify_normal_list(Image.new('RGB', (900, 600), background), GEOMETRY, LAYOUT)
    assert value._search_cache is None


def test_two_matching_visible_titles_are_rejected():
    with pytest.raises(ReadNotVisible):
        _match_title([line(), line(y=180)], 'Alice', LAYOUT, [(110, 123), (180, 193)], [*AVATARS, (175, 210)])


@pytest.mark.parametrize('candidate,label,spans', [
    (line('Alice…'), 'Alice…', [(110, 123)]),
    (line('Alice...'), 'Alice...', [(110, 123)]),
    (line(width=147), 'Alice', [(110, 123)]),
    (line(x=140), 'Alice', [(110, 123)]),
    (line(y=82), 'Alice', [(82, 95)]),
    (line(y=111, height=4), 'Alice', [(111, 114)]),
    (line(height=30), 'Alice', [(110, 139)]),
    (line(), 'Alice', []),
])
def test_clipped_truncated_merged_or_unmatched_title_cannot_be_clicked(candidate, label, spans):
    with pytest.raises(ReadNotVisible):
        _match_title([candidate], label, LAYOUT, spans, AVATARS)


@pytest.mark.parametrize('change', ['geometry', 'pane', 'header'])
def test_witness_rejects_window_pane_or_header_change(change):
    value = adapter()
    original = Image.new('RGB', (900, 600), 'white')
    witness = {'layout': LAYOUT, 'token': value._token(original, GEOMETRY, LAYOUT)}
    current, geometry = original.copy(), deepcopy(GEOMETRY)
    if change == 'geometry':
        geometry['left'] += 1
    else:
        current.putpixel((150, 150) if change == 'pane' else (400, 40), (0, 0, 0))
    value._snapshot = Mock(return_value=(current, geometry))
    with pytest.raises(ReadTargetChanged):
        value._assert_token(witness)


def test_chat_body_repaint_does_not_rebind_list_or_header_witness():
    value = adapter()
    image = Image.new('RGB', (900, 600), 'white')
    witness = {'layout': LAYOUT, 'token': value._token(image, GEOMETRY, LAYOUT)}
    image.putpixel((500, 300), (0, 0, 0))
    value._snapshot = Mock(return_value=(image, GEOMETRY))
    value._assert_token(witness)


def test_source_guard_required_and_expired_deadline_stops_before_query():
    value = adapter()
    with pytest.raises(ReadNotSupported):
        value._guard()
    value._source_guard = Mock(return_value=TARGET)
    value._deadline = 10
    with patch('src.wechat_read_visual.time.monotonic', return_value=10):
        with pytest.raises(ReadNotVisible):
            value._guard()
    value._source_guard.assert_not_called()


def mocked_activation(states):
    value = adapter()
    value._click_verified = Mock(return_value=True)
    value._header_state = Mock(side_effect=states)
    value._guard = Mock()
    value._inspect_visible = Mock(return_value={'fresh': True})
    return value


def test_empty_header_allows_one_retry_bound_to_a_fresh_witness():
    value = mocked_activation(['empty', 'target'])
    original = {'original': True}
    value.activate(original, TARGET)
    assert value._click_verified.call_args_list == [call(original, TARGET), call({'fresh': True}, TARGET)]
    value._guard.assert_called_once_with()
    value._inspect_visible.assert_called_once_with(TARGET)


def test_another_header_is_never_retried():
    value = mocked_activation(['different'])
    with pytest.raises(ReadTargetChanged):
        value.activate({'original': True}, TARGET)
    assert value._click_verified.call_count == 1
    value._inspect_visible.assert_not_called()


def test_empty_header_retry_is_bounded_to_two_clicks():
    value = mocked_activation(['empty', 'empty'])
    with pytest.raises(ReadTargetChanged):
        value.activate({'original': True}, TARGET)
    assert value._click_verified.call_count == 2
    value._inspect_visible.assert_called_once_with(TARGET)


def test_source_change_after_first_empty_header_prevents_second_click():
    value = mocked_activation(['empty'])
    value._guard.side_effect = ReadTargetChanged('synthetic source change')
    with pytest.raises(ReadTargetChanged):
        value.activate({'original': True}, TARGET)
    assert value._click_verified.call_count == 1
    value._inspect_visible.assert_not_called()


def test_no_click_because_source_is_already_read_never_reopens_header():
    value = mocked_activation([])
    value._click_verified.return_value = False
    value.activate({'original': True}, TARGET)
    value._header_state.assert_not_called()
    value._inspect_visible.assert_not_called()


def test_header_ocr_keeps_context_but_excludes_titlebar_and_body_text():
    value = adapter()
    image = Image.new('RGB', (900, 600), 'white')
    value._snapshot = Mock(return_value=(image, GEOMETRY))
    value._ocr = Mock(return_value=[line('titlebar', y=5), line('Alice', y=50), line('body', y=82)])
    assert value._header_state({'layout': LAYOUT}, TARGET) == 'target'
    assert value._ocr.call_args.args[1][1] == 0
    # A matching word outside the actual title band cannot identify a chat.
    value._ocr.return_value = [line('Alice', y=5), line('Someone else', y=50)]
    assert value._header_state({'layout': LAYOUT}, TARGET) == 'different'


def test_header_with_an_extra_punctuation_glyph_is_not_guessed_into_a_match():
    value = adapter()
    image = Image.new('RGB', (900, 600), 'white')
    value._snapshot = Mock(return_value=(image, GEOMETRY))
    value._ocr = Mock(return_value=[line('《 Alice', y=50)])
    assert value._header_state({'layout': LAYOUT}, TARGET) == 'different'


def test_other_rows_can_repaint_but_target_identity_region_cannot():
    value = adapter()
    image = Image.new('RGB', (900, 600), 'white')
    target_box = (60, 100, 310, 155)
    witness = {'layout': LAYOUT, 'target_box': target_box,
               'token': value._token(image, GEOMETRY, LAYOUT, target_box)}
    changed = image.copy()
    changed.putpixel((170, 350), (0, 0, 0))  # Unrelated row hover/new message.
    value._snapshot = Mock(return_value=(changed, GEOMETRY))
    value._assert_token(witness)
    changed.putpixel((170, 120), (0, 0, 0))
    with pytest.raises(ReadTargetChanged):
        value._assert_token(witness)


def test_expected_unread_badge_repaint_does_not_invalidate_post_click_header():
    value = adapter()
    before = Image.new('RGB', (900, 600), 'white')
    after = before.copy()
    after.putpixel((100, 110), (255, 0, 0))
    value._snapshot = Mock(side_effect=[(before, GEOMETRY), (after, GEOMETRY)])
    value._ocr = Mock(return_value=[line('Alice', y=50)])
    assert value._header_state({'layout': LAYOUT, 'geometry': GEOMETRY}, TARGET) == 'target'


def test_empty_chat_ignores_caption_tint_but_not_unrecognized_title_ink():
    value = adapter()
    image = Image.new('RGB', (900, 600), (250, 250, 250))
    ImageDraw.Draw(image).rectangle((320, 0, 899, 32), fill=(208, 212, 188))
    value._snapshot = Mock(return_value=(image, GEOMETRY))
    value._ocr = Mock(return_value=[])
    assert value._header_state({'layout': LAYOUT}, TARGET) == 'empty'
    image.putpixel((370, 50), (20, 20, 20))
    assert value._header_state({'layout': LAYOUT}, TARGET) == 'different'


@pytest.fixture
def scroll_api(monkeypatch):
    cursor = [(0, 0)]
    api = SimpleNamespace(SetCursorPos=Mock(side_effect=lambda point: cursor.__setitem__(0, point)),
                          GetCursorPos=Mock(side_effect=lambda: cursor[0]), mouse_event=Mock())
    monkeypatch.setitem(sys.modules, 'win32api', api)
    monkeypatch.setitem(sys.modules, 'win32con', SimpleNamespace(MOUSEEVENTF_WHEEL=0x0800, SPI_GETWHEELSCROLLLINES=104))
    monkeypatch.setitem(sys.modules, 'win32gui', SimpleNamespace(SystemParametersInfo=Mock(return_value=3)))
    monkeypatch.setattr('src.wechat_read_visual._layout', lambda image, geometry: dict(LAYOUT))
    monkeypatch.setattr('src.wechat_read_visual.time.sleep', lambda seconds: None)
    return api


def scroll_witness(value, image):
    return {'geometry': GEOMETRY, 'layout': LAYOUT, 'token': value._scroll_token(image, GEOMETRY, LAYOUT)}


def test_scroll_allows_unrelated_rows_to_repaint_but_preserves_source_and_mouse_checks(scroll_api):
    value = adapter()
    initial = search_placeholder_image()
    first, second = initial.copy(), initial.copy()
    first.putpixel((200, 250), (0, 0, 0))
    second.putpixel((80, 105), (240, 240, 240))  # Hover after moving pointer.
    second.putpixel((200, 320), (0, 0, 0))  # Another row repaints meanwhile.
    value._snapshot = Mock(side_effect=[(first, GEOMETRY), (second, GEOMETRY)])
    value._guard = Mock()
    value._scroll(scroll_witness(value, initial), 1, 2)
    assert value._guard.call_count == 2
    scroll_api.GetCursorPos.assert_called_once_with()
    scroll_api.mouse_event.assert_called_once_with(0x0800, 0, 0, 240, 0)


@pytest.mark.parametrize('change', ['header', 'controls', 'geometry', 'layout'])
def test_scroll_rejects_changed_controls_header_geometry_or_layout_before_wheel(scroll_api, change):
    value = adapter()
    initial, changed = search_placeholder_image(), search_placeholder_image()
    geometry = deepcopy(GEOMETRY)
    if change == 'header':
        changed.putpixel((400, 40), (0, 0, 0))
    elif change == 'controls':
        changed.putpixel((80, 25), (0, 0, 0))
    elif change == 'geometry':
        geometry['left'] += 1
    value._snapshot = Mock(side_effect=[(initial, GEOMETRY), (changed, geometry)])
    value._guard = Mock()
    with patch('src.wechat_read_visual._layout', side_effect=[dict(LAYOUT),
            {**LAYOUT, 'right': 321} if change == 'layout' else dict(LAYOUT)]):
        with pytest.raises(ReadTargetChanged):
            value._scroll(scroll_witness(value, initial), 1)
    scroll_api.mouse_event.assert_not_called()


def test_scroll_revalidates_normal_list_even_when_control_token_matches(scroll_api):
    value = adapter()
    image = search_placeholder_image()
    image.putpixel((125, 50), (0, 0, 0))  # Search query/caret before witness creation.
    value._snapshot = Mock(return_value=(image, GEOMETRY))
    value._guard = Mock()
    with pytest.raises(ReadNotSupported):
        value._scroll(scroll_witness(value, image), 1)
    scroll_api.SetCursorPos.assert_not_called()
    scroll_api.mouse_event.assert_not_called()


@pytest.mark.parametrize('change', ['source', 'pointer'])
def test_scroll_never_emits_wheel_after_source_or_pointer_changes(scroll_api, change):
    value = adapter()
    image = search_placeholder_image()
    value._snapshot = Mock(return_value=(image, GEOMETRY))
    value._guard = Mock(side_effect=[None, ReadTargetChanged('synthetic source change')] if change == 'source' else None)
    if change == 'pointer':
        scroll_api.GetCursorPos.side_effect = lambda: (999, 999)
    with pytest.raises(ReadTargetChanged):
        value._scroll(scroll_witness(value, image), 1)
    scroll_api.mouse_event.assert_not_called()


def test_reaching_top_compares_list_content_not_the_unchanged_navigation_token(scroll_api):
    value = adapter()
    first, moved = search_placeholder_image(), search_placeholder_image()
    moved.putpixel((200, 200), (0, 0, 0))
    assert value._scroll_token(first, GEOMETRY, LAYOUT) == value._scroll_token(moved, GEOMETRY, LAYOUT)
    value._snapshot = Mock(side_effect=[(image, GEOMETRY) for image in (first, first, moved, moved, moved)])
    value._guard = Mock()
    value.backend = Mock()
    value._scroll = Mock()
    found = {'synthetic': 'target witness'}
    value._inspect_visible = Mock(side_effect=[ReadNotVisible('synthetic hidden target'), found])
    assert value.inspect({**TARGET, 'session_count': 1}) == found
    assert value._scroll.call_count == 2  # First scroll moved; second was stationary.
    assert all(item.args[1] == 1 for item in value._scroll.call_args_list)


def test_reaching_top_remains_bounded_when_list_content_never_stops_changing(scroll_api):
    value = adapter()
    counter = [0]
    def snapshot():
        image = search_placeholder_image()
        counter[0] += 1
        image.putpixel((200, 200), (counter[0], 0, 0))
        return image, GEOMETRY
    value._snapshot = Mock(side_effect=snapshot)
    value._guard = Mock()
    value.backend = Mock()
    value._scroll = Mock()
    value._inspect_visible = Mock(side_effect=ReadNotVisible('synthetic hidden target'))
    with pytest.raises(ReadNotVisible, match='列表顶部'):
        value.inspect({**TARGET, 'session_count': 1})
    assert value._scroll.call_count == 3


def test_focus_refusal_has_actionable_reason_and_never_starts_visual_navigation():
    value = adapter()
    value._guard = Mock()
    value.backend = Mock()
    value.backend.focus.side_effect = WindowActivationError('请先手动打开微信后重试')
    value._inspect_visible = Mock()
    with pytest.raises(ReadNotSupported, match='手动打开微信'):
        value.inspect(TARGET)
    value._inspect_visible.assert_not_called()


def visible_title_frames():
    initial = search_placeholder_image()
    draw = ImageDraw.Draw(initial)
    draw.rectangle((72, 105, 107, 140), fill='blue')
    draw.rectangle((118, 110, 145, 122), fill='black')
    repaint = initial.copy()
    repaint.putpixel((200, 120), (0, 0, 0))
    return initial, repaint


def observing_adapter(snapshots):
    value = adapter()
    value._guard = Mock()
    value._snapshot = Mock(side_effect=snapshots)
    value._ocr = Mock(return_value=[line()])
    return value


def test_pixel_repaint_gets_fresh_guard_and_ocr_then_returns_only_stable_witness(scroll_api):
    initial, repaint = visible_title_frames()
    value = observing_adapter([(image, GEOMETRY) for image in (initial, repaint, repaint, repaint)])
    with patch('src.wechat_read_visual.time.sleep') as pause:
        witness = value._inspect_visible(TARGET)
    assert value._guard.call_count == 2 and value._ocr.call_count == 2
    assert value._snapshot.call_count == 4
    pause.assert_called_once_with(.12)
    assert witness['point'] == (148, 117)
    assert witness['token'] == value._token(repaint, GEOMETRY, LAYOUT, witness['target_box'])
    scroll_api.mouse_event.assert_not_called()


def test_persistent_repaint_stops_after_three_observations_without_click(scroll_api):
    initial, repaint = visible_title_frames()
    value = observing_adapter([(image, GEOMETRY) for image in (initial, repaint) * 3])
    with patch('src.wechat_read_visual.time.sleep') as pause:
        with pytest.raises(ReadVisualRepaint):
            value._inspect_visible(TARGET)
    assert value._guard.call_count == value._ocr.call_count == 3
    assert value._snapshot.call_count == 6 and pause.call_count == 2
    scroll_api.mouse_event.assert_not_called()


@pytest.mark.parametrize('change', ['geometry', 'window'])
def test_window_or_geometry_change_is_not_classified_as_retryable_paint(scroll_api, change):
    initial, _ = visible_title_frames()
    changed = {**GEOMETRY, **({'left': 11} if change == 'geometry' else {'window_id': (9, 2, 123.0, 'synthetic-process')})}
    value = observing_adapter([(initial, GEOMETRY), (initial, changed)])
    with pytest.raises(ReadTargetChanged) as failure:
        value._inspect_visible(TARGET)
    assert type(failure.value) is ReadTargetChanged
    assert value._guard.call_count == value._ocr.call_count == 1
    assert value._snapshot.call_count == 2


def test_geometry_between_repaint_attempts_cannot_be_adopted_as_new_baseline(scroll_api):
    initial, repaint = visible_title_frames()
    value = observing_adapter([(initial, GEOMETRY), (repaint, GEOMETRY), (repaint, {**GEOMETRY, 'left': 11})])
    with pytest.raises(ReadTargetChanged) as failure:
        value._inspect_visible(TARGET)
    assert type(failure.value) is ReadTargetChanged
    assert value._guard.call_count == 2 and value._ocr.call_count == 1


def test_source_change_after_repaint_prevents_second_screenshot_or_ocr(scroll_api):
    initial, repaint = visible_title_frames()
    value = observing_adapter([(initial, GEOMETRY), (repaint, GEOMETRY)])
    value._guard.side_effect = [None, ReadTargetChanged('synthetic account switch')]
    with pytest.raises(ReadTargetChanged, match='account switch'):
        value._inspect_visible(TARGET)
    assert value._snapshot.call_count == 2 and value._ocr.call_count == 1
    scroll_api.mouse_event.assert_not_called()


def test_foreground_loss_after_repaint_is_not_retried(scroll_api):
    initial, repaint = visible_title_frames()
    value = observing_adapter([(initial, GEOMETRY), (repaint, GEOMETRY), ValueError('synthetic foreground loss')])
    with pytest.raises(ValueError, match='foreground loss'):
        value._inspect_visible(TARGET)
    assert value._guard.call_count == 2 and value._ocr.call_count == 1


def test_repaint_exception_during_actual_activation_does_not_retry_click():
    value = mocked_activation([])
    value._click_verified.side_effect = ReadVisualRepaint('synthetic post-observation repaint')
    with pytest.raises(ReadVisualRepaint):
        value.activate({'original': True}, TARGET)
    value._click_verified.assert_called_once()
    value._header_state.assert_not_called()
    value._inspect_visible.assert_not_called()
