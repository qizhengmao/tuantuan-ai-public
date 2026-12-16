from __future__ import annotations

import csv
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from fastapi import HTTPException

from src.parse import Message
from src.events import ChatEvent
from src.live_csv import append_live_event_to_csv
from web_app import (
    PersonRequest,
    _DICTIONARY_JOBS,
    _PERSONA_JOBS,
    _append_live_event_to_message_caches,
    _assistant_context_from_store,
    _apply_sender_aliases,
    _build_my_persona_records,
    _conversation_overview,
    _conversation_person_messages,
    _conversation_display_messages,
    _clear_message_caches,
    _display_sender,
    _generate_dictionary_report,
    _is_local_sender,
    _memory_source_key,
    _message_page_keys,
    _message_store,
    _resolve_analysis_target,
    _resolve_media_path,
    _persona_scene_from_scores,
    _persona_time_period,
    _public_message_dict,
    _packed_info_md5,
    _retained_item_time,
    _sample_messages_across_timeline,
    _targeted_reply_samples,
    api_retained_assets,
    api_start_dictionary_job,
    api_start_persona_job,
    api_personas,
    api_messages,
)


class WebBoundaryTests(unittest.TestCase):
    def tearDown(self) -> None:
        _PERSONA_JOBS.clear()
        _DICTIONARY_JOBS.clear()
        _clear_message_caches()

    def test_local_sender_accepts_exported_me_alias_and_configured_name(self) -> None:
        self.assertTrue(_is_local_sender("我", "示例本人"))
        self.assertTrue(_is_local_sender("示例本人", "示例本人"))
        self.assertFalse(_is_local_sender("朋友", "示例本人"))

    def test_retained_media_md5_is_extracted_from_resource_blob(self) -> None:
        digest = "a1" * 16
        self.assertEqual(_packed_info_md5(b"\x12\x22\x0a\x20" + digest.encode()), digest)

    def test_analysis_target_resolves_private_contact_from_pasted_text(self) -> None:
        messages = [
            Message("2026-08-14 10:00", "Friend", "text", "Come home early tonight?", "Friend"),
            Message("2026-08-14 10:01", "Me", "text", "OK", "Friend"),
        ]
        result = _resolve_analysis_target("Friend 10:00\nCome home early tonight?", messages, "Me")
        self.assertTrue(result["matched"])
        self.assertEqual(result["person"], "Friend")
        self.assertIsNone(result["group_member"])

    def test_analysis_target_resolves_group_and_member(self) -> None:
        messages = [
            Message("1", "Member A", "text", "Send the API document today", "Project Group"),
            Message("2", "Member B", "text", "Received", "Project Group"),
        ]
        result = _resolve_analysis_target("Send the API document today", messages, "Me")
        self.assertTrue(result["matched"])
        self.assertEqual(result["person"], "Project Group")
        self.assertEqual(result["group_member"], "Member A")

    def test_analysis_target_does_not_guess_duplicate_message(self) -> None:
        messages = [
            Message("1", "A", "text", "Received", "A"),
            Message("2", "B", "text", "Received", "B"),
        ]
        result = _resolve_analysis_target("Received", messages, "Me")
        self.assertFalse(result["matched"])
        self.assertTrue(result.get("candidates"))

    def test_group_reply_style_only_uses_replies_near_target_member(self) -> None:
        messages = [
            Message("1", "Member A", "text", "Question A", "Group"),
            Message("2", "Me", "text", "Reply A", "Group"),
            Message("3", "Member B", "text", "Question B", "Group"),
            Message("4", "Me", "text", "Reply B", "Group"),
        ]
        replies = _targeted_reply_samples(messages, "Me", "Member A")
        self.assertEqual([message.content for message in replies], ["Reply A"])

    def test_assistant_context_uses_latest_unanswered_message(self) -> None:
        messages = [
            Message("2026-08-14 10:00", "Friend", "text", "First", "Friend"),
            Message("2026-08-14 10:01", "Me", "text", "Seen", "Friend"),
            Message("2026-08-14 10:02", "Friend", "text", "Second", "Friend"),
            Message("2026-08-14 10:03", "Friend", "text", "Third", "Friend"),
        ]
        result = _assistant_context_from_store(
            {"messages": messages, "by_conversation": {"Friend": messages}},
            "Me",
        )
        self.assertTrue(result["awaiting_reply"])
        self.assertEqual(result["conversation"], "Friend")
        self.assertIn("Second", result["text"])
        self.assertIn("Third", result["text"])
        self.assertNotIn("First", result["text"])
        self.assertEqual(result["source"], "synced_history")
        self.assertEqual(result["completeness"], "complete")

    def test_assistant_context_marks_session_summary_as_partial(self) -> None:
        messages = [
            Message("2026-08-14 10:00", "Friend", "会话摘要", "Notification text", "Friend"),
        ]
        result = _assistant_context_from_store(
            {"messages": messages, "by_conversation": {"Friend": messages}},
            "Me",
        )
        self.assertTrue(result["is_partial"])
        self.assertEqual(result["source"], "session_summary")
        self.assertEqual(result["completeness"], "partial")

    def test_assistant_context_does_not_request_reply_after_own_message(self) -> None:
        messages = [
            Message("2026-08-14 10:00", "Friend", "text", "Question", "Friend"),
            Message("2026-08-14 10:01", "Me", "text", "Answer", "Friend"),
        ]
        result = _assistant_context_from_store(
            {"messages": messages, "by_conversation": {"Friend": messages}},
            "Me",
        )
        self.assertFalse(result["awaiting_reply"])
        self.assertTrue(result["latest_is_mine"])

    def test_assistant_context_skips_group_name_system_summary(self) -> None:
        messages = [
            Message("2026-08-14 10:00", "Friend", "text", "Real question", "Friend"),
            Message(
                "2026-08-14 10:01",
                "Family Group",
                "session_summary",
                "Voice call ended",
                "Family Group",
                "session_123@chatroom_0123456789ab",
            ),
        ]
        result = _assistant_context_from_store(
            {
                "messages": messages,
                "by_conversation": {
                    "Friend": [messages[0]],
                    "Family Group": [messages[1]],
                },
            },
            "Me",
        )
        self.assertEqual(result["conversation"], "Friend")
        self.assertEqual(result["speaker"], "Friend")

    def test_assistant_context_skips_long_running_one_way_feed(self) -> None:
        friend = Message("2026-08-14 10:00", "Friend", "text", "Need an answer", "Friend")
        feed = [
            Message(f"2026-08-{day:02d} 12:00", "News Feed", "session_summary", f"Article {day}", "News Feed")
            for day in range(10, 15)
        ]
        result = _assistant_context_from_store(
            {
                "messages": [friend, *feed],
                "by_conversation": {"Friend": [friend], "News Feed": feed},
            },
            "Me",
        )
        self.assertEqual(result["conversation"], "Friend")

    def test_assistant_context_skips_internal_wechat_session_names(self) -> None:
        friend = Message("2026-08-14 10:00", "Friend", "text", "Need an answer", "Friend")
        internal = Message(
            "2026-08-14 10:01",
            "brandsessionholder",
            "session_summary",
            "Official Account: New article",
            "brandsessionholder",
        )
        result = _assistant_context_from_store(
            {
                "messages": [friend, internal],
                "by_conversation": {"Friend": [friend], "brandsessionholder": [internal]},
            },
            "Me",
        )
        self.assertEqual(result["conversation"], "Friend")

    def test_retained_items_prefer_message_time(self) -> None:
        self.assertEqual(
            _retained_item_time({"captured_at": "2026-08-13 20:00", "message_time": "2026-08-13 12:00"}),
            "2026-08-13 12:00",
        )

    def test_retained_assets_filter_by_conversation(self) -> None:
        items = [
            {"id": "1", "kind": "image", "conversation": "甲群", "captured_at": "2026-08-13 12:00"},
            {"id": "2", "kind": "voice", "conversation": "乙", "captured_at": "2026-08-13 13:00"},
        ]
        with patch("web_app._config", return_value={}), patch(
            "web_app._retained_asset_items", return_value=items
        ):
            result = api_retained_assets(conversation="甲群")
        self.assertEqual([item["id"] for item in result["items"]], ["1"])
        self.assertEqual({item["name"] for item in result["conversations"]}, {"甲群", "乙"})

    def test_persona_sample_spans_the_complete_timeline(self) -> None:
        messages = [
            Message(str(index), "我", "text", str(index), "朋友")
            for index in range(10)
        ]
        sampled = _sample_messages_across_timeline(messages, 4)
        self.assertEqual([message.content for message in sampled], ["0", "3", "6", "9"])

    def test_my_persona_records_keep_all_own_messages_and_four_dimensions(self) -> None:
        messages = [
            Message("2025-01-10 09:00", "我", "text", "项目上线前再测试一次", "项目群"),
            Message("2025-04-10 20:00", "我", "text", "周末回家吃饭", "朋友"),
            Message("2025-04-10 20:01", "甲", "text", "好", "朋友"),
            Message("2025-01-10 09:01", "甲", "text", "收到", "项目群"),
            Message("2025-01-10 09:02", "乙", "text", "收到", "项目群"),
        ]
        store = {
            "by_conversation": {
                "项目群": [messages[0], messages[3], messages[4]],
                "朋友": [messages[1], messages[2]],
            }
        }
        records, coverage = _build_my_persona_records(messages[:2], store, "我")
        self.assertEqual(len(records), 2)
        self.assertEqual({record.time_period for record in records}, {"2025-Q1", "2025-Q2"})
        self.assertEqual({record.chat_type for record in records}, {"群聊", "私聊"})
        self.assertEqual({record.scene for record in records}, {"工作", "生活"})
        self.assertEqual(coverage["total_messages"], 2)
        self.assertEqual(coverage["contacts"], {"朋友": 1, "项目群": 1})

    def test_persona_dimension_helpers_keep_uncertain_values_explicit(self) -> None:
        self.assertEqual(_persona_time_period("2026-08-10 10:30"), "2026-Q3")
        self.assertEqual(_persona_time_period("not-a-time"), "未知时间")
        self.assertEqual(_persona_scene_from_scores(0, 0), "未分类")
        self.assertEqual(_persona_scene_from_scores(1, 1), "工作/生活混合")

    def test_persona_job_is_queued_and_duplicate_submission_is_reused(self) -> None:
        request = PersonRequest(person="朋友", provider="codex")
        with patch("web_app._PERSONA_JOB_EXECUTOR.submit") as submit:
            first = api_start_persona_job(request)
            second = api_start_persona_job(request)
        self.assertEqual(first["id"], second["id"])
        self.assertEqual(first["status"], "queued")
        self.assertEqual(first["progress"], 0)
        submit.assert_called_once()

    def test_dictionary_job_is_queued_and_duplicate_submission_is_reused(self) -> None:
        request = PersonRequest(
            person="项目群",
            group_member="朋友",
            analysis_scope="group_member",
            provider="codex",
        )
        with patch("web_app._DICTIONARY_JOB_EXECUTOR.submit") as submit:
            first = api_start_dictionary_job(request)
            second = api_start_dictionary_job(request)
        self.assertEqual(first["id"], second["id"])
        self.assertEqual(first["status"], "queued")
        self.assertEqual(first["group_member"], "朋友")
        submit.assert_called_once()

    def test_dictionary_generation_retries_one_invalid_json_response(self) -> None:
        request = PersonRequest(person="朋友")
        message = Message("2026-08-14 00:00", "朋友", "text", "收到", "朋友")
        dictionary = {"person": "朋友", "items": [], "summary": "简洁"}
        with tempfile.TemporaryDirectory() as directory, patch(
            "web_app._load_person_messages", return_value=([message], "朋友")
        ), patch("web_app.get_analysis_config", return_value={"max_messages": 100}), patch(
            "web_app.provider_model", return_value="auto"
        ), patch("web_app.create_ai_client", return_value=object()), patch(
            "web_app.generate_slang_dictionary",
            side_effect=[ValueError("模型没有返回合法 JSON"), dictionary],
        ) as generate, patch("web_app.get_output_dir", return_value=Path(directory)):
            result = _generate_dictionary_report({}, request)
        self.assertEqual(generate.call_count, 2)
        self.assertEqual(result["dictionary"]["_source"]["person"], "朋友")

    def test_group_room_name_is_not_treated_as_a_member(self) -> None:
        messages = [
            Message("1", "甲", "text", "甲的消息", "晓组织"),
            Message("2", "乙", "text", "乙的消息", "晓组织"),
            Message("3", "晓组织", "系统消息", "撤回了一条消息", "晓组织"),
        ]
        members = _conversation_person_messages(messages, "我")
        self.assertEqual([message.sender for message in members], ["甲", "乙"])

    def test_private_contact_named_as_conversation_is_not_a_system_sender(self) -> None:
        contact = Message(
            "2026-08-13 20:00:00", "联系人", "文本", "你好", "联系人",
            message_id="wxid_friend:100",
        )
        system = Message(
            "2026-08-13 20:01:00", "系统消息", "系统消息", "撤回", "联系人",
            message_id="wxid_friend:101",
        )
        self.assertEqual(_display_sender(contact, [contact, system], "我"), "联系人")

    def test_group_room_name_can_still_be_normalized_as_system_sender(self) -> None:
        room = Message(
            "2026-08-13 20:00:00", "测试群", "系统消息", "撤回", "测试群",
            message_id="12345@chatroom:100",
        )
        member = Message(
            "2026-08-13 20:01:00", "群成员", "文本", "你好", "测试群",
            message_id="12345@chatroom:101",
        )
        self.assertEqual(_display_sender(room, [room, member], "我"), "系统消息")

    def test_summary_only_conversation_is_hidden_from_overview(self) -> None:
        messages = [Message("1", "brandsessionholder", "会话摘要", "摘要", "brandsessionholder")]
        self.assertEqual(_conversation_overview(messages), {})

    def test_all_uncovered_live_summaries_remain_visible(self) -> None:
        messages = [
            Message("2026-08-13 10:00:01", "我", "会话摘要", "1", "朋友"),
            Message("2026-08-13 10:00:02", "我", "会话摘要", "2", "朋友"),
            Message("2026-08-13 10:00:03", "我", "会话摘要", "3", "朋友"),
        ]
        self.assertEqual(
            [message.content for message in _conversation_display_messages(messages)],
            ["1", "2", "3"],
        )

    def test_conversation_overview_counts_only_remote_messages_as_incoming(self) -> None:
        overview = _conversation_overview(
            [
                Message("1", "朋友", "文本", "第一条", "朋友"),
                Message("2", "我", "文本", "回复", "朋友"),
                Message("3", "朋友", "文本", "第二条", "朋友"),
            ],
            exclude="我",
        )
        self.assertEqual(overview["朋友"]["incoming_count"], 2)

    def test_sender_resolved_summary_replaces_same_misclassified_summary(self) -> None:
        messages = [
            Message(
                "2026-08-13 10:00:01", "朋友", "会话摘要", "收到", "朋友",
                message_id="session_wxid_friend_111111111111",
            ),
            Message(
                "2026-08-13 10:00:01", "我", "会话摘要", "收到", "朋友",
                message_id="session_wxid_friend_222222222222",
            ),
        ]
        displayed = _conversation_display_messages(messages)
        self.assertEqual(len(displayed), 1)
        self.assertEqual(displayed[0].sender, "我")

    def test_live_summaries_with_same_second_are_persisted_once_each(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            target = Path(directory) / "chat.csv"
            events = [
                ChatEvent(
                    id="old-colliding-id",
                    occurred_at="2026-08-13 10:00:00",
                    role="user",
                    type="session_summary",
                    text=content,
                    sender="我",
                    conversation="朋友",
                    source_ref={"kind": "wechat_session_summary", "username": "wxid_friend"},
                )
                for content in ("1", "2", "3")
            ]
            for event in events:
                self.assertTrue(append_live_event_to_csv(event, target))
            self.assertFalse(append_live_event_to_csv(events[-1], target))
            with target.open("r", newline="", encoding="utf-8-sig") as file:
                rows = list(csv.DictReader(file))
        self.assertEqual([row["内容"] for row in rows], ["1", "2", "3"])
        self.assertEqual(len({row["message_id"] for row in rows}), 3)

    def test_live_append_updates_loaded_index_without_reparsing_csv(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            target = Path(directory) / "chat.csv"
            config = {
                "input_csv": str(target),
                "input_format": "csv",
                "local_sender_name": "我",
            }
            first = ChatEvent(
                id="first",
                occurred_at="2026-08-13 10:00:00",
                role="persona",
                text="第一条",
                sender="朋友",
                conversation="朋友",
            )
            second = ChatEvent(
                id="second",
                occurred_at="2026-08-13 10:00:01",
                role="user",
                text="第二条",
                sender="我",
                conversation="朋友",
            )
            self.assertTrue(append_live_event_to_csv(first, target))
            initial = _message_store(config, text_only=False, source_format="csv")
            self.assertEqual(len(initial["messages"]), 1)

            self.assertTrue(append_live_event_to_csv(second, target))
            _append_live_event_to_message_caches(second, target, config)
            with patch("web_app.load_messages", side_effect=AssertionError("full parse")):
                updated = _message_store(config, text_only=False, source_format="csv")

            self.assertEqual([message.content for message in updated["messages"]], ["第一条", "第二条"])
            self.assertEqual(updated["overview"]["朋友"]["content"], "第二条")

    def test_media_path_is_limited_to_configured_roots(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            allowed = root / "wechat"
            allowed.mkdir()
            media = allowed / "voice.mp3"
            media.write_bytes(b"ID3")
            denied = root / "private.mp3"
            denied.write_bytes(b"ID3")
            config = {"wechat_export": {"wechat_data_dir": str(allowed)}}
            self.assertEqual(_resolve_media_path(config, media), media.resolve())
            self.assertIsNone(_resolve_media_path(config, denied))

    def test_persona_library_lists_saved_profiles(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            output_dir = Path(directory)
            (output_dir / "my_persona.json").write_text(
                json.dumps({"person": "我", "sample_size": 12, "overview": "简洁"}, ensure_ascii=False),
                encoding="utf-8",
            )
            (output_dir / "朋友_persona.json").write_text(
                json.dumps({"person": "朋友", "sample_size": 8, "overview": "随和"}, ensure_ascii=False),
                encoding="utf-8",
            )
            with patch("web_app._config", return_value={}), patch(
                "web_app.get_output_dir", return_value=output_dir
            ):
                result = api_personas()
        self.assertEqual(result["count"], 2)
        self.assertTrue(any(item["is_mine"] for item in result["personas"]))
        self.assertTrue(any(item["display_name"] == "朋友" for item in result["personas"]))

    def test_sender_aliases_improve_display_without_changing_local_sender(self) -> None:
        messages = [
            Message(
                time="2025-01-01",
                sender="wxid_member",
                type="text",
                content="wxid_member:\n你好",
                conversation="群聊",
            ),
            Message(
                time="2025-01-01",
                sender="我",
                type="text",
                content="收到",
                conversation="群聊",
            ),
        ]
        resolved = _apply_sender_aliases(
            messages,
            aliases={"wxid_member": "群成员"},
            local_sender_name="我",
        )
        self.assertEqual(resolved[0].sender, "群成员")
        self.assertEqual(resolved[0].content, "你好")
        self.assertEqual(resolved[1].sender, "我")

    def test_message_cache_isolated_by_role_fallback_sender(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory) / "role-only.jsonl"
            source.write_text(
                json.dumps(
                    {
                        "occurredAt": "2025-01-01T10:00:00+08:00",
                        "role": "assistant",
                        "type": "text",
                        "text": "hello",
                    },
                    ensure_ascii=False,
                ),
                encoding="utf-8",
            )
            config = {
                "input_csv": str(source),
                "input_format": "auto",
                "local_sender_name": "我",
            }
            first = _message_store(
                config,
                str(source),
                remote_sender_name="甲",
                text_only=False,
                source_format="auto",
            )
            second = _message_store(
                config,
                str(source),
                remote_sender_name="乙",
                text_only=False,
                source_format="auto",
            )
            self.assertEqual(first["messages"][0].sender, "甲")
            self.assertEqual(second["messages"][0].sender, "乙")

    def test_memory_source_key_changes_with_parser_variant(self) -> None:
        path = Path("history.jsonl")
        config = {"local_sender_name": "我"}
        self.assertNotEqual(
            _memory_source_key(path, config=config, remote_sender_name="甲"),
            _memory_source_key(path, config=config, remote_sender_name="乙"),
        )

    def test_csv_with_conversation_shares_contact_independent_cache_key(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory) / "chat.csv"
            with source.open("w", newline="", encoding="utf-8") as file:
                writer = csv.DictWriter(
                    file,
                    fieldnames=["time", "sender", "type", "content", "conversation"],
                )
                writer.writeheader()
                writer.writerow(
                    {
                        "time": "2025-01-01",
                        "sender": "甲",
                        "type": "text",
                        "content": "hello",
                        "conversation": "甲",
                    }
                )
            config = {"local_sender_name": "我"}
            self.assertEqual(
                _memory_source_key(source, config=config, remote_sender_name="甲", source_format="auto"),
                _memory_source_key(source, config=config, remote_sender_name="乙", source_format="auto"),
            )

    def test_message_page_keys_are_stable_and_distinguish_duplicates(self) -> None:
        messages = [
            Message("2026-08-13 10:00", "朋友", "text", "相同内容", "朋友"),
            Message("2026-08-13 10:00", "朋友", "text", "相同内容", "朋友"),
        ]
        first = _message_page_keys(messages)
        second = _message_page_keys(messages)
        self.assertEqual(first, second)
        self.assertEqual(len(set(first)), 2)

    def test_imported_duration_does_not_promise_a_missing_voice_attachment(self) -> None:
        message = Message("2026-01-01 10:00:00", "示例联系人", "语音", '[语音 6 秒]',
                          "演示群", "demo-voice", duration_seconds=6.0)
        data = _public_message_dict(message, {})
        self.assertEqual(data["type"], "语音")
        self.assertEqual(data["duration_seconds"], 6.0)
        self.assertFalse(data["media_available"])
        self.assertFalse(data["media_resolvable"])
        self.assertNotIn("media_url", data)

    def test_messages_api_pages_backwards_without_overlap(self) -> None:
        messages = [
            Message(f"2026-08-13 10:0{index}", "朋友", "text", str(index), "朋友")
            for index in range(5)
        ]
        store = {"by_conversation": {"朋友": messages}}
        with patch("web_app._config", return_value={"local_sender_name": "我"}), patch(
            "web_app._message_store", return_value=store
        ):
            latest = api_messages("朋友", None, 2, None, "csv")
            older = api_messages("朋友", None, 2, latest["next_cursor"], "csv")

        self.assertEqual([item["content"] for item in latest["messages"]], ["3", "4"])
        self.assertEqual([item["content"] for item in older["messages"]], ["1", "2"])
        self.assertEqual(latest["total"], 5)
        self.assertTrue(latest["has_more"])
        self.assertTrue(older["has_more"])
        self.assertFalse(
            {item["page_key"] for item in latest["messages"]}
            & {item["page_key"] for item in older["messages"]}
        )

    def test_messages_api_rejects_an_expired_cursor(self) -> None:
        store = {
            "by_conversation": {
                "朋友": [Message("2026-08-13 10:00", "朋友", "text", "消息", "朋友")]
            }
        }
        with patch("web_app._config", return_value={"local_sender_name": "我"}), patch(
            "web_app._message_store", return_value=store
        ), self.assertRaises(HTTPException) as raised:
            api_messages("朋友", None, 2, "expired-cursor", "csv")
        self.assertEqual(raised.exception.status_code, 409)


if __name__ == "__main__":
    unittest.main()
