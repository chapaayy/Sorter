"""Owner-scoped tool API. No FO or reference access is granted."""
from __future__ import annotations
import uuid
from typing import Literal
from fastapi import APIRouter,HTTPException,Request
from pydantic import BaseModel
from starlette.concurrency import run_in_threadpool
from ...database import connect
from ...security.access_policy import current_user,is_owner
from ...services import tools_conversion as service
from ...media.tool_conversion import VIDEO_TARGETS,PHOTO_TARGETS

router=APIRouter(prefix='/api/tools',tags=['tools'])

class ManifestFile(BaseModel):
    id:uuid.UUID
    filename:str
    kind:Literal['image','video']
    size:int

class CreateJob(BaseModel):
    id:uuid.UUID
    photo:dict
    video:dict
    files:list[ManifestFile]

class Retention(BaseModel):
    hours:int

@router.get('/profiles')
def profiles():
    return {'photo':list(PHOTO_TARGETS),'video':VIDEO_TARGETS}

@router.get('/retention')
def retention(request:Request):
    if not is_owner(current_user(request)):
        raise HTTPException(403,'Недостаточно прав')
    with connect() as db:
        return {'hours':db.execute('SELECT retention_hours FROM tool_settings WHERE id=1').fetchone()['retention_hours']}

@router.patch('/retention')
def set_retention(body:Retention,request:Request):
    if not is_owner(current_user(request)):
        raise HTTPException(403,'Недостаточно прав')
    if not 1<=body.hours<=720:
        raise HTTPException(422,'От 1 до 720 часов')
    with connect() as db:
        db.execute('UPDATE tool_settings SET retention_hours=%s WHERE id=1',(body.hours,))
    return {'hours':body.hours}

@router.get('/conversion')
def listing(request:Request,limit:int=50,offset:int=0):
    if not 1<=limit<=100 or offset<0:
        raise HTTPException(422,'Недопустимая страница')
    user=current_user(request)
    with connect() as db:
        rows=db.execute("""SELECT * FROM tool_jobs WHERE state<>'deleted' AND (%s OR owner_id=%s)
            ORDER BY created_at DESC LIMIT %s OFFSET %s""",(is_owner(user),user['id'],limit,offset)).fetchall()
        return {'jobs':[service.public_job(db,row) for row in rows]}

@router.post('/conversion')
def create(body:CreateJob,request:Request):
    return service.create_job(current_user(request),body.id,{'photo':body.photo,'video':body.video},[f.model_dump() for f in body.files])

@router.get('/conversion/{job_id}')
def detail(job_id:uuid.UUID,request:Request):
    with connect() as db:
        return service.public_job(db,service.get_job(db,job_id,current_user(request)),True)

@router.get('/conversion/{job_id}/uploads/{file_id}')
def status(job_id:uuid.UUID,file_id:uuid.UUID,request:Request,checksum:bool=False):
    return service.upload_status(job_id,file_id,current_user(request),checksum)

@router.patch('/conversion/{job_id}/uploads/{file_id}')
async def append(job_id:uuid.UUID,file_id:uuid.UUID,request:Request):
    try:
        start=int(request.headers['upload-offset'])
    except (ValueError,KeyError):
        raise HTTPException(422,'Не указано смещение загрузки')
    user=current_user(request)
    def authorize_upload():
        with connect() as db:
            job=service.get_job(db,job_id,user)
            row=service.file_row(db,job_id,file_id)
            if job['state']!='uploading' or row['finalized']:
                raise HTTPException(409,'Загрузка завершена или отменена')
        return service.pin_existing(service.directory(job_id))
    pin=await run_in_threadpool(authorize_upload)
    try:
        chunk=bytearray()
        async for part in request.stream():
            if len(chunk)+len(part)>service.CHUNK:
                raise HTTPException(413,'Слишком большой блок')
            chunk.extend(part)
        return await run_in_threadpool(service.append,job_id,file_id,user,start,chunk)
    finally:
        pin.close()

@router.post('/conversion/{job_id}/uploads/{file_id}/finish')
def finish(job_id:uuid.UUID,file_id:uuid.UUID,request:Request):
    return service.finish_upload(job_id,file_id,current_user(request))

@router.post('/conversion/{job_id}/retry',status_code=202)
def retry(job_id:uuid.UUID,request:Request):
    service.retry(job_id,current_user(request))
    return {'ok':True}

@router.delete('/conversion/{job_id}',status_code=202)
def delete(job_id:uuid.UUID,request:Request):
    service.request_delete(job_id,current_user(request))
    return {'ok':True}

@router.get('/conversion/{job_id}/download')
@router.head('/conversion/{job_id}/download')
def download(job_id:uuid.UUID,request:Request):
    return service.download(job_id,current_user(request))

@router.get('/conversion/{job_id}/files/{file_id}')
@router.head('/conversion/{job_id}/files/{file_id}')
def file(job_id:uuid.UUID,file_id:uuid.UUID,request:Request):
    return service.download(job_id,current_user(request),file_id)
