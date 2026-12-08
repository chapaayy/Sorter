"""Owner-isolated conversion manifests and durable common FIFO scheduling."""
from __future__ import annotations
import hashlib
import os
import re
import uuid
from pathlib import PurePath
from fastapi import HTTPException
from psycopg.types.json import Jsonb
from app.storage.filesystem import parent_fd
from ..database import connect
from ..db.repositories import work_queue
from ..media.tool_conversion import PhotoProfile,VideoProfile,conversion_capabilities
from ..storage import admission
from . import tool_storage as storage

MIB=1024**2
GIB=1024**3
CHUNK=16*MIB
MAX_FILES=1000
MAX_INPUT=10*GIB
PHOTO_EXT=set('jpg jpeg png webp bmp tif tiff gif heic heif avif ico jp2 ppm tga pcx'.split())
VIDEO_EXT=set('mp4 m4v mov qt avi mkv webm mpg mpeg mts m2ts ts 3gp 3g2 wmv asf flv ogv mxf rm dv'.split())
ACTIVE=('uploading','queued','running')
FINAL=('completed','completed_with_errors')

def admin(user):
    from ..security.access_policy import is_owner
    return is_owner(user) or user.get('role_id')=='administrator'

def access(db,user,job_id,*,lock=False,own=False):
    row=db.execute('SELECT * FROM tool_jobs WHERE id=%s'+(' FOR UPDATE' if lock else ''),(job_id,)).fetchone()
    if not row or (row['owner_id']!=user['id'] and (own or not admin(user))):
        raise HTTPException(404,'Задание не найдено')
    return row

def fifo(db):
    db.execute('SELECT pg_advisory_xact_lock(%s)',(work_queue.LOCK,))

def actor(db,user):
    row=db.execute('SELECT blocked FROM users WHERE id=%s FOR SHARE',(user['id'],)).fetchone()
    if not row or row['blocked'] or db.execute("SELECT 1 FROM account_lifecycle WHERE source_id=%s AND state<>'completed'",(user['id'],)).fetchone():
        raise HTTPException(403,'Аккаунт недоступен')

def profile_dict(cls,raw):
    from dataclasses import asdict
    try:
        obj=cls(**raw)
        data=asdict(obj)
        if data.get('size') is not None:data['size']=list(data['size'])
        return data
    except (ValueError,TypeError,OverflowError) as exc:raise HTTPException(422,'Недопустимый профиль обработки') from exc

def profiles(photo,video,kinds):
    p=profile_dict(PhotoProfile,photo)
    v=profile_dict(VideoProfile,video)
    caps=conversion_capabilities()
    if 'photo' in kinds and p['target'] not in caps['photos']:raise HTTPException(422,'Формат фотографии недоступен')
    if 'video' in kinds:
        options=caps['videos'].get(v['target'])
        if not options:raise HTTPException(422,'Контейнер видео недоступен')
        for key,kind in [('codec','video'),('audio','audio')]:
            if v[key] is not None and v[key] not in options[kind]:raise HTTPException(422,'Кодек недоступен')
            if v[key] is None:v[key]=options[kind][0]
    return p,v

def name(value):
    if not isinstance(value,str) or not 1<=len(value)<=200 or value in ('.','..') or any(ord(c)<32 or ord(c)==127 or c in '/\\' for c in value) or any(c in value for c in '<>:"|?*') or any(0xD800<=ord(c)<=0xDFFF for c in value) or value.endswith(('.', ' ')):
        raise HTTPException(422,'Недопустимое имя файла')
    return value

def cap(kind,size,target):
    # Finite ceilings are reserved before upload; very high-expansion media
    # fails safely instead of exhausting the common disk.
    if kind=='video':return min(8*GIB,max(64*MIB,size*4))
    if target in ('bmp','tiff','png'):
        from ..media.formats import PIXEL_LIMIT
        return max(size,PIXEL_LIMIT*5+4*MIB)
    return max(size,min(256*MIB,max(16*MIB,size*8)))

