"""Keep already-observed originals; revocation is evidence, not a recovery claim.

Only this application's scoped copies are deleted. WeChat and upload sources
are read-only. No process injection, traffic interception, or key scanning.
"""
from __future__ import annotations

from contextlib import contextmanager
from dataclasses import replace
import hashlib
import json
import logging
import os
from pathlib import Path
import re
import sqlite3
import threading
import time
import xml.etree.ElementTree as ET

from src.events import ChatEvent, event_from_dict
from src.retention import (RetentionPolicy, safe_managed_path, source_scope, utc_datetime,
                           message_snapshot_directory, cleanup_stale_capture_snapshots)

logger = logging.getLogger(__name__)
MEDIA_TYPES = {'image', 'voice', 'video'}
LIMITATION = '仅保留本机已采集的内容；撤回前未采集或原件未下载的内容无法保证留存。'


def recall_signal(raw_content: str, local_type, conversation_id: str) -> dict:
    """Require a system message or structured revokemsg, never quote matching."""
    text = str(raw_content or '')
    try:
        system_type = int(local_type) & 0xFFFFFFFF in {10000, 10002}
    except (ValueError, TypeError):
        system_type = str(local_type).lower() in {'system', '系统消息', '撤回消息'}
    if system_type and '<revokemsg' in text.lower():
        try:
            xml = ET.fromstring(text[text.find('<'):])
        except ET.ParseError:
            xml = None
        if xml is not None:
            node = xml if xml.tag == 'revokemsg' else xml.find('.//revokemsg')
            if node is not None:
                session = (node.findtext('session') or '').strip()
                if session and session != conversation_id:
                    return {}  # Explicit foreign conversation is not this row's target.
                server = (node.findtext('newmsgid') or node.findtext('serverid') or '').strip()
                target = f'{conversation_id}:{server}' if re.fullmatch(r'[1-9][0-9]*', server) else ''
                return {'is_recall': True, 'target_message_id': target,
                        'evidence': 'system_revoke_xml', 'target_resolved': bool(target)}
    if system_type and any(word in text for word in ('撤回了一条消息', '撤回了这条消息', 'recalled a message')):
        return {'is_recall': True, 'target_message_id': '',
                'evidence': 'system_revoke_text', 'target_resolved': False}
    return {}


