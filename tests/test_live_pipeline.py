from unittest.mock import Mock
import pytest
from src.events import ChatEvent
from src.live_pipeline import LiveEventSink


def test_failed_index_retries_even_after_csv_was_written():
    persist = Mock(side_effect=[True, False])
    update = Mock(side_effect=[OSError("index unavailable"), None])
    notify = Mock()
    sink = LiveEventSink(persist, update, notify)
    event = ChatEvent(id="1", occurred_at="2026-11-03T12:00:00+08:00", role="persona", conversation_id="a", text="test")
    with pytest.raises(OSError):
        sink(event)
    sink(event)
    sink(event)
    assert persist.call_count == 2
    assert update.call_count == 2
    notify.assert_called_once_with(event)


def test_failed_persistence_is_not_acknowledged():
    persist = Mock(side_effect=[OSError("disk full"), True])
    update = Mock()
    sink = LiveEventSink(persist, update)
    event = ChatEvent(id="1", occurred_at="2026-11-03T12:00:00+08:00", role="persona", text="test")
    with pytest.raises(OSError):
        sink(event)
    update.assert_not_called()
    sink(event)
    update.assert_called_once()