def manifest(items,photo,video):
    if not 1<=len(items)<=MAX_FILES:raise HTTPException(422,'Выберите от 1 до 1000 файлов')
    rows=[];ids=set();total=0
    for i,item in enumerate(items):
        try:ident=uuid.UUID(str(item['id']));n=name(item['name']);size=item['size']
        except (KeyError,ValueError,TypeError) as exc:raise HTTPException(422,'Неверный манифест') from exc
        ext=PurePath(n).suffix.lower().lstrip('.')
        kind='photo' if ext in PHOTO_EXT else 'video' if ext in VIDEO_EXT else None
        if not kind or type(size) is not int or not 0<size<=(2*GIB if kind=='video' else 60*MIB) or ident in ids:
            raise HTTPException(422,'Неподдерживаемый тип, размер или повтор ID файла')
        total+=size;ids.add(ident)
        rows.append(dict(id=ident,ordinal=i,name=n,source_ext=ext,media_kind=kind,declared_size=size))
    if total>MAX_INPUT:raise HTTPException(422,'Размер задания превышает 10 ГиБ')
    p,v=profiles(photo,video,{r['media_kind'] for r in rows})
    used=set()
    for r in rows:
        target=(p if r['media_kind']=='photo' else v)['target']
        stem=PurePath(r['name']).stem
        candidate=stem+'.'+target;index=2
        while candidate.casefold() in used:
            candidate=stem+' ('+str(index)+').'+target;index+=1
        used.add(candidate.casefold())
        r.update(target_ext=target,output_name=candidate,output_limit=cap(r['media_kind'],r['declared_size'],target))
    return rows,p,v

def check_active_limit(db,owner):
    if db.execute("SELECT count(*) AS n FROM tool_jobs WHERE owner_id=%s AND state IN ('uploading','queued','running','deleting','delete_failed')",(owner,)).fetchone()['n']>=3:
        raise HTTPException(409,'Не более трёх активных заданий на аккаунт')
    if db.execute("SELECT count(*) AS n FROM tool_jobs WHERE state IN ('uploading','queued','running','deleting','delete_failed')").fetchone()['n']>=20:
        raise HTTPException(409,'Достигнут общий лимит активных заданий инструментов')

def create(user,job_id,title,items,photo,video):
    rows,p,v=manifest(items,photo,video)
    title=name(title)
    with connect() as db:
        fifo(db);admission.lock(db);actor(db,user)
        if db.execute("SELECT 1 FROM tool_cancelled_ids WHERE owner_id=%s AND job_id=%s",(user['id'],job_id)).fetchone():
            raise HTTPException(409,'Задание отменено')
        existing=db.execute('SELECT * FROM tool_jobs WHERE id=%s FOR UPDATE',(job_id,)).fetchone()
        if existing:
            saved=db.execute('SELECT '+','.join(rows[0])+' FROM tool_files WHERE job_id=%s ORDER BY ordinal',(job_id,)).fetchall()
            if existing['owner_id']!=user['id'] or existing['name']!=title or existing['photo_profile']!=p or existing['video_profile']!=v or saved!=rows:
                raise HTTPException(409,'Идентификатор задания уже используется')
            return detail(db,existing)
        check_active_limit(db,user['id'])
        needed=sum(admission.rounded(r['declared_size'])+admission.rounded(r['output_limit']) for r in rows)
        admission.admit(db,needed,temporary=needed,owner=user['id'],personal=0)
        job=db.execute("INSERT INTO tool_jobs(id,owner_id,name,photo_profile,video_profile) VALUES(%s,%s,%s,%s,%s) RETURNING *",(job_id,user['id'],title,Jsonb(p),Jsonb(v))).fetchone()
        with db.cursor() as cur:
            cur.executemany("""INSERT INTO tool_files(id,job_id,ordinal,name,source_ext,output_name,target_ext,media_kind,declared_size,output_limit)
                VALUES(%(id)s,%(job_id)s,%(ordinal)s,%(name)s,%(source_ext)s,%(output_name)s,%(target_ext)s,%(media_kind)s,%(declared_size)s,%(output_limit)s)""",[dict(r,job_id=job_id) for r in rows])
        return detail(db,job)

