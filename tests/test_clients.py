from __future__ import annotations

import unittest

from src.agent_clients import create_ai_client, provider_model
from src.llm import OpenAICompatibleClient, _parse_json_response


class ClientTests(unittest.TestCase):
    def test_local_openai_compatible_provider_is_configuration_only(self) -> None:
        config = {
            "ai": {
                "providers": {
                    "ollama": {
                        "model": "qwen3:8b",
                        "base_url": "http://127.0.0.1:11434/v1",
                        "extra_body": {"chat_template_kwargs": {"enable_thinking": False}},
                    }
                }
            }
        }
        client = create_ai_client(config, provider="ollama", model="fallback")
        self.assertIsInstance(client, OpenAICompatibleClient)
        self.assertEqual(client.model, "qwen3:8b")
        self.assertFalse(client.extra_body["chat_template_kwargs"]["enable_thinking"])
        self.assertEqual(provider_model(config, provider="ollama", deep=False), "qwen3:8b")

    def test_json_parser_accepts_fenced_or_prefixed_output(self) -> None:
        self.assertEqual(_parse_json_response("```json\n{\"ok\": true}\n```"), {"ok": True})
        self.assertEqual(_parse_json_response("```JSON\n{\"ok\": true}\n```"), {"ok": True})
        self.assertEqual(_parse_json_response("前缀文本 {\"ok\": true} 后缀"), {"ok": True})

    def test_openai_compatible_provider_keeps_extra_body_options(self) -> None:
        client = OpenAICompatibleClient(
            model="qwen3:8b",
            base_url="http://127.0.0.1:11434/v1",
            extra_body={"chat_template_kwargs": {"enable_thinking": False}},
        )
        self.assertEqual(client.extra_body["chat_template_kwargs"]["enable_thinking"], False)


if __name__ == "__main__":
    unittest.main()
