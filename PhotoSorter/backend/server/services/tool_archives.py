"""On-demand ZIP and Range responses use the existing cache/builder/leases."""
import fcntl
import hashlib
import json
import os
import zipfile
from fastapi import HTTPException
from app.storage.filesystem import directory_fd
from ..database import connect
from ..api.file_response import LeasedFileResponse
from ..storage.paths import owned_file
from . import tool_jobs,tool_storage as storage,archives,archive_cache

class Pins:
    def __init__(self,*pins):self.pins=pins
    def close(self):
        for pin in reversed(self.pins):pin.close()

def _selection(user,job_id,file_id=None):
    with connect() as db:
        job=tool_jobs.access(db,user,job_id,lock=True)
        if job['state'] not in tool_jobs.FINAL or db.execute("SELECT %s<=now() AS due",(job['expires_at'],)).fetchone()['due']:
            raise HTTPException(409,'Готовые файлы недоступны')
        pin=storage.pin(job_id)
        try:
            rows=db.execute("SELECT * FROM tool_files WHERE job_id=%s AND state='completed' AND (%s::uuid IS NULL OR id=%s) ORDER BY ordinal",(job_id,file_id,file_id)).fetchall()
            if not rows:raise HTTPException(404,'Готовые файлы не найдены')
            selected=[]
            for row in rows:
                _,_,target=storage.paths(job_id,row)
                if storage.size(target)!=row['output_bytes']:raise HTTPException(409,'Готовый файл повреждён')
                selected.append((target,row['output_name']))
            return job,pin,selected
        except BaseException:pin.close();raise

def download(user,job_id,file_id=None):
    job,pin,selected=_selection(user,job_id,file_id)
    archive_pin=None
    try:
        if file_id is not None:
            target,title=selected[0]
            return LeasedFileResponse(target,archive_pin=pin,media_type='application/octet-stream',filename=title,headers={'Cache-Control':'private, no-store','X-Content-Type-Options':'nosniff'})
        folder=storage.archive_folder(job_id)
        archive_pin=archive_cache.pin(folder)
        digest=hashlib.sha256()
        total=0
        for path,name in selected:
            st=path.stat();total+=st.st_size
            digest.update(json.dumps([str(path),name,st.st_size,st.st_mtime_ns],ensure_ascii=False).encode())
        target=folder/(digest.hexdigest()+'.zip')
        lock=target.with_suffix('.lock')
        with os.fdopen(os.open(lock,os.O_CREAT|os.O_RDWR|os.O_NOFOLLOW,0o600),'a+b') as handle:
            fcntl.flock(handle.fileno(),fcntl.LOCK_EX)
            if not archive_cache.fresh(target) or not zipfile.is_zipfile(owned_file(target,folder)):
                needed=total+1024**2+sum(2*len(n.encode('utf8'))+512 for _,n in selected)
                with archive_cache.build_space(storage.ROOT,needed,kind='tool_archive',work=target.with_suffix('.reservation')) as lease:
                    archives._build(target,selected,total,None,None,storage.folder(job_id),lease=lease)
            # Lock inode also belongs to registry, even for cached ZIP hits.
            with connect() as db:storage.sync(db,target,lock)
        return LeasedFileResponse(target,archive_pin=Pins(pin,archive_pin),media_type='application/zip',filename=job['name']+'.zip',headers={'Cache-Control':'private, no-store','X-Content-Type-Options':'nosniff'})
    except BaseException as exc:
        if archive_pin:archive_pin.close()
        pin.close()
        import errno
        if isinstance(exc,OSError) and exc.errno==errno.ENOSPC:raise HTTPException(507,'Недостаточно места для временного ZIP') from exc
        raise
