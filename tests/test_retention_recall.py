from dataclasses import replace
from datetime import datetime, timedelta, timezone
from pathlib import Path
import hashlib
import json
import sqlite3
import time
import types
from unittest.mock import patch

import pytest

from src.events import ChatEvent
from src.recall_archive import RecallArchive, recall_signal
from src.retention import (RetentionPolicy, safe_managed_path, source_scope, utc_datetime,
                           cleanup_stale_capture_snapshots,message_snapshot_directory)

NOW = datetime(2026, 11, 3, 12, 0, tzinfo=timezone.utc)


def event(identity='42', conversation='friend', *, text='original text', kind='text', when=None, scope='account-a'):
    return ChatEvent(id=f'{conversation}:{identity}', occurred_at=(when or NOW-timedelta(hours=1)).isoformat(),
                     role='persona', type=kind, text=text, sender='same name', sender_id='stable-sender',
                     conversation='same name', conversation_id=conversation, source_ref={'scope':scope})


def withdrawn(original, *, notice_id=None):
    return replace(original, id=notice_id or original.id, type='system',text='撤回了一条消息',
                   metadata={'recall':{'is_recall':True,'target_message_id':original.id,'evidence':'test_system_event'}})


def test_exact_rolling_window_utc_and_invalid_time():
    policy = RetentionPolicy(clock=lambda:NOW)
    assert policy.accepts(NOW-timedelta(days=7))
    assert not policy.accepts(NOW-timedelta(days=7,microseconds=1))
    assert not policy.accepts(NOW+timedelta(seconds=1))
    assert not policy.accepts('unknown')
    assert policy.accepts((NOW-timedelta(days=6)).astimezone(timezone(timedelta(hours=8))).isoformat())
    assert policy.accepts(str(int(NOW.timestamp()-60)))
    assert policy.accepts(str(int(NOW.timestamp()*1000)-60000))
    assert utc_datetime(NOW.replace(tzinfo=None)).tzinfo == timezone.utc


def test_observation_page_is_atomic_and_notifies_once_after_commit(tmp_path):
    archive=RecallArchive(tmp_path,policy=RetentionPolicy(clock=lambda:NOW))
    original=event()
    changes=[]
    archive._on_change=lambda:changes.append(archive.list_recalls('account-a')['total'])
    with pytest.raises(AttributeError):
        archive.observe_many([original,withdrawn(original),None])
    assert not changes and not archive.list_recalls('account-a')['total']
    assert archive.observe_many([original,withdrawn(original)])==2
    assert changes==[1]
    assert not archive.observe_many([original,withdrawn(original)])
    assert changes==[1]
    assert archive.list_recalls('account-a')['items'][0]['content']=='original text'


def test_text_original_survives_same_row_recall_and_reimport(tmp_path):
    archive = RecallArchive(tmp_path, policy=RetentionPolicy(clock=lambda:NOW))
    original = event()
    assert archive.observe(original)
    assert archive.observe(withdrawn(original))
    assert not archive.observe(replace(original,text='reimport changed text'))
    result = archive.list_recalls('account-a')
    assert result['total'] == 1
    item = result['items'][0]
    assert item['status'] == 'retained'
    assert item['content_available'] is True
    assert item['content'] == 'original text'
    assert item['evidence'] == 'test_system_event'


def test_explicit_server_identity_never_mix_same_id_or_name(tmp_path):
    archive = RecallArchive(tmp_path,policy=RetentionPolicy(clock=lambda:NOW))
    first, second, foreign = event(conversation='a'),event(conversation='b'),event(conversation='a',scope='account-b')
    for item in (first,second,foreign):
        archive.observe(item)
    signal = recall_signal('<sysmsg type="revokemsg"><revokemsg><session>a</session><newmsgid>42</newmsgid></revokemsg></sysmsg>',10002,'a')
    archive.observe(replace(first,id='a:1000',type='system',text='notice',metadata={'recall':signal}))
    assert archive.list_recalls('account-a',conversation_id='a')['total'] == 1
    assert archive.list_recalls('account-a',conversation_id='b')['total'] == 0
    assert archive.list_recalls('account-b')['total'] == 0
    assert not recall_signal('<sysmsg><revokemsg><session>b</session><newmsgid>42</newmsgid></revokemsg></sysmsg>',10002,'a')
    assert not recall_signal('朋友说他撤回了一条消息',1,'a')
    assert not recall_signal('<sysmsg><revokemsg><newmsgid>42</newmsgid></revokemsg></sysmsg>',1,'a')


def test_unobserved_recall_reports_missing_never_fabricates_original(tmp_path):
    archive = RecallArchive(tmp_path,policy=RetentionPolicy(clock=lambda:NOW))
    original=event()
    archive.observe(withdrawn(original))
    archive.observe(original)
    item=archive.list_recalls('account-a')['items'][0]
    assert item['status']=='missing'
    assert item['content']=='' and not item['original_captured']
    assert not item['occurred_at_known']


