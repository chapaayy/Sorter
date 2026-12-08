"""Independent tool jobs using MAP's single FIFO and data mount.

The directory lease protects all file IO, including streaming downloads, from
cleanup. SQL states gate admission; only the existing leader converts files.
"""
from __future__ import annotations

import fcntl
import hashlib
import os
import shutil
import time
import uuid
import zipfile
import tempfile
from contextlib import contextmanager
from pathlib import Path

from fastapi import HTTPException
from psycopg.types.json import Jsonb
from app.config import DATA_DIR
from ..database import connect
from ..db.repositories import work_queue
from ..media.tool_conversion import PhotoProfile, VideoProfile, convert_photo, convert_video
from ..media.formats import probe,register_heif
from ..media.estimate import Estimate,Work
from PIL import Image
from ..security.access_policy import is_owner
from ..storage.paths import owned_directory, owned_file
from . import archive_cache, disk_guard
from .archive_layout import portable_name, _unique
from .upload_validation import safe_name, MAX_FO_BYTES, MAX_FILE_BYTES

ROOT = DATA_DIR / 'tools' / 'conversion'
CHUNK = 16 * 1024**2
ACTIVE = ('uploading','queued','running')
TERMINAL = ('completed','completed_with_errors')
MARGIN = 256 * 1024**2
ADMISSION_LOCK = 723409187


def directory(job_id, create=False):
    for path in (DATA_DIR / 'tools', ROOT, ROOT / str(uuid.UUID(str(job_id)))):
        if path.is_symlink():
            raise ValueError('Небезопасный каталог инструментов')
        if create:
            path.mkdir(exist_ok=True)
    return owned_directory(ROOT / str(job_id), ROOT)


def pin_existing(root):
    try:
        fd=os.open(root,os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW)
    except FileNotFoundError as exc:
        raise HTTPException(404,'Файлы задания не найдены') from exc
    try:
        fcntl.flock(fd,fcntl.LOCK_SH)
        if not root.is_dir() or os.fstat(fd).st_ino!=root.stat().st_ino:
            raise HTTPException(404,'Файлы задания не найдены')
        return archive_cache.DirectoryPin(fd)
    except BaseException:
        os.close(fd)
        raise


def subdir(root, name):
    path = owned_directory(root / name, root)
    path.mkdir(exist_ok=True)
    return path


def source_path(root, row):
    return owned_file(root / 'originals' / str(row['id']), root)


def upload_part(root,row):
    return owned_file(root/'temp'/(str(row['id'])+'.upload.part'),root)


def receiving_path(root,row):
    # Recover a crash between atomic publication and the finalized DB commit.
    original=source_path(root,row)
    return original if original.exists() else upload_part(root,row)


def output_path(root, row):
    return owned_file(root / 'converted' / (str(row['id']) + Path(row['output_name']).suffix), root)


def sync_dir(path):
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def get_job(db, job_id, user=None, lock=False):
    row = db.execute('SELECT * FROM tool_jobs WHERE id=%s' + (' FOR UPDATE' if lock else ''), (job_id,)).fetchone()
    if not row or row['state']=='deleted' or (user is not None and not is_owner(user) and row['owner_id']!=user['id']):
        raise HTTPException(404,'Задание не найдено')
    return row


def files(db, job_id):
    return db.execute('SELECT * FROM tool_files WHERE job_id=%s ORDER BY filename,id',(job_id,)).fetchall()


def file_row(db, job_id, file_id):
    row = db.execute('SELECT * FROM tool_files WHERE job_id=%s AND id=%s',(job_id,file_id)).fetchone()
    if not row:
        raise HTTPException(404,'Файл не найден')
    return row


