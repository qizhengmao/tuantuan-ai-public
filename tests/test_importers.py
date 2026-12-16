from __future__ import annotations

import csv
import json
import tempfile
import unittest
from types import SimpleNamespace
from pathlib import Path

from main import run_normalize
from src.events import ChatEvent, event_from_dict
from src.importers import ImporterRegistry, load_events, register_importer
from src.parse import load_messages, message_from_event, source_requires_remote_sender


class ImporterTests(unittest.TestCase):
    def test_csv_stays_backward_compatible(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "chat.csv"
            with path.open("w", newline="", encoding="utf-8-sig") as file:
                writer = csv.DictWriter(file, fieldnames=["time", "sender", "type", "content", "conversation"])
                writer.writeheader()
                writer.writerow(
                    {
                        "time": "2025-01-01 10:00:00",
                        "sender": "我",
                        "type": "文本",
                        "content": "你好",
                        "conversation": "小明",
                    }
                )
            messages = load_messages(path, local_sender_name="我", remote_sender_name="小明")
            self.assertEqual(messages[0].content, "你好")
            self.assertEqual(messages[0].type, "文本")
            self.assertFalse(source_requires_remote_sender(path, source_format="auto"))

    def test_group_sender_prefix_is_removed_from_csv_content(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "group.csv"
            with path.open("w", newline="", encoding="utf-8-sig") as file:
                writer = csv.DictWriter(
                    file,
                    fieldnames=["time", "sender", "type", "content", "conversation"],
                )
                writer.writeheader()
                writer.writerow(
                    {
                        "time": "2025-01-01 10:00:00",
                        "sender": "wxid_member",
                        "type": "文本",
                        "content": "wxid_member:\n你好",
                        "conversation": "群聊",
                    }
                )
            messages = load_messages(path)
            self.assertEqual(messages[0].content, "你好")

    def test_group_system_row_does_not_use_room_name_as_sender(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "group-system.csv"
            with path.open("w", newline="", encoding="utf-8-sig") as file:
                writer = csv.DictWriter(
                    file,
                    fieldnames=["time", "sender", "type", "content", "conversation"],
                )
                writer.writeheader()
                writer.writerow(
                    {
                        "time": "2025-01-01 10:00:00",
                        "sender": "晓组织",
                        "type": "系统消息",
                        "content": "撤回了一条消息",
                        "conversation": "晓组织",
                    }
                )
            messages = load_messages(path, local_sender_name="我", text_only=False)
            self.assertEqual(messages[0].sender, "系统消息")

    def test_mixed_timestamp_formats_are_sorted_chronologically(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "mixed.csv"
            with path.open("w", newline="", encoding="utf-8-sig") as file:
                writer = csv.DictWriter(file, fieldnames=["time", "sender", "type", "content"])
                writer.writeheader()
                writer.writerow({"time": "1704067200", "sender": "甲", "type": "text", "content": "早"})
                writer.writerow({"time": "2024-01-01 00:00:01", "sender": "甲", "type": "text", "content": "晚"})
            messages = load_messages(path)
            self.assertEqual([message.content for message in messages], ["早", "晚"])

    def test_role_flag_csv_without_conversation_requires_remote_sender(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "chat.csv"
            with path.open("w", newline="", encoding="utf-8") as file:
                writer = csv.DictWriter(file, fieldnames=["time", "is_sender", "content"])
                writer.writeheader()
                writer.writerow({"time": "2025-01-01", "is_sender": "0", "content": "hello"})
            self.assertTrue(source_requires_remote_sender(path))
            messages = load_messages(path, remote_sender_name="小明")
            self.assertEqual(messages[0].sender, "小明")

    def test_jsonl_protocol_preserves_roles_and_media(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "history.jsonl"
            rows = [
                {
                    "id": "m-1",
                    "occurredAt": "2025-01-01T10:00:00+08:00",
                    "role": "user",
                    "type": "text",
                    "text": "hello",
                    "conversation": "小明",
                },
                {
                    "occurredAt": "2025-01-01T10:01:00+08:00",
                    "role": "persona",
                    "type": "voice",
                    "transcript": "在呢",
                    "mediaPath": "media/a.wav",
                    "conversation": "小明",
                },
            ]
            path.write_text("\n".join(json.dumps(row, ensure_ascii=False) for row in rows), encoding="utf-8")
            events = load_events(path, text_only=False)
            self.assertEqual([event.role for event in events], ["user", "persona"])
            self.assertEqual(events[1].media_path, "media/a.wav")
            messages = load_messages(path, local_sender_name="我", remote_sender_name="小明", text_only=False)
            self.assertEqual(messages[1].sender, "小明")
            self.assertEqual(messages[1].content, "在呢")
            self.assertEqual(messages[1].media_path, "media/a.wav")

    def test_registry_allows_a_custom_source(self) -> None:
        registry = ImporterRegistry()

        def loader(path: Path, **_: object) -> list[ChatEvent]:
            return [ChatEvent(occurred_at="2025-01-01", role="persona", text="custom")]

        registry.register("custom", loader, extensions=(".custom",))
        name, resolved = registry.resolve("sample.custom")
        self.assertEqual(name, "custom")
        self.assertEqual(resolved(Path("sample.custom"), local_sender_name="我", remote_sender_name=None, text_only=True)[0].text, "custom")

    def test_registry_rejects_extension_collision_without_replace(self) -> None:
        registry = ImporterRegistry()

        def loader(path: Path, **_: object) -> list[ChatEvent]:
            return []

        registry.register("first", loader, extensions=(".same",))
        with self.assertRaises(ValueError):
            registry.register("second", loader, extensions=(".same",))

    def test_json_wrapper_is_supported(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "history.json"
            path.write_text(
                json.dumps(
                    {
                        "messages": [
                            {
                                "occurredAt": "2025-01-01",
                                "role": "persona",
                                "type": "text",
                                "text": "from-json",
                            }
                        ]
                    }
                ),
                encoding="utf-8",
            )
            events = load_events(path)
            self.assertEqual(events[0].text, "from-json")

    def test_explicit_custom_format_reaches_registry_from_legacy_api(self) -> None:
        registry_name = "test_custom_protocol"

        def loader(path: Path, **_: object) -> list[ChatEvent]:
            return [
                ChatEvent(
                    occurred_at="2025-01-01T12:00:00+08:00",
                    role="assistant",
                    type="message",
                    text="from-plugin",
                    conversation="chat",
                )
            ]

        register_importer(registry_name, loader, extensions=(".chatx",))
        messages = load_messages(
            Path("not-a-real.chatx"),
            source_format=registry_name,
            local_sender_name="我",
            remote_sender_name="小明",
        )
        self.assertEqual(messages[0].sender, "chat")
        self.assertEqual(messages[0].type, "text")

    def test_role_only_event_uses_conversation_as_sender_fallback(self) -> None:
        event = ChatEvent(
            occurred_at="2025-01-01",
            role="assistant",
            type="text",
            text="hello",
            conversation="小明",
        )
        messages = message_from_event(event)
        self.assertEqual(messages.sender, "小明")

    def test_normalize_preserves_canonical_media_and_provenance(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory) / "source.jsonl"
            output = Path(directory) / "normalized.jsonl"
            source.write_text(
                json.dumps(
                    {
                        "id": "voice-1",
                        "occurredAt": "2025-01-01T10:00:00+08:00",
                        "role": "assistant",
                        "type": "voice",
                        "transcript": "到家了",
                        "mediaPath": "media/voice.wav",
                        "sourceRef": {"row": 7},
                        "conversation": "小明",
                    },
                    ensure_ascii=False,
                ),
                encoding="utf-8",
            )
            result = run_normalize(
                SimpleNamespace(
                    csv=str(source),
                    output=str(output),
                    source_format="jsonl",
                    json=True,
                ),
                {"local_sender_name": "我"},
            )
            self.assertEqual(result["event_count"], 1)
            normalized = json.loads(output.read_text(encoding="utf-8").strip())
            self.assertEqual(normalized["id"], "voice-1")
            self.assertEqual(normalized["mediaPath"], "media/voice.wav")
            self.assertEqual(normalized["sourceRef"], {"row": 7})

    def test_csv_preserves_media_path_duration_and_message_id(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "media.csv"
            with path.open("w", newline="", encoding="utf-8-sig") as file:
                writer = csv.DictWriter(
                    file,
                    fieldnames=[
                        "时间", "发送人", "类型", "内容", "会话", "message_id",
                        "media_path", "duration_seconds",
                        "transcript",
                    ],
                )
                writer.writeheader()
                writer.writerow(
                    {
                        "时间": "2026-08-13 10:00:00",
                        "发送人": "小明",
                        "类型": "语音",
                        "内容": "[语音]",
                        "会话": "小明",
                        "message_id": "voice-1",
                        "media_path": "media/voice.mp3",
                        "duration_seconds": "3.5",
                        "transcript": "我马上回来",
                    }
                )
            message = load_messages(path, text_only=False)[0]
            self.assertEqual(message.message_id, "voice-1")
            self.assertEqual(message.media_path, "media/voice.mp3")
            self.assertEqual(message.duration_seconds, 3.5)
            self.assertEqual(message.transcript, "我马上回来")
            self.assertEqual(message.sender, "小明")

    def _load_rows(self, rows: list[dict], **kwargs):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "chat.csv"
            with path.open("w", newline="", encoding="utf-8") as file:
                writer = csv.DictWriter(file, fieldnames=list(rows[0]))
                writer.writeheader()
                writer.writerows(rows)
            return load_messages(path, **kwargs)

    def test_talker_is_a_conversation_and_direction_identifies_self(self) -> None:
        messages = self._load_rows([
            {"time": "1", "talker": "朋友", "is_sender": "1.0", "content": "出站"},
            {"time": "2", "talker": "朋友", "is_sender": "0.0", "content": "入站"},
        ])
        self.assertEqual([m.sender for m in messages], ["我", "朋友"])
        self.assertEqual([m.conversation for m in messages], ["朋友", "朋友"])
        self.assertEqual([m.is_self for m in messages], [True, False])

    def test_explicit_direction_overrides_sender_label(self) -> None:
        message = self._load_rows([
            {"time": "1", "sender": "联系人", "is_sender": "true", "content": "出站", "conversation": "联系人"},
        ])[0]
        self.assertEqual(message.sender, "我")
        self.assertTrue(message.is_self)

    def test_csv_does_not_coerce_ids_or_literal_names(self) -> None:
        messages = self._load_rows([
            {"time": "1", "sender": "NA", "sender_id": "00017", "wxid": "wxid_a", "message_id": "9999999999999999999", "content": "a", "conversation": "同名"},
            {"time": "2", "sender": "NA", "sender_id": "00018", "wxid": "wxid_b", "message_id": "", "content": "b", "conversation": "同名"},
        ])
        self.assertEqual(messages[0].message_id, "9999999999999999999")
        self.assertEqual([m.sender for m in messages], ["NA", "NA"])
        self.assertEqual([m.sender_id for m in messages], ["00017", "00018"])
        self.assertEqual([m.conversation_id for m in messages], ["wxid_a", "wxid_b"])

    def test_single_peer_export_keeps_outgoing_messages_in_same_conversation(self) -> None:
        messages = self._load_rows([
            {"time": "1", "sender": "我", "content": "出站"},
            {"time": "2", "sender": "朋友", "content": "入站"},
        ])
        self.assertEqual([m.conversation for m in messages], ["朋友", "朋友"])

    def test_single_peer_inference_excludes_own_account_nickname(self) -> None:
        messages = self._load_rows([
            {"time": "1", "sender": "自己的账号昵称", "is_sender": "1", "content": "出站"},
            {"time": "2", "sender": "朋友", "is_sender": "0", "content": "入站"},
        ])
        self.assertEqual([m.conversation for m in messages], ["朋友", "朋友"])

    def test_ids_without_display_names_are_stronger_than_selected_contact(self) -> None:
        message = self._load_rows([
            {"time": "1", "sender_id": "member-a", "wxid": "group@chatroom", "is_sender": "0", "content": "hello"},
        ], remote_sender_name="当前选中联系人")[0]
        self.assertEqual(message.sender, "member-a")
        self.assertEqual(message.conversation, "group@chatroom")
        self.assertEqual(message.conversation_type, "group")

    def test_unknown_group_member_is_not_the_group_or_selected_contact(self) -> None:
        unknown = message_from_event(ChatEvent(
            occurred_at="1", role="persona", text="hi", conversation="项目群",
            conversation_id="42@chatroom",
        ), remote_sender_name="别的联系人")
        self.assertEqual(unknown.sender, "未知群成员")
        self.assertEqual(unknown.conversation_type, "group")
        prefixed = self._load_rows([
            {"time": "1", "talker": "42@chatroom", "is_sender": "0", "content": "wxid_member:\nhi"},
        ])[0]
        self.assertEqual(prefixed.sender_id, "wxid_member")
        self.assertEqual(prefixed.sender, "wxid_member")
        self.assertEqual(prefixed.content, "hi")

    def test_selected_contact_does_not_override_source_identity(self) -> None:
        event = ChatEvent(occurred_at="1", role="persona", text="hi", conversation="真实联系人")
        self.assertEqual(message_from_event(event, remote_sender_name="当前选中").sender, "真实联系人")

    def test_user_role_overrides_account_display_name_and_keeps_id(self) -> None:
        event = event_from_dict({
            "occurredAt": "1", "role": "user", "sender": "自己的微信昵称",
            "senderId": "wxid_self", "conversation": "朋友", "conversationId": "wxid_peer", "text": "hi",
        })
        message = message_from_event(event)
        self.assertEqual(message.sender, "我")
        self.assertEqual(message.sender_id, "wxid_self")
        self.assertTrue(message.is_self)
        self.assertEqual(event.to_dict()["conversationId"], "wxid_peer")

    def test_legacy_message_ids_restore_conversation_id(self) -> None:
        messages = self._load_rows([
            {"time": "1", "sender": "甲", "content": "a", "message_id": "wxid_peer:123", "conversation": "朋友"},
            {"time": "2", "sender": "乙", "content": "b", "message_id": "session_42@chatroom_0123456789ab", "conversation": "项目群"},
        ])
        self.assertEqual([m.conversation_id for m in messages], ["wxid_peer", "42@chatroom"])

    def test_csv_normalization_preserves_source_ids_media_and_system_role(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "chat.csv"
            with path.open("w", newline="", encoding="utf-8") as file:
                writer = csv.DictWriter(file, fieldnames=["time", "sender", "type", "content", "message_id", "media_path", "duration_seconds", "transcript", "wxid"])
                writer.writeheader()
                writer.writerow({"time": "1", "sender": "甲", "type": "语音", "content": "[语音]", "message_id": "voice-1", "media_path": "a.wav", "duration_seconds": "2", "transcript": "hi", "wxid": "wxid_peer"})
                writer.writerow({"time": "2", "sender": "系统消息", "type": "系统消息", "content": "撤回", "message_id": "sys-1"})
            events = load_events(path, text_only=False)
            self.assertEqual(events[0].id, "voice-1")
            self.assertEqual(events[0].media_path, "a.wav")
            self.assertEqual(events[0].duration_seconds, 2)
            self.assertEqual(events[0].transcript, "hi")
            self.assertEqual(events[0].conversation_id, "wxid_peer")
            self.assertEqual(events[1].role, "system")

    def test_json_deduplicates_source_ids_without_dropping_real_repetitions(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "chat.jsonl"
            event = {"id": "m-1", "occurredAt": "1704067200", "role": "persona", "text": "hello", "conversation": "A"}
            repeated = {"occurredAt": "2024-01-01T00:00:01Z", "role": "persona", "text": "again", "conversation": "A"}
            path.write_text("\n".join(json.dumps(row) for row in [repeated, event, event, repeated]), encoding="utf-8")
            events = load_events(path)
            self.assertEqual(len(events), 3)
            self.assertEqual(events[0].id, "m-1")
            self.assertNotEqual(events[1].id, events[2].id)


if __name__ == "__main__":
    unittest.main()
