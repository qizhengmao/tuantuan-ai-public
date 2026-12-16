from __future__ import annotations

from copy import deepcopy
from pathlib import Path
import unittest
import tempfile
from unittest.mock import patch

from src.wechat_sender import SendTarget, VerifiedTextSender, resolve_send_target
from src.wechat_visual_sender import ClipboardTransaction, InputCalibration, VisualTextAdapter, WindowsVisualBackend, calibrate_input, load_input_calibration, parse_input_calibration, save_input_calibration, verify_ocr_observation


CATALOGUE = {"conversations": [{"id": "person-1", "key": "测试甲", "name": "测试甲"}]}
REQUEST = {"conversation_id": "person-1", "conversation": "测试甲", "text": "原样发送\n第二行", "request_id": "synthetic-operation-0001"}


class FakeAdapter:
    def __init__(self, *, draft="", change_after_write=False, altered=False, fail_send=False):
        self.draft = draft
        self.change_after_write = change_after_write
        self.altered = altered
        self.fail_send = fail_send
        self.writes = self.sends = self.closed = 0

    def inspect(self, target):
        return {"target": target}

    def verify_target(self, witness, target):
        if self.change_after_write and self.writes:
            raise ValueError("会话已经切换")

    def read_draft(self, witness):
        return self.draft

    def write_draft(self, witness, target, text):
        self.writes += 1
        self.draft = "被改写" if self.altered else text

    def submit(self, witness, target):
        self.sends += 1
        if self.fail_send:
            raise RuntimeError("发送调用结果未知")

    def close(self):
        self.closed += 1


class VerifiedSenderTests(unittest.TestCase):
    def sender(self, adapter, **kwargs):
        return VerifiedTextSender(lambda: deepcopy(CATALOGUE), lambda: adapter, **kwargs)

    def test_draft_is_read_back_but_never_sent(self):
        adapter = FakeAdapter()
        result = self.sender(adapter).perform("draft", REQUEST)
        self.assertEqual(result["status"], "draft_ready")
        self.assertEqual((adapter.writes, adapter.sends, adapter.closed), (1, 0, 1))
        self.assertFalse(result["delivered"])

    def test_duplicate_names_and_missing_identity_rejected_before_ui(self):
        catalogue = {"conversations": [{"id": f"person-{index}", "key": f"同名 [person-{index}]", "name": "同名"} for index in [1, 2]]}
        with self.assertRaisesRegex(ValueError, "同名"):
            resolve_send_target({"conversation_id": "person-1", "conversation": "同名 [person-1]"}, catalogue)
        with self.assertRaisesRegex(ValueError, "身份"):
            resolve_send_target({"conversation": "测试甲"}, CATALOGUE)
        spaced = {"conversations": [*CATALOGUE["conversations"], {"id": "person-2", "key": "测 试甲", "name": "测 试甲"}]}
        with self.assertRaisesRegex(ValueError, "同名"):
            resolve_send_target(REQUEST, spaced)

    def test_existing_other_draft_is_not_overwritten(self):
        adapter = FakeAdapter(draft="用户原有未发送草稿")
        result = self.sender(adapter).perform("send", REQUEST)
        self.assertEqual(result["status"], "rejected")
        self.assertEqual((adapter.writes, adapter.sends), (0, 0))

    def test_title_changes_or_text_changes_never_send(self):
        for options in [{"change_after_write": True}, {"altered": True}]:
            adapter = FakeAdapter(**options)
            result = self.sender(adapter).perform("send", REQUEST)
            self.assertFalse(result["ok"])
            self.assertEqual(adapter.sends, 0)

    def test_native_submit_is_not_delivery_and_duplicate_request_does_not_repeat(self):
        adapter = FakeAdapter()
        sender = self.sender(adapter)
        result = sender.perform("send", REQUEST)
        self.assertEqual(result["status"], "submitted")
        self.assertFalse(result["delivered"])
        self.assertTrue(sender.perform("send", REQUEST)["replayed"])
        self.assertEqual(adapter.sends, 1)

    def test_unknown_invocation_is_not_retried(self):
        adapter = FakeAdapter(fail_send=True)
        sender = self.sender(adapter)
        self.assertEqual(sender.perform("send", REQUEST)["status"], "unknown")
        self.assertEqual(sender.perform("send", REQUEST)["status"], "unknown")
        self.assertEqual(adapter.sends, 1)

    def test_preparation_failure_does_not_invoke_send(self):
        adapter = FakeAdapter()
        result = self.sender(adapter, prepare_send=lambda target, text: {}).perform("send", REQUEST)
        self.assertFalse(result["ok"])
        self.assertEqual(adapter.sends, 0)

    def test_echo_distinguishes_observed_from_unknown_without_delivery_claim(self):
        for state, expected in [("observed", "observed"), ("pending", "unknown"), ("expired", "unknown")]:
            adapter = FakeAdapter()
            result = self.sender(adapter, prepare_send=lambda target, text: {"attempt_id": "attempt-1"},
                                 observe_send=lambda attempt: {"state": state}).perform("send", REQUEST)
            self.assertEqual(result["status"], expected)
            self.assertEqual(result["attempt_id"], "attempt-1")
            self.assertFalse(result["delivered"])
            self.assertEqual(adapter.sends, 1)


