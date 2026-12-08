"""Run one Tools job in the existing FIFO leader; recover per-file publication."""
from __future__ import annotations
import logging
import time
from app.storage.filesystem import atomic_publish,directory_fd
from ..database import connect
from ..media import tool_conversion as codec
from ..media.formats import probe
from ..storage import admission
from ..storage.hardlinks import link_or_copy
from ..services import tool_storage as storage,tool_jobs

LOG=logging.getLogger(__name__)

class Stop:
    def __init__(self,job_id,stopping):
        self.job_id=job_id;self.stopping=stopping;self.checked=0
    def __call__(self):
        if self.stopping():return True
        now=time.monotonic()
        if now-self.checked<0.5:return False
        self.checked=now
        with connect() as db:
            row=db.execute("SELECT state FROM tool_jobs WHERE id=%s",(self.job_id,)).fetchone()
            if not row or row['state']!='running':return True
            storage.physical_check(db)
        return False

def _require_running(stop):
    if stop():raise InterruptedError('Обработка остановлена')

def _mkdir(path):
    with directory_fd(storage.ROOT,storage.relative(path.parent),create=True):pass

def _publish(job_id,row):
    source,stage,target=storage.paths(job_id,row)
    _mkdir(target)
    # The validated result length and action were durably journaled first.
    # A crash after atomic rename but before DB handoff never repeats encoding.
    if target.exists():
        if storage.size(target)!=row['output_bytes']:raise ValueError('Размер опубликованного результата не совпадает')
    elif row['action']=='keep':
        if storage.size(source)!=row['output_bytes']:raise ValueError('Исходник изменился')
        link_or_copy(source,target)
        import os
        from app.storage.filesystem import safe_read
        with safe_read(storage.ROOT,storage.relative(target)) as stream:os.fsync(stream.fileno())
        with directory_fd(storage.ROOT,storage.relative(target.parent)) as fd:os.fsync(fd)
    else:
        if storage.size(stage)!=row['output_bytes']:raise ValueError('Размер промежуточного результата не совпадает')
        atomic_publish(storage.ROOT,storage.relative(stage),storage.relative(target))
    with connect() as db:
        admission.lock(db)
        storage.sync(db,source,stage,target)
        db.execute("UPDATE tool_files SET state='completed',error=NULL WHERE id=%s AND state='publishing'",(row['id'],))
    # A crash here leaves a safe duplicate; completed rows are cleaned on resume.
    storage.unlink(source)
    storage.unlink(stage)
    with connect() as db:storage.sync(db,source,stage,target)

def _progress(job_id,seq,done,total,current,fraction=0,eta=None):
    value=min(99.9,100*(done+min(.99,max(0,fraction)))/total)
    with connect() as db:
        db.execute("UPDATE tool_jobs SET progress=%s,current_file=%s,eta_seconds=%s,updated_at=now() WHERE id=%s AND state='running'",(value,current,eta,job_id))
        db.execute("UPDATE work_queue SET media_progress_percent=%s,media_current_file=%s,media_eta_seconds=%s WHERE seq=%s AND state='running'",(value,current,eta,seq))

def _convert(job,row,cpus,stop,seq,done,total):
    job_id=job['id']
    source,stage,target=storage.paths(job_id,row)
    if row['state']=='publishing':
        _publish(job_id,row);return
    _require_running(stop)
    if storage.size(source)!=row['declared_size']:raise ValueError('Неверный размер исходного файла')
    storage.unlink(stage)
    _mkdir(stage)
    if row['media_kind']=='photo':
        action=codec.convert_photo(source,stage,codec.PhotoProfile(**job['photo_profile']),max_bytes=row['output_limit'],stop=stop)
    else:
        meta=probe(source)
        started=time.monotonic();last=0
        def progress(seconds):
            nonlocal last
            now=time.monotonic()
            if now-last<1 or not meta.duration:return
            last=now
            fraction=min(.99,seconds/meta.duration)
            # Timeline measurement is only a whole-job ETA for the last file.
            eta=(now-started)*(1-fraction)/fraction if done==total-1 and fraction>0 and now-started>=3 else None
            _progress(job_id,seq,done,total,row['name'],fraction,eta)
        action=codec.convert_video(source,stage,codec.VideoProfile(**job['video_profile']),cpus=cpus,stop=stop,progress=progress,meta=meta,max_bytes=row['output_limit'])
    _require_running(stop)
    result_size=storage.size(source if action=='keep' else stage)
    if result_size>row['output_limit']:raise ValueError('Превышен лимит результата')
    if action!='keep':
        # Fsync validated private data before journaling the publication.
        from app.storage.filesystem import safe_read
        import os
        with safe_read(storage.ROOT,storage.relative(stage)) as stream:os.fsync(stream.fileno())
        with directory_fd(storage.ROOT,storage.relative(stage.parent)) as fd:os.fsync(fd)
    with connect() as db:
        admission.lock(db)
        storage.sync(db,source,stage)
        db.execute("UPDATE tool_files SET state='publishing',action=%s,output_bytes=%s WHERE id=%s",(action,result_size,row['id']))
    _publish(job_id,dict(row,state='publishing',action=action,output_bytes=result_size))

