from __future__ import annotations

from dataclasses import replace
from pathlib import Path
from unittest.mock import patch
import wave

import pytest
from PIL import Image

from src.multimodal import MultimodalProcessor, format_analysis_messages
from src.parse import Message


def test_desktop_ocr_restores_rotated_boxes_in_source_image_coordinates(tmp_path):
    from PIL import Image
    from src.multimodal import recognize_image_local
    picture = tmp_path / "controls.png"
    Image.new("RGB", (200, 100), "white").save(picture)
    raw = {"status": "ready", "text_angle": 90, "lines": [
        {"text": "control", "x": 80, "y": 40, "width": 20, "height": 10}]}
    with patch.object(MultimodalProcessor, "_run_worker", return_value=raw):
        result = recognize_image_local(picture, root=tmp_path)
    assert result["boxes_coordinate_space"] == "source"
    assert result["lines"][0]["x"] == pytest.approx(100)
    assert result["lines"][0]["y"] == pytest.approx(30)
    assert result["lines"][0]["width"] == pytest.approx(10)
    assert result["lines"][0]["height"] == pytest.approx(20)
    assert raw["lines"][0]["x"] == 80


def test_desktop_ocr_invalid_geometry_never_returns_actionable_boxes(tmp_path):
    from PIL import Image
    from src.multimodal import recognize_image_local
    picture = tmp_path / "controls.png"
    Image.new("RGB", (200, 100), "white").save(picture)
    with patch.object(MultimodalProcessor, "_run_worker", return_value={"status": "ready", "text_angle": float("nan"), "lines": []}):
        result = recognize_image_local(picture, root=tmp_path)
    assert result["status"] == "error" and not result.get("lines")


def picture(tmp_path: Path) -> Message:
    path = tmp_path / "fixture.png"
    Image.new("RGB", (100, 80), "white").save(path)
    return Message("2026-11-03 12:00:00", "朋友", "image", "[图片]", "朋友",
                   message_id="m-1", media_path=str(path), sender_id="wxid_peer", conversation_id="wxid_peer", is_self=False)


def test_existing_voice_transcript_is_used_without_media_or_worker(tmp_path):
    processor = MultimodalProcessor(tmp_path)
    message = Message("1", "我", "voice", "[语音]", "朋友", transcript="下午见")
    with patch.object(processor, "_run_worker", side_effect=AssertionError("unnecessary recognition")):
        result = processor.extract(message)
    assert result.text == "下午见"
    assert result.method == "exported_transcript"
    assert result.local_only


def test_missing_media_is_explicitly_unavailable(tmp_path):
    result = MultimodalProcessor(tmp_path).extract(Message("1", "朋友", "image", "[图片]"))
    assert result.status == "unavailable"
    assert result.text == ""
    assert result.warnings


def test_image_ocr_preserves_source_identity_and_uncertainty(tmp_path):
    processor = MultimodalProcessor(tmp_path)
    message = picture(tmp_path)
    with patch.object(processor, "_run_worker", return_value={"status": "ready", "text": "明 天 开 会", "language": "zh-Hans-CN"}):
        enriched, reports = processor.enrich_messages([message])
    assert enriched[0].sender_id == "wxid_peer"
    assert enriched[0].is_self is False
    assert "明天开会" in enriched[0].content
    assert "windows_ocr" in enriched[0].content
    assert message.content == "[图片]"
    assert reports[0]["status"] == "partial"
    assert reports[0]["confidence"] is None
    assert reports[0]["metadata"]["width"] == 100
    assert reports[0]["warnings"]


def test_unchanged_media_uses_cache_and_file_change_invalidates_it(tmp_path):
    processor = MultimodalProcessor(tmp_path)
    message = picture(tmp_path)
    with patch.object(processor, "_run_worker", return_value={"status": "ready", "text": "cached"}) as worker:
        first = processor.extract(message)
        second = processor.extract(message)
        assert first.to_dict() == second.to_dict()
        assert worker.call_count == 1
        Image.new("RGB", (101, 80), "black").save(message.media_path)
        third = processor.extract(message)
        assert third.cache_key != first.cache_key
        assert worker.call_count == 2


def test_path_outside_allowed_media_roots_is_not_read(tmp_path):
    allowed = tmp_path / "allowed"
    allowed.mkdir()
    processor = MultimodalProcessor(tmp_path, allowed_roots=[allowed])
    with patch.object(processor, "_run_worker", side_effect=AssertionError("outside media read")):
        result = processor.extract(picture(tmp_path))
    assert result.status == "unavailable"


