"""Read user-selected, closed SQLite snapshots with an explicit SQLCipher passphrase.

This adapter handles ordinary database files presented by the owner. It never
enumerates an account directory or discovers passwords. No SQL, local paths or
secrets are accepted from the HTTP API.
"""
from __future__ import annotations

from contextlib import closing, contextmanager, ExitStack
from dataclasses import dataclass, field
from datetime import datetime
import hashlib
import json
import os
from pathlib import Path
import re
import sqlite3
import sys
import tempfile
import time

from src.chat_library import ForeignAccount, digest
from src.display_names import friendly_name
from src.parse import Message
from src.reply_voice import local_timestamp
from src.retention import safe_managed_path

SQLITE_HEADER = b"SQLite format 3\x00"
MAX_FILES = 64
MAX_NAMES = 500_000
MAX_TEXT = 2 * 1024 * 1024
MAX_ROWS = 50_000_000
TABLE = re.compile(r"Msg_([0-9a-f]{32})\Z", re.I)
SUFFIXES = {".db", ".sqlite", ".sqlite3", ".db3", ".sqlcipher"}
TYPES = {1:"text", 3:"image", 34:"voice", 42:"contact", 43:"video", 47:"emoji",
         48:"location", 49:"link", 50:"call", 10000:"system", 10002:"system"}
LABELS = {"image":"图片", "voice":"语音", "video":"视频", "contact":"名片",
          "location":"位置", "link":"分享", "emoji":"表情", "call":"通话", "system":"系统消息"}
WRONG = "无法只读打开。请核对自己的数据库口令、格式和快照完整性。微信登录密码不能代替数据库口令。"
CHANGED = "源文件在检查后发生了变化，已取消本批导入。请在文件写入完成后重试。"
SCHEMA = "数据库可打开，但没有找到支持的消息表。可改用 CSV、JSONL 或团团历史包。"
UNBOUND = "这份数据未标明本人。请填写来源中属于你自己的账号标识，再核验一次。"
MIXED = "检测到账号或发送方向冲突，已停止本批导入。请只选择同一账号的记录。"


class SourceError(ValueError):
    """Safe to display. Never place input text, filenames or driver errors here."""


@dataclass(frozen=True)
class Source:
    path: Path = field(repr=False)
    password: str = field(default="", repr=False)


def check_file(path):
    if not isinstance(path, Path) or not path.is_absolute() or path.suffix.lower() not in SUFFIXES:
        raise SourceError("请选择本机的 .db、.sqlite、.sqlite3、.db3 或 .sqlcipher 文件。")
    if str(path).startswith(("\\\\", "//")):
        raise SourceError("请把数据库快照放在本机磁盘上。")
    try:
        if path.is_symlink() or not path.is_file():
            raise SourceError("找不到选中的文件，请重新选择本机快照。")
        for side in ("-wal", "-journal"):
            journal = Path(str(path)+side)
            if journal.is_symlink() or (journal.exists() and journal.stat().st_size):
                raise SourceError("数据库还有未合并的日志。请从来源程序正常导出完整、停止写入的快照，勿删除日志。")
        info = path.stat()
        if info.st_size < 512:
            raise SourceError("选中的文件为空或并非完整的数据库。")
        return [info.st_size, info.st_mtime_ns, info.st_ctime_ns, str(info.st_ino)]
    except OSError:
        raise SourceError("无法读取源文件，请检查路径和本机权限。") from None


def requires_password(path):
    check_file(path)
    with path.open("rb") as stream:
        return stream.read(16) != SQLITE_HEADER


def signature(sources):
    if not 1 <= len(sources) <= MAX_FILES or len({s.path.resolve() for s in sources}) != len(sources):
        raise SourceError("每次选择 1 到 64 个不同的数据库快照。")
    return [[digest(str(s.path)), *check_file(s.path)] for s in sources]


def _check_signature(sources, expected):
    if signature(sources) != expected:
        raise SourceError(CHANGED)