def public_job(db, row, detail=False):
    result = dict(row)
    result.pop('expire_only',None)
    owner=db.execute('SELECT username FROM users WHERE id=%s',(row['owner_id'],)).fetchone()
    result['owner_name']=owner['username'] if owner else None
    result['files_count'],result['output_bytes'],result['failed_count'],result['completed_count'],result['finalized_count'],result['input_bytes'],result['received_bytes'] = db.execute("""
        SELECT count(*) AS n,coalesce(sum(output_size),0) AS bytes,
          count(*) FILTER(WHERE error IS NOT NULL) AS failed,
          count(*) FILTER(WHERE output_size IS NOT NULL) AS completed,
          count(*) FILTER(WHERE finalized) AS finalized,coalesce(sum(size),0) AS input_bytes,coalesce(sum(received),0) AS received_bytes
        FROM tool_files WHERE job_id=%s
        """,(row['id'],)).fetchone().values()
    result['waiting_queue']=row['state']=='uploading' and result['files_count']==result['finalized_count']
    q = db.execute("""SELECT seq,media_progress_percent,media_current_file,media_eta_seconds FROM work_queue
        WHERE tool_job_id=%s ORDER BY seq DESC LIMIT 1""",(row['id'],)).fetchone()
    if q:
        result.update(q)
        if row['state'] in ('queued','running'):
            result['queue_position']=db.execute("""SELECT count(*) AS n FROM work_queue WHERE seq<=%s AND
                (state IN ('queued','running') OR (kind='reference_preparation' AND state IN ('failed','interrupted','blocked')))""",(q['seq'],)).fetchone()['n']
    if detail:
        result['files']=files(db,row['id'])
    return result


def profile_objects(profile):
    try:
        if any(type(p.get('force',False)) is not bool for p in (profile['photo'],profile['video'])):
            raise ValueError('Недопустимый параметр force')
        return PhotoProfile(**profile['photo']), VideoProfile(**profile['video'])
    except (TypeError,ValueError,KeyError,AttributeError) as exc:
        raise HTTPException(422,'Недопустимые параметры перекодирования') from exc


def obligations(db, exclude=None):
    # Reserve unreceived bytes and an initial output allowance for accepted work.
    return disk_guard.tool_commitments(db,exclude)


def create_job(user, job_id, profile, manifest):
    photo,video=profile_objects(profile)
    if not 1<=len(manifest)<=500 or len({f['id'] for f in manifest})!=len(manifest):
        raise HTTPException(422,'Выберите от 1 до 500 файлов без повторов ID')
    for f in manifest:
        safe_name(f['filename'])
        if f['kind'] not in ('image','video') or not 0<f['size']<=(MAX_FO_BYTES if f['kind']=='video' else MAX_FILE_BYTES):
            raise HTTPException(422,'Недопустимый размер или тип файла')
    names=list(_unique([portable_name(Path(f['filename']).stem+'.'+(photo.target if f['kind']=='image' else video.target),'Файл',file=True) for f in manifest],file=True))
    with connect() as db:
        db.execute('SELECT pg_advisory_xact_lock(%s)',(ADMISSION_LOCK,))
        old=db.execute('SELECT * FROM tool_jobs WHERE id=%s FOR UPDATE',(job_id,)).fetchone()
        if old:
            old=get_job(db,job_id,user)
            stored=files(db,job_id)
            if old['owner_id']!=user['id'] or old['profile']!=profile or sorted((str(f['id']),f['filename'],f['size'],f['kind']) for f in stored)!=sorted((str(f['id']),f['filename'],f['size'],f['kind']) for f in manifest):
                raise HTTPException(409,'Манифест уже зафиксирован')
            return public_job(db,old,True)
        count=db.execute("SELECT count(*) AS n FROM tool_jobs WHERE owner_id=%s AND state IN ('uploading','queued','running')",(user['id'],)).fetchone()['n']
        if count>=5:
            raise HTTPException(429,'Слишком много активных заданий')
        disk_guard.check_admission(MARGIN+obligations(db)+sum(f['size']+disk_guard.tool_output_allowance(f['size'],f['kind']) for f in manifest),include_tools=False)
        db.execute('INSERT INTO tool_jobs(id,owner_id,profile) VALUES (%s,%s,%s)',(job_id,user['id'],Jsonb(profile)))
        for f,name in zip(manifest,names):
            db.execute('INSERT INTO tool_files(id,job_id,filename,output_name,kind,size) VALUES (%s,%s,%s,%s,%s,%s)',
                       (f['id'],job_id,f['filename'],name,f['kind'],f['size']))
        directory(job_id,True)
        return public_job(db,get_job(db,job_id),True)


