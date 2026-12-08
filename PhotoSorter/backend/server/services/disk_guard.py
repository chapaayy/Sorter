"""Reserve filesystem space for PostgreSQL/WAL and running operations."""
from __future__ import annotations
import os
from pathlib import Path
from fastapi import HTTPException
from app.config import DATA_DIR

def stat(path:Path=DATA_DIR):
    fs=os.statvfs(path)
    total=fs.f_frsize*fs.f_blocks
    return total,fs.f_frsize*fs.f_bavail

def reserve(total_bytes):
    configured=os.environ.get("PHOTOSORTER_MIN_FREE_BYTES")
    if configured:return max(0,int(configured))
    return min(12*1024**3,max(256*1024**2,int(total_bytes*.06)))

def tool_output_allowance(size,kind):
    return max(2*size,16*1024**2 if kind=='image' else 64*1024**2)

def tool_commitments(db=None,exclude=None):
    from ..database import DB_URL,connect
    if db is None:
        if not DB_URL:return 0
        with connect() as connection:
            return tool_commitments(connection,exclude)
    return int(db.execute("""SELECT coalesce(sum((f.size-f.received)+greatest(f.size*2,
            CASE WHEN f.kind='image' THEN 16777216 ELSE 67108864 END)),0) AS n
            FROM tool_files f JOIN tool_jobs j ON j.id=f.job_id
            WHERE j.state IN ('uploading','queued','running') AND f.output_size IS NULL
            AND (%s::uuid IS NULL OR j.id<>%s::uuid)""",(exclude,exclude)).fetchone()['n'])

def check_admission(bytes_needed,*,include_tools=True):
    DATA_DIR.mkdir(parents=True,exist_ok=True)
    total,available=stat(DATA_DIR)
    if available-int(bytes_needed)-(tool_commitments() if include_tools else 0)<reserve(total):
        raise HTTPException(507,"Недостаточно места: сохранён резерв для базы и системы")
    return {"total":total,"available":available,"reserved":reserve(total)}