def _limited_read(action, arg, name, schema, caller):
    if caller is not None:
        return sqlite3.SQLITE_DENY
    if action in (sqlite3.SQLITE_SELECT, sqlite3.SQLITE_READ):
        return sqlite3.SQLITE_OK
    if action == sqlite3.SQLITE_FUNCTION and name in {"count", "min", "max", "length", "typeof"}:
        return sqlite3.SQLITE_OK
    if action == sqlite3.SQLITE_PRAGMA and arg in {"table_info", "table_list"}:
        return sqlite3.SQLITE_OK
    return sqlite3.SQLITE_DENY


@contextmanager
def readonly(source, cancelled=lambda: False):
    """Use immutable only for a closed snapshot. Recheck the file before commit."""
    need = requires_password(source.path)
    if need and not source.password:
        raise SourceError("此文件可能已加密。只有你已持有兼容数据库的口令时才可打开。")
    if not need and source.password:
        raise SourceError("来源的加密状态变了，请重新选择数据库。")
    if not isinstance(source.password, str) or "\x00" in source.password or len(source.password)>2048:
        raise SourceError("口令格式无效。")
    if need:
        try:
            import sqlcipher3 as driver
        except ImportError:
            raise SourceError("当前安装缺少 SQLCipher 驱动，请更新安装包。") from None
    else:
        driver = sqlite3
    uri = source.path.as_uri() + "?mode=ro&immutable=1"
    try:
        with closing(driver.connect(uri, uri=True, isolation_level=None, timeout=2)) as db:
            if need:
                if not db.execute("PRAGMA cipher_version").fetchone():
                    raise SourceError("未找到可用的 SQLCipher 驱动。")
                db.set_key(source.password)
            db.execute("PRAGMA query_only=ON")
            db.execute("PRAGMA trusted_schema=OFF")
            db.execute("PRAGMA temp_store=MEMORY")
            if hasattr(db, "setlimit"):
                db.setlimit(sqlite3.SQLITE_LIMIT_LENGTH, MAX_TEXT * 4)
                db.setlimit(sqlite3.SQLITE_LIMIT_COLUMN, 1024)
            db.set_progress_handler(lambda: int(cancelled()), 20_000)
            db.execute("SELECT count(*) FROM sqlite_master").fetchone()
            db.set_authorizer(_limited_read)
            yield db
    except driver.Error:
        if cancelled():
            raise InterruptedError from None
        raise SourceError(WRONG) from None


def _scalar(data, size=512, *, required=False):
    if data is None and not required:
        return ""
    if type(data) not in (str, int):
        raise SourceError("记录字段类型不受支持，请核对源文件。")
    s = str(data).strip()
    if (required and not s) or len(s)>size or "\x00" in s:
        raise SourceError("部分消息的身份或名称字段无效，已取消本批导入。")
    return s


def _text(value):
    if value is None:
        return ""
    if isinstance(value, bytes):
        if len(value)>MAX_TEXT:
            raise SourceError("单条消息过大，请先检查快照。")
        if value.startswith(b"\x28\xb5\x2f\xfd"):
            import zstandard
            try:
                n = zstandard.frame_content_size(value)
                if n > MAX_TEXT:
                    raise SourceError("单条消息解压后过大。")
                value = zstandard.ZstdDecompressor(max_window_size=8192).decompress(
                    value, max_output_size=MAX_TEXT)
            except zstandard.ZstdError:
                raise SourceError("有消息未能完整解压，已取消本批导入。") from None
        try:
            value = value.decode("utf-8")
        except UnicodeError:
            raise SourceError("不支持这份文本编码，请确认数据库格式。") from None
    if not isinstance(value, str) or len(value)>MAX_TEXT or "\x00" in value:
        raise SourceError("存在不兼容的消息正文，请检查来源格式。")
    return value


def _time(value):
    stamp = local_timestamp(str(value))
    if not stamp or not 0 < stamp <= time.time()+86400:
        raise SourceError("有消息时间无效，已取消本批导入。")
    return datetime.fromtimestamp(stamp).isoformat(" ", timespec="milliseconds")


