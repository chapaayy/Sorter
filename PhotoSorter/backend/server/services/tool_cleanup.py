"""Existing cleanup worker integration; cancel, expire and recover safely."""
import logging
from ..database import connect
from ..storage import admission
from . import tool_jobs,tool_storage as storage,archive_cache

LOG=logging.getLogger(__name__)

def request_owner_locked(db,owner):
    for row in db.execute("SELECT id FROM tool_jobs WHERE owner_id=%s FOR UPDATE",(owner,)).fetchall():
        tool_jobs.request_delete_locked(db,row['id'])

def owner_pending(owner):
    with connect() as db:
        tool_jobs.fifo(db)
        request_owner_locked(db,owner)
        return bool(db.execute("SELECT 1 FROM tool_jobs WHERE owner_id=%s LIMIT 1",(owner,)).fetchone())

def _delete(job_id):
    with connect() as db:
        tool_jobs.fifo(db);admission.lock(db)
        job=db.execute("SELECT * FROM tool_jobs WHERE id=%s FOR UPDATE",(job_id,)).fetchone()
        if not job or job['state']!='deleting':return
        if db.execute("SELECT 1 FROM work_queue WHERE tool_job_id=%s AND state='running'",(job_id,)).fetchone():return
        with storage.exclusive(job_id) as available:
            if not available:return
            # A crashed ZIP builder can leave a durable reservation. The
            # existing storage recovery must reconcile and release it first.
            from ..storage.registry import key_for
            prefix=key_for(storage.folder(job_id))+'/'
            if db.execute("""SELECT 1 FROM storage_reservations WHERE
                starts_with(work_key,%s) OR EXISTS(SELECT 1 FROM unnest(publish_keys) AS p(path) WHERE starts_with(p.path,%s)) LIMIT 1""",(prefix,prefix)).fetchone():return
            storage.remove_tree(db,job_id)
            if job['expire_only']:
                db.execute("UPDATE tool_jobs SET state='expired',current_file=NULL,eta_seconds=NULL,error=NULL,updated_at=now() WHERE id=%s",(job_id,))
            else:db.execute("DELETE FROM tool_jobs WHERE id=%s",(job_id,))

def tick():
    with connect() as db:
        tool_jobs.fifo(db)
        due=db.execute("""SELECT id FROM tool_jobs WHERE
          (state='uploading' AND updated_at<now()-interval '24 hours') OR
          (state IN ('completed','completed_with_errors') AND expires_at<=now())
          ORDER BY updated_at LIMIT 50 FOR UPDATE SKIP LOCKED""").fetchall()
        for row in due:tool_jobs.request_delete_locked(db,row['id'],expire=True)
        pending=db.execute("SELECT id FROM tool_jobs WHERE state='deleting' ORDER BY updated_at LIMIT 50").fetchall()
        db.execute("DELETE FROM tool_cancelled_ids WHERE cancelled_at<now()-interval '7 days'")
    for row in pending:
        try:_delete(row['id'])
        except Exception:
            LOG.exception('Tools cleanup failed for %s',row['id'])
            with connect() as db:
                db.execute("UPDATE tool_jobs SET state='delete_failed',error='Не удалось удалить временные файлы',updated_at=now() WHERE id=%s AND state='deleting'",(row['id'],))

def sweep_archives():
    # Reuse the same archive TTL, filename rules and nonblocking reader locks.
    with connect() as db:
        ids=[r['id'] for r in db.execute("SELECT id FROM tool_jobs WHERE state IN ('completed','completed_with_errors','queued','running')")]
    return sum(archive_cache.sweep_folder(storage.archive_folder(job_id),tools=True) for job_id in ids)