class FakeVisualBackend:
    def __init__(self):
        self.current = "测试甲"
        self.width = 1000
        self.clicked = []
        self.written = []
        self.draft = ""
        self.change_during_ocr = False
        self.change_before_action = False
        self.show_send_button = True

    def geometry(self):
        return {"window_id": (1, 2), "width": self.width, "height": 700, "dpi": 96, "left": 0, "top": 0}

    def focus(self):
        pass

    def require_foreground(self):
        pass

    def observe(self, target):
        result = {"status": "ready", "titles": [self.current], "send_buttons": [{"x": 900, "y": 650, "width": 60, "height": 24}] if self.show_send_button else [], "token": self.current}
        if self.change_during_ocr:
            self.current = "测试乙"
        return result

    def assert_observation(self, token):
        if token != self.current:
            raise ValueError("微信标题在核验后发生变化")

    def read_input(self, relative, token):
        self.assert_observation(token)
        return self.draft

    def write_input(self, relative, text, token):
        if self.change_before_action:
            self.current = "测试乙"
        self.assert_observation(token)
        self.written.append((relative, text))
        self.draft = text

    def click(self, relative, token):
        if self.change_before_action:
            self.current = "测试乙"
        self.assert_observation(token)
        self.clicked.append(relative)


class VisualSenderTests(unittest.TestCase):
    def test_persisted_calibration_roundtrip_preserves_process_revision(self):
        calibration = InputCalibration((11, 22, 1000.5, "Qt51514QWindowIcon"), 1000, 700, 96, 500, 580)
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "calibration.json"
            save_input_calibration(path, calibration)
            self.assertEqual(load_input_calibration(path), calibration)
            path.write_text('{"version":1,"x":true}', encoding='utf-8')
            self.assertIsNone(load_input_calibration(path))

    def test_persisted_calibration_rejects_invalid_types_and_outside_points(self):
        valid = {"version": 1, "window_id": [11, 22, 1000.5, "Qt51514QWindowIcon"], "width": 1000, "height": 700, "dpi": 96, "x": 500, "y": 580}
        for change in [{"x": True}, {"x": 50}, {"y": 680}, {"dpi": "96"}, {"window_id": [11, 22, float("nan"), "Qt51514QWindowIcon"]}]:
            with self.assertRaises(ValueError):
                parse_input_calibration({**valid, **change})

    def setUp(self):
        self.target = SendTarget("person-1", "测试甲", "测试甲")
        self.backend = FakeVisualBackend()
        self.adapter = VisualTextAdapter(self.backend, InputCalibration((1, 2), 1000, 700, 96, 500, 580))

    def test_calibration_and_fresh_ocr_button_are_used(self):
        witness = self.adapter.inspect(self.target)
        self.adapter.write_draft(witness, self.target, "文本")
        self.adapter.submit(witness, self.target)
        self.assertEqual(self.backend.written, [((500, 580), "文本")])
        self.assertEqual(self.backend.clicked, [(930, 662)])

    def test_calibration_accepts_a_tap_completed_between_polls(self):
        with patch("win32api.GetAsyncKeyState", side_effect=[0, 1]), patch("win32api.GetCursorPos", return_value=(500, 580)):
            calibration = calibrate_input(self.backend, self.target, timeout=1)
        self.assertEqual((calibration.x, calibration.y), (500, 580))
        self.assertEqual(self.backend.clicked + self.backend.written, [])

    def test_empty_editor_does_not_require_button_but_submit_always_does(self):
        self.backend.show_send_button = False
        witness = self.adapter.inspect(self.target)
        self.adapter.write_draft(witness, self.target, "文本")
        with self.assertRaisesRegex(ValueError, "发送按钮"):
            self.adapter.submit(witness, self.target)
        self.assertEqual(self.backend.clicked, [])
        self.backend.show_send_button = True
        self.adapter.submit(witness, self.target)
        self.assertEqual(self.backend.clicked, [(930, 662)])

    def test_scaled_ocr_boxes_map_back_to_original_pixels_without_guessing_glyphs(self):
        from PIL import Image
        backend = WindowsVisualBackend.__new__(WindowsVisualBackend)
        backend.root = Path('.')
        backend.geometry = self.backend.geometry
        backend.require_foreground = lambda: None
        backend.assert_observation = lambda token: None
        recognized = {"status": "ready", "lines": [
            {"text": "测 试 甲", "x": 40, "y": 60, "width": 100, "height": 30},
            {"text": "发 送", "x": 1200, "y": 300, "words": [
                {"text": "发", "x": 1200, "y": 300, "width": 20, "height": 40},
                {"text": "送", "x": 1220, "y": 300, "width": 20, "height": 40}]}]}
        with patch("PIL.ImageGrab.grab", return_value=Image.new("RGB", (1000, 700), "white")), patch("src.multimodal.recognize_image_local", return_value=recognized):
            observation = backend.observe(self.target)
        self.assertEqual(verify_ocr_observation(observation, self.target), (910, 660))
        observation["titles"] = ["测诅甲"]
        with self.assertRaisesRegex(ValueError, "标题"):
            verify_ocr_observation(observation, self.target, require_send=False)

    def test_window_resize_or_title_change_blocks_actions(self):
        witness = self.adapter.inspect(self.target)
        self.backend.current = "测试乙"
        with self.assertRaisesRegex(ValueError, "标题"):
            self.adapter.submit(witness, self.target)
        self.backend.current = "测试甲"
        self.backend.width = 1001
        with self.assertRaisesRegex(ValueError, "重新校准"):
            self.adapter.write_draft(witness, self.target, "文本")
        self.assertEqual(self.backend.clicked + self.backend.written, [])

    def test_ambiguous_or_absent_ocr_never_guesses(self):
        for observation in [{"status": "error"}, {"status": "ready", "titles": ["测试甲", "测试甲"]},
                            {"status": "ready", "titles": ["测试甲"], "send_buttons": []}]:
            with self.assertRaises(ValueError):
                verify_ocr_observation(observation, self.target)

    def test_switch_during_ocr_or_immediately_before_write_is_rejected(self):
        witness = self.adapter.inspect(self.target)
        self.backend.change_during_ocr = True
        with self.assertRaisesRegex(ValueError, "标题"):
            self.adapter.inspect(self.target)
        self.backend.change_during_ocr = False
        self.backend.current = "测试甲"
        self.backend.change_before_action = True
        with self.assertRaisesRegex(ValueError, "标题"):
            self.adapter.write_draft(witness, self.target, "文本")
        self.assertEqual(self.backend.clicked + self.backend.written, [])

    def test_submit_rereads_draft_and_verifies_after_final_read(self):
        witness = self.adapter.inspect(self.target)
        self.adapter.write_draft(witness, self.target, "文本")
        self.backend.draft = "改过的草稿"
        with self.assertRaisesRegex(ValueError, "草稿已变化"):
            self.adapter.submit(witness, self.target)
        self.backend.draft = "文本"
        self.backend.change_before_action = True
        with self.assertRaisesRegex(ValueError, "标题"):
            self.adapter.submit(witness, self.target)
        self.assertEqual(self.backend.clicked, [])

    def test_submit_remains_bound_to_the_user_confirmed_preview(self):
        witness = self.adapter.inspect(self.target)
        self.adapter.write_draft(witness, self.target, "文本")
        def changed_preview():
            raise ValueError("用户确认的预览已变化")
        self.adapter._preview_guard = changed_preview
        with self.assertRaisesRegex(ValueError, "预览已变化"):
            self.adapter.submit(witness, self.target)
        self.assertEqual(self.backend.clicked, [])


