from dataclasses import replace
from unittest.mock import Mock, patch

from src.parse import Message
import web_app as web


def test_analysis_enriches_recent_media_without_changing_source_identity():
    text = Message("2026-11-03", "朋友", "text", "hello", "朋友", "1", sender_id="a", conversation_id="a")
    photo = replace(text, type="image", content="[图片]", message_id="2", media_path="photo.png")
    enriched_photo = replace(photo, content="[图片]\n[媒体提取证据]会议通知")
    processor = Mock()
    processor.enrich_messages.return_value = ([enriched_photo], [{"message_id": "2", "method": "windows_ocr", "local_only": True}])
    with patch.object(web, "_media_processor", return_value=processor):
        messages, evidence = web._enrich_for_analysis({}, [text, photo])
    assert messages[0] is text
    assert messages[1].sender_id == "a"
    assert photo.content == "[图片]"
    assert "会议通知" in messages[1].content
    assert evidence[0]["local_only"]


def test_persona_loader_includes_only_selected_persons_media():
    first = Message("2026-11-03", "甲", "image", "[图片]", "甲", "1", sender_id="a", conversation_id="a", is_self=False)
    second = replace(first, sender="乙", conversation="乙", sender_id="b", conversation_id="b", message_id="2")
    store = web._build_message_store([first, second], exclude="我")
    with patch.object(web, "_message_store", return_value=store) as loader:
        selected, _ = web._load_person_messages({"local_sender_name": "我"}, web.PersonRequest(person="甲"))
    assert loader.call_args.kwargs["text_only"] is False
    assert [message.sender_id for message in selected] == ["a"]


def test_capture_capability_does_not_claim_freshness_from_thread_liveness():
    status = {"mode": "full_messages", "running": True, "source_confirmed": True,
              "source_latest_at": "2026-09-09 12:00:00", "last_event_at": ""}
    assert web._capture_freshness(status)["freshness_state"] == "waiting"
    status.update(source_confirmed=False)
    assert web._capture_freshness(status)["freshness_state"] == "stale"


def test_reply_keeps_explicit_old_image_and_enriches_it_without_crossing_conversations():
    original = Message("2026-11-03", "Alice", "image", "[image]", "Alice", "older-image",
                       sender_id="alice", conversation_id="alice")
    messages = [original] + [replace(original, message_id=str(index), type="text") for index in range(50)]
    with patch.object(web, "_enrich_for_analysis", return_value=([], [])) as enrich:
        web._reply_media_context({}, messages, ["older-image", "bob-image"])
    context = enrich.call_args.args[1]
    assert context[0] is original
    assert len(context) == 41
    assert all(item.conversation_id == "alice" for item in context)
    assert enrich.call_args.kwargs == {"max_media": 41, "cached_only": True}


def test_media_job_uses_selected_source_instead_of_default_chat_file():
    photo = Message("2026-11-03", "Alice", "image", "[image]", "Alice", "same-id",
                    sender_id="alice", conversation_id="alice")
    request = web.MediaAnalysisRequest(person="Alice", csv_path="data/imported.jsonl", source_format="jsonl", message_ids=["same-id"])
    with patch.object(web, "_config", return_value={}), patch.object(web, "_message_store", return_value={"by_conversation": {"Alice": [photo]}}) as loader, patch.object(web._MEDIA_EXECUTOR, "submit"):
        result = web.api_start_media_analysis(request)
    assert loader.call_args.args[1] == "data/imported.jsonl"
    assert loader.call_args.kwargs["source_format"] == "jsonl"
    web._MEDIA_JOBS.pop(result["id"], None)


def test_installing_offline_speech_engine_invalidates_native_transcript_cache(tmp_path):
    from src.multimodal import MultimodalProcessor
    audio = tmp_path / "voice.wav"
    audio.write_bytes(b"audio")
    model = tmp_path / "model"
    model.mkdir()
    (model / "model.bin").write_bytes(b"weights")
    message = Message("2026-11-03", "Alice", "voice", "[voice]", "Alice", "voice-id", media_path=str(audio))
    processor = MultimodalProcessor(tmp_path)
    with patch.object(processor, "_offline_asr", return_value=None):
        previous = processor._cache_key(message, audio, use_vision=False, allow_remote=False)
    with patch.object(processor, "_offline_asr", return_value=(tmp_path / "python", tmp_path / "worker", model)):
        current = processor._cache_key(message, audio, use_vision=False, allow_remote=False)
    assert previous != current


def test_reply_media_lookup_does_not_resolve_or_recognize_missing_media(tmp_path):
    from src.multimodal import MultimodalProcessor
    processor = MultimodalProcessor(tmp_path)
    photo = Message("2026-11-03", "朋友", "image", "[图片]", "朋友", "photo", conversation_id="peer")
    with patch.object(web, "_media_processor", return_value=processor), \
         patch.object(processor, "extract", side_effect=AssertionError("blocking recognition")), \
         patch.object(web, "_prefetch_media", return_value="queued") as prefetch:
        messages, evidence = web._enrich_for_analysis({}, [photo], cached_only=True)
    assert messages == [photo]
    assert evidence[0]["status"] == "pending"
    assert evidence[0]["metadata"]["background_status"] == "queued"
    prefetch.assert_called_once()


def test_source_transcript_is_immediately_available_without_prefetch(tmp_path):
    from src.multimodal import MultimodalProcessor
    voice = Message("2026-11-03", "朋友", "voice", "[语音]", "朋友", "voice", transcript="下午见")
    with patch.object(web, "_media_processor", return_value=MultimodalProcessor(tmp_path)), \
         patch.object(web, "_prefetch_media", side_effect=AssertionError("unnecessary work")):
        messages, evidence = web._enrich_for_analysis({}, [voice], cached_only=True)
    assert "下午见" in messages[0].content
    assert evidence[0]["status"] == "ready"


def test_prefetch_is_bounded_and_deduplicated():
    message = Message("2026-11-03", "朋友", "image", "[图片]", "朋友", "photo", conversation_id="peer")
    with patch.object(web, "_MEDIA_PREFETCH", {}), patch.object(web._MEDIA_EXECUTOR, "submit") as submit:
        assert web._prefetch_media({}, message) == "queued"
        assert web._prefetch_media({}, message) == "queued"
        assert submit.call_count == 1
        for index in range(1, 6):
            assert web._prefetch_media({}, replace(message, message_id=str(index))) == "queued"
        assert web._prefetch_media({}, replace(message, message_id="overflow")) == "deferred"
        assert submit.call_count == 6


def test_zero_media_budget_never_starts_work():
    message = Message("2026-11-03", "朋友", "image", "[图片]")
    with patch.object(web, "_media_processor", side_effect=AssertionError("zero budget")):
        assert web._enrich_for_analysis({}, [message], max_media=0) == ([message], [])