def test_external_vision_requires_both_configuration_and_request_approval(tmp_path):
    config = {"multimodal": {"vision": {"enabled": True, "base_url": "https://example.invalid/v1", "model": "vision-test"}}}
    processor = MultimodalProcessor(tmp_path, config)
    with patch.object(processor, "_run_worker", return_value={"status": "ready", "text": "local OCR"}), patch("src.llm.OpenAICompatibleClient") as client:
        result = processor.extract(picture(tmp_path), use_vision=True)
        client.assert_not_called()
    assert result.local_only
    assert any("未授权" in warning for warning in result.warnings)


def test_failed_authorized_external_request_does_not_claim_local_only(tmp_path):
    config = {"multimodal": {"vision": {"enabled": True, "base_url": "https://example.invalid/v1", "model": "vision-test"}}}
    processor = MultimodalProcessor(tmp_path, config)
    with patch.object(processor, "_run_worker", return_value={"status": "ready", "text": "local OCR"}), patch("src.llm.OpenAICompatibleClient") as client:
        client.return_value.chat_json.side_effect = ConnectionError("synthetic failure")
        result = processor.extract(picture(tmp_path), use_vision=True, allow_remote=True)
    assert result.local_only is False
    assert result.text == "local OCR"
    assert any("调用失败" in warning for warning in result.warnings)


def test_local_vision_is_explicit_and_receives_image_parts(tmp_path):
    config = {"multimodal": {"vision": {"enabled": True, "base_url": "http://127.0.0.1:11434/v1", "model": "local-vision"}}}
    processor = MultimodalProcessor(tmp_path, config)
    with patch.object(processor, "_run_worker", return_value={"status": "ready", "text": ""}), patch("src.llm.OpenAICompatibleClient") as client:
        client.return_value.chat_json.return_value = {"description": "一只杯子", "uncertainty": "无法确认材质"}
        result = processor.extract(picture(tmp_path), use_vision=True)
        request = client.return_value.chat_json.call_args.args[0]
    assert result.local_only
    assert "杯子" in result.text
    assert request[1]["content"][1]["image_url"]["url"].startswith("data:image/png;base64,")


def test_low_confidence_local_speech_is_reported_as_partial(tmp_path):
    audio = tmp_path / "voice.wav"
    with wave.open(str(audio), "wb") as wav:
        wav.setnchannels(1)
        wav.setsampwidth(2)
        wav.setframerate(16000)
        wav.writeframes(b"\x00\x00" * 16000)
    processor = MultimodalProcessor(tmp_path)
    payload = {"status": "ready", "text": "可能的转写", "segments": [{"text": "可能的转写", "confidence": 0.3}], "language": "zh-CN"}
    with patch.object(processor, "_ffmpeg", return_value=None), patch.object(processor, "_run_worker", return_value=payload):
        result = processor.extract(Message("1", "朋友", "voice", "[语音]", media_path=str(audio)))
    assert result.status == "partial"
    assert result.confidence == pytest.approx(0.3)
    assert result.method == "windows_speech"
    assert result.metadata["duration_seconds"] == pytest.approx(1.0)


def test_unrecognized_media_and_existing_transcripts_are_not_conflated():
    image = Message("1", "朋友", "image", "[图片]")
    voice = Message("2", "我", "voice", "下午见", transcript="下午见")
    assert "尚未识别" in format_analysis_messages([image])
    assert "尚未识别" not in format_analysis_messages([voice])
    assert "来源已有语音转写" in format_analysis_messages([voice])


def test_video_extracts_real_sample_frames_without_claiming_full_understanding(tmp_path):
    cv2 = pytest.importorskip("cv2")
    numpy = pytest.importorskip("numpy")
    path = tmp_path / "video.avi"
    writer = cv2.VideoWriter(str(path), cv2.VideoWriter_fourcc(*"MJPG"), 10, (100, 80))
    if not writer.isOpened():
        pytest.skip("test video codec unavailable")
    try:
        for index in range(20):
            writer.write(numpy.full((80, 100, 3), index * 10, dtype=numpy.uint8))
    finally:
        writer.release()
    processor = MultimodalProcessor(tmp_path, {"multimodal": {"video_frame_count": 3, "video_audio": False}})
    with patch.object(processor, "_run_worker", return_value={"status": "ready", "text": "采 样 画 面"}):
        result = processor.extract(Message("1", "朋友", "video", "[视频]", media_path=str(path)))
    assert result.status == "partial"
    assert result.metadata["duration_seconds"] == pytest.approx(2.0)
    assert len(result.frames) == 3
    assert all(Path(frame["path"]).is_file() for frame in result.frames)
    assert "采样画面" in result.text
    assert any("不能证明" in warning for warning in result.warnings)


def test_corrupt_media_reports_error_instead_of_fabricated_text(tmp_path):
    message = picture(tmp_path)
    Path(message.media_path).write_bytes(b"not an image")
    result = MultimodalProcessor(tmp_path).extract(message)
    assert result.status == "error"
    assert result.text == ""


