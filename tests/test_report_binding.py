from contextlib import ExitStack
from dataclasses import replace
import json
from pathlib import Path
from unittest.mock import Mock, patch

import pytest

import web_app as web
from src.parse import Message
from src.report_binding import make_binding, matches, source_key


def peer(identity="peer_a", *, name="Same", conversation=None):
    return Message("2026-11-03", name, "text", "synthetic", "Same", identity + ":1",
                   sender_id=identity, conversation_id=conversation or identity, is_self=False)


def own(identity="self_a", *, name="Me"):
    return replace(peer(identity, name=name, conversation="peer_a"), is_self=True)


def test_binding_survives_normal_append_and_display_rename(tmp_path):
    path = tmp_path / "chat.csv"
    path.write_text("initial", encoding="utf-8")
    key = source_key(path, source_format="csv", local_sender_name="Me")
    before = make_binding(key, [peer()], scope="conversation")
    path.write_text("initial\nappended", encoding="utf-8")
    after = make_binding(source_key(path, source_format="auto", local_sender_name="Me"),
                         [peer(), replace(peer(name="Renamed"), message_id="peer_a:2")], scope="conversation")
    assert matches(before, after)


def test_binding_rejects_cross_source_and_same_path_replaced_identity(tmp_path):
    key = source_key(tmp_path / "a.csv", source_format=None, local_sender_name="Me")
    other = source_key(tmp_path / "b.csv", source_format=None, local_sender_name="Me")
    before = make_binding(key, [peer()], scope="conversation")
    assert not matches(before, make_binding(other, [peer()], scope="conversation"))
    assert not matches(before, make_binding(key, [peer("peer_b")], scope="conversation"))
    assert not matches(None, before)
    assert not matches(before, make_binding(key, [replace(peer(), sender_id="")], scope="conversation"))


def test_group_member_binding_requires_same_group_and_stable_member(tmp_path):
    before = make_binding("source", [peer(conversation="room@chatroom")], scope="group_member")
    assert not matches(before, make_binding("source", [peer("peer_b", conversation="room@chatroom")], scope="group_member"))
    assert not matches(before, make_binding("source", [peer(conversation="other@chatroom")], scope="group_member"))


@pytest.mark.parametrize("endpoint", ["chat", "translate"])
def test_reply_never_passes_same_name_profiles_from_other_csv_to_model(tmp_path, endpoint):
    config = {"output_dir": str(tmp_path), "local_sender_name": "Me"}
    request_a = web.PersonRequest(person="Same", csv_path=str(tmp_path / "a.csv"))
    request_b = web.PersonRequest(person="Same", csv_path=str(tmp_path / "b.csv"))
    a_store = web._build_message_store([peer(), own()], exclude="Me")
    b_store = web._build_message_store([peer("peer_b"), own("self_b")], exclude="Me")
    bindings = {
        "Same_persona.json": web._recipient_report_binding(config, request_a, a_store),
        "Same_dictionary.json": web._recipient_report_binding(config, request_a, a_store),
        "my_persona.json": web._own_report_binding(config, request_a, a_store),
        "my_dictionary.json": web._own_report_binding(config, request_a, a_store),
    }
    for name, binding in bindings.items():
        (tmp_path / name).write_text(json.dumps({"overview": "source A", "_source": {"binding": binding}}), encoding="utf-8")
    captured = {}
    def model(*args, **kwargs):
        captured.update(kwargs)
        return {"suggested_reply": "synthetic"}
    with ExitStack() as stack:
        for name, value in {"_config": lambda: config, "_message_store": lambda *a, **k: b_store,
            "provider_model": lambda *a, **k: "test", "create_ai_client": lambda *a, **k: Mock(),
            "_memory_source_key": lambda *a, **k: "b", "_retrieve_memory_context": lambda *a, **k: [],
            "_reply_media_context": lambda *a, **k: ([], []), "simulate_chat_reply": model, "translate_message": model}.items():
            stack.enter_context(patch.object(web, name, value))
        if endpoint == "chat":
            result = web.api_chat(web.ChatRequest(**request_b.model_dump(), message="synthetic"))
        else:
            result = web.api_translate(web.TranslateRequest(**request_b.model_dump(), text="synthetic"))
    assert captured["persona"] == captured["slang_dictionary"] == {}
    assert captured["my_persona"] == captured["my_slang_dictionary"] == {}
    assert not result["style_context"]["my_persona"]
    assert not result["style_context"]["recipient_persona"]
    assert all((tmp_path / name).exists() for name in bindings)


