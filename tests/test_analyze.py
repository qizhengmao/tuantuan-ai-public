from __future__ import annotations

import unittest
from dataclasses import replace
from unittest.mock import patch

from src.analyze import analyze_persona, analyze_stratified_persona, StratifiedPersonaMessage
from src.parse import Message


class FakePersonaClient:
    def __init__(self) -> None:
        self.calls = 0

    def chat_json(self, messages, *, model=None, temperature=0.2):
        self.calls += 1
        prompt = messages[-1]["content"]
        if "形成一份最终性格画像" in prompt:
            return {"person": "朋友", "sample_size": 3, "overview": "测试画像"}
        return {"chunk_index": self.calls, "traits": ["测试倾向"]}


class AnalyzeProgressTests(unittest.TestCase):
    def test_windowed_desktop_persona_works_without_console_streams(self):
        records = [StratifiedPersonaMessage(Message(str(index), "Me", "text", "test", "Contact"),
                                            "2026-Q4", "Contact", "private", "test") for index in range(2)]
        for workers in (1, 2):
            with self.subTest(workers=workers), patch("src.analyze.sys.stderr", None):
                persona, summaries = analyze_stratified_persona(
                    records, person="Me", client=FakePersonaClient(), model="test", coverage={},
                    chunk_size=1, workers=workers, client_factory=FakePersonaClient,
                )
            self.assertTrue(persona)
            self.assertEqual(len(summaries), 2)

    def test_recognized_media_survives_persona_sampling_within_message_budget(self):
        messages = [Message(str(i), "朋友", "text", str(i), "朋友", message_id=str(i)) for i in range(10)]
        messages[7] = replace(messages[7], type="image", content="[图片]\n[媒体提取证据；来源=windows_ocr+codex_vision]已完成画面理解")
        seen = []
        def chunk(items, **kwargs):
            seen.extend(items)
            return {}
        with patch("src.analyze._analyze_persona_chunk", side_effect=chunk), patch(
            "src.analyze._merge_persona_summaries", return_value={}
        ):
            analyze_persona(messages, person="朋友", client=FakePersonaClient(), model="test", max_messages=4)
        self.assertEqual(len(seen), 4)
        self.assertIn(messages[7], seen)
        self.assertIn(messages[0], seen)
        self.assertIn(messages[-1], seen)
        self.assertEqual(len({item.message_id for item in seen}), 4)

    def test_media_anchors_do_not_exceed_budget_when_all_messages_are_enriched(self):
        messages = [Message(str(i), "朋友", "voice", "[媒体提取证据]转写", "朋友", message_id=str(i)) for i in range(10)]
        seen = []
        with patch("src.analyze._analyze_persona_chunk", side_effect=lambda items, **kwargs: seen.extend(items) or {}), patch(
            "src.analyze._merge_persona_summaries", return_value={}
        ):
            analyze_persona(messages, person="朋友", client=FakePersonaClient(), model="test", max_messages=3)
        self.assertEqual(len(seen), 3)
        self.assertEqual(seen[0], messages[0])
        self.assertEqual(seen[-1], messages[-1])

    def test_my_stratified_persona_keeps_every_media_record_without_sampling(self):
        messages = [Message(str(i), "我", "text", str(i), "朋友", message_id=str(i)) for i in range(10)]
        messages[7] = replace(messages[7], type="video", content="[媒体提取证据]视频采样结果")
        records = [StratifiedPersonaMessage(item, "2026-Q4", "朋友", "私聊", "生活") for item in messages]
        seen = []
        with patch("src.analyze._analyze_stratified_persona_chunk", side_effect=lambda items, **kwargs: seen.extend(items) or {}), patch(
            "src.analyze._merge_stratified_persona_summaries", return_value={}
        ):
            analyze_stratified_persona(records, person="我", client=FakePersonaClient(), model="test", coverage={}, chunk_size=3)
        self.assertEqual(len(seen), len(records))
        self.assertIn(records[7], seen)

    def test_parallel_analysis_keeps_chunk_order_and_timeline_coverage(self):
        messages = [Message(str(i), "朋友", "text", str(i), "朋友") for i in range(10)]
        seen = []
        def chunk(items, **kwargs):
            seen.extend(int(item.content) for item in items)
            return {"chunk": kwargs["chunk_index"]}
        with patch("src.analyze._analyze_persona_chunk", side_effect=chunk), patch(
            "src.analyze._merge_persona_summaries", return_value={}
        ) as merge:
            analyze_persona(messages, person="朋友", client=FakePersonaClient(), model="test",
                            chunk_size=1, max_messages=4, workers=3,
                            client_factory=FakePersonaClient)
        self.assertEqual(sorted(seen), [0, 3, 6, 9])
        self.assertEqual(merge.call_args.args[0], [{"chunk": i} for i in range(1, 5)])

    def test_persona_progress_tracks_real_chunks_and_merge(self) -> None:
        messages = [
            Message(str(index), "朋友", "text", f"消息{index}", "朋友")
            for index in range(3)
        ]
        progress = []
        result = analyze_persona(
            messages,
            person="朋友",
            client=FakePersonaClient(),
            model="test",
            chunk_size=2,
            max_messages=10,
            progress_callback=lambda percentage, stage: progress.append((percentage, stage)),
        )
        self.assertEqual(result["overview"], "测试画像")
        self.assertEqual(progress[0][0], 5)
        self.assertTrue(any("1/2" in stage for _, stage in progress))
        self.assertTrue(any("2/2" in stage for _, stage in progress))
        self.assertEqual(progress[-2][0], 90)
        self.assertEqual(progress[-1][0], 96)


if __name__ == "__main__":
    unittest.main()