@pytest.mark.parametrize('kind,suffix', [('image','.png'),('voice','.wav'),('video','.mp4')])
def test_media_copied_before_recall_survives_source_removal(tmp_path,kind,suffix):
    original_file=tmp_path/('user-original'+suffix)
    original_file.write_bytes(b'original media bytes')
    archive=RecallArchive(tmp_path,policy=RetentionPolicy(clock=lambda:NOW),media_resolver=lambda e,s:original_file)
    message=event(kind=kind,text='[media]')
    archive.observe(message)
    assert archive.hydrate_pending()==1
    original_file.unlink()
    archive.observe(withdrawn(message))
    item=archive.list_recalls('account-a')['items'][0]
    assert item['media_state']=='ready' and item['status']=='retained'
    assert Path(item['media_path']).read_bytes()==b'original media bytes'
    assert Path(item['media_path']).is_relative_to(archive.media_root)


def test_media_not_downloaded_is_missing_then_retries(tmp_path):
    clock=[NOW]
    original_file=tmp_path/'later.mp4'
    archive=RecallArchive(tmp_path,policy=RetentionPolicy(clock=lambda:clock[0]),media_resolver=lambda e,s:original_file if original_file.exists() else None)
    message=event(kind='video',text='[video]')
    archive.observe(message); archive.hydrate_pending(); archive.observe(withdrawn(message))
    item=archive.list_recalls('account-a')['items'][0]
    assert item['media_state']=='missing' and item['media_path']==''
    assert item['status']=='partial' and '未下载' in item['reason']
    original_file.write_bytes(b'complete video')
    clock[0]+=timedelta(seconds=3)
    assert archive.hydrate_pending()==1
    assert archive.list_recalls('account-a')['items'][0]['media_state']=='ready'


def test_expiry_preview_then_cleanup_preserves_shared_live_copy_and_original(tmp_path):
    clock=[NOW]
    uploaded=tmp_path/'never-delete-upload.mp4'; uploaded.write_bytes(b'shared contents')
    archive=RecallArchive(tmp_path,policy=RetentionPolicy(clock=lambda:clock[0]),media_resolver=lambda e,s:uploaded)
    old=event('1',kind='video',when=NOW-timedelta(days=6))
    recent=event('2',kind='video',when=NOW-timedelta(days=1))
    for message in (old,recent):
        archive.observe(message); archive.observe(withdrawn(message))
    assert archive.hydrate_pending()==2
    copies={item['media_path'] for item in archive.list_recalls('account-a')['items']}
    assert len(copies)==1
    clock[0]+=timedelta(days=2)
    preview=archive.preview_cleanup()
    assert preview['expired_messages']==1 and preview['file_count']==0
    assert uploaded.exists() and all(Path(path).exists() for path in copies)
    archive.cleanup()
    assert archive.list_recalls('account-a')['total']==1
    assert not archive.observe(old)  # Full re-export cannot reintroduce old records.
    clock[0]+=timedelta(days=7)
    preview=archive.preview_cleanup()
    assert preview['file_count']==1
    archive.cleanup()
    assert not any(Path(path).exists() for path in copies)
    assert uploaded.read_bytes()==b'shared contents'


def test_path_escape_and_external_manifest_path_never_deleted(tmp_path):
    archive=RecallArchive(tmp_path,policy=RetentionPolicy(clock=lambda:NOW))
    external=tmp_path/'original.wav'; external.write_bytes(b'keep')
    with pytest.raises(ValueError):
        safe_managed_path(archive.media_root,external)
    with pytest.raises(ValueError):
        safe_managed_path(archive.media_root,archive.media_root/'..'/'escape.wav')
    message=event(kind='voice'); archive.observe(message); archive.observe(withdrawn(message))
    with sqlite3.connect(archive.db_path) as connection:
        connection.execute("UPDATE originals SET media_path=?,media_state='ready'",(str(external),))
    assert archive.list_recalls('account-a')['items'][0]['media_path']==''
    archive.cleanup()
    assert external.read_bytes()==b'keep'


def test_expiry_during_media_copy_discards_unreferenced_copy_only(tmp_path):
    clock=[NOW]
    original=tmp_path/'original.mp4'; original.write_bytes(b'keep original')
    def resolver(event,scope):
        clock[0]+=timedelta(days=8)
        return original
    archive=RecallArchive(tmp_path,policy=RetentionPolicy(clock=lambda:clock[0]),media_resolver=resolver)
    archive.observe(event(kind='video'))
    assert archive.hydrate_pending()==0
    assert not list(archive.media_root.rglob('*.mp4'))
    assert original.read_bytes()==b'keep original'


def test_snapshot_cleanup_only_dead_owned_directories_and_stop_cleans(tmp_path):
    import psutil
    active=message_snapshot_directory(tmp_path)
    base=tmp_path/'output/capture-temp'
    dead=base/'messages-dead';dead.mkdir()
    (dead/'.owner.json').write_text(json.dumps({'kind':'workbench-message-snapshot-v1','pid':99999999,'process_created_at':1}))
    (dead/'history.db').write_bytes(b'temporary plaintext')
    unrelated=base/'person-history';unrelated.mkdir();(unrelated/'data').write_bytes(b'keep')
    unknown=base/'messages-unknown';unknown.mkdir();(unknown/'data').write_bytes(b'keep')
    try:
        result=cleanup_stale_capture_snapshots(tmp_path)
        assert result['removed_directories']==1
        assert not dead.exists()
        assert Path(active.name).exists() and unrelated.exists() and unknown.exists()
    finally:
        active.cleanup()