def _mine(flag):
    if flag in (1, "1", "true", "True"):
        return True
    if flag in (0, "0", "false", "False"):
        return False
    raise SourceError("消息缺少发送方向，请使用含 is_sender 的来源。")


def _kind(value):
    raw = _scalar(value, 50) or "text"
    if raw.isdecimal():
        return TYPES.get(int(raw) & 0xffff, "other")
    return {"文本":"text", "图片":"image", "视频":"video", "语音":"voice"}.get(raw, raw)


def _body(value, kind, sender, group):
    if kind in LABELS:
        return "["+LABELS[kind]+"]"
    if kind == "other":
        return "[其他消息]"
    body = _text(value)
    if group and sender:
        body = body.removeprefix(sender+":\n")
    if not body.strip():
        raise SourceError("有文字记录缺失正文，已取消本批导入。")
    return body


def _tables(db):
    # table_list distinguishes virtual/shadow tables from ordinary data tables.
    plain = {}
    for schema, name, kind, *_ in db.execute("PRAGMA table_list"):
        if schema=="main" and kind=="table" and (name in ("messages","Name2Id","contact") or TABLE.fullmatch(name)):
            plain[name] = {r[1] for r in db.execute(f'PRAGMA table_info("{name}")')}
    return plain


def _names(db, tables, names):
    if "username" not in tables.get("contact",set()):
        return
    cols = [k for k in ("username","remark","nick_name","alias") if k in tables["contact"]]
    for row in db.execute("SELECT "+",".join(cols)+" FROM contact"):
        who = _scalar(row[0], required=True)
        label = next((friendly_name(_scalar(x), identity=who) for x in row[1:]
                      if friendly_name(_scalar(x), identity=who)), "")
        if label:
            names[who] = label
        if len(names)>MAX_NAMES:
            raise SourceError("联系人数量超过单次限制。")


# Logical fields mapped to known export columns. Never interpolate a user query.
COLUMNS = {
    "time": ("time","sent","timestamp","create_time"),
    "sender": ("sender","sender_name"),
    "type": ("type","kind","local_type"),
    "content": ("content","body","message_content"),
    "conversation": ("conversation","title","room_name"),
    "message_id": ("message_id","mid","server_id"),
    "sender_id": ("sender_id","sid"),
    "conversation_id": ("conversation_id","room","room_id"),
    "is_sender": ("is_sender","mine","is_self"),
    "conversation_type": ("conversation_type","chat_type"),
    "transcript": ("transcript",),
}


def _layout(cols):
    fields = {key:next((c for c in choices if c in cols), None) for key, choices in COLUMNS.items()}
    if any(not fields[k] for k in ("time","content","message_id","sender_id","conversation_id","is_sender")):
        raise SourceError(SCHEMA)
    return fields


@dataclass
class Part:
    db: object = field(repr=False)
    table: str
    fields: dict
    room: str = ""


def _scan(db, tables):
    if "messages" in tables:
        yield Part(db, "messages", _layout(tables["messages"]))
    if "user_name" not in tables.get("Name2Id",set()):
        return
    rooms = {}
    for (value,) in db.execute("SELECT user_name FROM Name2Id"):
        if not value:
            continue
        user = _scalar(value, required=True)
        # This is the existing conversation table naming convention, not a password.
        rooms[hashlib.md5(user.encode(), usedforsecurity=False).hexdigest()] = user
        if len(rooms)>MAX_NAMES:
            raise SourceError("会话数量超过单次限制。")
    for table, cols in tables.items():
        match = TABLE.fullmatch(table)
        if not match:
            continue
        required = {"real_sender_id","local_type","message_content","create_time","server_id","local_id"}
        if not cols.issuperset(required):
            raise SourceError(SCHEMA)
        room = rooms.get(match[1].lower())
        if not room:
            raise SourceError("有会话找不到对应身份，已取消本批导入。")
        yield Part(db, table, {"time":"create_time","compress":"compress_content" in cols}, room)


