import csv
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path
import sqlite3
import threading
import os
import stat
import pytest

from src.chat_retention import ChatRetention, trim_csv, trim_json, trim_jsonl, record_artifact
from src.events import ChatEvent
from src.live_csv import CSV_WRITE_LOCK
from src.live_notifications import NotificationCapture
from src.memory import MemoryStore
from src.parse import Message
from src.retention import RetentionPolicy

NOW = datetime(2026,11,3,12,tzinfo=timezone.utc)


def write_csv(path, rows):
    path.parent.mkdir(parents=True,exist_ok=True)
    with path.open('w',encoding='utf-8-sig',newline='') as file:
        writer=csv.DictWriter(file,fieldnames=['时间','内容','message_id'])
        writer.writeheader(); writer.writerows(rows)


def test_csv_preview_is_read_only_and_removes_expired_complete_records(tmp_path):
    path=tmp_path/'chat.csv'
    old=(NOW-timedelta(days=8)).isoformat(); current=(NOW-timedelta(hours=1)).isoformat()
    write_csv(path,[{'时间':old,'内容':'EXPIRED_CSV_UNIQUE\nsecond line','message_id':'1'},
                    {'时间':current,'内容':'retained, with\nnew line','message_id':'2'}])
    before=path.read_bytes(); policy=RetentionPolicy(clock=lambda:NOW)
    preview=trim_csv(path,policy)
    assert preview['removed']==1 and preview['retained']==1 and path.read_bytes()==before
    assert trim_csv(path,policy,execute=True)['removed']==1
    assert b'EXPIRED_CSV_UNIQUE' not in path.read_bytes()
    with path.open(encoding='utf-8-sig',newline='') as file: rows=list(csv.DictReader(file))
    assert rows[0]['内容']=='retained, with\nnew line'


def test_jsonl_atomic_compaction_does_not_lose_concurrent_capture(tmp_path):
    path=tmp_path/'events.jsonl'
    old=ChatEvent((NOW-timedelta(days=8)).isoformat(),'persona',text='EXPIRED_JSONL_UNIQUE',id='old')
    current=ChatEvent((NOW-timedelta(minutes=1)).isoformat(),'persona',text='new event',id='new')
    path.write_text(old.to_json()+'\n',encoding='utf-8')
    capture=NotificationCapture(path)
    started=threading.Event(); finished=threading.Event()
    def append():
        started.set(); capture._append(current); finished.set()
    with CSV_WRITE_LOCK:
        worker=threading.Thread(target=append);worker.start();assert started.wait(1)
        assert not finished.wait(.05)
        trim_jsonl(path,RetentionPolicy(clock=lambda:NOW),execute=True)
    worker.join(timeout=2)
    assert finished.is_set()
    raw=path.read_text(encoding='utf-8')
    assert 'EXPIRED_JSONL_UNIQUE' not in raw
    assert [json.loads(line)['id'] for line in raw.splitlines()]==['new']


def test_memory_purge_removes_rows_fts_and_expired_text_bytes(tmp_path):
    path=tmp_path/'memory.sqlite3'; store=MemoryStore(path)
    secret='expireduniquemarkerfortest'
    store.sync('source',[
        Message((NOW-timedelta(days=8)).isoformat(),'person','text',secret,message_id='old'),
        Message((NOW-timedelta(days=1)).isoformat(),'person','text','recent retained',message_id='new'),
        Message('invalid','person','text','invalidtimeuniquemarker',message_id='invalid'),
    ])
    assert store.purge_before(NOW-timedelta(days=7))==2
    with sqlite3.connect(path) as connection:
        assert connection.execute('SELECT COUNT(*) FROM memory_messages').fetchone()[0]==1
        assert connection.execute('SELECT COUNT(*) FROM memory_fts WHERE memory_fts MATCH ?',(secret,)).fetchone()[0]==0
    for candidate in (path,Path(str(path)+'-wal')):
        if candidate.exists():
            assert secret.encode() not in candidate.read_bytes()
            assert b'invalidtimeuniquemarker' not in candidate.read_bytes()


def test_external_csv_database_and_user_original_are_untouched(tmp_path):
    root=tmp_path/'app';root.mkdir()
    source=tmp_path/'user-original.csv'
    write_csv(source,[{'时间':(NOW-timedelta(days=100)).isoformat(),'内容':'keep original','message_id':'x'}])
    memory=tmp_path/'user.sqlite3'; memory.write_bytes(b'not app memory')
    before=source.read_bytes()
    config={'retention':{'enabled':True},'input_csv':str(source),
            'memory':{'db_path':str(memory)},'live_notifications_path':str(tmp_path/'user.jsonl')}
    result=ChatRetention(root,config,policy=RetentionPolicy(clock=lambda:NOW)).run(execute=True,migration=True)
    assert result['errors']
    assert source.read_bytes()==before
    assert memory.read_bytes()==b'not app memory'


