from dataclasses import replace
from unittest.mock import patch

import pytest
from fastapi import HTTPException

import web_app as web
from src.parse import Message


def row(identity, name="同名", sender_id="", **values):
    return Message("2026-11-03 12:00:00", name, "text", "测试", name,
                   message_id="1", conversation_id=identity,
                   sender_id=sender_id or identity, is_self=False, **values)


def test_duplicate_names_do_not_merge_people_or_conversations():
    store = web._build_message_store([row("a"), row("b")], exclude="我")
    assert set(store["by_conversation"]) == {"同名 [a]", "同名 [b]"}
    assert len(store["by_sender"]) == 2
    assert len(store["message_ids"]) == 2


def test_contact_rename_keeps_one_history():
    store = web._build_message_store([row("a", "旧名字"), replace(row("a", "新名字"), message_id="2")])
    assert list(store["by_conversation"]) == ["新名字"]
    assert len(store["by_conversation"]["新名字"]) == 2


def test_ambiguous_legacy_name_is_never_attached_to_an_arbitrary_id():
    unknown = replace(row(""), message_id="3")
    store = web._build_message_store([row("a"), row("b"), unknown])
    assert len(store["by_conversation"]["同名 [身份未确认]"]) == 1


def test_explicit_remote_named_me_is_not_self():
    store = web._build_message_store([row("a", "我")], exclude="我")
    message = store["messages"][0]
    assert message.sender == "我 [a]"
    assert not web._message_is_self(message, "我")


def test_live_collision_rekeys_existing_history_without_merging():
    store = web._build_message_store([row("a")])
    web._conversation_page(store, "同名")
    assert web._append_message_to_store(store, row("b"))
    assert set(store["by_conversation"]) == {"同名 [a]", "同名 [b]"}
    assert len(store["messages"]) == 2
    assert not web._append_message_to_store(store, row("b"))


def test_unambiguous_new_group_members_update_indexes_without_rebuilding():
    messages = [replace(row("room@chatroom", "同事群", sender_id=str(i)), sender=f"同事{i}",
                        message_id=f"m{i}", conversation_type="group") for i in range(120)]
    store = web._build_message_store(messages[:2], exclude="我")
    with patch.object(web, "_build_message_store", side_effect=AssertionError("unexpected rebuild")):
        for item in messages[2:]:
            assert web._append_message_to_store(store, item)
    expected = web._build_message_store(messages, exclude="我")
    for key in ("identities", "raw_messages", "messages", "by_sender", "by_conversation", "overview"):
        assert store[key] == expected[key]


def test_late_name_collision_and_legacy_rows_still_match_full_resolution():
    messages = [row(""), row("b"), row("c"), row("a", "阿伯"),
                replace(row("a", "同名"), message_id="new", time="2026-11-04 12:00:00"),
                replace(row("b", "阿玉"), message_id="old", time="2026-11-01 12:00:00"),
                replace(row("", "阿玉"), message_id="missing"),
                replace(row("b", "阿玉"), message_id="two", time="2026-11-05 12:00:00"),
                row("d", "我"), row("e", "我")]
    store = web._build_message_store([], exclude="我")
    for i, item in enumerate(messages):
        assert web._append_message_to_store(store, item)
        expected = web._build_message_store(messages[:i+1], exclude="我")
        for key in ("identities", "messages", "by_sender", "by_conversation"):
            assert store[key] == expected[key], (i, key)


def test_out_of_order_live_message_keeps_pagination_chronological():
    store = web._build_message_store([row("a")])
    web._append_message_to_store(store, replace(row("a"), time="2026-11-02 12:00:00", message_id="older"))
    messages, keys = web._conversation_page(store, "同名")
    assert [m.message_id for m in messages] == ["older", "1"]
    assert len(set(keys)) == 2


def test_late_backfill_advances_retention_expiry_even_with_warm_cache():
    current = row("a")
    earlier = replace(current, time="2026-10-30 12:00:00", message_id="2")
    store = web._build_message_store([current])
    store["_retention_next_expiry"] = web.utc_datetime(current.time).timestamp() + 7 * 86400
    assert web._append_message_to_store(store, earlier)
    assert store["_retention_next_expiry"] == web.utc_datetime(earlier.time).timestamp() + 7 * 86400


