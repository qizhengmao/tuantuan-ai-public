"""Account-bound SQLite library. This store is independent of the 7-day live cache."""
from __future__ import annotations

from collections import Counter
from contextlib import contextmanager, closing
import hashlib
import json
from pathlib import Path
import sqlite3
import threading
import time

from src.display_names import friendly_name
from src.multimodal import media_kind
from src.parse import Message
from src.reply_voice import local_timestamp
from src.retention import safe_managed_path
from src.self_voice import build_self_voice, writing_summary


def digest(text):
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _encoded(value):
    return json.dumps(value, separators=(",", ":"), ensure_ascii=False)


def _short_name(value, identity, default="未命名联系人"):
    return friendly_name(value, identity=identity) or default


def _message(row):
    return Message(row["sent"], row["sender"], row["kind"], row["body"], row["title"],
                   row["mid"], row["media"], row["duration"], row["transcript"], row["sid"],
                   row["room"], None if row["mine"] is None else bool(row["mine"]), row["chat_type"])


_SCHEMA = """
CREATE TABLE IF NOT EXISTS state (key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS messages (
    seq INTEGER PRIMARY KEY, room TEXT NOT NULL, mid TEXT NOT NULL, ts REAL NOT NULL, sent TEXT NOT NULL,
    sid TEXT NOT NULL, sender TEXT NOT NULL, title TEXT NOT NULL, mine INTEGER, chat_type TEXT NOT NULL,
    kind TEXT NOT NULL, body TEXT NOT NULL, transcript TEXT NOT NULL, media TEXT NOT NULL, duration REAL,
    precedence INTEGER NOT NULL, UNIQUE(room,mid));
CREATE INDEX IF NOT EXISTS room_date ON messages(room,ts DESC,seq DESC);
CREATE INDEX IF NOT EXISTS by_date ON messages(ts DESC,seq DESC);
CREATE INDEX IF NOT EXISTS by_author ON messages(sid,ts);
CREATE INDEX IF NOT EXISTS mine ON messages(seq) WHERE mine=1;
"""
_INSERT = """
INSERT INTO messages(room,mid,ts,sent,sid,sender,title,mine,chat_type,kind,body,transcript,media,duration,precedence)
VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
ON CONFLICT(room,mid) DO UPDATE SET
    ts=excluded.ts,sent=excluded.sent,sid=coalesce(nullif(excluded.sid,''),sid),
    sender=excluded.sender,title=excluded.title,mine=coalesce(excluded.mine,mine),
    chat_type=excluded.chat_type,kind=excluded.kind,body=excluded.body,
    transcript=coalesce(nullif(excluded.transcript,''),transcript),
    media=coalesce(nullif(excluded.media,''),media),duration=coalesce(excluded.duration,duration),
    precedence=excluded.precedence
WHERE excluded.precedence>=precedence AND (
    excluded.precedence>precedence OR ts!=excluded.ts OR sender!=excluded.sender OR title!=excluded.title OR
    (excluded.sid!='' AND sid!=excluded.sid) OR (excluded.mine IS NOT NULL AND mine IS NOT excluded.mine) OR
    kind!=excluded.kind OR body!=excluded.body OR chat_type!=excluded.chat_type OR
    (excluded.transcript!='' AND transcript!=excluded.transcript) OR
    (excluded.media!='' AND media!=excluded.media) OR (excluded.duration IS NOT NULL AND duration IS NOT excluded.duration))
"""


class ForeignAccount(ValueError):
    pass


