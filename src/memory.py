"""Local-first lexical memory index for normalized chat messages.

The index intentionally has no mandatory embedding dependency.  SQLite FTS5
is used when available and a small token/LIKE scorer remains as a fallback for
older Python builds or Chinese text that an FTS tokenizer cannot segment well.
The public ``MemoryStore`` API is narrow so a future vector or hybrid backend
can replace it without changing the chat workflow.
"""

from __future__ import annotations

import hashlib
import json
import re
import sqlite3
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterable

from src.parse import Message


_TOKEN_RE = re.compile(r"[A-Za-z0-9_]+|[\u3400-\u9fff]")
_MEDIA_TYPES = {"image", "图片", "video", "视频", "sticker", "表情包", "file", "文件"}
_ROW_FIELDS = (
    "source_key", "message_id", "ordinal", "time", "sender", "type", "content", "conversation",
    "source_message_id", "media_path", "duration_seconds", "transcript", "sender_id",
    "conversation_id", "is_self", "conversation_type", "row_hash",
)


@dataclass(frozen=True)
class MemoryHit:
    message: Message
    score: float
    message_id: str


class MemoryStore:
    """Persistent per-source message index with a replaceable search API."""

    def __init__(self, db_path: str | Path) -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._ensure_schema()

    def sync(
        self,
        source_key: str,
        messages: Iterable[Message],
        *,
        fingerprint: str | None = None,
    ) -> bool:
        """Index a source if it changed; return whether rows were rewritten."""

        source = str(source_key)
        with self._connection() as connection:
            # A caller-provided file revision makes the hot read path O(1).
            # Do this before touching the iterable or scanning message text.
            existing = connection.execute(
                "SELECT fingerprint FROM memory_sources WHERE source_key = ?",
                (source,),
            ).fetchone()
            if fingerprint is not None and existing and existing[0] == fingerprint:
                return False
            rows = [message for message in messages if _is_indexable(message)]
            digest = fingerprint if fingerprint is not None else _messages_fingerprint(rows)
            if existing and existing[0] == digest:
                return False

            connection.execute("BEGIN IMMEDIATE")
            current = connection.execute(
                "SELECT fingerprint FROM memory_sources WHERE source_key = ?", (source,)
            ).fetchone()
            if current and current[0] == digest:
                return False

            # Compare every identity and payload: a growing export can also
            # contain edits or removals earlier in its history.
            previous = {
                str(row["message_id"]): (str(row["row_hash"]), int(row["rowid"]))
                for row in connection.execute(
                    "SELECT message_id, row_hash, rowid FROM memory_messages WHERE source_key = ?",
                    (source,),
                )
            }
            insert_rows: list[tuple] = []
            stale_fts_rowids: list[tuple[int]] = []
            occurrences: dict[str, int] = {}
            for ordinal, message in enumerate(rows):
                base_id = _message_id(message, ordinal)
                occurrence = occurrences.get(base_id, 0)
                occurrences[base_id] = occurrence + 1
                message_id = base_id if occurrence == 0 else f"{base_id}_{occurrence}"
                record = _message_record(source, message_id, ordinal, message)
                old = previous.pop(message_id, None)
                if old is None or old[0] != record[-1]:
                    insert_rows.append(record)
                    if old is not None:
                        stale_fts_rowids.append((old[1],))
            stale_fts_rowids.extend((old[1],) for old in previous.values())
            has_fts = self._fts_available(connection)
            if has_fts and stale_fts_rowids:
                connection.executemany("DELETE FROM memory_fts WHERE rowid = ?", stale_fts_rowids)
            connection.executemany(
                "DELETE FROM memory_messages WHERE source_key = ? AND message_id = ?",
                [(source, message_id) for message_id in previous],
            )
            connection.executemany(
                "INSERT INTO memory_messages(" + ",".join(_ROW_FIELDS) + ") VALUES ("
                + ",".join("?" for _ in _ROW_FIELDS) + ") ON CONFLICT(source_key, message_id) DO UPDATE SET "
                + ",".join(f"{field}=excluded.{field}" for field in _ROW_FIELDS[2:]),
                insert_rows,
            )
            if has_fts:
                for offset in range(0, len(insert_rows), 500):
                    identifiers = [row[1] for row in insert_rows[offset:offset + 500]]
                    connection.execute(
                        "INSERT INTO memory_fts(rowid, source_key, message_id, content, conversation, sender) "
                        "SELECT rowid, source_key, message_id, content, conversation, sender FROM memory_messages "
                        "WHERE source_key = ? AND message_id IN (" + ",".join("?" for _ in identifiers) + ")",
                        [source, *identifiers],
                    )
            connection.execute(
                """
                INSERT INTO memory_sources(source_key, fingerprint, updated_at)
                VALUES (?, ?, ?)
                ON CONFLICT(source_key) DO UPDATE SET
                  fingerprint = excluded.fingerprint,
                  updated_at = excluded.updated_at
                """,
                (source, digest, datetime.now(timezone.utc).isoformat()),
            )
        return True

    def search(
        self,
        query: str,
        *,
        source_key: str,
        conversation: str | None = None,
        sender: str | None = None,
        limit: int = 6,
        window: int = 2,
    ) -> list[Message]:
        """Return relevant messages plus a small local context window."""

        return [
            hit.message
            for hit in self.search_hits(
                query,
                source_key=source_key,
                conversation=conversation,
                sender=sender,
                limit=limit,
                window=window,
            )
        ]

    def search_hits(
        self,
        query: str,
        *,
        source_key: str,
        conversation: str | None = None,
        sender: str | None = None,
        limit: int = 6,
        window: int = 2,
    ) -> list[MemoryHit]:
        text = str(query or "").strip()
        if not text:
            return []
        limit = max(1, min(int(limit or 6), 30))
        window = max(0, min(int(window), 8))
        tokens = _query_tokens(text)
        if not tokens:
            return []

        with self._connection() as connection:
            candidates = self._find_candidates(
                connection,
                text,
                tokens,
                source_key=source_key,
                conversation=conversation,
                sender=sender,
                limit=max(limit * 8, 24),
            )
            if not candidates:
                return []

            hits: list[MemoryHit] = []
            used_ids: set[str] = set()
            centers = 0
            for row, base_score in candidates:
                message_id = str(row["message_id"])
                if message_id in used_ids:
                    continue
                used_ids.add(message_id)
                center = _row_to_message(row)
                context_rows = self._context_rows(
                    connection,
                    source_key=source_key,
                    center_ordinal=int(row["ordinal"]),
                    conversation=str(row["conversation"] or ""),
                    conversation_id=str(row["conversation_id"] or ""),
                    window=window,
                )
                # A hit carries the center score; context rows are returned as
                # additional zero-score entries by the caller-facing flattening
                # below, while preserving their original order.
                hits.append(MemoryHit(center, base_score, message_id))
                centers += 1
                for context_row in context_rows:
                    context_id = str(context_row["message_id"])
                    if context_id in used_ids:
                        continue
                    used_ids.add(context_id)
                    hits.append(MemoryHit(_row_to_message(context_row), base_score * 0.15, context_id))
                if centers >= limit:
                    break
            return hits

    def recent(
        self,
        *,
        source_key: str,
        conversation: str | None = None,
        limit: int = 40,
    ) -> list[Message]:
        with self._connection() as connection:
            clauses = ["source_key = ?"]
            params: list[object] = [str(source_key)]
            if conversation:
                clauses.append("conversation = ?")
                params.append(conversation)
            rows = connection.execute(
                "SELECT * FROM memory_messages WHERE "
                + " AND ".join(clauses)
                + " ORDER BY ordinal DESC LIMIT ?",
                [*params, max(1, min(int(limit), 200))],
            ).fetchall()
        return [_row_to_message(row) for row in reversed(rows)]

    def stats(self, *, source_key: str) -> dict[str, int | str]:
        with self._connection() as connection:
            row = connection.execute(
                "SELECT COUNT(*) AS count, MIN(time) AS first_time, MAX(time) AS last_time "
                "FROM memory_messages WHERE source_key = ?",
                (str(source_key),),
            ).fetchone()
        return {
            "message_count": int(row["count"] or 0),
            "first_time": str(row["first_time"] or ""),
            "last_time": str(row["last_time"] or ""),
        }

    def purge_before(self, cutoff: datetime) -> int:
        """Remove expired/undated text from both the rows and the FTS index."""
        from src.retention import utc_datetime
        threshold = utc_datetime(cutoff)
        if threshold is None:
            raise ValueError("Invalid retention cutoff")
        with self._connection() as connection:
            connection.execute("PRAGMA secure_delete=ON")
            stale = []
            sources = set()
            for row in connection.execute("SELECT rowid,time,source_key FROM memory_messages"):
                parsed = utc_datetime(row["time"])
                if parsed is None or parsed < threshold:
                    stale.append((row["rowid"],))
                    sources.add(row["source_key"])
            if not stale:
                return 0
            if self._fts_available(connection):
                connection.executemany("DELETE FROM memory_fts WHERE rowid=?", stale)
                connection.execute("INSERT INTO memory_fts(memory_fts) VALUES('optimize')")
            connection.executemany("DELETE FROM memory_messages WHERE rowid=?", stale)
            connection.executemany("UPDATE memory_sources SET fingerprint='' WHERE source_key=?",
                                   [(source,) for source in sources])
        with self._connection() as connection:
            connection.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        return len(stale)

    def _find_candidates(
        self,
        connection: sqlite3.Connection,
        query: str,
        tokens: list[str],
        *,
        source_key: str,
        conversation: str | None,
        sender: str | None,
        limit: int,
    ) -> list[tuple[sqlite3.Row, float]]:
        rows_by_id: dict[str, sqlite3.Row] = {}
        if self._fts_available(connection):
            fts_query = " OR ".join('"' + token.replace('"', '""') + '"' for token in tokens)
            try:
                rows = connection.execute(
                    """
                    SELECT m.*, bm25(memory_fts) AS fts_rank
                    FROM memory_fts
                    JOIN memory_messages AS m
                      ON m.source_key = memory_fts.source_key
                     AND m.message_id = memory_fts.message_id
                    WHERE memory_fts.source_key = ?
                      AND memory_fts MATCH ?
                    ORDER BY fts_rank
                    LIMIT ?
                    """,
                    (str(source_key), fts_query, limit),
                ).fetchall()
                rows_by_id.update({str(row["message_id"]): row for row in rows})
            except sqlite3.OperationalError:
                # Some SQLite builds expose FTS5 but not a tokenizer suitable
                # for the query.  The LIKE scorer below remains deterministic.
                pass

        clauses = ["source_key = ?"]
        params: list[object] = [str(source_key)]
        if conversation:
            clauses.append("conversation = ?")
            params.append(conversation)
        if sender:
            clauses.append("sender = ?")
            params.append(sender)
        token_clauses = []
        for token in tokens:
            token_clauses.append("(content LIKE ? OR conversation LIKE ? OR sender LIKE ?)")
            wildcard = f"%{token}%"
            params.extend([wildcard, wildcard, wildcard])
        clauses.append("(" + " OR ".join(token_clauses) + ")")
        try:
            like_rows = connection.execute(
                "SELECT * FROM memory_messages WHERE " + " AND ".join(clauses) + " LIMIT ?",
                [*params, limit],
            ).fetchall()
        except sqlite3.OperationalError:
            like_rows = []
        rows_by_id.update({str(row["message_id"]): row for row in like_rows})

        scored: list[tuple[sqlite3.Row, float]] = []
        lowered_query = query.lower()
        for row in rows_by_id.values():
            if conversation and str(row["conversation"] or "") != conversation:
                continue
            if sender and str(row["sender"] or "") != sender:
                continue
            haystack = " ".join(
                str(row[field] or "").lower() for field in ("content", "conversation", "sender")
            )
            score = sum(haystack.count(token.lower()) for token in tokens)
            if lowered_query in haystack:
                score += 3.0
            # Prefer the original FTS ranking only as a tie-breaker; the
            # explicit score is more predictable for Chinese single characters.
            score += max(0.0, 0.001 * float(row["ordinal"] or 0))
            if score > 0:
                scored.append((row, score))
        scored.sort(key=lambda item: (-item[1], int(item[0]["ordinal"] or 0)))
        return scored[:limit]

    @staticmethod
    def _context_rows(
        connection: sqlite3.Connection,
        *,
        source_key: str,
        center_ordinal: int,
        conversation: str,
        conversation_id: str = "",
        window: int,
    ) -> list[sqlite3.Row]:
        if window <= 0:
            return []
        identity_field = "conversation_id" if conversation_id else "conversation"
        return connection.execute(
            "SELECT * FROM memory_messages WHERE source_key = ? AND " + identity_field + " = ? "
            "AND ordinal BETWEEN ? AND ? ORDER BY ordinal",
            (str(source_key), conversation_id or conversation, center_ordinal - window, center_ordinal + window),
        ).fetchall()

    def _ensure_schema(self) -> None:
        with self._connection() as connection:
            connection.executescript(
                """
                CREATE TABLE IF NOT EXISTS memory_sources(
                    source_key TEXT PRIMARY KEY,
                    fingerprint TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS memory_messages(
                    source_key TEXT NOT NULL,
                    message_id TEXT NOT NULL,
                    ordinal INTEGER NOT NULL,
                    time TEXT NOT NULL,
                    sender TEXT NOT NULL,
                    type TEXT NOT NULL,
                    content TEXT NOT NULL,
                    conversation TEXT NOT NULL,
                    PRIMARY KEY(source_key, message_id)
                );
                CREATE INDEX IF NOT EXISTS idx_memory_messages_source_ordinal
                    ON memory_messages(source_key, ordinal);
                CREATE INDEX IF NOT EXISTS idx_memory_messages_source_conversation
                    ON memory_messages(source_key, conversation, ordinal);
                """
            )
            columns = {str(row[1]) for row in connection.execute("PRAGMA table_info(memory_messages)")}
            additions = {
                "source_message_id": "TEXT NOT NULL DEFAULT ''", "media_path": "TEXT NOT NULL DEFAULT ''",
                "duration_seconds": "REAL", "transcript": "TEXT NOT NULL DEFAULT ''",
                "sender_id": "TEXT NOT NULL DEFAULT ''", "conversation_id": "TEXT NOT NULL DEFAULT ''",
                "is_self": "INTEGER", "conversation_type": "TEXT NOT NULL DEFAULT ''",
                "row_hash": "TEXT NOT NULL DEFAULT ''",
            }
            migrated = False
            for column, declaration in additions.items():
                if column not in columns:
                    connection.execute(f"ALTER TABLE memory_messages ADD COLUMN {column} {declaration}")
                    migrated = True
            if migrated:
                # Force one refresh after upgrading an older index so its
                # rows gain source identities and the new stable key scheme.
                connection.execute("UPDATE memory_sources SET fingerprint = ''")
            try:
                connection.execute(
                    """
                    CREATE VIRTUAL TABLE IF NOT EXISTS memory_fts USING fts5(
                        source_key UNINDEXED,
                        message_id UNINDEXED,
                        content,
                        conversation,
                        sender
                    )
                    """
                )
                if migrated:
                    connection.execute("DELETE FROM memory_fts")
                    connection.execute(
                        "INSERT INTO memory_fts(rowid, source_key, message_id, content, conversation, sender) "
                        "SELECT rowid, source_key, message_id, content, conversation, sender FROM memory_messages"
                    )
            except sqlite3.OperationalError:
                # Fallback queries use memory_messages directly.
                pass

    def _connect(self) -> sqlite3.Connection:
        connection = sqlite3.connect(str(self.db_path))
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA journal_mode = WAL")
        connection.execute("PRAGMA busy_timeout = 5000")
        return connection

    @contextmanager
    def _connection(self):
        connection = self._connect()
        try:
            yield connection
            connection.commit()
        except Exception:
            connection.rollback()
            raise
        finally:
            connection.close()

    @staticmethod
    def _fts_available(connection: sqlite3.Connection) -> bool:
        try:
            return bool(
                connection.execute(
                    "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'memory_fts'"
                ).fetchone()
            )
        except sqlite3.OperationalError:
            return False


