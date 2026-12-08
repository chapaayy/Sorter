import {api,patch,del,query} from './client'
import type {ToolCapabilities,ToolDetail,ToolJob,ToolReceipt,ToolUpload} from '../types/tools'
const root='/tools/jobs'
const file=(job:string,id:string)=>root+'/'+job+'/files/'+id
export const toolsApi={
  capabilities:()=>api<ToolCapabilities>('/tools/capabilities'),
  list:(limit=50,offset=0)=>api<{jobs:ToolJob[];total:number}>(root+query({limit,offset})),
  detail:(job:string,signal?:AbortSignal)=>api<ToolDetail>(root+'/'+job,{signal}),
  create:(source:ToolUpload,signal:AbortSignal)=>api<ToolDetail>(root,{method:'POST',signal,body:JSON.stringify({
    id:source.jobId,name:source.name,photo:source.photo,video:source.video,
    files:source.entries.map(e=>({id:e.id,name:e.file.name,size:e.file.size}))
  })}),
  receipt:(job:string,id:string,signal:AbortSignal)=>api<ToolReceipt>(file(job,id),{signal}),
  append:(job:string,id:string,offset:number,chunk:Blob,signal:AbortSignal)=>api<{offset:number}>(file(job,id),{
    method:'PATCH',signal,body:chunk,headers:{'upload-offset':String(offset),'Content-Type':'application/octet-stream'}
  }),
  finish:(job:string,id:string,signal:AbortSignal)=>api<{finalized:boolean}>(file(job,id)+'/finish',{method:'POST',signal}),
  retry:(job:string)=>api<{state:string}>(root+'/'+job+'/retry',{method:'POST'}),
  remove:(job:string)=>del<{state:string}>(root+'/'+job),
  download:(job:string,id?:string)=>'/api'+(id?file(job,id):root+'/'+job)+'/download',
  settings:()=>api<{retention_hours:number}>('/tools/settings'),
  saveSettings:(retention_hours:number)=>patch<{retention_hours:number}>('/tools/settings',{retention_hours})
}