@contextmanager
def upload_lock(job_id, file_id, user):
    # Check before creating any directories. Check again after taking the lease.
    with connect() as db:
        get_job(db,job_id,user)
        file_row(db,job_id,file_id)
    root=directory(job_id)
    with pin_existing(root):
        locks=subdir(root,'temp')
        lock=owned_file(locks/(str(file_id)+'.lock'),root)
        with os.fdopen(os.open(lock,os.O_CREAT|os.O_RDWR|os.O_NOFOLLOW,0o600),'a+b') as handle:
            fcntl.flock(handle,fcntl.LOCK_EX)
            yield root


def offset(root,row):
    path=receiving_path(root,row)
    n=row['size'] if row['finalized'] else path.stat().st_size if path.exists() else 0
    if n>row['size']:
        raise HTTPException(409,'Файл повреждён')
    return n


def upload_status(job_id,file_id,user,checksum=False):
    with upload_lock(job_id,file_id,user) as root, connect() as db:
        job=get_job(db,job_id,user)
        row=file_row(db,job_id,file_id)
        if job['state'] not in ACTIVE or (job['state']!='uploading' and not row['finalized']):
            raise HTTPException(409,'Загрузка завершена или отменена')
        n=offset(root,row)
        result={'size':row['size'],'offset':n,'finalized':row['finalized']}
        if checksum and n and not row['finalized']:
            with receiving_path(root,row).open('rb') as stream:
                result['prefix_chunks']=[hashlib.sha256(block).hexdigest() for block in iter(lambda:stream.read(CHUNK),b'')]
        return result


def append(job_id,file_id,user,start,chunk):
    if not 0<len(chunk)<=CHUNK:
        raise HTTPException(422,'Недопустимый размер блока')
    with upload_lock(job_id,file_id,user) as root, connect() as db:
        job=get_job(db,job_id,user,True)
        row=file_row(db,job_id,file_id)
        if job['state']!='uploading' or row['finalized']:
            raise HTTPException(409,'Загрузка завершена или отменена')
        n=offset(root,row)
        if start!=n or n+len(chunk)>row['size']:
            raise HTTPException(409,'Смещение загрузки изменилось')
        disk_guard.check_admission(len(chunk)+MARGIN+obligations(db,job_id),include_tools=False)
        subdir(root,'temp')
        path=upload_part(root,row)
        with os.fdopen(os.open(path,os.O_RDWR|os.O_CREAT|os.O_NOFOLLOW,0o600),'r+b') as stream:
            stream.seek(n)
            stream.write(chunk)
            stream.flush()
            os.fsync(stream.fileno())
        db.execute('UPDATE tool_files SET received=%s WHERE id=%s',(n+len(chunk),file_id))
        db.execute('UPDATE tool_jobs SET updated_at=now() WHERE id=%s',(job_id,))
        return {'offset':n+len(chunk)}


def enqueue(db,job_id):
    # Lock order: FIFO first, then job. Caller must acquire FIFO before job.
    row=get_job(db,job_id,lock=True)
    if row['state']!='uploading':
        return
    stats=db.execute('SELECT count(*) AS n,count(*) FILTER(WHERE NOT finalized) AS missing FROM tool_files WHERE job_id=%s',(job_id,)).fetchone()
    if stats['missing'] or not stats['n']:
        return
    if db.execute("SELECT count(*) AS n FROM work_queue WHERE state='queued'").fetchone()['n']>=work_queue.MAX_WAITING:
        return
    db.execute("""INSERT INTO work_queue(kind,tool_job_id,media_total_count,media_completed_count,media_failed_count)
        VALUES ('tool_conversion',%s,%s,0,0)""",(job_id,stats['n']))
    db.execute("UPDATE tool_jobs SET state='queued',updated_at=now() WHERE id=%s",(job_id,))