def test_idle_poll_does_not_rescan_history_and_append_invalidates_cache():
    store = web._build_message_store([row("a")])
    web._conversation_page(store, "同名")
    web._assistant_context_from_store(store, "我")
    with patch.object(web, "_conversation_display_messages", side_effect=AssertionError("history scanned")):
        web._conversation_page(store, "同名")
        web._assistant_context_from_store(store, "我")
    web._append_message_to_store(store, replace(row("a"), message_id="2", content="新消息"))
    assert len(web._conversation_page(store, "同名")[0]) == 2
    assert "新消息" in web._assistant_context_from_store(store, "我")["text"]


def test_group_with_one_known_member_still_requires_member_selection():
    store = web._build_message_store([replace(row("room@chatroom", sender_id="member", conversation_type="group"), sender="成员")])
    with patch.object(web, "_message_store", return_value=store):
        with pytest.raises(HTTPException) as error:
            web._load_person_messages({"local_sender_name": "我"}, web.PersonRequest(person="同名"))
    assert error.value.status_code == 409


def test_live_rename_updates_keys_and_older_message_cannot_roll_name_back():
    original = replace(row("a", "旧名字"), time="2026-11-01 12:00:00")
    store = web._build_message_store([original])
    web._conversation_page(store, "旧名字")
    renamed = replace(row("a", "新名字"), time="2026-11-03 12:00:00", message_id="2")
    assert web._append_message_to_store(store, renamed)
    assert list(store["by_conversation"]) == ["新名字"]
    assert len(web._conversation_page(store, "新名字")[0]) == 2
    assert store["revision"] == 1
    old = replace(original, time="2026-11-02 12:00:00", message_id="3")
    assert web._append_message_to_store(store, old)
    assert list(store["by_conversation"]) == ["新名字"]
    assert list(store["by_sender"]) == ["新名字"]
    assert len(store["messages"]) == 3


def test_recent_unchanged_name_advances_clock_before_late_alias_arrives():
    store = web._build_message_store([replace(row("a", "当前名字"), time="2026-11-01 12:00:00")])
    assert web._append_message_to_store(store, replace(row("a", "当前名字"), time="2026-11-03 12:00:00", message_id="2"))
    assert web._append_message_to_store(store, replace(row("a", "旧别名"), time="2026-11-02 12:00:00", message_id="3"))
    assert list(store["by_conversation"]) == ["当前名字"]


def test_replayed_message_with_new_sender_id_is_not_appended_twice():
    original = replace(row("a"), sender_id="")
    store = web._build_message_store([original])
    assert not web._append_message_to_store(store, replace(original, sender_id="member-a"))
    assert len(store["messages"]) == 1
    assert len(store["raw_messages"]) == 1


@pytest.mark.parametrize(("local_name", "sender"), [("Me", "me"), ("自己", "我"), ("我", "SELF")])
def test_explicit_remote_without_id_cannot_be_classified_by_self_alias(local_name, sender):
    message = Message("1", sender, "text", "来自对方", "联系人", is_self=False)
    store = web._build_message_store([message], exclude=local_name)
    resolved = store["messages"][0]
    assert not web._message_is_self(resolved, local_name)
    assert not web._is_local_sender(resolved.sender, local_name)
    assert resolved.sender.endswith("[对方]")


def test_remote_conversation_named_like_self_remains_in_people():
    store = web._build_message_store([row("a", "我")], exclude="我")
    assert list(store["overview"]) == ["我 [a]"]


def test_unknown_group_member_does_not_become_a_persona():
    message = replace(row("group@chatroom"), sender="未知群成员", sender_id="", conversation_type="group")
    assert web._conversation_person_messages([message], "我") == []


def test_text_cache_reuses_original_aliases_instead_of_qualified_labels(tmp_path):
    source = tmp_path / "chat.csv"
    source.write_text("time,sender,content\n1,A,hello\n", encoding="utf-8")
    original = web._build_message_store([row("a"), row("b")], exclude="我")
    stat = source.stat()
    cache_key = (str(source.resolve()), False, "csv", "", "我")
    with patch.dict(web._BASE_MESSAGE_CACHE, {cache_key: (stat.st_mtime_ns, stat.st_size, original)}, clear=True), patch.dict(web._MESSAGE_CACHE, {}, clear=True):
        text_store = web._message_store({"input_csv": str(source), "local_sender_name": "我"}, text_only=True, source_format="csv")
    aliases = text_store["identities"]["conversation"]["aliases"]
    assert aliases == {"同名": {"a", "b"}}
    assert set(text_store["by_conversation"]) == {"同名 [a]", "同名 [b]"}