def detail(db,job):
    files=db.execute('SELECT id,ordinal,name,source_ext,output_name,target_ext,media_kind,declared_size,received,output_bytes,state,action,error FROM tool_files WHERE job_id=%s ORDER BY ordinal',(job['id'],)).fetchall()
    position=db.execute("SELECT queue_position FROM ("+work_queue.QUEUE_ORDER_SQL+") q JOIN work_queue w ON w.seq=q.seq WHERE w.tool_job_id=%s",(job['id'],)).fetchone()
    return {**job,'owner_id':str(job['owner_id']),'files':files,'queue_position':position['queue_position'] if position else None}

def listing(user,limit,offset):
    with connect() as db:
        where="" if admin(user) else " WHERE t.owner_id=%s"
        args=() if admin(user) else (user['id'],)
        total=db.execute('SELECT count(*) AS n FROM tool_jobs t'+where,args).fetchone()['n']
        rows=db.execute("""SELECT t.*,u.username AS owner_name,
            (SELECT count(*) FROM tool_files f WHERE f.job_id=t.id) AS total_count,
            (SELECT count(*) FROM tool_files f WHERE f.job_id=t.id AND f.state='completed') AS completed_count,
            (SELECT count(*) FROM tool_files f WHERE f.job_id=t.id AND f.state='failed') AS failed_count,
            (SELECT coalesce(sum(output_bytes),0) FROM tool_files f WHERE f.job_id=t.id AND f.state='completed') AS output_bytes,
            (SELECT coalesce(sum(received),0) FROM tool_files f WHERE f.job_id=t.id) AS received_bytes,
            (SELECT coalesce(sum(declared_size),0) FROM tool_files f WHERE f.job_id=t.id) AS declared_bytes,
            (SELECT q.queue_position FROM ("""+work_queue.QUEUE_ORDER_SQL+""") q JOIN work_queue w ON w.seq=q.seq WHERE w.tool_job_id=t.id) AS queue_position
            FROM tool_jobs t JOIN users u ON u.id=t.owner_id"""+where+' ORDER BY t.created_at DESC,t.id LIMIT %s OFFSET %s',(*args,limit,offset)).fetchall()
        return {'jobs':[{**row,'owner_id':str(row['owner_id'])} for row in rows],'total':total}

def file_row(db,job_id,file_id,*,lock=False):
    row=db.execute('SELECT * FROM tool_files WHERE job_id=%s AND id=%s'+(' FOR UPDATE' if lock else ''),(job_id,file_id)).fetchone()
    if not row:raise HTTPException(404,'Файл не найден')
    return row

def transfer_status(user,job_id,file_id):
    with connect() as db:
        job=access(db,user,job_id,lock=True)
        row=file_row(db,job_id,file_id)
        if job['state'] not in ACTIVE and job['state'] not in FINAL:raise HTTPException(409,'Задание недоступно')
        return {'size':row['declared_size'],'offset':row['received'],'finalized':row['state']!='uploading',
            'chunk_hashes':row['chunk_hashes'] if row['state']=='uploading' else []}

def _pin_upload(db,stack,user,job_id,file_id):
    """Pin a known job under its row lock, then release SQL before disk IO.

    The shared job pin protects against cleanup; the existing per-part kernel
    lock serializes writers and finalization across API processes.
    """
    actor(db,user)
    job=access(db,user,job_id,lock=True,own=True)
    row=file_row(db,job_id,file_id)
    if job['state'] not in ACTIVE+FINAL:raise HTTPException(409,'Задание недоступно')
    if row['state']!='uploading':return row,None
    if job['state']!='uploading':raise HTTPException(409,'Загрузка закрыта')
    source,_,_=storage.paths(job_id,row)
    stack.enter_context(storage.pin(job_id))
    # Create once, before the file lock; never truncate an existing part here.
    with parent_fd(storage.ROOT,storage.relative(source),create=True) as (parent,leaf):
        try:fd=os.open(leaf,os.O_WRONLY|os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW,0o600,dir_fd=parent)
        except FileExistsError:pass
        else:os.close(fd)
    db.commit()
    from ..storage.upload_part_lock import writing_part
    try:stack.enter_context(writing_part(storage.ROOT,source))
    except FileNotFoundError:
        # A concurrent finish may have published and removed the source.
        row=file_row(db,job_id,file_id)
        if row['state']!='uploading':return row,None
        raise HTTPException(409,'Временный файл отсутствует')
    return row,source


