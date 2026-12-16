"""A rolling, UTC seven-day window and fail-closed managed-file boundaries."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
import math
import re
from pathlib import Path
from typing import Callable, Iterable
import json
import os
import shutil
import tempfile

UTC = timezone.utc


def utc_datetime(value) -> datetime | None:
    """Legacy naive export times are local time, never silently assumed UTC."""
    try:
        if isinstance(value, datetime):
            parsed = value
        elif isinstance(value, (float, int)):
            if not math.isfinite(value):
                return None
            parsed = datetime.fromtimestamp(value, UTC)
        else:
            text = str(value or '').strip()
            if not text:
                return None
            # CSV create_time commonly stores epoch seconds as a string.
            # Recognize this explicitly so valid imported rows are not purged
            # merely because DictReader returns every value as text.
            if re.fullmatch(r'[+-]?\d{9,13}(?:\.\d+)?', text):
                stamp = float(text)
                if abs(stamp) >= 1e12:
                    stamp /= 1000
                parsed = datetime.fromtimestamp(stamp, UTC)
            else:
                parsed = datetime.fromisoformat(text.replace('Z', '+00:00'))
        if parsed.tzinfo is None:
            parsed = parsed.astimezone()
        return parsed.astimezone(UTC)
    except (ValueError, TypeError, OverflowError, OSError):
        return None


class RetentionPolicy:
    def __init__(self, days: float = 7, clock: Callable | None = None) -> None:
        if not math.isfinite(days) or days <= 0:
            raise ValueError('Retention days must be positive')
        self.days = float(days)
        self.clock = clock or (lambda: datetime.now(UTC))

    def now(self) -> datetime:
        result = utc_datetime(self.clock())
        if result is None:
            raise ValueError('Invalid retention clock')
        return result

    def cutoff(self, now=None) -> datetime:
        instant = self.now() if now is None else utc_datetime(now)
        if instant is None:
            raise ValueError('Invalid retention clock')
        return instant - timedelta(days=self.days)

    def cutoff_epoch(self, now=None) -> float:
        return self.cutoff(now).timestamp()

    def accepts(self, value, now=None) -> bool:
        instant = self.now() if now is None else utc_datetime(now)
        parsed = utc_datetime(value)
        return bool(instant and parsed and self.cutoff(instant) <= parsed <= instant)

    def filter_messages(self, messages: Iterable, now=None) -> list:
        instant = self.now() if now is None else now
        return [message for message in messages if self.accepts(
            getattr(message, 'occurred_at', getattr(message, 'time', '')), instant)]


def source_scope(database_root: Path) -> str:
    """Same opaque account-location scope as the conversation-state adapter."""
    import hashlib
    return hashlib.sha256(str(database_root.resolve()).casefold().encode()).hexdigest()[:24]


def safe_managed_path(managed_root: Path, path: Path, *, allow_root: bool = False) -> Path:
    """Never follow symlinks/junctions out of an explicitly owned tree."""
    base = Path(managed_root).absolute()
    candidate = Path(path).absolute()
    # Reject links in the root itself as well as in children. A caller may not
    # make an external directory owned simply by pointing a managed symlink at it.
    for item in (base, *base.parents):
        if item.is_symlink() or (hasattr(item, 'is_junction') and item.is_junction()):
            raise ValueError('Managed root contains a link')
    try:
        relative = candidate.relative_to(base)
    except ValueError:
        raise ValueError('Path outside managed root') from None
    if '..' in relative.parts or (not relative.parts and not allow_root):
        raise ValueError('Unsafe managed path')
    current = base
    for part in relative.parts:
        current = current / part
        if current.is_symlink() or (hasattr(current, 'is_junction') and current.is_junction()):
            raise ValueError('Managed path contains a link')
    resolved = candidate.resolve()
    if not resolved.is_relative_to(base.resolve()) or (resolved == base.resolve() and not allow_root):
        raise ValueError('Path outside managed root')
    return resolved


def cleanup_stale_capture_snapshots(root: Path) -> dict:
    """Only remove message snapshots whose recorded owning process has exited."""
    base = safe_managed_path(root, Path(root) / 'output/capture-temp')
    result = {'removed_directories': 0, 'refused_directories': 0}
    if not base.exists():
        return result
    try:
        import psutil
    except ImportError:
        return result  # Cannot establish ownership; fail closed.
    for candidate in base.glob('messages-*'):
        try:
            directory = safe_managed_path(base, candidate)
            marker = safe_managed_path(directory, directory / '.owner.json')
            owner = json.loads(marker.read_text(encoding='utf-8'))
            if owner.get('kind') != 'workbench-message-snapshot-v1':
                continue
            pid, created = int(owner['pid']), float(owner['process_created_at'])
            try:
                process = psutil.Process(pid)
                alive = abs(process.create_time() - created) < 0.01
            except psutil.NoSuchProcess:
                alive = False
            except psutil.Error:
                continue
            if alive:
                continue
            # Check every child before any recursive removal, including links.
            for child in directory.rglob('*'):
                safe_managed_path(directory, child)
            shutil.rmtree(directory)
            result['removed_directories'] += 1
        except (OSError, ValueError, TypeError, KeyError):
            result['refused_directories'] += 1
    return result


def message_snapshot_directory(root: Path):
    base = safe_managed_path(root, Path(root) / 'output/capture-temp')
    base.mkdir(parents=True, exist_ok=True)
    temporary = tempfile.TemporaryDirectory(prefix='messages-', dir=base)
    try:
        import psutil
        created = psutil.Process(os.getpid()).create_time()
        marker = Path(temporary.name) / '.owner.json'
        marker.write_text(json.dumps({'kind':'workbench-message-snapshot-v1',
                                     'pid':os.getpid(),'process_created_at':created}), encoding='utf-8')
    except ImportError:
        pass
    return temporary