class ChatLibrary:
    def __init__(self, root: Path, *, owner: str, source: str):
        if not owner or not source:
            raise ValueError("历史来源无法核对")
        self.root = Path(root).resolve()
        self.owner = owner
        self.scope = digest(_encoded(["tuantuan-library-v1", source, owner]))[:32]
        folder = safe_managed_path(self.root, self.root / "data/history")
        folder.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.path = safe_managed_path(self.root, folder / (self.scope + ".sqlite3"))
        self._write_lock = threading.RLock()
        self._cache = None
        self._directory = None
        with self.connection() as db:
            db.execute("PRAGMA journal_mode=WAL")
            db.executescript(_SCHEMA)
            if self.get("scope", db=db) not in (None, self.scope):
                raise ForeignAccount("历史库与当前来源不匹配")
            self.set("scope", self.scope, db=db)
            self.fts = self._init_search(db)

    @contextmanager
    def connection(self):
        with closing(sqlite3.connect(self.path, timeout=12)) as db:
            db.row_factory = sqlite3.Row
            db.execute("PRAGMA busy_timeout=12000")
            with db:
                yield db

    @staticmethod
    def _init_search(db):
        # Some system SQLite builds lack FTS5. Literal substring search is
        # still available, including one- and two-character Chinese queries.
        exists = db.execute("SELECT 1 FROM sqlite_master WHERE name='library_fts'").fetchone()
        try:
            db.execute("""CREATE VIRTUAL TABLE IF NOT EXISTS library_fts USING fts5(
                body,transcript,content='messages',content_rowid='seq',tokenize='trigram',detail=none)""")
        except sqlite3.OperationalError:
            if exists:
                raise
            return False
        db.executescript("""
          CREATE TRIGGER IF NOT EXISTS library_insert AFTER INSERT ON messages BEGIN
            INSERT INTO library_fts(rowid,body,transcript) VALUES(new.seq,new.body,new.transcript);
          END;
          CREATE TRIGGER IF NOT EXISTS library_change AFTER UPDATE OF body,transcript ON messages
          WHEN old.body!=new.body OR old.transcript!=new.transcript BEGIN
            INSERT INTO library_fts(library_fts,rowid,body,transcript) VALUES('delete',old.seq,old.body,old.transcript);
            INSERT INTO library_fts(rowid,body,transcript) VALUES(new.seq,new.body,new.transcript);
          END;
        """)
        if not exists:
            db.execute("INSERT INTO library_fts(library_fts) VALUES('rebuild')")
        return True

    def get(self, key, *, db=None):
        if db is None:
            with self.connection() as con:
                return self.get(key, db=con)
        row = db.execute("SELECT value FROM state WHERE key=?", (key,)).fetchone()
        return json.loads(row[0]) if row else None

    def set(self, key, value, *, db=None):
        if db is None:
            with self._write_lock, self.connection() as con:
                return self.set(key, value, db=con)
        db.execute("INSERT OR REPLACE INTO state VALUES(?,?)", (key, _encoded(value)))

    def _row(self, m: Message, rank: int, collisions):
        if m.is_self is True and m.sender_id and m.sender_id != self.owner:
            raise ForeignAccount("检测到另一账号的消息，已停止合并")
        if m.sender_id == self.owner and m.is_self is False:
            raise ForeignAccount("发送方向和当前账号冲突")
        if media_kind(m) in {"session_summary", "notification", "summary", "会话摘要"}:
            return None
        stamp = local_timestamp(m.time)
        if stamp is None or not (0 < stamp <= time.time() + 86400):
            return None
        room = m.conversation_id
        if not room:
            if not m.conversation:
                return None
            room = "import-" + digest(m.conversation)[:24]
        sid = m.sender_id
        mine = m.is_self
        if sid == self.owner:
            mine = True
        if mine:
            sid = self.owner
        chat_type = "group" if m.conversation_type == "group" or room.endswith("@chatroom") else m.conversation_type or "private"
        if not sid and mine is False and chat_type in {"direct", "private"} and media_kind(m) != "system":
            sid = room
        mid = m.message_id
        if not mid:
            # A repeated short message in the same second is not a duplicate.
            key = digest(_encoded([room, stamp, sid or m.sender, m.type, m.content, m.transcript]))
            collisions[key] += 1
            mid = f"local-copy-{key}-{collisions[key]}"
        title = _short_name(m.conversation, room, "未命名群聊" if chat_type == "group" else "未命名联系人")
        sender = "我" if mine else _short_name(m.sender, sid, "身份未确认")
        return (room, mid, stamp, m.time, sid, sender, title, mine, chat_type, m.type, m.content or "",
                m.transcript or "", m.media_path or "", m.duration_seconds, rank)

    def add(self, messages, *, rank=1, counters=None, cancelled=lambda: False):
        """One atomic batch. Source priority keeps rich native rows over older exports."""
        if counters is None:
            counters = Counter()
        rows = [r for m in messages if (r := self._row(m, rank, counters)) is not None]
        if not rows:
            return 0
        with self._write_lock, self.connection() as db:
            if cancelled():
                raise InterruptedError
            db.executemany(_INSERT, rows)
            changed = db.execute("SELECT changes()").fetchone()[0] if len(rows) == 1 else db.total_changes
            if not changed:
                return 0
            if cancelled():
                raise InterruptedError
            self.set("revision", (self.get("revision", db=db) or 0) + 1, db=db)
            return len(rows)

    def import_checked(self, stream, *, owner, cancelled=lambda: False,
                       checkpoint=None, verify=None, blocks=None):
        """Commit a validated source, its owner and its checkpoint together."""
        if not owner or owner == self.owner:
            raise ForeignAccount("缺少可核对的本人标识")
        with self._write_lock, self.connection() as db:
            db.execute("BEGIN IMMEDIATE")
            known = self.get("import_owner", db=db)
            if known and owner != known:
                raise ForeignAccount("与本机历史的账号不一致")
            before = db.execute("SELECT count(*) FROM messages").fetchone()[0]
            pending, repeats, count = [], Counter(), 0
            for message in stream:
                if cancelled():
                    raise InterruptedError
                row = self._row(message, 1, repeats)
                if not row:
                    raise ValueError("有消息缺少必要字段，请检查导出文件")
                pending.append(row)
                count += 1
                if len(pending) >= 1000:
                    db.executemany(_INSERT, pending)
                    pending.clear()
            if not count and not (blocks and blocks[1]):
                raise ValueError("所选数据库没有可导入的聊天记录")
            if pending:
                db.executemany(_INSERT, pending)
            changed = db.total_changes
            if verify:
                verify()
            if cancelled():
                raise InterruptedError
            self.set("import_owner", owner, db=db)
            if changed:
                self.set("revision", (self.get("revision", db=db) or 0) + 1, db=db)
            if checkpoint:
                self.set(*checkpoint, db=db)
            if blocks:
                self.set(*blocks, db=db)
            total = db.execute("SELECT count(*) FROM messages").fetchone()[0]
            return {"read": count, "added": total-before, "total": total}

    def import_rows(self, stream, *, rank=1, progress=None, cancelled=lambda: False):
        batch, collisions, count = [], Counter(), 0
        for m in stream:
            if cancelled():
                raise InterruptedError
            batch.append(m)
            if len(batch) >= 1000:
                self.add(batch, rank=rank, counters=collisions, cancelled=cancelled)
                count += len(batch)
                if progress:
                    progress(count)
                batch.clear()
        self.add(batch, rank=rank, counters=collisions, cancelled=cancelled)
        return count + len(batch)

    def stats(self):
        with self.connection() as db:
            db.execute("BEGIN")
            key = self.get("revision", db=db) or 0
            cached = self._cache
            if cached is not None and cached["revision"] == key:
                return dict(cached)
            row = db.execute("""SELECT (SELECT count(*) FROM messages) AS total,
                (SELECT count(*) FROM (SELECT DISTINCT room FROM messages)) AS conversations,
                (SELECT min(ts) FROM messages) AS first,(SELECT max(ts) FROM messages) AS last""").fetchone()
            cached = {**dict(row), "revision": key}
            self._cache = cached
            return dict(cached)

    def refresh_voice(self, cancelled=lambda: False):
        with self.connection() as db:
            db.execute("BEGIN")
            revision = self.get("revision", db=db) or 0
            previous = self.get("self_voice", db=db)
            if previous and previous.get("revision") == revision and previous.get("version") == 1:
                return previous
            result = build_self_voice(db.execute(
                "SELECT room,kind,body,transcript,chat_type FROM messages WHERE mine=1 AND sid=?", (self.owner,)),
                cancelled=cancelled)
        if cancelled():
            raise InterruptedError
        result["revision"] = revision
        self.set("self_voice", result)
        return result

    def style(self, owner, scene, group, *, room="", peer=""):
        if owner != self.owner:
            return {}
        profile = self.get("self_voice") or {}
        if not group and room and not room.startswith("import-") and peer and peer != owner and scene != "care":
            # A name-derived or shared room isn't a verified two-person conversation.
            # Keep older messages local, including the counterpart's entire side.
            with self.connection() as db:
                db.execute("BEGIN")
                participants = db.execute("""
                    SELECT count(*) AS n,
                           sum(CASE WHEN sid=? AND chat_type IN ('private','direct') THEN 1 ELSE 0 END) AS matched
                    FROM messages WHERE room=? AND mine=0 AND sid!=''
                    AND kind NOT IN ('system','系统','10000')""", (peer, room)).fetchone()
                if participants["n"] and participants["n"] == participants["matched"]:
                    individual = build_self_voice(db.execute("""
                        SELECT room,kind,body,transcript,chat_type FROM messages
                        WHERE room=? AND mine=1 AND sid=? AND chat_type IN ('private','direct')""", (room, owner)))
                    section = "work" if scene == "work" else "private"
                    if section in individual["sections"]:
                        result = writing_summary(individual, scene=scene, group=False)
                        result["适用范围"] = "和这个人谈工作" if scene == "work" else "和这个人私聊"
                        return result
        return writing_summary(profile, scene=scene, group=group)

    def rows(self, *, room="", sender="", since=0):
        if not (room or sender or since > 0):
            raise ValueError("请选择会话或发言人")
        clauses = ["ts>=?"]
        values = [since]
        for col, v in (("room", room), ("sid", sender)):
            if v:
                clauses.append(col + "=?")
                values.append(v)
        with self.connection() as db:
            cursor = db.execute("SELECT * FROM messages WHERE " + " AND ".join(clauses) + " ORDER BY ts,seq", values)
            for row in cursor:
                yield _message(row)

    def directory(self, room=""):
        # Fetch the latest name of each speaker, not every message body.
        with self.connection() as db:
            db.execute("BEGIN")
            key = self.get("revision", db=db) or 0
            cached = self._directory
            if not room and cached and cached[0] == key:
                return cached[1]
            where = "WHERE room=? AND sid<>''" if room else "WHERE sid<>''"
            rows = db.execute("SELECT sid,room,count(*) as n,max(ts) AS last,sender,title,mine "
                              f"FROM messages {where} GROUP BY sid,room", (room,) if room else ())
            result = [dict(r) for r in rows]
            if not room:
                self._directory = key, result
            return result

    def query(self, *, query="", room="", start=None, end=None, before=None, limit=40):
        if not 1 <= limit <= 80 or len(query) > 160 or "\0" in query:
            raise ValueError("搜索条件不正确")
        clauses, params = [], []
        if room:
            clauses.append("room=?")
            params.append(room)
        if start is not None:
            clauses.append("ts>=?")
            params.append(start)
        if end is not None:
            clauses.append("ts<?")
            params.append(end)
        if before:
            clauses.append("(ts,seq)<(?,?)")
            params.extend(before)
        query = query.strip()
        if query:
            # Phrase search as a conjunction of trigrams plus an exact check.
            # Bind terms and quote punctuation so MATCH never interprets chat syntax.
            if self.fts and len(query) >= 3 and not any(
                    c in query for c in ('"', "\x00")):
                grams = list(dict.fromkeys(query[i:i+3] for i in range(len(query)-2)))[:24]
                clauses.append("seq IN (SELECT rowid FROM library_fts WHERE library_fts MATCH ?)")
                params.append(" AND ".join('"' + t + '"' for t in grams))
            clauses.append("(instr(lower(body),lower(?))>0 OR instr(lower(transcript),lower(?))>0)")
            params += [query, query]
        sql = "SELECT * FROM messages " + ("WHERE " + " AND ".join(clauses) if clauses else "")
        with self.connection() as db:
            rows = list(db.execute(sql + " ORDER BY ts DESC,seq DESC LIMIT ?", (*params, limit+1)))
        cursor = [rows[limit-1]["ts"], rows[limit-1]["seq"]] if len(rows)>limit else None
        return {"rows": [self._public(row) for row in rows[:limit]], "before": cursor}

    def around(self, seq, radius=16):
        with self.connection() as db:
            row = db.execute("SELECT * FROM messages WHERE seq=?", (seq,)).fetchone()
            if not row:
                raise ValueError("未找到这条历史消息")
            key = (row["room"], row["ts"], seq, radius)
            before = list(db.execute("SELECT * FROM messages WHERE room=? AND (ts,seq)<(?,?) ORDER BY ts DESC,seq DESC LIMIT ?", key))
            after = list(db.execute("SELECT * FROM messages WHERE room=? AND (ts,seq)>(?,?) ORDER BY ts,seq LIMIT ?", key))
            return [self._public(r) for r in [*reversed(before), row, *after]]

    @staticmethod
    def _public(row):
        return {"seq": row["seq"], "room": row["room"], "time": row["sent"], "timestamp": row["ts"],
                "name": row["title"], "sender": row["sender"], "mine": bool(row["mine"]),
                "type": row["kind"], "content": row["body"], "transcript": row["transcript"]}

    def conversations(self):
        with self.connection() as db:
            result = db.execute("""SELECT m.room,m.title,m.ts,substr(m.body,1,96)
                FROM (SELECT DISTINCT room FROM messages) AS rooms
                JOIN messages AS m ON m.seq=(SELECT seq FROM messages WHERE room=rooms.room ORDER BY ts DESC,seq DESC LIMIT 1)
                ORDER BY ts DESC,seq DESC""")
            return [{"id": r[0], "name": r[1], "timestamp": r[2], "preview": r[3][:96]} for r in result]