def _upload_snapshot(db,user,job_id,file_id):
    actor(db,user)
    job=access(db,user,job_id,own=True)
    row=file_row(db,job_id,file_id)
    if job['state'] not in ACTIVE+FINAL:raise HTTPException(409,'Задание недоступно')
    if row['state']=='uploading' and job['state']!='uploading':raise HTTPException(409,'Загрузка закрыта')
    configured=admission.policy(db)['disk_reserve_bytes']
    db.commit()
    return row,configured


def _open_part(source):
    from contextlib import contextmanager
    import stat
    @contextmanager
    def opened():
        with parent_fd(storage.ROOT,storage.relative(source)) as (parent,leaf):
            fd=os.open(leaf,os.O_RDWR|os.O_NOFOLLOW|os.O_NONBLOCK|os.O_CLOEXEC,dir_fd=parent)
            with os.fdopen(fd,'r+b') as out:
                info=os.fstat(out.fileno())
                if not stat.S_ISREG(info.st_mode) or info.st_nlink!=1:
                    raise HTTPException(409,'Некорректная исходная часть')
                yield out,parent
    return opened()


def _verified_prefix(out,row):
    """Only on recovery/finalization: find the last complete matching chunk."""
    out.seek(0)
    offset=0
    hashes=[]
    for expected in row['chunk_hashes']:
        length=min(CHUNK,row['declared_size']-offset)
        if length<=0 or offset+length>row['received']:break
        data=out.read(length)
        if len(data)!=length or hashlib.sha256(data).hexdigest()!=expected:break
        offset+=length
        hashes.append(expected)
    return offset,hashes


def _record_receipt(db,user,job_id,file_id,row,source,received,hashes,*,replace=False,ready=False):
    """Short global transaction: durable receipt and exact registry handoff.

    No hashing, data writes, fsync or wait for a filesystem lease under this lock.
    """
    if ready:fifo(db)
    admission.lock(db);actor(db,user)
    job=access(db,user,job_id,lock=True,own=True)
    current=file_row(db,job_id,file_id,lock=True)
    if job['state']!='uploading' or current['state']!='uploading' or current['received']!=row['received']:
        raise HTTPException(409,'Загрузка закрыта или смещение изменилось')
    if ready:
        db.execute("UPDATE tool_files SET state='ready' WHERE id=%s",(file_id,))
    elif replace:
        db.execute("UPDATE tool_files SET received=%s,chunk_hashes=%s WHERE id=%s",(received,Jsonb(hashes),file_id))
    else:
        db.execute("UPDATE tool_files SET received=%s,chunk_hashes=chunk_hashes||%s WHERE id=%s",(received,Jsonb(hashes),file_id))
    db.execute("UPDATE tool_jobs SET updated_at=now() WHERE id=%s",(job_id,))
    # Same exact-path handoff as FO; avoid reacquiring an already held lock.
    from ..storage.reservations import sync_paths
    from ..storage.registry import key_for,note
    sync_paths(db,[key_for(source)])
    note([source],db=db)
    if ready and not db.execute("SELECT 1 FROM tool_files WHERE job_id=%s AND state='uploading' LIMIT 1",(job_id,)).fetchone():
        enqueue(db,job_id)
    db.commit()


