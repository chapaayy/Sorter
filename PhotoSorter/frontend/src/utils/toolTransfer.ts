import {api,ApiError} from '../api/client'
import {toolPath,toolsApi} from '../api/tools'
import type {ToolManifest,ToolProfile,ToolJob} from '../api/tools'
import type {UploadContext,UploadResult} from '../types/uploadQueue'
import {UPLOAD_CHUNK_BYTES} from './upload'
import {withUploadRetry} from './uploadRetry'
import {runUploadQueue} from './uploadQueue'
export type ToolTransferSource={kind:'tools';jobId:string;photo:ToolProfile;video:ToolProfile;manifest:ToolManifest[];selected:{id:string;file:File}[];resume?:boolean}
type Status={size:number;offset:number;finalized:boolean;prefix_chunks?:string[]}
async function verify(file:File,status:Status){
 if(status.finalized||!status.offset)return
 if(!status.prefix_chunks||status.prefix_chunks.length!==Math.ceil(status.offset/UPLOAD_CHUNK_BYTES))throw new Error('Не удалось проверить исходный файл')
 for(let i=0;i<status.prefix_chunks.length;i++){
   const blob=file.slice(i*UPLOAD_CHUNK_BYTES,Math.min(status.offset,(i+1)*UPLOAD_CHUNK_BYTES))
   const hash=await crypto.subtle.digest('SHA-256',await blob.arrayBuffer())
   if(Array.from(new Uint8Array(hash),b=>b.toString(16).padStart(2,'0')).join('')!==status.prefix_chunks[i])throw new Error('Выберите исходный файл: '+file.name)
 }
}
export async function transferTools(source:ToolTransferSource,context:UploadContext):Promise<UploadResult>{
 const {signal,parallel,report,setBatch}=context,path=toolPath(source.jobId)
 const request=<T>(fn:()=>Promise<T>)=>withUploadRetry(fn,signal)
 setBatch(source.jobId,'Перекодирование файлов')
 const job=source.resume?await request(()=>api<ToolJob>(path,{signal})):await request(()=>toolsApi.create(source.jobId,source.photo,source.video,source.manifest,signal))
 const result={message:'Файлы приняты в обработку',action:{to:path,label:'Открыть'}}
 if(job.state!=='uploading'){
  if(['queued','running','completed','completed_with_errors'].includes(job.state))return result
  throw new Error('Задание недоступно для загрузки')
 }
 const offsets=new Map<string,number>(),finished=new Set<string>()
 const totalBytes=source.manifest.reduce((n,f)=>n+f.size,0)
 for(const f of job.files||[]){offsets.set(f.id,f.received);if(f.finalized)finished.add(f.id)}
 const update=()=>report({phase:'Передача файлов',totalBytes,totalFiles:source.manifest.length,sentBytes:[...offsets.values()].reduce((a,b)=>a+b,0),completed:finished.size})
 update()
 const failures=await runUploadQueue(source.selected.length,parallel,signal,async i=>{
  const {id,file}=source.selected[i]
  if(finished.has(id))return
  const url=path+'/uploads/'+id
  const status=await request(()=>api<Status>(url+'?checksum=true',{signal}))
  if(status.size!==file.size||status.offset<0||status.offset>file.size)throw new Error('Размер файла отличается')
  await verify(file,status)
  let offset=status.offset
  offsets.set(id,offset);update()
  if(!status.finalized){
   while(offset<file.size){
    const part=file.slice(offset,Math.min(file.size,offset+UPLOAD_CHUNK_BYTES))
    try{
     const next=await request(()=>api<{offset:number}>(url,{method:'PATCH',body:part,headers:{'upload-offset':String(offset),'Content-Type':'application/octet-stream'},signal}))
     if(next.offset<=offset||next.offset>file.size)throw new Error('Некорректное смещение')
     offset=next.offset
    }catch(e){
     if(!(e instanceof ApiError)||e.status!==409||signal.aborted)throw e
     const next=await request(()=>api<Status>(url+'?checksum=true',{signal}))
     if(next.offset<=offset||next.offset>file.size)throw e
     await verify(file,next);offset=next.offset
    }
    offsets.set(id,offset);update()
   }
   await request(()=>api(url+'/finish',{method:'POST',signal}))
  }
  finished.add(id);offsets.set(id,file.size);update()
 },{haltAfterFailuresWithoutSuccess:3})
 if(failures.length)throw failures[0].error
 if(finished.size!==source.manifest.length)throw new Error('Не все файлы выбраны для передачи')
 return result
}
