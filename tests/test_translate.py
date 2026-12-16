from __future__ import annotations

import unittest

from src.parse import Message
from src.translate import translate_message


class RecordingClient:
    def __init__(self) -> None:
        self.messages = []

    def chat_json(self, messages, **kwargs):
        self.messages = messages
        return {"likely_meaning": "status request", "suggested_reply": "I will update you later."}


class MeaningAndReplyTests(unittest.TestCase):
    def test_analysis_combines_both_people_and_my_reply_style(self) -> None:
        client = RecordingClient()
        result = translate_message(
            "Any update?",
            person="Friend",
            client=client,
            model="test-model",
            persona={"overview": "prefers direct answers"},
            slang_dictionary={"items": [{"phrase": "Any update"}]},
            my_persona={"overview": "brief replies"},
            my_slang_dictionary={"items": [{"phrase": "update later"}]},
            my_reply_samples=[Message("1", "Me", "text", "I will check and update later", "Friend")],
            accepted_reply_samples=["Got it, I will handle it"],
            recent_messages=[Message("2", "Friend", "text", "Any update?", "Friend")],
        )
        prompt = client.messages[-1]["content"]
        self.assertEqual(result["suggested_reply"], "I will update you later.")
        self.assertIn("prefers direct answers", prompt)
        self.assertIn("brief replies", prompt)
        self.assertIn("update later", prompt)
        self.assertIn("I will check and update later", prompt)
        self.assertIn("Got it, I will handle it", prompt)


if __name__ == "__main__":
    unittest.main()