def _review(parts, requested):
    count, times, confirmed, rooms, owner_in_names = 0, [], set(), set(), set()
    exported = 0
    for p in parts:
        name = p.table
        when = p.fields["time"]
        n, first, last = p.db.execute(f'SELECT count(*),min("{when}"),max("{when}") FROM "{name}"').fetchone()
        if not n:
            continue
        times.extend((_time(first), _time(last)))
        count += n
        if count>MAX_ROWS:
            raise SourceError("记录超过单批限制，请分批导入。")
        if p.room:
            rooms.add(p.room)
            owner_in_names.add(p.db)
        else:
            flags, sid, rid = (p.fields[key] for key in ("is_sender","sender_id","conversation_id"))
            for (user,) in p.db.execute(f'SELECT DISTINCT "{sid}" FROM messages WHERE "{flags}" IN (1,\'1\',\'true\',\'True\') LIMIT 2'):
                confirmed.add(_scalar(user,required=True))
            for (room,) in p.db.execute(f'SELECT DISTINCT "{rid}" FROM messages'):
                rooms.add(_scalar(room,required=True))
                if len(rooms)>MAX_NAMES:
                    raise SourceError("会话数量超过单次限制。")
            exported += n
    if not count:
        raise SourceError(SCHEMA)
    if requested:
        confirmed.add(_scalar(requested, required=True))
    if not confirmed:
        raise SourceError(UNBOUND)
    if len(confirmed)!=1:
        raise ForeignAccount(MIXED)
    me = confirmed.pop()
    if me=="tuantuan-local-owner" or me.endswith("@chatroom"):
        raise SourceError("本人标识无效。团团已有历史请用「导出团团历史包」迁移。")
    for db in owner_in_names:
        if not db.execute("SELECT 1 FROM Name2Id WHERE user_name=? LIMIT 1", (me,)).fetchone():
            raise ForeignAccount(MIXED)
    return me, {"count":count, "conversations":len(rooms), "first":min(times)[:10],
                "last":max(times)[:10], "mapped":exported, "files":len({p.db for p in parts})}


def _generic(part, me, destination, names, chunks):
    columns = ",".join('"'+v+'"' if v else "NULL" for v in part.fields.values())
    for row in chunks(part.db.execute("SELECT "+columns+" FROM messages")):
        when, sender, typ, body, title, mid, who, room, flag, category, transcript = row
        mine = _mine(flag)
        sid, room = _scalar(who, required=True), _scalar(room, required=True)
        if (me==sid) != mine:
            raise ForeignAccount(MIXED)
        group = room.endswith("@chatroom") or _scalar(category).lower()=="group"
        kind = _kind(typ)
        yield Message(time=_time(when), sender="我" if mine else _scalar(sender) or names.get(sid,""),
                      type=kind, content=_body(body, kind, sid, group),
                      conversation=_scalar(title) or names.get(room,""), message_id=_scalar(mid,1024,required=True),
                      transcript=_text(transcript), sender_id=destination if mine else sid,
                      conversation_id=room, is_self=mine, conversation_type="group" if group else "private")


def _native(part, me, destination, names, chunks):
    payload = "m.compress_content" if part.fields["compress"] else "NULL"
    rows = part.db.execute(f'SELECT m.local_id,m.server_id,m.local_type,m.create_time,m.message_content,'
                           f'{payload},n.user_name FROM "{part.table}" m LEFT JOIN Name2Id n ON n.rowid=m.real_sender_id')
    room = part.room
    group = room.endswith("@chatroom")
    for local, server, typ, when, raw, packed, author in chunks(rows):
        sid, kind = _scalar(author), _kind(typ)
        if not sid and kind!="system":
            raise SourceError("有发言人身份无法确认，已停止本批导入。")
        if not group and sid and sid not in (me, room) and kind!="system":
            raise ForeignAccount(MIXED)
        body = _body(raw or packed, kind, sid, group)
        stamp = _time(when)
        key = _scalar(server)
        if key in ("", "0", "-1"):
            key = "local-"+digest(json.dumps([room, _scalar(local,required=True), stamp, sid, body]))
        mine = sid==me and kind!="system"
        yield Message(time=stamp, sender="我" if mine else names.get(sid, ""),
                      type=kind, content=body, conversation=names.get(room,""), message_id=key,
                      sender_id=destination if mine else (sid if kind!="system" else ""),
                      conversation_id=room, is_self=mine if kind!="system" else None,
                      conversation_type="group" if group else "private")


