from __future__ import annotations

import tempfile
import time
import unittest
from pathlib import Path

from src.events import ChatEvent
from src.live_alerts import LiveAlertAnalyzer, LiveAlertEngine, LiveAlertStore


class FakeClient:
    def __init__(self, result: dict) -> None:
        self.result = result
        self.calls = []

    def chat_json(self, messages, *, model=None, temperature=0.2):
        self.calls.append(messages)
        return self.result


class LiveAlertTests(unittest.TestCase):
    def test_private_multi_message_request_extracts_action_and_deadline(self) -> None:
        analyzer = LiveAlertAnalyzer(local_sender_name="柒缪")
        result = analyzer.analyze(
            "项目私聊",
            [
                {"time": "2026-08-26 10:00:00", "sender": "小王", "content": "合同我改完了"},
                {"time": "2026-08-26 10:00:03", "sender": "小王", "content": "麻烦你明天上午确认一下，可以吗？"},
            ],
        )
        self.assertTrue(result["related_to_me"])
        self.assertTrue(result["action_required"])
        self.assertTrue(result["reply_needed"])
        self.assertEqual(result["urgency"], "medium")
        self.assertIn("明天上午", result["actions"][0]["deadline"])

    def test_generic_group_request_is_not_assigned_to_me(self) -> None:
        analyzer = LiveAlertAnalyzer(local_sender_name="柒缪")
        result = analyzer.analyze(
            "项目群",
            [
                {
                    "time": "2026-08-26 10:00:00",
                    "sender": "负责人",
                    "content": "请大家今天把周报交一下",
                    "is_group": True,
                }
            ],
        )
        self.assertFalse(result["related_to_me"])
        self.assertFalse(result["action_required"])
        self.assertFalse(result["alert_worthy"])

    def test_group_mention_is_related(self) -> None:
        analyzer = LiveAlertAnalyzer(local_sender_name="柒缪")
        result = analyzer.analyze(
            "项目群",
            [
                {
                    "time": "2026-08-26 10:00:00",
                    "sender": "负责人",
                    "content": "@柒缪 麻烦今天确认发布清单",
                    "is_group": True,
                }
            ],
        )
        self.assertTrue(result["related_to_me"])
        self.assertTrue(result["action_required"])

    def test_ai_result_is_normalized_and_receives_all_messages(self) -> None:
        client = FakeClient(
            {
                "related_to_me": True,
                "relation_reason": "明确要求我确认",
                "impact": "negative",
                "urgency": "critical",
                "summary": "发布存在阻塞，需要立即确认",
                "action_required": True,
                "actions": [{"description": "确认发布阻塞", "owner": "我", "confidence": 3}],
                "reply_needed": True,
                "suggested_response_window": "立即",
                "confidence": 0.91,
            }
        )
        analyzer = LiveAlertAnalyzer(local_sender_name="我", client_factory=lambda: client)
        result = analyzer.analyze(
            "研发群",
            [
                {"sender": "我", "content": "我先部署", "is_mine": True},
                {"sender": "同事", "content": "先别发，线上报错了", "is_group": True},
            ],
        )
        self.assertEqual(result["analysis_source"], "ai")
        self.assertEqual(result["impact"], "negative")
        self.assertEqual(result["actions"][0]["confidence"], 1.0)
        self.assertIn("线上报错了", client.calls[0][1]["content"])

    def test_store_deduplicates_and_updates_status(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            store = LiveAlertStore(Path(directory) / "alerts.json")
            first = store.upsert({"fingerprint": "same", "summary": "first", "alert_worthy": True})
            second = store.upsert({"fingerprint": "same", "summary": "updated", "alert_worthy": True})
            self.assertEqual(first["id"], second["id"])
            self.assertEqual(len(store.list()), 1)
            updated = store.update_status(first["id"], "dismissed")
            self.assertEqual(updated["status"], "dismissed")
            self.assertEqual(store.list(), [])

    def test_store_updates_overlapping_conversation_window(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            store = LiveAlertStore(Path(directory) / "alerts.json")
            first = store.upsert(
                {
                    "fingerprint": "window-1",
                    "conversation": "项目群",
                    "context_message_ids": ["m1", "m2"],
                    "summary": "first",
                    "alert_worthy": False,
                }
            )
            second = store.upsert(
                {
                    "fingerprint": "window-2",
                    "conversation": "项目群",
                    "context_message_ids": ["m2", "m3"],
                    "summary": "updated",
                    "alert_worthy": True,
                }
            )
            self.assertEqual(first["id"], second["id"])
            self.assertEqual(second["status"], "new")
            self.assertEqual(store.list()[0]["summary"], "updated")

    def test_engine_debounces_two_messages_into_one_analysis(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            context = [
                {"id": "m1", "time": "2026-08-26 10:00:00", "sender": "小王", "content": "先看第一版"},
                {"id": "m2", "time": "2026-08-26 10:00:01", "sender": "小王", "content": "麻烦明天确认"},
            ]
            store = LiveAlertStore(Path(directory) / "alerts.json")
            engine = LiveAlertEngine(
                store=store,
                analyzer=LiveAlertAnalyzer(local_sender_name="我"),
                context_provider=lambda _conversation: context,
                debounce_seconds=0.05,
            )
            engine.start()
            try:
                for message_id in ("m1", "m2"):
                    engine.enqueue(
                        ChatEvent(
                            id=message_id,
                            occurred_at="2026-08-26 10:00:00",
                            role="persona",
                            sender="小王",
                            conversation="小王",
                            text="消息",
                        )
                    )
                deadline = time.time() + 2
                while time.time() < deadline and not store.list():
                    time.sleep(0.02)
                items = store.list()
                self.assertEqual(len(items), 1)
                self.assertEqual(items[0]["message_count"], 2)
                self.assertEqual(items[0]["trigger_message_ids"], ["m1", "m2"])
            finally:
                engine.stop()


if __name__ == "__main__":
    unittest.main()
