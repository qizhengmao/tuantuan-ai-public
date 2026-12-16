"""Portable, compressed local history without media paths, credentials or settings."""
from __future__ import annotations

from contextlib import closing, contextmanager
import gzip
import json
import math
import os
from pathlib import Path
import sqlite3
import tempfile

from src.chat_library import ForeignAccount
from src.parse import Message

MAGIC = "tuantuan-local-history-v1"
LIMIT = 16 * 1024 * 1024


def _line(values):
    return (json.dumps(values, ensure_ascii=False, separators=(",",":"),allow_nan=False)+"\n").encode()


def export_history(db_path: Path, target: Path, scope: str):
    if (not target.is_absolute() or target.suffix.lower() != ".tuantuan" or target.is_symlink()
            or db_path.is_symlink() or target.resolve() == db_path.resolve()):
        raise ValueError("请选择历史包保存位置")
    # Read a consistent SQLite snapshot even while the desktop receives new messages.
    temp = None
    try:
        with closing(sqlite3.connect(db_path.resolve().as_uri()+"?mode=ro",uri=True)) as db:
            db.execute("BEGIN")
            values={key:json.loads(data) for key,data in db.execute(
                "SELECT key,value FROM state WHERE key IN ('scope','import_owner')")}
            if values.get("scope") != scope:
                raise ForeignAccount
            owner=values.get("import_owner") or ""
            if not owner:
                row=db.execute("SELECT sid FROM messages WHERE mine=1 LIMIT 1").fetchone()
                if row and row[0] != "tuantuan-local-owner":
                    owner=row[0]
            count=db.execute("SELECT count(*) FROM messages").fetchone()[0]
            if not count:
                raise ValueError("历史库为空")
            with tempfile.NamedTemporaryFile(dir=target.parent,suffix=".part",delete=False) as stream:
                temp=Path(stream.name)
                with gzip.GzipFile(fileobj=stream,filename="",mode="wb",compresslevel=4,mtime=0) as out:
                    out.write(_line([MAGIC,owner,count]))
                    cursor=db.execute("""SELECT sent,sender,kind,body,title,mid,duration,transcript,
                                     CASE WHEN mine=1 THEN '' ELSE sid END,room,mine,chat_type
                                     FROM messages ORDER BY seq""")
                    for row in cursor:
                        data=_line(row)
                        if len(data)>LIMIT:
                            raise ValueError("记录长度超出限制")
                        out.write(data)
                stream.flush()
                os.fsync(stream.fileno())
            temp.replace(target)
        return count
    finally:
        if temp:
            temp.unlink(missing_ok=True)


def _row(data, destination):
    if not isinstance(data,list) or len(data)!=12:
        raise ValueError
    sent,sender,kind,body,title,mid,duration,transcript,sid,room,mine,chat_type=data
    if (not all(isinstance(s,str) for s in (sent,sender,kind,body,title,mid,transcript,sid,room,chat_type))
            or not room or not mid or mine not in (0,1,None)
            or not all(len(x)<=1024 for x in (sid,room,mid))
            or (duration is not None and (type(duration) not in (float,int) or not math.isfinite(duration)))):
        raise ValueError
    if sid==destination or (mine and sid):
        raise ForeignAccount
    return Message(sent,sender,kind,body,title,mid,"",duration,transcript,
                   destination if mine else sid,room,None if mine is None else bool(mine),chat_type)


@contextmanager
def transfer_rows(path, expected, destination):
    # Verify the entire archive and gzip CRC before accepting any rows.
    with gzip.open(path,"rb") as src:
        tag,owner,count=json.loads(src.readline(4096))
        if (tag!=MAGIC or not isinstance(owner,str) or len(owner)>512 or
                type(count) is not int or not 0<count<=50_000_000):
            raise ValueError
        if expected and expected!=owner:
            raise ForeignAccount
        def rows():
            for _ in range(count):
                line=src.readline(LIMIT+1)
                if not line.endswith(b"\n") or len(line)>LIMIT:
                    raise ValueError
                yield _row(json.loads(line),destination)
            if src.read(1):
                raise ValueError
        for _ in rows():
            pass
        src.seek(0)
        src.readline(4096)
        yield owner,rows()
