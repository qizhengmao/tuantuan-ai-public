"""Local library synchronization. No network, model or notification calls."""
from __future__ import annotations

from dataclasses import replace
from datetime import datetime, timezone
import logging
import os
from pathlib import Path
import threading
import time
import uuid

from src.chat_library import ChatLibrary, ForeignAccount, digest
from src.parse import load_messages
from src.retention import safe_managed_path
from src.login_start import selected_folder

log = logging.getLogger(__name__)
EXTENSIONS = {".csv", ".json", ".jsonl", ".ndjson", ".tuantuan"}
_FILE_SOURCE = "tuantuan-file-import"
_FILE_OWNER = "tuantuan-local-owner"


def history_enabled(config):
    return str((config.get("history") or {}).get("enabled", True)).lower() not in {"false", "0", "no"}


def _stamp():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _stat(path):
    stat = path.stat()
    return [stat.st_size, stat.st_mtime_ns]


def file_library(root, scope):
    """Resolve a library by its public identifier, never a user-supplied path."""
    from src.database_source import check_scope
    check_scope(root, scope)
    library = ChatLibrary(root, owner=_FILE_OWNER, source=_FILE_SOURCE)
    if library.scope != scope:
        raise ForeignAccount
    return library


class LibraryReader:
    """PersonAssistant interface for history already imported on this computer."""
    def __init__(self, library):
        self.library = library
        self.coverage = {"source": "local_library", "available_history_complete": False,
                         "limited": True, "scope_note": "仅包含这台电脑已经归档的消息。"}

    def iter_person_messages(self, sender_id):
        return self.library.rows(sender=sender_id)