def _messages_fingerprint(messages: list[Message]) -> str:
    digest = hashlib.sha256()
    for ordinal, message in enumerate(messages):
        digest.update(_message_record("", "", ordinal, message)[-1].encode("ascii"))
        digest.update(b"\n")
    return digest.hexdigest()


def _message_record(source: str, identity: str, ordinal: int, message: Message) -> tuple:
    values = (
        ordinal, str(message.time or ""), str(message.sender or ""), str(message.type or "text"),
        str(message.content or ""), str(message.conversation or ""), str(message.message_id or ""),
        str(message.media_path or ""), message.duration_seconds, str(message.transcript or ""),
        str(message.sender_id or ""), str(message.conversation_id or ""),
        None if message.is_self is None else int(message.is_self), str(message.conversation_type or ""),
    )
    digest = hashlib.sha256(json.dumps(values, ensure_ascii=False, separators=(",", ":")).encode("utf-8")).hexdigest()
    return (source, identity, *values, digest)


def _is_indexable(message: Message) -> bool:
    """Avoid indexing binary/media placeholders as searchable prose."""

    content = str(message.content or "")
    if not content:
        return False
    if len(content) > 20_000:
        return False
    message_type = str(message.type or "").strip().lower()
    if message_type in _MEDIA_TYPES:
        return False
    control_count = sum(1 for char in content if ord(char) < 32 and char not in "\r\n\t")
    return control_count <= max(2, len(content) // 20)


def _message_id(message: Message, ordinal: int) -> str:
    conversation = str(message.conversation_id or message.conversation or "")
    if message.message_id:
        values = ("source", conversation, str(message.message_id))
    else:
        # Ordinals change when earlier history is inserted. Identity does not.
        # Repeated equal messages are disambiguated by occurrence in sync().
        values = (
            "content", conversation,
            str(message.time or ""),
            str(message.sender_id or message.sender or ""),
            str(message.type or ""),
            str(message.content or ""),
        )
    payload = json.dumps(values, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:32]


def _query_tokens(query: str) -> list[str]:
    tokens: list[str] = []
    for token in _TOKEN_RE.findall(query.lower()):
        if token not in tokens:
            tokens.append(token)
    return tokens[:32]


def _row_to_message(row: sqlite3.Row) -> Message:
    return Message(
        time=str(row["time"] or ""),
        sender=str(row["sender"] or ""),
        type=str(row["type"] or "text"),
        content=str(row["content"] or ""),
        conversation=str(row["conversation"] or ""),
        message_id=str(row["source_message_id"] or ""),
        media_path=str(row["media_path"] or ""),
        duration_seconds=row["duration_seconds"],
        transcript=str(row["transcript"] or ""),
        sender_id=str(row["sender_id"] or ""),
        conversation_id=str(row["conversation_id"] or ""),
        is_self=None if row["is_self"] is None else bool(row["is_self"]),
        conversation_type=str(row["conversation_type"] or ""),
    )