def test_artifact_cleanup_uses_message_time_and_shared_latest_reference(tmp_path):
    root=tmp_path
    folder=root/'output/media_cache';folder.mkdir(parents=True)
    expired=folder/'expired.png';expired.write_bytes(b'expired derived')
    shared=folder/'shared.png';shared.write_bytes(b'retained derived')
    os.utime(shared,((NOW-timedelta(days=20)).timestamp(),)*2)
    original=root/'original.png';original.write_bytes(b'original')
    record_artifact(root,expired,NOW-timedelta(days=8))
    record_artifact(root,shared,NOW-timedelta(days=9))
    record_artifact(root,shared,NOW-timedelta(days=1))
    # A corrupted registry entry must never expand the allowed artifact roots.
    index=root/'output/artifact-retention.json';entries=json.loads(index.read_text())
    entries['original.png']=(NOW-timedelta(days=10)).timestamp()
    entries['../outside.png']=(NOW-timedelta(days=10)).timestamp()
    index.write_text(json.dumps(entries))
    retention=ChatRetention(root,{'retention':{'enabled':True}},policy=RetentionPolicy(clock=lambda:NOW))
    preview=retention.run()
    assert preview['files']==1 and expired.exists()
    retention.run(execute=True)
    assert not expired.exists() and shared.exists() and original.exists()


def retention_for(root, **kwargs):
    return ChatRetention(root,{'retention':{'enabled':True},
        'live_notifications_path':str(root/'data/live_notifications.jsonl')},
        policy=RetentionPolicy(clock=lambda:NOW),**kwargs)


def old_file(path, data=b'generated'):
    path.parent.mkdir(parents=True,exist_ok=True);path.write_bytes(data)
    os.utime(path,((NOW-timedelta(days=20)).timestamp(),)*2)
    return path


def test_readonly_cleanup_retries_only_safe_expired_file_and_preview_does_not_chmod(tmp_path,monkeypatch):
    path=old_file(tmp_path/'output/captured_media/expired.dat')
    path.chmod(stat.S_IREAD)
    real_unlink=Path.unlink; attempts=[]
    def windows_unlink(candidate,*args,**kwargs):
        if candidate==path:
            attempts.append(bool(candidate.stat().st_mode&stat.S_IWUSR))
            if not attempts[-1]:raise PermissionError('readonly')
        return real_unlink(candidate,*args,**kwargs)
    monkeypatch.setattr(Path,'unlink',windows_unlink)
    retention=retention_for(tmp_path)
    assert retention.run()['files']==1
    assert not path.stat().st_mode&stat.S_IWUSR and attempts==[]
    result=retention.run(execute=True)
    assert not path.exists() and attempts==[False,True]
    assert result['deleted_files']==1 and result['failed_files']==0


def test_locked_file_does_not_abort_other_expired_files_or_lose_artifact_retry(tmp_path,monkeypatch):
    locked=old_file(tmp_path/'output/captured_media/a-locked.dat')
    other=old_file(tmp_path/'output/captured_media/b-removable.dat')
    cached=old_file(tmp_path/'output/multimodal_cache/locked.json')
    record_artifact(tmp_path,cached,NOW-timedelta(days=10))
    real_unlink=Path.unlink
    def unlink(candidate,*args,**kwargs):
        if candidate in {locked,cached}:raise PermissionError('busy')
        return real_unlink(candidate,*args,**kwargs)
    monkeypatch.setattr(Path,'unlink',unlink)
    result=retention_for(tmp_path).run(execute=True)
    assert locked.exists() and cached.exists() and not other.exists()
    assert result['deleted_files']==1 and result['failed_files']==2
    entries=json.loads((tmp_path/'output/artifact-retention.json').read_text())
    assert 'output/multimodal_cache/locked.json' in entries


def test_recent_legacy_evidence_preserves_only_surviving_media_despite_old_mtime(tmp_path):
    base=tmp_path/'output/captured_media'
    voice=old_file(base/'voice/known.wav');silk=old_file(voice.with_suffix('.silk'))
    sidecar=old_file(voice.with_suffix('.json'),json.dumps({'create_time':(NOW-timedelta(days=1)).timestamp()}).encode())
    image=old_file(base/'images/decoded/only-image.png');encrypted=old_file(base/'images/encrypted/only-image.dat')
    manifest=old_file(base/'images/manifest.jsonl',(json.dumps({'captured_at':(NOW-timedelta(days=2)).isoformat(),
        'encrypted_path':str(encrypted),'decoded_path':str(image)})+'\n').encode())
    video=old_file(base/'videos/only-video.mp4')
    write_csv(tmp_path/'data/chat.csv',[{'时间':(NOW-timedelta(days=1)).isoformat(),'内容':'[video]','message_id':'1'}])
    # Preserve actual canonical media references, including shared old copies.
    with (tmp_path/'data/chat.csv').open('w',encoding='utf-8',newline='') as file:
        writer=csv.DictWriter(file,fieldnames=['时间','内容','media_path']);writer.writeheader()
        writer.writerow({'时间':(NOW-timedelta(days=1)).isoformat(),'内容':'[video]','media_path':str(video)})
    expired=old_file(base/'images/decoded/unreferenced.png')
    result=retention_for(tmp_path).run(execute=True)
    assert not expired.exists()
    assert all(path.exists() for path in (voice,silk,sidecar,image,encrypted,manifest,video))
    assert result['protected_files']==7