def _counts(db,job_id):
    return db.execute("""SELECT count(*) AS total,count(*) FILTER(WHERE state='completed') AS completed,
        count(*) FILTER(WHERE state='failed') AS failed FROM tool_files WHERE job_id=%s""",(job_id,)).fetchone()

def _settle(job_id,seq,*,stopping=False):
    with connect() as db:
        tool_jobs.fifo(db)
        admission.lock(db)
        job=db.execute("SELECT state FROM tool_jobs WHERE id=%s FOR UPDATE",(job_id,)).fetchone()
        if not job:return
        if job['state']=='deleting':
            db.execute("UPDATE work_queue SET state='stopped',finished_at=now() WHERE seq=%s",(seq,))
            return
        counts=_counts(db,job_id)
        if stopping or counts['completed']+counts['failed']!=counts['total']:
            db.execute("UPDATE tool_jobs SET state='queued',eta_seconds=NULL,current_file=NULL,updated_at=now() WHERE id=%s",(job_id,))
            db.execute("UPDATE work_queue SET state='queued',started_at=NULL,finished_at=NULL,media_eta_seconds=NULL WHERE seq=%s",(seq,))
            return
        state='completed_with_errors' if counts['failed'] else 'completed'
        db.execute("""UPDATE tool_jobs SET state=%s,progress=100,current_file=NULL,eta_seconds=NULL,finished_at=now(),
            expires_at=now()+make_interval(hours=>(SELECT retention_hours FROM tool_settings)),updated_at=now() WHERE id=%s""",(state,job_id))
        db.execute("""UPDATE work_queue SET state=%s,finished_at=now(),media_progress_percent=100,media_eta_seconds=NULL,media_current_file=NULL,
            media_total_count=%s,media_completed_count=%s,media_failed_count=%s WHERE seq=%s""",(state,counts['total'],counts['completed'],counts['failed'],seq))

def run(item,*,stopping,cpus):
    job_id,seq=item['id'],item['seq']
    stop=Stop(job_id,stopping)
    pin=None
    try:
        with connect() as db:
            job=db.execute("SELECT * FROM tool_jobs WHERE id=%s FOR UPDATE",(job_id,)).fetchone()
            if not job or job['state']!='running':return
            pin=storage.pin(job_id)
            rows=db.execute("SELECT * FROM tool_files WHERE job_id=%s ORDER BY ordinal",(job_id,)).fetchall()
        total=len(rows)
        done=sum(r['state'] in ('completed','failed') for r in rows)
        for row in rows:
            _require_running(stop)
            source,stage,target=storage.paths(job_id,row)
            if row['state']=='completed':
                storage.unlink(source);storage.unlink(stage)
                with connect() as db:storage.sync(db,source,stage,target)
                continue
            if row['state']=='failed':continue
            _progress(job_id,seq,done,total,row['name'])
            try:_convert(job,row,cpus,stop,seq,done,total)
            except InterruptedError:raise
            except Exception:
                LOG.exception('Tool file %s failed',row['id'])
                with connect() as db:
                    state=db.execute("SELECT state FROM tool_files WHERE id=%s",(row['id'],)).fetchone()['state']
                # Publication failures remain retryable recovery, not a lost
                # result or a deleted source. Do not mask a DB/storage error.
                if state in ('publishing','completed'):raise
                storage.unlink(stage)
                with connect() as db:
                    admission.lock(db);storage.sync(db,source,stage,target)
                    db.execute("UPDATE tool_files SET state='failed',error='Не удалось обработать файл: формат, повреждение или лимит результата' WHERE id=%s",(row['id'],))
            done+=1
            with connect() as db:
                counts=_counts(db,job_id)
                db.execute("UPDATE work_queue SET media_completed_count=%s,media_failed_count=%s WHERE seq=%s",(counts['completed'],counts['failed'],seq))
    except InterruptedError:
        pass
    except Exception:
        LOG.exception('Tools job %s interrupted; journal retained for recovery',job_id)
        time.sleep(2)
    finally:
        if pin:pin.close()
        _settle(job_id,seq,stopping=stopping())
