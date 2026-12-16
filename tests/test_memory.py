from __future__ import annotations

import tempfile
import unittest
import sqlite3
from dataclasses import replace
from contextlib import closing
from pathlib import Path

from src.memory import MemoryStore
from src.parse import Message


class MemoryTests(unittest.TestCase):
    def test_sync_is_incremental_and_search_returns_context(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            store = MemoryStore(Path(directory) / "memory.sqlite3")
            messages = [
                Message("2025-01-01 10:00", "我", "text", "我们去吃火锅吧", "小明"),
                Message("2025-01-01 10:01", "小明", "text", "好呀，今晚去", "小明"),
                Message("2025-01-02 10:00", "我", "text", "明天开会", "小明"),
            ]
            self.assertTrue(store.sync("source-a", messages))
            self.assertFalse(store.sync("source-a", messages))
            found = store.search("火锅", source_key="source-a", conversation="小明", limit=1, window=1)
            self.assertEqual([item.content for item in found], ["我们去吃火锅吧", "好呀，今晚去"])

    def test_sources_and_conversations_are_isolated(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            store = MemoryStore(Path(directory) / "memory.sqlite3")
            store.sync("a", [Message("1", "甲", "text", "同一个词", "甲")])
            store.sync("b", [Message("1", "乙", "text", "同一个词", "乙")])
            self.assertEqual(store.search("同一个词", source_key="a", conversation="乙"), [])
            self.assertEqual(store.search("同一个词", source_key="b", conversation="乙")[0].sender, "乙")

    def test_unchanged_revision_never_traverses_messages(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            store = MemoryStore(Path(directory) / "memory.sqlite3")
            store.sync("a", [Message("1", "A", "text", "hello", "A")], fingerprint="revision-1")

            def forbidden_iterator():
                raise AssertionError("unchanged source was traversed")
                yield

            self.assertFalse(store.sync("a", forbidden_iterator(), fingerprint="revision-1"))

    def test_append_writes_only_new_row_and_keeps_fts_consistent(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "memory.sqlite3"
            store = MemoryStore(path)
            original = [Message(str(n), "A", "text", f"message {n}", "A", message_id=f"m-{n}") for n in range(50)]
            store.sync("a", original, fingerprint="1")
            with closing(sqlite3.connect(path)) as connection:
                connection.executescript("""
                    CREATE TABLE mutations(kind TEXT);
                    CREATE TRIGGER track_insert AFTER INSERT ON memory_messages BEGIN INSERT INTO mutations VALUES ('insert'); END;
                    CREATE TRIGGER track_update AFTER UPDATE ON memory_messages BEGIN INSERT INTO mutations VALUES ('update'); END;
                    CREATE TRIGGER track_delete AFTER DELETE ON memory_messages BEGIN INSERT INTO mutations VALUES ('delete'); END;
                """)
            store.sync("a", [*original, Message("50", "A", "text", "unique appended", "A", message_id="m-50")], fingerprint="2")
            with closing(sqlite3.connect(path)) as connection:
                self.assertEqual(connection.execute("SELECT kind FROM mutations").fetchall(), [("insert",)])
                self.assertEqual(connection.execute("SELECT count(*) FROM memory_fts").fetchone()[0], 51)
            self.assertEqual(store.search("unique", source_key="a", window=0)[0].message_id, "m-50")

    def test_append_also_detects_edit_and_removal_in_earlier_history(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            store = MemoryStore(Path(directory) / "memory.sqlite3")
            first = Message("1", "A", "text", "outdated", "A", message_id="m-1")
            deleted = Message("2", "A", "text", "removed", "A", message_id="m-2")
            store.sync("a", [first, deleted])
            store.sync("a", [replace(first, content="corrected"), Message("3", "A", "text", "new third", "A", message_id="m-3"), Message("4", "A", "text", "new fourth", "A", message_id="m-4")])
            self.assertEqual(store.search("outdated", source_key="a"), [])
            self.assertEqual(store.search("removed", source_key="a"), [])
            self.assertEqual([m.message_id for m in store.recent(source_key="a")], ["m-1", "m-3", "m-4"])
            self.assertEqual(store.search("corrected", source_key="a", window=0)[0].content, "corrected")

    def test_retrieval_preserves_identity_and_media_fields(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            store = MemoryStore(Path(directory) / "memory.sqlite3")
            message = Message("1", "同名", "voice", "转写内容", "同名群", "msg-1", "voice.wav", 2.5, "转写内容", "wxid_a", "room@chatroom", False, "group")
            store.sync("a", [message])
            self.assertEqual(store.recent(source_key="a"), [message])
            self.assertEqual(store.search("转写内容", source_key="a", window=0), [message])
            changed = replace(message, sender_id="wxid_b", is_self=True)
            self.assertTrue(store.sync("a", [changed]))
            self.assertEqual(store.recent(source_key="a"), [changed])

    def test_same_named_conversations_do_not_leak_into_hit_context(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            store = MemoryStore(Path(directory) / "memory.sqlite3")
            messages = [
                Message("1", "A", "text", "needle", "同名", message_id="1", conversation_id="wxid_a"),
                Message("2", "B", "text", "unrelated secret", "同名", message_id="1", conversation_id="wxid_b"),
            ]
            store.sync("a", messages)
            self.assertEqual(store.search("needle", source_key="a", window=2), [messages[0]])
            self.assertEqual(len(store.recent(source_key="a")), 2)

    def test_existing_database_is_upgraded_without_losing_rows(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "memory.sqlite3"
            with closing(sqlite3.connect(path)) as connection:
                connection.executescript("""
                    CREATE TABLE memory_sources(source_key TEXT PRIMARY KEY, fingerprint TEXT NOT NULL, updated_at TEXT NOT NULL);
                    CREATE TABLE memory_messages(source_key TEXT NOT NULL, message_id TEXT NOT NULL, ordinal INTEGER NOT NULL, time TEXT NOT NULL, sender TEXT NOT NULL, type TEXT NOT NULL, content TEXT NOT NULL, conversation TEXT NOT NULL, PRIMARY KEY(source_key,message_id));
                    INSERT INTO memory_sources VALUES ('a', 'old-revision', 'now');
                    INSERT INTO memory_messages VALUES ('a', 'old-internal-id', 0, '1', 'A', 'text', 'preserved', 'A');
                """)
            store = MemoryStore(path)
            self.assertEqual(store.recent(source_key="a")[0].content, "preserved")
            original = Message("1", "A", "text", "preserved", "A", message_id="source-id", sender_id="wxid_a")
            self.assertTrue(store.sync("a", [original], fingerprint="old-revision"))
            self.assertEqual(store.search("preserved", source_key="a", window=0), [original])


if __name__ == "__main__":
    unittest.main()