class RecallArchive:
    def __init__(self, root: Path, *, policy: RetentionPolicy | None = None,
                 media_resolver=None, interval_seconds: float = 1.0) -> None:
        self.root = Path(root).resolve()
        self.policy = policy or RetentionPolicy()
        self.directory = safe_managed_path(self.root, self.root / 'output/recall_archive')
        self.directory.mkdir(parents=True, exist_ok=True)
        self.db_path = safe_managed_path(self.directory, self.directory / 'index.sqlite3')
        self.media_root = safe_managed_path(self.directory, self.directory / 'media')
        self.media_root.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._hydration_lock = threading.Lock()
        self._stop = threading.Event()
        self._thread = None
        self._on_change = None
        self._resolver = media_resolver
        cleanup_stale_capture_snapshots(self.root)
        self.interval_seconds = max(0.1, float(interval_seconds))
        self._last_cleanup_preview = {}
        self._revision = 0
        with self._connection() as connection:
            connection.executescript('''
                CREATE TABLE IF NOT EXISTS originals(
                    scope TEXT NOT NULL, conversation_id TEXT NOT NULL, message_id TEXT NOT NULL,
                    occurred_at TEXT NOT NULL, occurred_epoch REAL NOT NULL,
                    observed_at TEXT NOT NULL, recalled_at TEXT NOT NULL DEFAULT '',
                    event_json TEXT NOT NULL, original_captured INTEGER NOT NULL,
                    media_path TEXT NOT NULL DEFAULT '', media_state TEXT NOT NULL,
                    attempts INTEGER NOT NULL DEFAULT 0, next_retry REAL NOT NULL DEFAULT 0,
                    evidence TEXT NOT NULL DEFAULT '',
                    PRIMARY KEY(scope, conversation_id, message_id));
                CREATE INDEX IF NOT EXISTS idx_recall_time ON originals(occurred_epoch);
                CREATE INDEX IF NOT EXISTS idx_recall_pending ON originals(media_state,next_retry);
            ''')

    @contextmanager
    def _connection(self):
        # Revalidate before every open; never follow a later directory swap.
        safe_managed_path(self.directory, self.db_path)
        connection = sqlite3.connect(str(self.db_path), timeout=5)
        connection.row_factory = sqlite3.Row
        connection.execute('PRAGMA journal_mode=WAL')
        connection.execute('PRAGMA secure_delete=ON')
        try:
            yield connection
            connection.commit()
        except Exception:
            connection.rollback()
            raise
        finally:
            connection.close()

    def start(self, *, on_change=None) -> bool:
        if self._thread and self._thread.is_alive():
            return True
        self._on_change = on_change
        self._stop.clear()
        self._thread = threading.Thread(target=self._run, name='wechat-recall-archive', daemon=True)
        self._thread.start()
        return True

    def stop(self) -> None:
        self._stop.set()
        if self._thread and self._thread is not threading.current_thread():
            self._thread.join(timeout=3)

    def _run(self) -> None:
        cleaned = 0.0
        while not self._stop.is_set():
            try:
                if time.monotonic() - cleaned >= 60:
                    self.cleanup()
                    cleaned = time.monotonic()
                self.hydrate_pending(limit=8)
            except Exception as error:
                logger.warning('Recall archive task failed: %s', type(error).__name__)
            self._stop.wait(self.interval_seconds)

    def _changed(self) -> None:
        self._revision += 1
        if self._on_change:
            self._on_change()

    def observe(self, event: ChatEvent, *, scope: str | None = None) -> bool:
        return bool(self.observe_many((event,), scope=scope))

    def observe_many(self, events, *, scope: str | None = None) -> int:
        """One transaction per ordered input batch, one notification after commit."""
        changed = 0
        with self._lock, self._connection() as connection:
            for item in events:
                changed += self._record(connection, item, scope)
        if changed:
            self._changed()
        return changed

    def _record(self, connection, event, scope):
        item = event.normalized()
        binding = str(scope or item.source_ref.get('scope', '')).strip()
        if not binding or not item.id or not item.conversation_id or not self.policy.accepts(item.occurred_at):
            return False
        signal = item.metadata.get('recall', {})
        signal = signal if isinstance(signal, dict) else {}
        is_recall = signal.get('is_recall') is True
        target = str(signal.get('target_message_id', '') or item.id) if is_recall else item.id
        if not target.startswith(item.conversation_id + ':'):
            return False
        now = self.policy.now().isoformat()
        instant = utc_datetime(item.occurred_at)
        changed = False
        existing = connection.execute('SELECT recalled_at FROM originals WHERE scope=? AND conversation_id=? AND message_id=?',
            (binding, item.conversation_id, target)).fetchone()
        if is_recall:
            if existing is None:
                # Only the notice was observed; never display it as original text.
                unknown = replace(item, id=target, type='unknown', text='', transcript='', media_path='')
                connection.execute('INSERT INTO originals(scope,conversation_id,message_id,occurred_at,occurred_epoch,'
                    'observed_at,recalled_at,event_json,original_captured,media_state,evidence) VALUES(?,?,?,?,?,?,?,?,?,?,?)',
                    (binding,item.conversation_id,target,instant.isoformat(),instant.timestamp(),now,now,
                     unknown.to_json(),0,'missing',str(signal.get('evidence', ''))))
                changed = True
            elif not existing['recalled_at']:
                connection.execute('UPDATE originals SET recalled_at=?,evidence=? WHERE scope=? AND conversation_id=? AND message_id=?',
                    (now,str(signal.get('evidence','')),binding,item.conversation_id,target))
                changed = True
        elif item.type in {'text', *MEDIA_TYPES} and existing is None:
            connection.execute('INSERT INTO originals(scope,conversation_id,message_id,occurred_at,occurred_epoch,'
                'observed_at,event_json,original_captured,media_state) VALUES(?,?,?,?,?,?,?,?,?)',
                (binding,item.conversation_id,item.id,instant.isoformat(),instant.timestamp(),now,item.to_json(),1,
                 'pending' if item.type in MEDIA_TYPES else 'not_applicable'))
            changed = True
        # Never overwrite an original or turn a missing pre-capture notice
        # into a claim that its original was captured before withdrawal.
        return changed

    def _resolve_media(self, event: ChatEvent, scope: str, *, cache_dir: Path) -> Path | None:
        return None  # No private attachment reader in this edition.

    def hydrate_pending(self, *, limit: int = 8) -> int:
        with self._hydration_lock:
            with message_snapshot_directory(self.root) as temporary:
                return self._hydrate_pending(limit=limit, cache_dir=Path(temporary))

    def _hydrate_pending(self, *, limit: int = 8, cache_dir: Path) -> int:
        now = self.policy.now()
        with self._lock, self._connection() as connection:
            rows = connection.execute('SELECT * FROM originals WHERE original_captured=1 '
                "AND media_state IN ('pending','missing') AND next_retry<=? AND occurred_epoch>=? AND occurred_epoch<=? "
                'ORDER BY next_retry,occurred_epoch DESC LIMIT ?',
                (now.timestamp(),self.policy.cutoff_epoch(now),now.timestamp(),max(1,min(int(limit),100)))).fetchall()
        ready = 0
        for row in rows:
            if self._stop.is_set():
                break
            event = event_from_dict(json.loads(row['event_json']))
            try:
                source = (self._resolver(event, row['scope']) if self._resolver is not None else
                          self._resolve_media(event, row['scope'], cache_dir=cache_dir))
                copied = self._copy_media(Path(source), row['scope']) if source is not None else None
            except Exception as error:
                logger.debug('Recall media not available: %s', type(error).__name__)
                copied = None
            with self._lock, self._connection() as connection:
                if not self.policy.accepts(row['occurred_at']):
                    self._discard_unreferenced_copy(connection,copied)
                    continue
                attempts = int(row['attempts']) + 1
                updated = connection.execute('UPDATE originals SET media_path=?,media_state=?,attempts=?,next_retry=? '
                    'WHERE scope=? AND conversation_id=? AND message_id=? AND original_captured=1',
                    (str(copied.relative_to(self.directory)) if copied else '', 'ready' if copied else 'missing',
                     attempts,now.timestamp()+min(300,2 ** min(attempts,8)),row['scope'],row['conversation_id'],row['message_id']))
                if not updated.rowcount:
                    self._discard_unreferenced_copy(connection,copied)
                    continue
            if copied:
                ready += 1
            self._changed()
        return ready

    def _discard_unreferenced_copy(self, connection, copied: Path | None) -> None:
        if copied is None:
            return
        safe = safe_managed_path(self.media_root,copied)
        relative = str(safe.relative_to(self.directory))
        if not connection.execute('SELECT 1 FROM originals WHERE media_path=? LIMIT 1',(relative,)).fetchone():
            safe.unlink(missing_ok=True)

    def _copy_media(self, source: Path, scope: str) -> Path | None:
        if not source.is_file():
            return None
        original = source.stat()
        if not original.st_size:
            return None
        bucket = hashlib.sha256(scope.encode()).hexdigest()[:24]
        directory = safe_managed_path(self.media_root, self.media_root / bucket)
        directory.mkdir(parents=True, exist_ok=True)
        temporary = safe_managed_path(self.media_root, directory / f'.{os.getpid()}.{threading.get_ident()}.{time.time_ns()}.tmp')
        digest = hashlib.sha256()
        try:
            with source.open('rb') as reader, temporary.open('xb') as writer:
                while block := reader.read(1024 * 1024):
                    digest.update(block)
                    writer.write(block)
            current = source.stat()
            if (current.st_size,current.st_mtime_ns) != (original.st_size,original.st_mtime_ns):
                return None  # Download still in progress; retry a stable file later.
            suffix = source.suffix.lower()
            if not re.fullmatch(r'\.[a-z0-9]{1,8}', suffix):
                suffix = '.bin'
            destination = safe_managed_path(self.media_root, directory / (digest.hexdigest() + suffix))
            with self._lock:
                # A shared copy may already belong to a retained record.
                # Replacing equal bytes is unnecessary and disrupts media readers.
                if not destination.exists():
                    os.replace(temporary,destination)
            return destination
        finally:
            temporary.unlink(missing_ok=True)

    def list_recalls(self, scope: str, *, conversation_id: str = '', since=None, until=None,
                     limit: int = 100, offset: int = 0) -> dict:
        now = self.policy.now()
        conditions = ["scope=?", "recalled_at<>''", 'occurred_epoch>=?', 'occurred_epoch<=?']
        params = [str(scope),self.policy.cutoff_epoch(now),now.timestamp()]
        if conversation_id:
            conditions.append('conversation_id=?'); params.append(conversation_id)
        for value,operator in ((since,'>='),(until,'<=')):
            if value is not None:
                parsed = utc_datetime(value)
                if parsed is None:
                    raise ValueError('Invalid recall time filter')
                conditions.append('occurred_epoch'+operator+'?'); params.append(parsed.timestamp())
        where = ' AND '.join(conditions)
        with self._lock, self._connection() as connection:
            total = connection.execute('SELECT COUNT(*) FROM originals WHERE '+where,params).fetchone()[0]
            rows = connection.execute('SELECT * FROM originals WHERE '+where+' ORDER BY recalled_at DESC,message_id LIMIT ? OFFSET ?',
                [*params,max(1,min(int(limit),500)),max(0,int(offset))]).fetchall()
        return {'items':[self._public_row(row) for row in rows], 'total':total,
                'retention_days':self.policy.days,'cutoff':self.policy.cutoff(now).isoformat(),
                'limitations':LIMITATION,'revision':self._revision}

    def _public_row(self, row) -> dict:
        event = event_from_dict(json.loads(row['event_json']))
        captured = bool(row['original_captured'])
        media_state = row['media_state']
        path = ''
        if row['media_path']:
            try:
                candidate = safe_managed_path(self.media_root,self.directory / row['media_path'])
                if candidate.is_file():
                    path = str(candidate)
                else:
                    media_state = 'missing'
            except ValueError:
                media_state = 'missing'
        available = captured and event.type == 'text' and bool(event.text)
        status = 'retained' if available or media_state == 'ready' else ('partial' if captured else 'missing')
        reason = '' if status == 'retained' else ('原件未下载或未采集，后台会继续检查本地可用来源' if captured else '撤回前未采集到原内容，无法恢复')
        return {'id':hashlib.sha256((row['scope']+'\0'+row['conversation_id']+'\0'+row['message_id']).encode()).hexdigest()[:32],
                'scope':row['scope'],'message_id':row['message_id'],'conversation_id':row['conversation_id'],
                'conversation':event.conversation,'sender_id':event.sender_id,'sender':event.sender,
                'type':event.type,'occurred_at':row['occurred_at'],'recalled_at':row['recalled_at'],
                'original_captured':captured,'content_available':available,'content':event.text if available else '',
                'media_path':path,'media_state':media_state,'status':status,'reason':reason,
                'evidence':row['evidence'],'occurred_at_known':captured}

    def preview_cleanup(self) -> dict:
        now = self.policy.now()
        with self._lock, self._connection() as connection:
            expired = connection.execute('SELECT COUNT(*) FROM originals WHERE occurred_epoch<? OR occurred_epoch>?',
                (self.policy.cutoff_epoch(now),now.timestamp())).fetchone()[0]
            references = {str(row[0]) for row in connection.execute('SELECT media_path FROM originals '
                'WHERE occurred_epoch>=? AND occurred_epoch<=? AND media_path<>?',
                (self.policy.cutoff_epoch(now),now.timestamp(),''))}
            all_references = {str(row[0]) for row in connection.execute("SELECT media_path FROM originals WHERE media_path<>''")}
            files = []
            refused = 0
            for path in self.media_root.rglob('*'):
                if path.is_dir() or path.suffix == '.tmp':
                    continue
                try:
                    safe = safe_managed_path(self.media_root,path)
                    relative = str(safe.relative_to(self.directory))
                    stat = safe.stat()
                    # Shared files remain while ANY retained record owns them.
                    if relative not in references and (relative in all_references or stat.st_mtime < self.policy.cutoff_epoch(now)):
                        files.append({'path':relative,'bytes':stat.st_size})
                except (OSError,ValueError):
                    refused += 1
        return {'cutoff':self.policy.cutoff(now).isoformat(),'expired_messages':expired,
                'files':files,'file_count':len(files),'bytes':sum(item['bytes'] for item in files),
                'refused_paths':refused,'managed_root':str(self.directory),'dry_run':True}

    def cleanup(self) -> dict:
        with self._lock:
            plan = self.preview_cleanup()
            self._last_cleanup_preview = plan
            removed = 0
            with self._connection() as connection:
                connection.execute('DELETE FROM originals WHERE occurred_epoch<? OR occurred_epoch>?',
                    (self.policy.cutoff_epoch(),self.policy.now().timestamp()))
                references = {str(row[0]) for row in connection.execute("SELECT media_path FROM originals WHERE media_path<>''")}
                for item in plan['files']:
                    if item['path'] in references:
                        continue
                    try:
                        path = safe_managed_path(self.media_root,self.directory / item['path'])
                        path.unlink(missing_ok=True)
                        removed += 1
                    except (OSError,ValueError):
                        continue
            if plan['expired_messages']:
                with self._connection() as connection:
                    connection.execute('VACUUM')
                    connection.execute('PRAGMA wal_checkpoint(TRUNCATE)')
                self._changed()
        return {**plan,'dry_run':False,'deleted_files':removed}

    def status(self) -> dict:
        return {'running':bool(self._thread and self._thread.is_alive()),'revision':self._revision,
                'retention_days':self.policy.days,'cutoff':self.policy.cutoff().isoformat(),
                'last_cleanup_preview':self._last_cleanup_preview,'limitations':LIMITATION}
