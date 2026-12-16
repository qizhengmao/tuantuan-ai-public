from __future__ import annotations

import unittest

from src.chat import simulate_chat_reply
from src.parse import Message


class RecordingClient:
    def __init__(self) -> None:
        self.messages = []

    def chat_json(self, messages, **kwargs):
        self.messages = messages
        return {"suggested_reply": "收到，我晚点看"}


class ChatSuggestionTests(unittest.TestCase):
    def test_prompt_prioritizes_my_persona_and_per_person_reply_style(self) -> None:
        client = RecordingClient()
        result = simulate_chat_reply(
            person="朋友",
            user_message="文件看了吗",
            client=client,
            model="test-model",
            my_persona={"overview": "直接、简短"},
            my_slang_dictionary={"items": [{"phrase": "收到～"}]},
            my_reply_samples=[
                Message("2026-08-10 10:00", "我", "text", "收到，晚点看", "朋友")
            ],
        )
        prompt = client.messages[-1]["content"]
        self.assertEqual(result["suggested_reply"], "收到，我晚点看")
        self.assertIn("用户本人的人格", prompt)
        self.assertIn("直接、简短", prompt)
        self.assertIn("收到～", prompt)
        self.assertIn("收到，晚点看", prompt)
        self.assertIn("最高优先级证据", prompt)


if __name__ == "__main__":
    unittest.main()