def test_recent_readonly_file_is_never_modified(tmp_path):
    recent=old_file(tmp_path/'output/captured_media/recent.wav')
    stamp=(NOW-timedelta(hours=2)).timestamp();os.utime(recent,(stamp,stamp));recent.chmod(stat.S_IREAD)
    try:
        result=retention_for(tmp_path).run(execute=True)
        assert result['deleted_files']==0 and recent.exists()
        assert not recent.stat().st_mode&stat.S_IWUSR
    finally:
        recent.chmod(stat.S_IREAD|stat.S_IWRITE)


@pytest.mark.parametrize('alias',['occurredAt','occurred_at','time','created_at'])
@pytest.mark.parametrize('suffix',['.json','.jsonl'])
def test_json_time_aliases_share_importer_normalization_and_preserve_recent_empty_media(tmp_path,alias,suffix):
    path=tmp_path/('history'+suffix)
    rows=[{alias:(NOW-timedelta(days=1)).isoformat(),'id':'recent','type':'image','media_path':'example.png'},
          {alias:(NOW-timedelta(days=8)).isoformat(),'id':'expired','text':'old content'}]
    if suffix=='.json':path.write_text(json.dumps({'messages':rows,'version':1}),encoding='utf-8')
    else:path.write_text('\n'.join(json.dumps(row) for row in rows)+'\n',encoding='utf-8')
    trim=trim_json if suffix=='.json' else trim_jsonl
    result=trim(path,RetentionPolicy(clock=lambda:NOW),execute=True)
    assert result['retained']==1 and result['removed']==1
    value=json.loads(path.read_text()) if suffix=='.json' else [json.loads(line) for line in path.read_text().splitlines()]
    remaining=value['messages'] if suffix=='.json' else value
    assert remaining==[rows[0]]
    if suffix=='.json':assert value['version']==1


@pytest.mark.parametrize('suffix',['.csv','.json','.jsonl'])
def test_custom_data_source_is_original_even_inside_project(tmp_path,suffix):
    root=tmp_path/'app';root.mkdir()
    source=old_file(root/('data/customer-original'+suffix),b'original upload bytes must remain untouched')
    original=source.read_bytes()
    retention=retention_for(root);retention.config['input_csv']=str(source)
    retention.run(execute=True,migration=True)
    assert source.read_bytes()==original


def test_linked_generated_path_never_chmods_or_deletes_external_original(tmp_path):
    root=tmp_path/'app';root.mkdir()
    external=old_file(tmp_path/'external-original.wav')
    link=root/'output/captured_media/escape.wav';link.parent.mkdir(parents=True)
    try:link.symlink_to(external)
    except OSError:pytest.skip('Platform does not allow creating a file link')
    normal=old_file(link.with_name('normal.wav'))
    before=external.stat().st_mode
    result=retention_for(root).run(execute=True)
    assert external.read_bytes()==b'generated' and external.stat().st_mode==before
    assert link.is_symlink() and not normal.exists()
    assert result['failed_files']>=1


def test_only_known_intermediate_removed_and_legacy_records_use_original_record_time(tmp_path):
    output=tmp_path/'output';output.mkdir()
    intermediate=output/'my_persona_strata.json';intermediate.write_text('{"chunk_summaries":["intermediate"]}')
    finals=[output/'my_persona.json',output/'my_persona.md',output/'dictionary.json',output/'user-report.json']
    for path in finals:path.write_text('keep final or user file')
    alerts=output/'live_alerts.json'
    alerts.write_text(json.dumps([
        {'id':'old','latest_message_at':(NOW-timedelta(days=8)).isoformat(),'created_at':NOW.isoformat(),'updated_at':NOW.isoformat(),'summary':'old quote'},
        {'id':'recent','latest_message_at':(NOW-timedelta(days=1)).isoformat(),'created_at':NOW.isoformat(),'summary':'recent'},
    ]))
    feedback=output/'reply_feedback.jsonl'
    feedback.write_text('\n'.join(json.dumps({'id':name,'created_at':stamp.isoformat(),'source_text':'quote','reply_text':'draft'})
        for name,stamp in [('old',NOW-timedelta(days=8)),('recent',NOW-timedelta(days=1))])+'\n')
    entered=[]
    class Lock:
        def __init__(self,name):self.name=name
        def __enter__(self):entered.append(self.name)
        def __exit__(self,*args):pass
    retention=retention_for(tmp_path,record_locks={name:Lock(name) for name in ('live_alerts','reply_feedback')})
    preview=retention.run()
    assert intermediate.exists() and preview['rows_removed']==2
    result=retention.run(execute=True)
    assert not intermediate.exists() and all(path.read_text()=='keep final or user file' for path in finals)
    assert [row['id'] for row in json.loads(alerts.read_text())]==['recent']
    assert [json.loads(line)['id'] for line in feedback.read_text().splitlines()]==['recent']
    assert set(entered)=={'live_alerts','reply_feedback'} and result['rows_removed']==2
