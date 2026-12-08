"""Typed temporary paths, leases, durable receipt budgets and registry handoff."""
from contextlib import contextmanager
import fcntl
import os
from app import config
from app.storage.categories import Category
from app.storage.paths import managed_path, managed_prefix
from app.storage.filesystem import directory_fd, safe_remove_tree, safe_unlink, file_stat
from ..storage import admission, registry
from ..storage.reservations import sync_paths
from . import archive_cache, disk_guard

ROOT = config.APP_STORAGE_ROOT

def folder(job_id):
    return managed_prefix(Category.TOOL_ORIGINAL,session_uuid=job_id).parent

def paths(job_id,row):
    keys=dict(session_uuid=job_id,upload_uuid=row['id'])
    return (managed_path(Category.TOOL_ORIGINAL,**keys,ext=row['source_ext']),
            managed_path(Category.TOOL_FRAGMENT,**keys,ext=row['target_ext']),
            managed_path(Category.TOOL_OUTPUT,**keys,ext=row['target_ext']))

def archive_folder(job_id):
    return managed_prefix(Category.TOOL_ARCHIVE,session_uuid=job_id)

def pin(job_id):
    return archive_cache.pin(folder(job_id))

def relative(path):
    return path.relative_to(ROOT)

def sync(db,*paths):
    admission.lock(db)
    sync_paths(db,[registry.key_for(p) for p in paths])

def unlink(path):
    safe_unlink(ROOT,relative(path),missing_ok=True)

def size(path):
    return file_stat(ROOT,relative(path))['logical']

def physical_check(db,additional=0):
    total,free=disk_guard.stat(ROOT)
    if free-additional < disk_guard.reserve(total,configured=admission.policy(db)['disk_reserve_bytes']):
        from fastapi import HTTPException
        raise HTTPException(507,'Недостаточно физического места: сохранён системный резерв')

@contextmanager
def exclusive(job_id):
    # Caller locks the authoritative job row before acquiring this lease.
    path=folder(job_id)
    from contextlib import ExitStack
    with ExitStack() as stack:
        try:fd=stack.enter_context(directory_fd(ROOT,relative(path)))
        except FileNotFoundError:
            yield True
            return
        try:fcntl.flock(fd,fcntl.LOCK_EX|fcntl.LOCK_NB)
        except BlockingIOError:
            yield False
            return
        yield True

def remove_tree(db,job_id):
    path=folder(job_id)
    safe_remove_tree(ROOT,relative(path),missing_ok=True)
    sync_paths(db,[],registry.key_for(path))