class HistorySync:
    """One writer, independent short-lived readers, account-checked checkpoints."""
    def __init__(self, root, config, *, on_change=lambda: None):
        self.root = Path(root).resolve()
        self.config = config
        self._on_change = on_change
        self._local = str(config.get("local_sender_name") or "我")
        self._lock = threading.RLock()
        self._running = threading.Lock()
        self._stop, self._wake, self._again = threading.Event(), threading.Event(), threading.Event()
        self._thread = None
        self._library = None
        self._bound = None
        self._status = {"enabled": True, "stage": "starting", "total": 0, "conversations": 0}
        self._generation = 0

    def _update(self, **kwargs):
        with self._lock:
            self._status.update(kwargs)

    def _valid(self, bound):
        return not self._stop.is_set() and bound == (_FILE_OWNER, _FILE_SOURCE)

    def library(self, scope=None):
        with self._lock:
            lib, bound = self._library, self._bound
        if lib and (scope is None or lib.scope == scope) and self._valid(bound):
            return lib
        return None

    def is_file_library(self):
        with self._lock:
            return bool(self._bound and self._bound[1] == _FILE_SOURCE)

    def recent(self, lib, messages, *, text_only=False):
        from src.parse import TEXT_TYPE_VALUES
        from src.reply_voice import local_timestamp
        if lib is None or self.library() is not lib:
            return []
        items = []
        for m in lib.rows(since=time.time()-7*86400):
            if text_only and m.type.lower() not in TEXT_TYPE_VALUES:
                continue
            items.append(replace(m, sender=self._local) if m.is_self else m)
        if self.library() is not lib:
            return []
        return sorted(items, key=lambda m: local_timestamp(m.time) or 0)

    @property
    def generation(self):
        return self._generation

    def status(self):
        with self._lock:
            status, bound = dict(self._status), self._bound
        if bound and not self._valid(bound):
            return {"enabled": True, "stage": "switching", "total": 0, "conversations": 0}
        return status

    def _attach(self, bound):
        if not self._valid(bound):
            raise InterruptedError
        with self._lock:
            previous = self._library if bound == self._bound else None
        lib = previous or ChatLibrary(self.root, owner=bound[0], source=bound[1])
        initial = dict(enabled=True, scope=lib.scope, stage="syncing", scanned=0, skipped=0,
                       mode="files",
                       completed_at=lib.get("last_success"), voice=lib.get("self_voice") or {},
                       **lib.stats())
        with self._lock:
            self._bound, self._library, self._status = bound, lib, initial
        if previous is None:
            self._generation += 1
            self._on_change()
        return lib

    def folder(self, lib):
        path = safe_managed_path(self.root, self.root / "data/history-imports" / lib.scope)
        path.mkdir(parents=True, exist_ok=True, mode=0o700)
        return path

    def import_file(self, scope, suffix, stream, *, max_bytes=512 * 1024 * 1024):
        """Stage a user-selected upload under an opaque name, never its supplied path."""
        lib = self.library(scope)
        if not lib:
            raise ForeignAccount
        if suffix not in EXTENSIONS:
            raise ValueError("请使用团团历史包、CSV、JSON 或 JSONL 聊天记录")
        folder = self.folder(lib)
        temporary = folder / ("." + uuid.uuid4().hex + ".part")
        from hashlib import sha256
        checksum = sha256()
        try:
            with temporary.open("xb") as output:
                while chunk := stream.read(1024 * 1024):
                    if output.tell() + len(chunk) > max_bytes:
                        raise ValueError("单个文件超过 512 MB，请分批导出后再导入")
                    checksum.update(chunk)
                    output.write(chunk)
                if not output.tell():
                    raise ValueError("选中的文件是空的")
            if self.library(scope) is not lib:
                raise ForeignAccount
            target = safe_managed_path(self.root, folder / ("upload-" + checksum.hexdigest() + suffix))
            os.replace(temporary, target)
        finally:
            temporary.unlink(missing_ok=True)
        self.request()

    def _load_file(self, lib, path, *, seed=False):
        if not path.stat().st_size:
            return []
        data = load_messages(path, text_only=False, local_sender_name=self._local, source_format="auto")
        ids = {m.sender_id for m in data if m.is_self and m.sender_id}
        if not data:
            return []
        if len(ids) > 1:
            raise ForeignAccount
        declared = next(iter(ids), "")
        known = lib.get("import_owner")
        if declared and known and declared != known:
            raise ForeignAccount
        owner = declared or known
        if owner and any(m.sender_id == owner and m.is_self is False for m in data):
            raise ForeignAccount
        if declared and not known:
            lib.set("import_owner", declared)
        result = []
        for m in data:
            mine = bool(m.is_self or (owner and m.sender_id == owner))
            room = m.conversation_id
            if not room and m.conversation:
                room = "import-" + digest(m.conversation)[:24]
            # Never let an export turn a path into a local attachment read.
            # Private, named two-party exports can use the room as the peer.
            other = m.is_self is False or (m.is_self is None and
                (m.conversation_type == "private" or m.sender == m.conversation) and
                not room.endswith("@chatroom") and m.conversation_type != "group")
            result.append(replace(m, sender_id=lib.owner if mine else m.sender_id,
                                  is_self=True if mine else False if other else None,
                                  conversation_id=room, media_path="", sender=self._local if mine else m.sender))
        return result

    def _restore(self, lib, path, cancelled):
        from src.history_transfer import transfer_rows
        owner = lib.get("import_owner")
        base = self._status["scanned"]
        with transfer_rows(path, owner, lib.owner) as (source_id, records):
            if source_id and not owner:
                lib.set("import_owner", source_id)
            return lib.import_rows(records, rank=1, cancelled=cancelled,
                                   progress=lambda n: self._update(scanned=base+n))

    def _files(self, lib, cancelled):
        folder = self.folder(lib)
        configured = self.root / self.config.get("input_csv", "data/chat.csv")
        files = [(configured, True, self.root)] if configured.is_file() and configured.suffix.lower() in EXTENSIONS else []
        files.extend((p, False, self.root) for p in sorted(folder.iterdir()) if p.suffix.lower() in EXTENSIONS)
        failed, mismatches = 0, 0
        external = selected_folder(self.root, lib.scope)
        self._update(folder_selected=bool(external), folder_missing=False)
        if external:
            try:
                paths = sorted(external.iterdir())
                files.extend((p, False, external) for p in paths
                             if not p.name.startswith(".") and p.suffix.lower() in EXTENSIONS)
            except OSError:
                self._update(folder_missing=True)
                failed += 1
        for path, seed, root in files:
            if cancelled():
                raise InterruptedError
            try:
                path = safe_managed_path(root, path)
                if not path.is_file():
                    raise ValueError
                key = "file:" + digest(str(path))
                sig = _stat(path)
                if lib.get(key) == sig:
                    continue
                base = self._status["scanned"]
                if path.suffix.lower() == ".tuantuan":
                    count = self._restore(lib, path, cancelled)
                else:
                    data = self._load_file(lib, path, seed=seed)
                    if not data and not seed:
                        raise ValueError
                    count = lib.import_rows(data, rank=2 if seed else 1, cancelled=cancelled,
                        progress=lambda n: self._update(scanned=base+n))
                    del data
                self._update(scanned=base+count)
                if _stat(path) == sig and not cancelled():
                    lib.set(key, sig)
            except InterruptedError:
                raise
            except ForeignAccount:
                mismatches += 1
            except Exception as error:
                log.warning("History file skipped (%s)", type(error).__name__)
                failed += 1
        from src.database_source import sync_saved
        base_count = self._status["scanned"]
        result = sync_saved(lib, cancelled, lambda n: self._update(scanned=base_count + n))
        self._update(database=result, scanned=base_count+result.get("read",0))
        if result.get("error"):
            failed += 1
        return failed, mismatches

    def _publish(self, lib, **opts):
        stats = lib.stats()
        self._update(**stats, **opts)
        self._generation += 1
        self._on_change()

    def run(self):
        with self._running:
            bound = (_FILE_OWNER, _FILE_SOURCE)
            cancelled = lambda: not self._valid(bound)
            try:
                lib = self._attach(bound)
                failed, foreign = self._files(lib, cancelled)
                if cancelled():
                    raise InterruptedError
                self._update(stage="profiling", **lib.stats())
                voice = lib.refresh_voice(cancelled)
                if cancelled():
                    raise InterruptedError
                stage = "partial" if failed or foreign else "ready" if self._status["total"] else "empty"
                finished = _stamp()
                if stage == "ready":
                    lib.set("last_success", finished)
                self._publish(lib, stage=stage, voice=voice, failed=failed, foreign=foreign,
                              completed_at=lib.get("last_success"), checked_at=finished)
            except InterruptedError:
                self._update(stage="switching")
            except Exception as error:
                self._update(stage="error")
                log.warning("Local history sync stopped (%s)", type(error).__name__)
        return self.status()

    def request(self):
        self._again.set()
        self._wake.set()

    def _work(self):
        retry = 0
        while not self._stop.is_set():
            self._wake.clear()
            if self._again.is_set() or time.monotonic() >= retry:
                self._again.clear()
                try:
                    status = self.run()
                    regular = 300 if (status.get("database") or {}).get("selected") or status.get("folder_selected") else 3600
                    retry = time.monotonic() + {"partial": 300, "error": 60, "switching": 5}.get(
                        status["stage"], regular)
                except Exception as error:
                    log.warning("History update deferred (%s)", type(error).__name__)
                    retry = time.monotonic() + 30
            if not self._stop.is_set():
                self._wake.wait(max(.05, min(3600, retry-time.monotonic())))
    def start(self):
        if not self._thread or not self._thread.is_alive():
            self._thread = threading.Thread(target=self._work, daemon=True, name="local-history-sync")
            self._thread.start()

    def close(self):
        self._stop.set()
        self._wake.set()
        if self._thread:
            self._thread.join(timeout=5)
