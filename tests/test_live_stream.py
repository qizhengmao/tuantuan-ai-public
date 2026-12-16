import asyncio
from src.events import ChatEvent
from src.live_stream import MessageStream


def test_stream_notifies_without_disclosing_content_and_cleans_up():
    async def run():
        stream = MessageStream()
        events = stream.events()
        assert '"revision": 0' in await anext(events)
        for index in range(10):
            stream.publish(ChatEvent(id=str(index), occurred_at="2026-11-03", role="persona", text="private body"))
        await asyncio.sleep(0)
        result = await anext(events)
        assert '"revision": 10' in result
        assert "private body" not in result
        await events.aclose()
        assert not stream._subscribers
    asyncio.run(run())


def test_metadata_change_invalidates_without_fabricating_a_message():
    async def run():
        stream = MessageStream()
        events = stream.events()
        await anext(events)
        stream.publish_state_change("conversations")
        await asyncio.sleep(0)
        result = await anext(events)
        assert '"kind": "conversations"' in result
        assert '"revision": 1' in result
        assert "message_id" not in result and "conversation_id" not in result
        await events.aclose()
    asyncio.run(run())