@contextmanager
def inspect_sources(sources, requested="", cancelled=lambda: False):
    mark = signature(sources)
    parts, names = [], {}
    with ExitStack() as stack:
        for source in sources:
            if cancelled():
                raise InterruptedError
            db = stack.enter_context(readonly(source, cancelled))
            tables = _tables(db)
            _names(db,tables,names)
            current = list(_scan(db,tables))
            if not current and "username" not in tables.get("contact",set()):
                raise SourceError(SCHEMA)
            parts.extend(current)
        me, review = _review(parts, requested)
        review.update(encrypted=sum(bool(x.password) for x in sources), files=len(sources),
                      contacts=len(names), owner_label=names.get(me, ""))
        _check_signature(sources,mark)
        def stream(destination, previous, current, progress=None):
            scanned = 0
            # Hash rows in bounded chunks before parsing. Changes in an earlier
            # part (including backfills and edits) cannot be hidden by a newer date.
            names_hash = digest(json.dumps(names,ensure_ascii=False,sort_keys=True))
            for index,part in enumerate(parts):
                def chunks(cursor):
                    nonlocal scanned
                    block = 0
                    base = hashlib.sha256(json.dumps(
                        ["block-v1", me, names_hash, part.table, part.room, part.fields],
                        sort_keys=True).encode())
                    while True:
                        if cancelled():
                            raise InterruptedError
                        rows = cursor.fetchmany(512)
                        if not rows:
                            return
                        value = base.copy()
                        # SQLite returns only built-in scalars. Include types,
                        # bytes, NULLs and order, and persist just the digest.
                        for entry in rows:
                            value.update(repr(entry).encode("utf-8"))
                            value.update(b"\n")
                        key = f"{index}:{block}"
                        current[key] = value.hexdigest()
                        if current[key] != previous.get(key):
                            yield from rows
                        scanned += len(rows)
                        if progress:
                            progress(scanned)
                        block += 1
                read = _native if part.room else _generic
                yield from read(part,me,destination,names,chunks)
        yield me, review, mark, stream



def check_scope(root, scope):
    if not isinstance(scope,str) or not re.fullmatch(r"[0-9a-f]{32}",scope):
        raise ForeignAccount
    folder = Path(root).resolve()
    db = safe_managed_path(folder, folder/"data/history"/(scope+".sqlite3"))
    if not db.is_file():
        raise ForeignAccount
    return safe_managed_path(folder, db.with_suffix(".source"))


def _protector():
    from src.ai_services import DPAPI, MacKeychain
    if sys.platform == "win32":
        return DPAPI()
    if sys.platform == "darwin":
        class DatabaseKeychain(MacKeychain):
            service = "com.qizhengmao.tuantuan.public.database"
        return DatabaseKeychain()
    raise SourceError("此系统不支持记住口令。可以只导入一次。")


def _encode(lib, sources, owner):
    payload = {"version":1,"scope":lib.scope,"owner":owner,
               "files":[[str(s.path),s.password] for s in sources]}
    try:
        return _protector().protect(json.dumps(payload, ensure_ascii=False)).encode("ascii")
    except Exception:
        raise SourceError("系统未能保护数据库连接信息。可以取消勾选后仅导入一次。") from None