def test_bound_report_loads_for_current_identity_but_legacy_report_stays_on_disk(tmp_path):
    binding = make_binding("source", [peer()], scope="conversation")
    path = tmp_path / "persona.json"
    path.write_text(json.dumps({"overview": "current", "_source": {"binding": binding}}), encoding="utf-8")
    assert web._load_bound_report(path, binding)["overview"] == "current"
    path.write_text(json.dumps({"overview": "legacy"}), encoding="utf-8")
    assert web._load_bound_report(path, binding) == {}
    assert path.exists()


def test_feedback_reuses_only_bound_current_identity(tmp_path):
    current = make_binding("current", [peer()], scope="conversation")
    other = make_binding("other", [peer()], scope="conversation")
    rows = [{"conversation": "Same", "reply_text": "legacy"},
            {"conversation": "Same", "reply_text": "wrong source", "binding": other},
            {"conversation": "Same", "reply_text": "current", "binding": current}]
    (tmp_path / "reply_feedback.jsonl").write_text("\n".join(json.dumps(row) for row in rows), encoding="utf-8")
    assert web._accepted_reply_feedback(tmp_path, "Same", None, binding=current) == ["current"]
    assert web._accepted_reply_feedback(tmp_path, "Same", None) == []


def test_feedback_save_captures_source_and_normalizes_private_speaker_scope(tmp_path):
    config = {"output_dir": str(tmp_path), "local_sender_name": "Me"}
    store = web._build_message_store([peer(), own()], exclude="Me")
    request = web.ReplyFeedbackRequest(conversation="Same", speaker="Same", csv_path=str(tmp_path / "a.csv"), reply_text="synthetic")
    with patch.object(web, "_config", return_value=config), patch.object(web, "_message_store", return_value=store):
        web.api_reply_feedback(request)
    saved = json.loads((tmp_path / "reply_feedback.jsonl").read_text(encoding="utf-8"))
    expected = web._recipient_report_binding(config, web.PersonRequest(person="Same", csv_path=request.csv_path), store)
    assert matches(saved["binding"], expected)


def test_my_persona_get_rejects_legacy_and_changed_source_without_deleting_it(tmp_path):
    config = {"output_dir": str(tmp_path), "local_sender_name": "Me"}
    path = tmp_path / "my_persona.json"
    path.write_text('{"overview":"legacy"}', encoding="utf-8")
    with patch.object(web, "_config", return_value=config), patch.object(web, "_message_store", side_effect=AssertionError("legacy requires no source read")):
        result = web.api_get_my_persona(csv_path="b.csv")
    assert result["exists"] is False and result["legacy_exists"] is True and result["persona"] is None
    store = web._build_message_store([own()], exclude="Me")
    request = web.MyPersonaRequest(csv_path="a.csv")
    binding = web._own_report_binding(config, request, store)
    path.write_text(json.dumps({"overview": "bound", "_source": {"binding": binding}}), encoding="utf-8")
    with patch.object(web, "_config", return_value=config), patch.object(web, "_message_store", return_value=store):
        assert web.api_get_my_persona(csv_path="a.csv")["exists"] is True
        assert web.api_get_my_persona(csv_path="b.csv")["exists"] is False
    assert path.exists()


@pytest.mark.parametrize("kind", ["persona", "dictionary"])
def test_self_reports_use_explicit_self_flag_over_display_name(tmp_path, kind):
    mine = own(name="Renamed self")
    impostor = replace(peer("peer_b", name="Me"), is_self=False)
    store = {"messages": [mine, impostor], "by_conversation": {"Same": [mine, impostor]}}
    config = {"output_dir": str(tmp_path), "local_sender_name": "Me"}
    observed = []
    def analyze(records, **kwargs):
        observed.extend(record.message for record in records)
        return {}, []
    def dictionary(messages, **kwargs):
        observed.extend(messages)
        return {}
    with ExitStack() as stack:
        for name, value in {"_config": lambda: config, "_message_store": lambda *a, **k: store,
            "_enrich_for_analysis": lambda c, rows, **k: (rows, []), "provider_model": lambda *a, **k: "test",
            "create_ai_client": lambda *a, **k: Mock(), "analyze_stratified_persona": analyze,
            "generate_slang_dictionary": dictionary}.items():
            stack.enter_context(patch.object(web, name, value))
        request = web.MyPersonaRequest(csv_path=str(tmp_path / "a.csv"))
        if kind == "persona":
            result = web.api_generate_my_persona(request)["persona"]
        else:
            result = web._generate_my_dictionary_report(config, request)["dictionary"]
    assert observed == [mine]
    assert result["_source"]["binding"]["sender_ids"] == ["self_a"]
    assert result["_source"]["binding"]["verified"] is True