def finish_upload(job_id,file_id,user):
    with upload_lock(job_id,file_id,user) as root, connect() as db:
        db.execute('SELECT pg_advisory_xact_lock(%s)',(work_queue.LOCK,))
        job=get_job(db,job_id,user,True)
        row=file_row(db,job_id,file_id)
        if not row['finalized']:
            if job['state']!='uploading' or offset(root,row)!=row['size']:
                raise HTTPException(409,'Файл не загружен полностью')
            subdir(root,'originals')
            original=source_path(root,row)
            if not original.exists():
                os.replace(upload_part(root,row),original)
                sync_dir(root/'temp')
            sync_dir(root/'originals')
            db.execute('UPDATE tool_files SET finalized=true,received=size WHERE id=%s',(file_id,))
            db.execute('UPDATE tool_jobs SET updated_at=now() WHERE id=%s',(job_id,))
        enqueue(db,job_id)
        return {'finalized':True}


def retry(job_id,user):
    with connect() as db:
        db.execute('SELECT pg_advisory_xact_lock(%s)',(ADMISSION_LOCK,))
        db.execute('SELECT pg_advisory_xact_lock(%s)',(work_queue.LOCK,))
        row=get_job(db,job_id,user,True)
        if row['state'] not in TERMINAL or not row['expires_at'] or row['expires_at']<=db.execute('SELECT now() AS n').fetchone()['n']:
            raise HTTPException(409,'Повтор недоступен')
        failed=db.execute("SELECT count(*) AS n FROM tool_files WHERE job_id=%s AND output_size IS NULL AND finalized",(job_id,)).fetchone()['n']
        if not failed:
            raise HTTPException(409,'Нет файлов для повтора')
        if db.execute("SELECT count(*) AS n FROM work_queue WHERE state='queued'").fetchone()['n']>=work_queue.MAX_WAITING:
            raise HTTPException(429,'Очередь заполнена')
        needed=sum(disk_guard.tool_output_allowance(f['size'],f['kind']) for f in files(db,job_id) if f['output_size'] is None)+MARGIN
        disk_guard.check_admission(obligations(db)+needed,include_tools=False)
        db.execute("UPDATE tool_files SET error=NULL WHERE job_id=%s AND output_size IS NULL",(job_id,))
        db.execute("""INSERT INTO work_queue(kind,tool_job_id,media_total_count,media_completed_count,media_failed_count)
            SELECT 'tool_conversion',%s,count(*),count(*) FILTER(WHERE output_size IS NOT NULL),0 FROM tool_files WHERE job_id=%s""",(job_id,job_id))
        db.execute("UPDATE tool_jobs SET state='queued',expires_at=NULL,finished_at=NULL,error=NULL,updated_at=now() WHERE id=%s",(job_id,))


def request_delete(job_id,user):
    with connect() as db:
        db.execute('SELECT pg_advisory_xact_lock(%s)',(ADMISSION_LOCK,))
        db.execute('SELECT pg_advisory_xact_lock(%s)',(work_queue.LOCK,))
        row=db.execute('SELECT * FROM tool_jobs WHERE id=%s FOR UPDATE',(job_id,)).fetchone()
        if row is None:
            recent=db.execute("SELECT count(*) AS n FROM tool_jobs WHERE owner_id=%s AND state='deleted' AND created_at>now()-interval '1 hour'",(user['id'],)).fetchone()['n']
            if recent>=100:
                raise HTTPException(429,'Слишком много отменённых заданий')
            db.execute("INSERT INTO tool_jobs(id,owner_id,profile,state) VALUES (%s,%s,'{}','deleted')",(job_id,user['id']))
            return
        if not is_owner(user) and row['owner_id']!=user['id']:
            raise HTTPException(404,'Задание не найдено')
        if row['state']=='deleted':
            return
        db.execute("UPDATE tool_jobs SET state='deleting',expire_only=false,error=NULL,updated_at=now() WHERE id=%s",(job_id,))
        db.execute("UPDATE work_queue SET state='stopped',finished_at=now() WHERE tool_job_id=%s AND state='queued'",(job_id,))


