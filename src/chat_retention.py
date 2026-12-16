"""Seven-day retention for application-owned exports, logs and derived caches.

Source WeChat databases and external user imports are never deletion targets.
The app's canonical export is compacted atomically under its writer lock.
"""
from __future__ import annotations

import csv
import json
import os
from pathlib import Path
import stat
import threading
from datetime import datetime, timezone

from src.live_csv import CSV_WRITE_LOCK
from src.retention import RetentionPolicy, safe_managed_path, utc_datetime

_ARTIFACT_LOCK = threading.RLock()


def _event_timestamp(item: dict):
    """Use the importer time aliases without requiring a nonempty text body."""
    from src.events import event_from_dict
    if not isinstance(item,dict):
        raise ValueError('Event must be an object')
    value = dict(item)
    # Keep the historical JSONL-only alias while canonical aliases retain the
    # same precedence as the event importer (occurredAt/occurred_at/time).
    if not any(key in value for key in ('occurredAt','occurred_at','time')) and 'created_at' in value:
        value['time'] = value['created_at']
    value['type'] = 'system'
    return event_from_dict(value).occurred_at


def record_artifact(root: Path, path: Path, occurred_at) -> None:
    """Attach message time to derived bytes, never their later download time."""
    root = Path(root).resolve()
    path = safe_managed_path(root, path)
    if not any(path.is_relative_to(root / prefix) for prefix in
               ("output/media_cache", "output/multimodal_cache")):
        return
    stamp = utc_datetime(occurred_at)
    if stamp is None:
        return
    index = root / "output/artifact-retention.json"
    with _ARTIFACT_LOCK:
        try:
            entries = json.loads(index.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            entries = {}
        key = path.relative_to(root).as_posix()
        # Shared derived files survive while any recent message references them.
        entries[key] = max(float(entries.get(key, 0)), stamp.timestamp())
        index.parent.mkdir(parents=True, exist_ok=True)
        temp = index.with_suffix(".tmp")
        temp.write_text(json.dumps(entries), encoding="utf-8")
        temp.replace(index)


def retention_enabled(config: dict) -> bool:
    return str((config.get("retention") or {}).get("enabled", False)).lower() in {"true", "1", "yes"}


def trim_csv(path: Path, policy: RetentionPolicy, *, execute: bool = False) -> dict:
    """Caller validates ownership. Preserve columns and complete CSV records."""
    result = {"path": str(path), "removed": 0, "retained": 0}
    if not path.is_file():
        return result
    now = policy.now()
    temporary = path.with_name(path.name + ".retention.tmp")
    with CSV_WRITE_LOCK:
        try:
            with path.open("r", encoding="utf-8-sig", newline="") as source:
                reader = csv.DictReader(source)
                fields = reader.fieldnames or []
                time_key = next((x for x in fields if x.casefold() in
                    {"时间", "time", "发送时间", "日期", "create_time", "createtime", "strtime", "str_time"}), None)
                if time_key is None:
                    return {**result, "skipped": "missing_time_column"}
                target = temporary.open("w", encoding="utf-8-sig", newline="") if execute else None
                try:
                    writer = csv.DictWriter(target, fieldnames=fields) if target else None
                    if writer:
                        writer.writeheader()
                    for row in reader:
                        if policy.accepts(row.get(time_key), now):
                            result["retained"] += 1
                            if writer:
                                writer.writerow(row)
                        else:
                            result["removed"] += 1
                finally:
                    if target:
                        target.close()
            if execute and result["removed"]:
                temporary.replace(path)
        finally:
            if execute:
                temporary.unlink(missing_ok=True)
    return result


def trim_jsonl(path: Path, policy: RetentionPolicy, *, execute: bool = False) -> dict:
    result = {"path": str(path), "removed": 0, "retained": 0}
    if not path.is_file():
        return result
    now = policy.now()
    temporary = path.with_name(path.name + ".retention.tmp")
    # Live capture writers also share this lock (see live message writer).
    with CSV_WRITE_LOCK:
        try:
            target = temporary.open("w", encoding="utf-8") if execute else None
            try:
                with path.open("r", encoding="utf-8-sig") as source:
                    for raw in source:
                        try:
                            item = json.loads(raw)
                            keep = policy.accepts(_event_timestamp(item), now)
                        except (ValueError, TypeError, AttributeError):
                            keep = False
                        result["retained" if keep else "removed"] += 1
                        if keep and target:
                            target.write(raw.rstrip("\r\n") + "\n")
            finally:
                if target:
                    target.close()
            if execute and result["removed"]:
                temporary.replace(path)
        finally:
            if execute:
                temporary.unlink(missing_ok=True)
    return result


def trim_json(path: Path, policy: RetentionPolicy, *, execute=False, timestamp_getter=None) -> dict:
    with CSV_WRITE_LOCK:
        return _trim_json_locked(path,policy,execute=execute,timestamp_getter=timestamp_getter)


def _trim_json_locked(path: Path, policy: RetentionPolicy, *, execute=False, timestamp_getter=None) -> dict:
    result = {"path": str(path), "removed": 0, "retained": 0}
    if not path.is_file():
        return result
    value = json.loads(path.read_text(encoding="utf-8-sig"))
    key = next((key for key in ("events", "messages", "data", "records")
                if isinstance(value, dict) and isinstance(value.get(key), list)), None)
    rows = value if isinstance(value, list) else value.get(key) if key else None
    if not isinstance(rows, list):
        raise ValueError("Unsupported managed JSON history")
    now = policy.now()
    retained = []
    for item in rows:
        try:
            keep = policy.accepts((timestamp_getter or _event_timestamp)(item), now)
        except (ValueError, TypeError):
            keep = False
        result["retained" if keep else "removed"] += 1
        if keep:
            retained.append(item)
    if execute and result["removed"]:
        if key:
            value[key] = retained
        else:
            value = retained
        temp = path.with_name(path.name + ".retention.tmp")
        try:
            temp.write_text(json.dumps(value, ensure_ascii=False), encoding="utf-8")
            temp.replace(path)
        finally:
            temp.unlink(missing_ok=True)
    return result


def trim_source(path: Path, policy: RetentionPolicy, *, execute=False) -> dict:
    if path.suffix.lower() == ".csv":
        return trim_csv(path, policy, execute=execute)
    if path.suffix.lower() in {".jsonl", ".ndjson"}:
        return trim_jsonl(path, policy, execute=execute)
    if path.suffix.lower() == ".json":
        return trim_json(path, policy, execute=execute)
    raise ValueError("Unsupported history format")


class ChatRetention:
    def __init__(self, root: Path, config: dict, *, policy=None, record_locks=None):
        self.root = Path(root).resolve()
        self.config = config
        self.policy = policy or RetentionPolicy()
        self._stop = threading.Event()
        self._thread = None
        self._lock = threading.RLock()
        self._record_locks = record_locks or {}
        self.last_result = {}

    def _owned(self, path: Path) -> Path:
        return safe_managed_path(self.root, path if path.is_absolute() else self.root / path)

    @staticmethod
    def _file_failure(result: dict, error: Exception) -> None:
        result['failed_files'] = result.get('failed_files',0) + 1
        # Do not put account paths or filenames into status/error messages.
        result.setdefault('errors',[]).append('managed_file:' + type(error).__name__)

    def _remove_file(self, path: Path, result: dict, execute: bool) -> bool:
        try:
            path = self._owned(path)
            if not path.is_file():
                return True
            info = path.stat()
            result["files"] += 1
            result["bytes"] += info.st_size
            if execute:
                try:
                    path.unlink()
                except PermissionError:
                    # Old generated attachments can retain FILE_ATTRIBUTE_READONLY.
                    # No ACL changes or process termination; a locked file stays.
                    readonly = bool(getattr(info,'st_file_attributes',0) & getattr(stat,'FILE_ATTRIBUTE_READONLY',1)) or not bool(info.st_mode & stat.S_IWUSR)
                    if not readonly:
                        raise
                    path = self._owned(path)
                    path.chmod(path.stat().st_mode | stat.S_IWUSR)
                    self._owned(path).unlink()
                result['deleted_files'] = result.get('deleted_files',0) + 1
            return True
        except (OSError,ValueError) as error:
            self._file_failure(result,error)
            return False

    def _cache_tree(self, path: Path, result: dict, execute: bool, *, cutoff=None, protected=()):
        base = self._owned(path)
        if not base.is_dir():
            return
        # Validate each resolved leaf; never recursively delete a linked tree.
        directories = []
        for directory,children,files in os.walk(base,followlinks=False,
                onerror=lambda error:self._file_failure(result,error)):
            directory = Path(directory)
            safe_children = []
            for name in children:
                try:
                    child = self._owned(directory / name)
                    safe_children.append(name)
                    directories.append(child)
                except (OSError,ValueError) as error:
                    self._file_failure(result,error)
            children[:] = safe_children
            for name in files:
                try:
                    item = self._owned(directory / name)
                    if any(item == ref or item.is_relative_to(ref) for ref in protected):
                        result['protected_files'] = result.get('protected_files',0) + 1
                        continue
                    if cutoff is None or item.stat().st_mtime < cutoff:
                        self._remove_file(item,result,execute)
                except (OSError,ValueError) as error:
                    self._file_failure(result,error)
        if execute:
            for item in sorted(directories, key=lambda p: len(p.parts), reverse=True):
                try:
                    item = self._owned(item)
                    if item.is_dir():
                        item.rmdir()
                except (OSError,ValueError):
                    pass

    def _legacy_protected_paths(self, roots: list[Path], candidates: list[Path]) -> set[Path]:
        """Recent evidence wins over a stale copied mtime; never guess a recall."""
        protected = set()
        now = self.policy.now()
        def add(value):
            if not value:
                return
            try:
                path = self._owned(Path(value))
                if any(path.is_relative_to(root) for root in roots):
                    protected.add(path)
            except (OSError,ValueError,TypeError):
                return
        for root in roots:
            if not root.exists():
                continue
            # Voice sidecars bind a group of generated files to message time.
            for marker in root.rglob('*.json'):
                try:
                    marker = self._owned(marker)
                    meta = json.loads(marker.read_text(encoding='utf-8'))
                    if isinstance(meta,dict) and self.policy.accepts(meta.get('create_time',meta.get('occurred_at')),now):
                        add(marker)
                        for ext in ('.silk','.wav','.mp3','.ogg','.mp4','.png','.jpg','.webp'):
                            add(marker.with_suffix(ext))
                except (OSError,ValueError,TypeError):
                    continue
            # Legacy images have exact generated paths and capture timestamps.
            for manifest in root.rglob('manifest.jsonl'):
                try:
                    manifest = self._owned(manifest)
                    with manifest.open(encoding='utf-8') as file:
                        for line in file:
                            try:
                                item = json.loads(line)
                                if isinstance(item,dict) and self.policy.accepts(item.get('captured_at'),now):
                                    add(manifest)
                                    add(item.get('encrypted_path'));add(item.get('decoded_path'))
                            except (ValueError,TypeError):
                                continue
                except (OSError,ValueError):
                    continue
        # Current canonical records can share an older generated attachment.
        for candidate in candidates:
            try:
                path = self._owned(candidate)
                if not path.is_file():
                    continue
                if path.suffix == '.csv':
                    with path.open(encoding='utf-8-sig',newline='') as file:
                        for item in csv.DictReader(file):
                            stamp = next((item.get(key) for key in ('时间','time','create_time','CreateTime','StrTime') if item.get(key)),None)
                            if self.policy.accepts(stamp,now):add(item.get('media_path') or item.get('mediaPath'))
                elif path.suffix in {'.jsonl','.ndjson'}:
                    with path.open(encoding='utf-8-sig') as file:
                        for line in file:
                            try:
                                item = json.loads(line)
                                if self.policy.accepts(_event_timestamp(item),now):add(item.get('mediaPath') or item.get('media_path'))
                            except (ValueError,TypeError,AttributeError):continue
                elif path.suffix == '.json':
                    value = json.loads(path.read_text(encoding='utf-8-sig'))
                    rows = value if isinstance(value,list) else next((value[key] for key in ('events','messages','data','records') if isinstance(value,dict) and isinstance(value.get(key),list)),[])
                    for item in rows:
                        try:
                            if self.policy.accepts(_event_timestamp(item),now):add(item.get('mediaPath') or item.get('media_path'))
                        except (ValueError,TypeError,AttributeError):continue
            except (OSError,ValueError):
                continue
        with _ARTIFACT_LOCK:
            try:
                entries = json.loads((self.root/'output/artifact-retention.json').read_text(encoding='utf-8'))
                if isinstance(entries,dict):
                    for path,stamp in entries.items():
                        if self.policy.accepts(stamp,now):add(path)
            except (OSError,ValueError):
                pass
        return protected

    def run(self, *, execute=False, migration=False) -> dict:
        with self._lock:
            marker = self.root / "output/retention-migration-v1.json"
            migration = migration and not marker.is_file()
            result = {"enabled": retention_enabled(self.config), "days": 7, "execute": execute,
                      "cutoff": self.policy.cutoff().isoformat(), "rows_removed": 0,
                      "files": 0, "bytes": 0, "deleted_files": 0, "failed_files": 0,
                      "protected_files": 0, "errors": []}
            if not result["enabled"]:
                return result
            # These names are written by our upload/export endpoints. A custom
            # input_csv is a user original, even if it happens to be under data/.
            candidates = [Path("data") / ("chat" + suffix) for suffix in (".csv", ".json", ".jsonl", ".ndjson")]
            candidates.append(Path("exports/wechatmsg/chat.latest.csv"))
            # The archive worker is asynchronous. Do not truncate its input
            # while a first import or retry may still need the original.
            if (self.config.get("history") or {}).get("enabled") is True:
                candidates = []
            for relative in candidates:
                try:
                    path = self._owned(relative)
                    result["rows_removed"] += trim_source(path, self.policy, execute=execute)["removed"]
                except (OSError, ValueError) as error:
                    result["errors"].append(type(error).__name__)
            # These exact files are generated by the legacy assistant. Never
            # sweep output/, final personas, dictionaries, or arbitrary reports.
            self._remove_file(self.root/'output/my_persona_strata.json',result,execute)
            try:
                with self._record_locks.get('live_alerts',CSV_WRITE_LOCK):
                    path = self._owned(self.root/'output/live_alerts.json')
                    def alert_time(item):
                        if not isinstance(item,dict):
                            raise ValueError('Invalid alert')
                        return item.get('latest_message_at') or item.get('created_at')
                    result['rows_removed'] += trim_json(path,self.policy,execute=execute,timestamp_getter=alert_time)['removed']
            except (OSError,ValueError) as error:
                result['errors'].append('legacy_alerts:'+type(error).__name__)
            try:
                with self._record_locks.get('reply_feedback',CSV_WRITE_LOCK):
                    path = self._owned(self.root/'output/reply_feedback.jsonl')
                    result['rows_removed'] += trim_jsonl(path,self.policy,execute=execute)['removed']
            except (OSError,ValueError) as error:
                result['errors'].append('legacy_feedback:'+type(error).__name__)
            try:
                from src.live_notifications import live_notification_path
                path = self._owned(live_notification_path(self.config))
                if path.is_relative_to(self.root / "data"):
                    result["rows_removed"] += trim_jsonl(path, self.policy, execute=execute)["removed"]
            except (OSError, ValueError) as error:
                result["errors"].append(type(error).__name__)
            try:
                from src.config import get_memory_config
                from src.memory import MemoryStore
                memory_path = self._owned(Path(get_memory_config(self.config)["db_path"]))
                if memory_path.is_file() and execute:
                    result["memory_removed"] = MemoryStore(memory_path).purge_before(self.policy.cutoff())
            except Exception as error:
                result["errors"].append("memory:" + type(error).__name__)
            if migration or result["rows_removed"]:
                for base in (self.root / "data", self.root / "exports"):
                    for path in base.rglob("*.cache.pkl"):
                        self._remove_file(path, result, execute)
            # These are generated backups/caches, never the user's WeChat directory.
            if migration:
                for name in ("data/backups", "output/multimodal_cache"):
                    if name == "data/backups" and (self.config.get("history") or {}).get("enabled") is True:
                        continue
                    try:
                        self._cache_tree(self.root / name, result, execute)
                    except (OSError, ValueError) as error:
                        result["errors"].append(name + ":" + type(error).__name__)
            # Legacy media may be the only surviving copy of a recent recall.
            # Its exact message identity is unknown: age by capture timestamp,
            # preserve the last week, and never label it a verified recall.
            legacy_roots = []
            for name in ("output/captured_media", "output/retracted_voice_capture", "output/media_cache"):
                try:
                    legacy_roots.append(self._owned(self.root/name))
                except (OSError, ValueError) as error:
                    result["errors"].append(name + ":" + type(error).__name__)
            protected = self._legacy_protected_paths(legacy_roots,candidates)
            for path in legacy_roots:
                try:
                    self._cache_tree(path,result,execute,cutoff=self.policy.cutoff_epoch(),protected=protected)
                except (OSError,ValueError) as error:
                    self._file_failure(result,error)
            with _ARTIFACT_LOCK:
                index = self.root / "output/artifact-retention.json"
                try:
                    entries = json.loads(index.read_text(encoding="utf-8"))
                except (OSError, ValueError):
                    entries = {}
                if not isinstance(entries,dict):
                    entries = {}
                for name, stamp in list(entries.items()):
                    if not self.policy.accepts(stamp):
                        try:
                            path = self._owned(Path(name))
                            if not any(path.is_relative_to(self.root / prefix) for prefix in
                                ("output/media_cache", "output/multimodal_cache")):
                                continue
                            removed = True
                            if path.is_dir():
                                self._cache_tree(path, result, execute)
                                if execute:
                                    path.rmdir()
                            else:
                                removed = self._remove_file(path, result, execute)
                            if execute and removed:
                                entries.pop(name, None)
                        except (ValueError, OSError) as error:
                            result["errors"].append("artifact:" + type(error).__name__)
                if execute and index.exists():
                    index.write_text(json.dumps(entries), encoding="utf-8")
            self.last_result = result
            if execute and migration and not result["errors"]:
                marker.parent.mkdir(parents=True, exist_ok=True)
                marker.write_text(json.dumps({"version": 1, "completed_at": datetime.now(timezone.utc).isoformat()}), encoding="utf-8")
            return result

    def start(self, on_change=None):
        def work():
            while not self._stop.wait(60):
                result = self.run(execute=True)
                if on_change:
                    on_change(result)
        self._stop.clear()
        self._thread = threading.Thread(target=work, name="chat-retention", daemon=True)
        self._thread.start()

    def stop(self):
        self._stop.set()
        if self._thread:
            self._thread.join(timeout=3)