def test_cached_only_never_invokes_recognition_and_reports_pending(tmp_path):
    processor = MultimodalProcessor(tmp_path)
    message = picture(tmp_path)
    with patch.object(processor, "extract", side_effect=AssertionError("blocking media work")):
        enriched, evidence = processor.enrich_messages([message], cached_only=True)
    assert evidence[0]["status"] == "pending"
    assert enriched[0] is message
    assert "尚未识别" in format_analysis_messages(enriched)


def test_completed_evidence_can_be_read_without_resolving_original_path(tmp_path):
    processor = MultimodalProcessor(tmp_path)
    message = picture(tmp_path)
    with patch.object(processor, "_run_worker", return_value={"status": "ready", "text": "cached"}):
        first = processor.extract(message)
    reader = MultimodalProcessor(tmp_path)
    original = replace(message, media_path="")
    with patch.object(reader, "extract", side_effect=AssertionError("blocking work")):
        assert reader.cached_result(original).cache_key == first.cache_key
        assert reader.cached_result(replace(original, conversation_id="another")) is None
        enriched, _ = reader.enrich_messages([original], cached_only=True)
        assert "cached" in enriched[0].content
        Image.new("RGB", (111, 80), "black").save(message.media_path)
        assert reader.cached_result(original) is None


def test_completed_visual_analysis_is_reused_without_another_upload(tmp_path):
    config = {"multimodal": {"vision": {"enabled": True, "provider": "codex"}}}
    processor = MultimodalProcessor(tmp_path, config)
    message = picture(tmp_path)
    with patch.object(processor, "_run_worker", return_value={"status": "ready", "text": ""}), patch("src.agent_clients.CodexCliClient") as client:
        client.return_value.image_json.return_value = {"description": "桌上有杯子", "visible_text": "", "uncertainty": "材质不确定"}
        vision = processor.extract(message, use_vision=True, allow_remote=True)
        assert not vision.local_only
        assert vision.metadata["vision_status"] == "ready"
    with patch.object(processor, "extract", side_effect=AssertionError("new upload")):
        enriched, results = processor.enrich_messages([replace(message, media_path="")], cached_only=True)
        persona_messages, _ = processor.enrich_messages([message])
    assert "杯子" in enriched[0].content
    assert "杯子" in persona_messages[0].content
    assert results[0]["method"].endswith("codex_vision")


def test_codex_vision_needs_explicit_invocation(tmp_path):
    processor = MultimodalProcessor(tmp_path, {"multimodal": {"vision": {"enabled": True, "provider": "codex"}}})
    with patch.object(processor, "_run_worker", return_value={"status": "ready", "text": ""}), patch("src.agent_clients.CodexCliClient") as client:
        result = processor.extract(picture(tmp_path), use_vision=True)
        client.assert_not_called()
    assert result.local_only
    assert any("未授权" in warning for warning in result.warnings)


def test_offline_asr_runtime_is_resolved_independently_of_frozen_executable(tmp_path):
    import sys
    runtime = tmp_path / "tools/asr-runtime/Scripts/python.exe"
    runtime.parent.mkdir(parents=True)
    runtime.touch()
    model = tmp_path / "output/models/faster-whisper-base/model.bin"
    model.parent.mkdir(parents=True)
    model.touch()
    (model.parent / "config.json").touch()
    (model.parent / "tokenizer.json").touch()
    worker = tmp_path / "bundled/tools/multimodal_asr.py"
    worker.parent.mkdir(parents=True)
    worker.touch()
    processor = MultimodalProcessor(tmp_path)
    with patch.object(sys, "_MEIPASS", str(tmp_path / "bundled"), create=True), \
         patch.object(sys, "executable", str(tmp_path / "desktop.exe")):
        settings = processor._offline_asr()
    assert settings is not None
    assert settings[0] == runtime
    assert settings[2] == model.parent


def test_failed_visual_analysis_is_retryable(tmp_path):
    processor = MultimodalProcessor(tmp_path, {"multimodal": {"vision": {"enabled": True, "provider": "codex"}}})
    with patch.object(processor, "_run_worker", return_value={"status": "ready", "text": "ocr"}), patch("src.agent_clients.CodexCliClient") as client:
        client.return_value.image_json.side_effect = [RuntimeError("failed"), {"description": "cup", "visible_text": "", "uncertainty": ""}]
        first = processor.extract(picture(tmp_path), use_vision=True, allow_remote=True)
        second = processor.extract(picture(tmp_path), use_vision=True, allow_remote=True)
    assert first.metadata["vision_status"] == "error"
    assert second.metadata["vision_status"] == "ready"