def run(item, *, stopping, cpus):
    ident,seq=item['id'],item['seq']
    root=None
    last_check=0.0
    reserved_other=0
    cancelled=False
    def stop():
        nonlocal last_check,cancelled,reserved_other
        if stopping():
            return True
        now=time.monotonic()
        if now-last_check>=.5:
            last_check=now
            with connect() as db:
                row=get_job(db,ident)
                cancelled=row['state']!='running'
                reserved_other=obligations(db,ident)
            if cancelled:return True
            total,free=disk_guard.stat(root)
            if free<disk_guard.reserve(total)+MARGIN+reserved_other:
                raise HTTPException(507,'Недостаточно места для обработки')
        return cancelled
    interrupted=False
    fatal=None
    try:
        root=directory(ident)
        cpus=cpus() if callable(cpus) else cpus
        with pin_existing(root):
            with connect() as db:
                job=get_job(db,ident)
                rows=files(db,ident)
                reserved_other=obligations(db,ident)
            photo,video=profile_objects(job['profile'])
            subdir(root,'converted')
            subdir(root,'temp')
            plan=[]
            metadata=[]
            for row in rows:
                if stop():raise InterruptedError()
                meta=None
                if row['output_size'] is not None:
                    plan.append(Work('completed',1,.001))
                elif row['kind']=='video':
                    try:meta=probe(source_path(root,row))
                    except (OSError,ValueError,RuntimeError,TimeoutError):pass
                    except Exception:pass
                    if meta and meta.duration:
                        units=max(.01,meta.duration*max(.08,meta.pixels/2073600)*max(.25,meta.fps/30))
                        plan.append(Work('video:'+video.target,units,max(.5,units*2)))
                    else:
                        units=max(1,row['size']/1024**2)
                        plan.append(Work('unknown-video',units,units+1))
                else:
                    units=max(1,row['size']/1024**2)
                    plan.append(Work('photo:'+photo.target,units,.16*units+.15))
                metadata.append(meta)
            estimate=Estimate(plan)

            def save_progress(index,fraction,filename):
                percent,eta=estimate.snapshot(index,fraction)
                # Don't advertise an overall ETA based on unmeasured workload types.
                if any(w.kind not in estimate.rates for w in plan[index:] if w.kind!='completed'):
                    eta=None
                with connect() as db:
                    db.execute("UPDATE work_queue SET media_current_file=%s,media_progress_percent=%s,media_eta_seconds=%s WHERE seq=%s",
                               (filename,percent,eta,seq))

            for index,row in enumerate(rows):
                if stop():
                    raise InterruptedError()
                source=source_path(root,row)
                output=output_path(root,row)
                if row['output_size'] is not None:
                    # DB commit preceded deletion; recover a crash in that gap.
                    if output.is_file() and output.stat().st_size==row['output_size']:
                        source.unlink(missing_ok=True)
                        continue
                    with connect() as db:
                        db.execute("UPDATE tool_files SET output_size=NULL,action=NULL,error='Не найден опубликованный результат' WHERE id=%s",(row['id'],))
                    if not source.is_file():
                        continue
                partial=owned_file(root/'temp'/(str(row['id'])+'.part'+output.suffix),root)
                partial.unlink(missing_ok=True)
                # A crash before DB commit leaves the original intact.
                if output.exists():
                    if not source.is_file():
                        raise ValueError('Не найден исходный файл')
                    output.unlink()
                save_progress(index,0,row['filename'])
                started=time.monotonic()
                source_format=None
                failure=None
                action=None
                size=None
                try:
                    if not source.is_file() or source.stat().st_size!=row['size']:
                        raise ValueError('Исходный файл повреждён')
                    disk_guard.check_admission(max(MARGIN,row['size'])+reserved_other,include_tools=False)
                    if row['kind']=='video':
                        meta=metadata[index] or probe(source)
                        source_format=meta.container+' / '+meta.codec
                        last=0.0
                        def progress(seconds):
                            nonlocal last
                            now=time.monotonic()
                            if meta.duration and now-last>=.7:
                                last=now
                                fraction=min(.99,max(0,seconds/meta.duration))
                                if fraction and now-started>=1:
                                    estimate.observe(index,fraction,now-started)
                                save_progress(index,fraction,row['filename'])
                        total,free=disk_guard.stat(root)
                        max_bytes=free-disk_guard.reserve(total)-MARGIN-reserved_other
                        if max_bytes<=0:raise HTTPException(507,'Недостаточно места для видео')
                        action=convert_video(source,partial,video,cpus=cpus,stop=stop,progress=progress,meta=meta,max_bytes=max_bytes)
                    else:
                        register_heif()
                        with Image.open(source) as image:
                            source_format=image.format
                        action=convert_photo(source,partial,photo,stop=stop)
                    if stop():
                        raise InterruptedError()
                    if action=='keep':
                        # No additional physical copy; original remains recoverable until commit.
                        os.link(source,output,follow_symlinks=False)
                    else:
                        with partial.open('rb') as stream:
                            os.fsync(stream.fileno())
                        os.replace(partial,output)
                    sync_dir(output.parent)
                    size=output.stat().st_size
                except InterruptedError:
                    raise
                except Exception as exc:
                    failure=exc.detail if isinstance(exc,HTTPException) else 'Не удалось прочитать или перекодировать файл'
                finally:
                    partial.unlink(missing_ok=True)
                if not failure:estimate.observe(index,1,time.monotonic()-started)
                percent,_=estimate.snapshot(index+1,0)
                with connect() as db:
                    db.execute('UPDATE tool_files SET output_size=%s,action=%s,error=%s,source_format=coalesce(%s,source_format) WHERE id=%s',(size,action if size is not None else None,failure,source_format,row['id']))
                    db.execute("""UPDATE work_queue SET media_completed_count=(SELECT count(*) FROM tool_files WHERE job_id=%s AND (output_size IS NOT NULL OR error IS NOT NULL)),
                        media_failed_count=(SELECT count(*) FROM tool_files WHERE job_id=%s AND error IS NOT NULL),
                        media_progress_percent=%s,media_eta_seconds=NULL WHERE seq=%s""",(ident,ident,percent,seq))
                if size is not None:
                    source.unlink(missing_ok=True)
                    sync_dir(source.parent)
    except InterruptedError:
        interrupted=True
    except Exception:
        fatal='Обработка прервана ошибкой'
    finally:
        with connect() as db:
            db.execute('SELECT pg_advisory_xact_lock(%s)',(work_queue.LOCK,))
            row=get_job(db,ident,lock=True)
            if row['state'] in ('deleting','delete_failed'):
                status='stopped'
            elif interrupted:
                # The same sequence is retried after leader restart.
                db.execute("UPDATE tool_jobs SET state='queued',updated_at=now() WHERE id=%s",(ident,))
                db.execute("UPDATE work_queue SET state='queued',started_at=NULL,media_current_file=NULL WHERE seq=%s",(seq,))
                return
            else:
                if fatal:
                    db.execute('UPDATE tool_files SET error=coalesce(error,%s) WHERE job_id=%s AND output_size IS NULL',(fatal,ident))
                failed=db.execute('SELECT count(*) AS n FROM tool_files WHERE job_id=%s AND output_size IS NULL',(ident,)).fetchone()['n']
                status='completed_with_errors' if failed or fatal else 'completed'
                db.execute("""UPDATE tool_jobs SET state=%s,error=%s,finished_at=now(),updated_at=now(),
                    expires_at=now()+(SELECT retention_hours FROM tool_settings WHERE id=1)*interval '1 hour' WHERE id=%s""",(status,fatal,ident))
            db.execute("""UPDATE work_queue SET state=%s,finished_at=now(),media_current_file=NULL,media_eta_seconds=NULL,
                media_progress_percent=CASE WHEN %s IN ('completed','completed_with_errors') THEN 100 ELSE media_progress_percent END,
                media_failed_count=(SELECT count(*) FROM tool_files WHERE job_id=%s AND error IS NOT NULL),
                media_completed_count=(SELECT count(*) FROM tool_files WHERE job_id=%s AND (output_size IS NOT NULL OR error IS NOT NULL)) WHERE seq=%s""",(status,status,ident,ident,seq))