def _decode(lib, blob):
    try:
        if not 0 < len(blob) < 1024*1024:
            raise ValueError
        payload = json.loads(_protector().unprotect(blob.decode("ascii")))
        if payload["version"] != 1 or payload["scope"] != lib.scope:
            raise ValueError
        owner = _scalar(payload["owner"],required=True)
        inputs = [Source(Path(p),secret) for p,secret in payload["files"]]
        if not all(isinstance(s.password,str) for s in inputs):
            raise ValueError
        return inputs,owner
    except Exception:
        raise SourceError("无法使用已保存的连接，请重新选择数据库并输入口令。") from None


def forget(root, scope):
    # Only this application's opt-in source configuration is removed.
    check_scope(root, scope).unlink(missing_ok=True)


def probe(lib, sources, owner="", *, cancelled=lambda: False):
    with inspect_sources(sources, owner, cancelled) as (me, review, mark, _):
        if lib.get("import_owner") not in (me, None, ""):
            raise ForeignAccount(MIXED)
        return me,review,mark


def _checkpoint(sources):
    return "snapshots:" + digest(json.dumps([str(s.path) for s in sources]))


def import_sources(lib, sources, owner, expected, *, remember=False, cancelled=lambda: False,
                   progress=None, saved_file=None, committing=None):
    """Revalidate after confirmation, then import in a single target transaction."""
    _check_signature(sources, expected)
    config = check_scope(lib.root,lib.scope)
    if any(s.path.resolve()==lib.path.resolve() for s in sources):
        raise SourceError("不能将当前历史库作为导入来源。")
    def verify():
        _check_signature(sources,expected)
        if saved_file is not None and (not config.is_file() or config.read_bytes()!=saved_file):
            raise InterruptedError
        if committing:
            committing()
    temp = None
    try:
        with inspect_sources(sources,owner,cancelled) as (me,review,mark,rows):
            if me!=owner or mark!=expected:
                raise SourceError(CHANGED)
            if remember:
                encrypted = _encode(lib,sources,owner)
                with tempfile.NamedTemporaryFile(dir=config.parent,delete=False,suffix=".part") as f:
                    temp = Path(f.name)
                    f.write(encrypted)
                    f.flush()
                    os.fsync(f.fileno())
            checkpoint = _checkpoint(sources)
            block_key = checkpoint+":blocks"
            previous = lib.get(block_key) or {}
            blocks = {}
            result = lib.import_checked(rows(lib.owner,previous,blocks,progress), owner=me,
                                        cancelled=cancelled, checkpoint=(checkpoint,mark), verify=verify,
                                        blocks=(block_key,blocks))
            result["processed"] = result["read"]
            result["read"] = review["count"]
        if temp:
            try:
                temp.replace(config)
                result["remembered"] = True
            except OSError:
                result["warning"] = "已经导入，自动补齐连接未保存。请重新选择。"
        return result
    finally:
        if temp:
            temp.unlink(missing_ok=True)


def sync_saved(lib, cancelled, progress):
    """Automatic refresh only for a source explicitly remembered on this device."""
    try:
        config = check_scope(lib.root, lib.scope)
        if not config.exists():
            return {"selected":False}
        if config.stat().st_size > 1024*1024:
            raise SourceError("本机连接设置损坏，请重新选择。")
        blob = config.read_bytes()
        sources,owner = _decode(lib,blob)
        if lib.get("import_owner") != owner:
            raise ForeignAccount
        mark = signature(sources)
        if lib.get(_checkpoint(sources)) == mark:
            return {"selected":True, "files":len(sources), "read":0}
        result = import_sources(lib,sources,owner,mark,progress=progress,cancelled=cancelled,saved_file=blob)
        return {"selected":True, "files":len(sources), **result}
    except InterruptedError:
        if cancelled():
            raise
        return {"selected":False}
    except ForeignAccount:
        return {"selected":True,"error":MIXED}
    except SourceError as exc:
        return {"selected":True,"error":str(exc)}
    except Exception:
        return {"selected":True,"error":"未能读取已选数据库，请检查文件和权限。之前的记录仍可查。"}
