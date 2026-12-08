"""Authenticated conversion API. All object operations recheck ownership."""
import uuid
from fastapi import APIRouter,HTTPException,Request,Query
from pydantic import BaseModel,Field
from starlette.concurrency import run_in_threadpool
from ...database import connect
from ...security.access_policy import current_user
from ...services import tool_jobs,tool_archives
from ...media.tool_conversion import conversion_capabilities

router=APIRouter(prefix='/api/tools',tags=['tools'])

class Item(BaseModel):
    id:uuid.UUID
    name:str
    size:int=Field(gt=0,strict=True)

class Create(BaseModel):
    id:uuid.UUID
    name:str='Перекодирование'
    files:list[Item]=Field(min_length=1,max_length=1000)
    photo:dict=Field(default_factory=dict)
    video:dict=Field(default_factory=dict)

class Settings(BaseModel):
    retention_hours:int=Field(ge=1,le=168,strict=True)

def user(request):
    actor=current_user(request)
    if not actor:raise HTTPException(401,'Необходим вход')
    return actor

@router.get('/capabilities')
def capabilities(request:Request):
    user(request)
    return conversion_capabilities()

@router.get('/settings')
def settings(request:Request):
    from ...security.route_permissions import require
    require(user(request),'storage.limits')
    return tool_jobs.settings()

@router.patch('/settings')
def save_settings(body:Settings,request:Request):
    from ...security.route_permissions import require
    require(user(request),'storage.configure')
    return tool_jobs.save_settings(body.retention_hours)

@router.get('/jobs')
def listing(request:Request,limit:int=Query(50,ge=1,le=100),offset:int=Query(0,ge=0)):
    return tool_jobs.listing(user(request),limit,offset)

@router.post('/jobs')
def create(body:Create,request:Request):
    return tool_jobs.create(user(request),body.id,body.name,[item.model_dump() for item in body.files],body.photo,body.video)

@router.get('/jobs/{job_id}')
def detail(job_id:uuid.UUID,request:Request):
    with connect() as db:return tool_jobs.detail(db,tool_jobs.access(db,user(request),job_id))

@router.get('/jobs/{job_id}/files/{file_id}')
def status(job_id:uuid.UUID,file_id:uuid.UUID,request:Request):
    return tool_jobs.transfer_status(user(request),job_id,file_id)

@router.patch('/jobs/{job_id}/files/{file_id}')
async def append(job_id:uuid.UUID,file_id:uuid.UUID,request:Request):
    actor=user(request)
    try:offset=int(request.headers['upload-offset'])
    except (KeyError,ValueError):raise HTTPException(422,'Некорректное смещение')
    if offset<0:raise HTTPException(422,'Некорректное смещение')
    data=bytearray()
    async for chunk in request.stream():
        if len(data)+len(chunk)>tool_jobs.CHUNK:raise HTTPException(413,'Размер части превышает 16 МиБ')
        data.extend(chunk)
    return await run_in_threadpool(tool_jobs.append,actor,job_id,file_id,offset,data)

@router.post('/jobs/{job_id}/files/{file_id}/finish')
def finish(job_id:uuid.UUID,file_id:uuid.UUID,request:Request):
    return tool_jobs.finish_upload(user(request),job_id,file_id)

@router.post('/jobs/{job_id}/retry')
def retry(job_id:uuid.UUID,request:Request):
    return tool_jobs.retry(user(request),job_id)

@router.delete('/jobs/{job_id}')
def delete(job_id:uuid.UUID,request:Request):
    return tool_jobs.request_delete(user(request),job_id)

@router.api_route('/jobs/{job_id}/files/{file_id}/download',methods=['GET','HEAD'])
def download_file(job_id:uuid.UUID,file_id:uuid.UUID,request:Request):
    return tool_archives.download(user(request),job_id,file_id)

@router.api_route('/jobs/{job_id}/download',methods=['GET','HEAD'])
def download_all(job_id:uuid.UUID,request:Request):
    return tool_archives.download(user(request),job_id)