def readable(job):
    if job['state'] not in TERMINAL or not job['expires_at']:
        raise HTTPException(409,'Файлы недоступны')
    from datetime import datetime,timezone
    if job['expires_at']<=datetime.now(timezone.utc):
        raise HTTPException(410,'Срок хранения истёк')


def download(job_id,user,file_id=None):
    from ..api.file_response import LeasedFileResponse
    with connect() as db:
        readable(get_job(db,job_id,user))
    root=directory(job_id)
    if not root.is_dir():
        raise HTTPException(404,'Файлы не найдены')
    pin=pin_existing(root)
    try:
        with connect() as db:
            readable(get_job(db,job_id,user))
            rows=[file_row(db,job_id,file_id)] if file_id else files(db,job_id)
        rows=[row for row in rows if row['output_size'] is not None]
        if not rows:
            raise HTTPException(404,'Нет готовых файлов')
        plan=[]
        for row in rows:
            path=output_path(root,row)
            if not path.is_file() or path.stat().st_size!=row['output_size']:
                raise HTTPException(409,'Готовый файл отсутствует')
            plan.append((path,row['output_name'],row['output_size']))
        if file_id:
            return LeasedFileResponse(plan[0][0],archive_pin=pin,filename=plan[0][1],media_type='application/octet-stream')
        folder=subdir(root,'archives')
        key=hashlib.sha256(repr([(str(p),n,s) for p,n,s in plan]).encode()).hexdigest()
        target=owned_file(folder/(key+'.zip'),root)
        lock=owned_file(folder/(key+'.lock'),root)
        archive_pin=archive_cache.pin(folder)
        try:
            with os.fdopen(os.open(lock,os.O_CREAT|os.O_RDWR|os.O_NOFOLLOW,0o600),'a+b') as handle:
                fcntl.flock(handle,fcntl.LOCK_EX)
                if not target.is_file() or not zipfile.is_zipfile(target):
                    with archive_cache.build_space(DATA_DIR,sum(s for _,_,s in plan)+1024**2+len(plan)*2048):
                        fd,name=tempfile.mkstemp(prefix='.references-',suffix='.tmp',dir=folder)
                        try:
                            with os.fdopen(fd,'wb') as stream:
                                with zipfile.ZipFile(stream,'w',compression=zipfile.ZIP_STORED,allowZip64=True) as archive:
                                    for path,member,_ in plan:
                                        archive.write(path,member)
                                stream.flush()
                                os.fsync(stream.fileno())
                            with zipfile.ZipFile(name) as archive:
                                if archive.testzip() is not None:
                                    raise ValueError('Ошибка проверки ZIP')
                            os.replace(name,target)
                            sync_dir(folder)
                        finally:
                            Path(name).unlink(missing_ok=True)
                os.utime(target,None)
            class Pins:
                def close(self):
                    try:
                        if target.is_file():os.utime(target,None)
                    except OSError:
                        pass
                    finally:
                        archive_pin.close()
                        pin.close()
            return LeasedFileResponse(target,archive_pin=Pins(),filename='Перекодирование.zip',media_type='application/zip')
        except BaseException:
            archive_pin.close()
            raise
    except BaseException:
        pin.close()
        raise