class FakeClipboard:
    def __init__(self, data):
        self.data, self.sequence, self.owner = dict(data), 1, 0

    def OpenClipboard(self): pass
    def CloseClipboard(self): pass
    def GetClipboardSequenceNumber(self): return self.sequence
    def GetClipboardOwner(self): return self.owner
    def GetClipboardData(self, kind): return self.data[kind]
    def EnumClipboardFormats(self, current): return next((kind for kind in sorted(self.data) if kind > current), 0)
    def EmptyClipboard(self): self.data.clear(); self.sequence += 1
    def SetClipboardData(self, kind, value): self.data[kind] = value; self.sequence += 1


class ClipboardTransactionTests(unittest.TestCase):
    def test_publish_on_close_with_null_owner_does_not_look_like_foreign_copy(self):
        class PublishOnClose(FakeClipboard):
            pending = False
            def SetClipboardData(self, kind, value):
                super().SetClipboardData(kind, value)
                self.pending = True
            def CloseClipboard(self):
                if self.pending:
                    self.sequence += 1
                    self.pending = False
            def GetClipboardOwner(self):
                raise RuntimeError("native NULL owner")
        api = PublishOnClose({13: "原文字"})
        transaction = ClipboardTransaction(api, 13, lambda owner: bool(owner))
        transaction.set_text("")
        self.assertEqual(transaction.copied_text(), "")
        transaction.restore()
        self.assertEqual(api.data, {13: "原文字"})

    def test_null_owner_after_an_unrelated_sequence_change_still_refuses(self):
        api = FakeClipboard({13: "原文字"})
        transaction = ClipboardTransaction(api, 13, lambda owner: bool(owner))
        transaction.set_text("")
        api.SetClipboardData(13, "外部新内容")
        with patch.object(api, "GetClipboardOwner", side_effect=RuntimeError("native NULL owner")):
            with self.assertRaisesRegex(ValueError, "复制来源"):
                transaction.copied_text()
        transaction.restore()
        self.assertEqual(api.data, {13: "外部新内容"})

    def test_restores_all_supported_formats(self):
        original = {13: "原文字", 1: b"original", 49152: b"<p>rich</p>"}
        api = FakeClipboard(original)
        transaction = ClipboardTransaction(api, 13, lambda owner: owner == 10)
        transaction.set_text("")
        api.owner = 10
        api.SetClipboardData(13, "草稿")
        self.assertEqual(transaction.copied_text(), "草稿")
        transaction.restore()
        self.assertEqual(api.data, original)

    def test_unsupported_handle_is_rejected_before_empty(self):
        api = FakeClipboard({2: 12345})
        with self.assertRaisesRegex(ValueError, "无法安全保存"):
            ClipboardTransaction(api, 13, lambda owner: True)
        self.assertEqual((api.data, api.sequence), ({2: 12345}, 1))

    def test_other_clipboard_owner_change_is_never_overwritten(self):
        api = FakeClipboard({13: "原文字"})
        transaction = ClipboardTransaction(api, 13, lambda owner: owner == 10)
        transaction.set_text("")
        api.owner = 20
        api.SetClipboardData(13, "用户刚复制的内容")
        with self.assertRaisesRegex(ValueError, "复制来源"):
            transaction.copied_text()
        transaction.restore()
        self.assertEqual(api.data, {13: "用户刚复制的内容"})


if __name__ == "__main__":
    unittest.main()