def _repair(db,user,job_id,file_id,row,source,received,hashes):
    # Truncate under the per-file lease, not under admission. If the SQL commit
    # fails, the next request can repeat recovery from the unchanged journal.
    with _open_part(source) as (out,_):
        out.truncate(received)
        out.flush()
    _record_receipt(db,user,job_id,file_id,row,source,received,hashes,replace=True)


def append(user,job_id,file_id,offset,data):
    if not 0<len(data)<=CHUNK:raise HTTPException(413,'Неверный размер части')
    from contextlib import ExitStack
    from ..uploads import _append_chunk
    with connect() as db,ExitStack() as stack:
        row,source=_pin_upload(db,stack,user,job_id,file_id)
        if source is None:raise HTTPException(409,'Файл уже загружен')
        row,configured=_upload_snapshot(db,user,job_id,file_id)
        if row['state']!='uploading' or row['received']!=offset or offset%CHUNK or len(data)!=min(CHUNK,row['declared_size']-offset):
            raise HTTPException(409,'Смещение не совпадает с подтверждённым')
        repair=None
        with _open_part(source) as (out,_):
            info=os.fstat(out.fileno())
            if info.st_size<offset:
                # The DB may be ahead of the page cache after a host crash.
                repair=_verified_prefix(out,row)
            else:
                if info.st_size>offset:out.truncate(offset)
                # Keep the configured reserve in addition to the baseline
                # checked by the existing FO append primitive.
                fs=os.fstatvfs(out.fileno())
                block=max(512,fs.f_frsize)
                info=os.fstat(out.fileno())
                extra=max(0,((offset+len(data)+block-1)//block)*block-info.st_blocks*512)
                from .disk_guard import reserve
                if fs.f_bavail*fs.f_frsize-extra<reserve(fs.f_blocks*fs.f_frsize,configured=configured):
                    raise HTTPException(507,'Недостаточно физического места: сохранён системный резерв')
        if repair is not None:
            _repair(db,user,job_id,file_id,row,source,*repair)
            raise HTTPException(409,{'expected_offset':repair[0],'message':'Восстановлено подтверждённое смещение'})
        # The complete input was admitted at manifest creation. Like FO, use
        # buffered append/flush and rollback partial writes on IO errors.
        digest=hashlib.sha256(data).hexdigest()
        confirmed=_append_chunk(source,offset,data,row['declared_size'])
        _record_receipt(db,user,job_id,file_id,row,source,confirmed,[digest])
        return {'offset':confirmed}

def enqueue(db,job_id):
    db.execute("INSERT INTO work_queue(kind,tool_job_id,state) VALUES('tool_conversion',%s,'queued') ON CONFLICT(tool_job_id) WHERE tool_job_id IS NOT NULL AND state IN ('queued','running') DO NOTHING",(job_id,))
    db.execute("""UPDATE tool_jobs SET state='queued',updated_at=now(),finished_at=NULL,expires_at=NULL,error=NULL,eta_seconds=NULL,
        recovery_attempts=0,progress=(SELECT 100.0*count(*) FILTER(WHERE state='completed')/greatest(count(*),1) FROM tool_files WHERE job_id=%s) WHERE id=%s""",(job_id,job_id))

def finish_upload(user,job_id,file_id):
    from contextlib import ExitStack
    from app.storage.filesystem import directory_fd
    with connect() as db,ExitStack() as stack:
        row,source=_pin_upload(db,stack,user,job_id,file_id)
        if source is None:return {'finalized':True}
        row,_=_upload_snapshot(db,user,job_id,file_id)
        if row['state']!='uploading':return {'finalized':True}
        if row['received']!=row['declared_size']:raise HTTPException(409,'Файл загружен не полностью')
        # Like FO, read/check and sync the complete file once, outside FIFO
        # and Storage Guard locks. A power-loss damaged prefix is recoverable.
        repair=None
        with _open_part(source) as (out,parent):
            verified,hashes=_verified_prefix(out,row)
            if verified!=row['declared_size']:
                repair=(verified,hashes)
            else:
                if os.fstat(out.fileno()).st_size!=verified:out.truncate(verified)
                out.flush()
                os.fsync(out.fileno())
                os.fsync(parent)
        if repair is not None:
            _repair(db,user,job_id,file_id,row,source,*repair)
            raise HTTPException(409,{'expected_offset':repair[0],'message':'Повреждённая часть отброшена; продолжите загрузку'})
        # Persist the new originals/job directory entries as well as the file.
        for directory in (source.parent.parent,source.parent.parent.parent):
            with directory_fd(storage.ROOT,storage.relative(directory)) as fd:os.fsync(fd)
        _record_receipt(db,user,job_id,file_id,row,source,row['received'],[],ready=True)
        return {'finalized':True}

def retry(user,job_id):
    with connect() as db:
        fifo(db);admission.lock(db);actor(db,user)
        job=access(db,user,job_id,lock=True,own=True)
        if job['state'] in ('queued','running'):return {'state':job['state']}
        if job['state']!='completed_with_errors' or job['expires_at'] is None or db.execute("SELECT %s<=now() AS due",(job['expires_at'],)).fetchone()['due']:
            raise HTTPException(409,'Повторная обработка недоступна')
        check_active_limit(db,job['owner_id'])
        rows=db.execute("SELECT * FROM tool_files WHERE job_id=%s AND state IN ('failed','ready','publishing')",(job_id,)).fetchall()
        if not rows and not job['error']:raise HTTPException(409,'Нет файлов с ошибками')
        with storage.pin(job_id):
            for row in rows:
                if storage.size(storage.paths(job_id,row)[0])!=row['declared_size']:raise HTTPException(409,'Исходный файл недоступен')
        needed=sum(admission.rounded(r['output_limit']) for r in rows)
        admission.admit(db,needed,temporary=needed,owner=job['owner_id'],personal=0)
        db.execute("UPDATE tool_files SET state='ready',error=NULL,action=NULL,output_bytes=NULL WHERE job_id=%s AND state='failed'",(job_id,))
        enqueue(db,job_id)
        return {'state':'queued'}

def request_delete_locked(db,job_id,*,expire=False):
    # Running queue entry is kept until the worker releases its pin.
    if not expire:
        db.execute("""INSERT INTO tool_cancelled_ids(owner_id,job_id)
            SELECT owner_id,id FROM tool_jobs WHERE id=%s ON CONFLICT DO NOTHING""",(job_id,))
    db.execute("UPDATE tool_jobs SET state='deleting',expire_only=%s,error=NULL,updated_at=now() WHERE id=%s",(expire,job_id))
    db.execute("UPDATE work_queue SET state='stopped',finished_at=now() WHERE tool_job_id=%s AND state='queued'",(job_id,))

def request_delete(user,job_id):
    with connect() as db:
        fifo(db)
        actor(db,user)
        job=db.execute("SELECT owner_id FROM tool_jobs WHERE id=%s FOR UPDATE",(job_id,)).fetchone()
        if job is None:
            # Also fences a create whose HTTP response was lost or aborted.
            if db.execute("SELECT count(*) AS n FROM tool_cancelled_ids WHERE owner_id=%s AND cancelled_at>now()-interval '1 hour'",(user['id'],)).fetchone()['n']>=1000:
                raise HTTPException(429,'Слишком много запросов отмены')
            db.execute("INSERT INTO tool_cancelled_ids(owner_id,job_id) VALUES(%s,%s) ON CONFLICT DO NOTHING",(user['id'],job_id))
            return {'state':'deleting'}
        if job['owner_id']!=user['id'] and not admin(user):raise HTTPException(404,'Задание не найдено')
        request_delete_locked(db,job_id)
    return {'state':'deleting'}

def settings():
    with connect() as db:return db.execute("SELECT retention_hours FROM tool_settings").fetchone()

def save_settings(hours):
    with connect() as db:
        db.execute("UPDATE tool_settings SET retention_hours=%s",(hours,))
    return settings()
