import {toolsApi} from '../api/tools'
import {ApiError} from '../api/client'
import {withUploadRetry} from './uploadRetry'
import {runUploadQueue} from './uploadQueue'
import {UPLOAD_CHUNK_BYTES} from './upload'
import type {ToolUpload,ToolReceipt} from '../types/tools'
import type {UploadContext,UploadResult} from '../types/uploadQueue'
import {errorText} from './format'

function checkReceipt(status:ToolReceipt,file:File){
  if(status.size!==file.size||!Number.isSafeInteger(status.offset)||status.offset<0||status.offset>file.size)
    throw new Error('Файл или смещение не соответствует манифесту')
}
async function checkPrefix(status:ToolReceipt,file:File,signal:AbortSignal,cache:Map<number,string>){
  if(status.finalized)return
  if(!status.offset)return
  if(!crypto.subtle||status.chunk_hashes.length!==Math.ceil(status.offset/UPLOAD_CHUNK_BYTES))
    throw new Error('Не удалось проверить исходный файл; нужен HTTPS и полный журнал частей')
  let offset=0
  for(const expected of status.chunk_hashes){
    if(signal.aborted)throw new DOMException('Загрузка остановлена','AbortError')
    const end=Math.min(offset+UPLOAD_CHUNK_BYTES,status.offset)
    let hex=cache.get(offset)
    if(!hex){
      const data=await file.slice(offset,end).arrayBuffer()
      const digest=await crypto.subtle.digest('SHA-256',data)
      hex=Array.from(new Uint8Array(digest),n=>n.toString(16).padStart(2,'0')).join('')
      cache.set(offset,hex)
    }
    if(hex!==expected)throw new Error('Выбран другой исходный файл: '+file.name)
    offset=end
  }
  if(offset!==status.offset)throw new Error('Неполный журнал частей')
}
export function createToolTransfer(source:ToolUpload){
  return async ({signal,parallel,report,setBatch}:UploadContext):Promise<UploadResult>=>{
    const {entries,jobId}=source
    setBatch(jobId,source.name)
    const request=<T,>(fn:()=>Promise<T>)=>withUploadRetry(fn,signal)
    const job=await request(()=>source.resume?toolsApi.detail(jobId,signal):toolsApi.create(source,signal))
    const index=new Map(job.files.map(f=>[f.id,f]))
    const totalBytes=entries.reduce((sum,e)=>sum+e.file.size,0)
    const amounts=entries.map(()=>0),done=new Set<number>(),active=new Set<number>()
    const waiting=new Set<number>()
    const publish=()=>report({phase:waiting.size?'Ожидание соединения':'Передача файлов',totalBytes,totalFiles:entries.length,
      sentBytes:amounts.reduce((sum,n)=>sum+n,0),completed:done.size,
      activeFiles:[...active].map(i=>({id:i,name:entries[i]!.file.name,total:entries[i]!.file.size,received:amounts[i]!}))})
    publish()
    const failures=await runUploadQueue(entries.length,parallel,signal,async i=>{
      const entry=entries[i]!,file=entry.file,record=index.get(entry.id)
      if(!record||record.name!==file.name||record.declared_size!==file.size)throw new Error('Файл не соответствует манифесту: '+file.name)
      active.add(i);publish()
      try{
        const send=<T,>(fn:()=>Promise<T>)=>withUploadRetry(fn,signal,state=>{
          if(state.state==='waiting')waiting.add(i);else waiting.delete(i)
          publish()
        })
        const hashes=new Map<number,string>()
        // The manifest is already the authoritative receipt for a new file.
        // Query status on resume/conflict, not before every fresh upload.
        let status:ToolReceipt=record.state==='uploading'&&record.received===0
          ?{size:record.declared_size,offset:0,finalized:false,chunk_hashes:[]}
          :await send(()=>toolsApi.receipt(jobId,entry.id,signal))
        checkReceipt(status,file)
        await checkPrefix(status,file,signal,hashes)
        let offset=status.offset,repairs=0
        amounts[i]=status.finalized?file.size:offset;publish()
        const reconcile=async(error:unknown)=>{
          if(signal.aborted||!(error instanceof ApiError)||error.status!==409)throw error
          const next=await send(()=>toolsApi.receipt(jobId,entry.id,signal))
          checkReceipt(next,file)
          if(!next.finalized&&next.offset===offset)throw error
          if(next.offset<offset&&++repairs>3)throw new Error('Не удалось восстановить загрузку: '+file.name)
          await checkPrefix(next,file,signal,hashes)
          status=next;offset=next.offset
          amounts[i]=status.finalized?file.size:offset;publish()
        }
        while(!status.finalized){
          if(signal.aborted)throw new DOMException('Загрузка остановлена','AbortError')
          if(offset===file.size){
            try{await send(()=>toolsApi.finish(jobId,entry.id,signal));break}
            catch(e){await reconcile(e);continue}
          }
          const end=Math.min(offset+UPLOAD_CHUNK_BYTES,file.size)
          try{
            const next=await send(()=>toolsApi.append(jobId,entry.id,offset,file.slice(offset,end),signal))
            if(next.offset!==end)throw new Error('Некорректное смещение сервера')
            offset=next.offset;amounts[i]=offset;publish()
          }catch(e){await reconcile(e)}
        }
        done.add(i);amounts[i]=file.size
      }finally{active.delete(i);waiting.delete(i);publish()}
    },{haltAfterFailuresWithoutSuccess:Math.min(3,parallel)})
    if(failures.length)throw new Error('Не загружено файлов: '+failures.length+' · '+errorText(failures[0]!.error))
    const final=await request(()=>toolsApi.detail(jobId,signal))
    const remaining=final.files.filter(f=>f.state==='uploading').length
    return {message:remaining?'Выбранные файлы сохранены. Осталось загрузить: '+remaining:'Файлы сохранены. Задание поставлено в общую очередь.',
      action:{to:'/tools/conversion/'+jobId,label:'Открыть'}}
  }
}