def maintenance():
    # A single cleanup service already owns the maintenance loop.
    with connect() as db:
        db.execute('SELECT pg_advisory_xact_lock(%s)',(work_queue.LOCK,))
        db.execute("""UPDATE tool_jobs SET state='deleting',expire_only=(state IN ('completed','completed_with_errors')),updated_at=now()
            WHERE (state IN ('completed','completed_with_errors') AND expires_at<=now())
               OR (owner_id IS NULL AND state NOT IN ('deleting','deleted','expired','delete_failed'))""")
        db.execute("""UPDATE work_queue SET state='stopped',finished_at=now() WHERE state='queued'
            AND tool_job_id IN (SELECT id FROM tool_jobs WHERE state='deleting')""")
        waiting=db.execute("""SELECT id FROM tool_jobs j WHERE state='uploading'
            AND NOT EXISTS(SELECT 1 FROM tool_files f WHERE f.job_id=j.id AND NOT f.finalized) ORDER BY created_at LIMIT 20""").fetchall()
        for row in waiting:
            enqueue(db,row['id'])
        candidates=db.execute("""SELECT id,state FROM tool_jobs WHERE state IN ('deleting','completed','completed_with_errors')
            OR (state='uploading' AND updated_at<now()-interval '24 hours' AND EXISTS
                (SELECT 1 FROM tool_files f WHERE f.job_id=tool_jobs.id AND NOT f.finalized))""").fetchall()
    for row in candidates:
        ident=row['id']
        fd=None
        try:
            root=directory(ident)
            if row['state'] in TERMINAL and root.is_dir():
                archive_cache.sweep_folder(root/'archives',reference=True)
            if root.exists():
                fd=os.open(root,os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW)
                try:
                    fcntl.flock(fd,fcntl.LOCK_EX|fcntl.LOCK_NB)
                except BlockingIOError:
                    continue
            if row['state']=='uploading':
                # Expire only with the exclusive lease, never while a chunk is in flight.
                with connect() as db:
                    db.execute("""UPDATE tool_jobs SET state='deleting',expire_only=false,updated_at=now()
                        WHERE id=%s AND state='uploading' AND updated_at<now()-interval '24 hours'
                        AND EXISTS (SELECT 1 FROM tool_files f WHERE f.job_id=tool_jobs.id AND NOT f.finalized)""",(ident,))
            with connect() as db:
                job=get_job(db,ident,lock=True)
                if job['state'] in TERMINAL:
                    # Recover a committed output whose original survived an interrupted unlink.
                    if root.is_dir():
                        for file in files(db,ident):
                            if file['output_size'] is None:
                                continue
                            source=source_path(root,file)
                            output=output_path(root,file)
                            if source.is_file() and output.is_file() and output.stat().st_size==file['output_size']:
                                source.unlink()
                                sync_dir(source.parent)
                    continue
                if job['state']!='deleting' or db.execute("SELECT 1 FROM work_queue WHERE tool_job_id=%s AND state='running'",(ident,)).fetchone():
                    continue
                if root.exists():
                    shutil.rmtree(root)
                if job['expire_only']:
                    db.execute("UPDATE tool_jobs SET state='expired',updated_at=now() WHERE id=%s",(ident,))
                else:
                    db.execute('DELETE FROM work_queue WHERE tool_job_id=%s',(ident,))
                    db.execute('DELETE FROM tool_files WHERE job_id=%s',(ident,))
                    db.execute("UPDATE tool_jobs SET state='deleted',profile='{}',error=NULL,finished_at=NULL,expires_at=NULL,updated_at=now() WHERE id=%s",(ident,))
        except Exception:
            with connect() as db:
                db.execute("UPDATE tool_jobs SET state='delete_failed',error='Не удалось удалить файлы' WHERE id=%s AND state='deleting'",(ident,))
        finally:
            if fd is not None:
                os.close(fd)
