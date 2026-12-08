export type ToolState='uploading'|'queued'|'running'|'completed'|'completed_with_errors'|'deleting'|'delete_failed'|'expired'
export type ToolFileState='uploading'|'ready'|'publishing'|'completed'|'failed'
export interface PhotoProfile {target:string;quality:number|null;size:[number,number]|null;force:boolean}
export interface VideoProfile {target:string;codec:string|null;audio:string|null;quality:number|null;size:[number,number]|null;fps:number|null;force:boolean}
export interface ToolCapabilities {photos:string[];videos:Record<string,{video:string[];audio:string[]}>}
export interface ToolFile {
  id:string;ordinal:number;name:string;source_ext:string;output_name:string;target_ext:string
  media_kind:'photo'|'video';declared_size:number;received:number;output_bytes:number|null
  state:ToolFileState;action:'keep'|'converted'|'remux'|null;error:string|null
}
export interface ToolJob {
  id:string;owner_id:string|number;owner_name?:string;name:string
  photo_profile:PhotoProfile;video_profile:VideoProfile;state:ToolState
  created_at:string;updated_at:string;finished_at:string|null;expires_at:string|null
  current_file:string|null;progress:number;eta_seconds:number|null;error:string|null;queue_position:number|null
  total_count?:number;completed_count?:number;failed_count?:number;output_bytes?:number;received_bytes?:number;declared_bytes?:number
}
export interface ToolDetail extends ToolJob {files:ToolFile[]}
export interface ToolEntry {id:string;file:File}
export interface ToolUpload {
  kind:'tools';jobId:string;name:string;entries:ToolEntry[];photo:PhotoProfile;video:VideoProfile;resume?:boolean
}
export interface ToolReceipt {size:number;offset:number;finalized:boolean;prefix_bytes:number;prefix_sha256:string|null}
export const TOOL_STATES:Record<ToolState,string>={
  uploading:'Загрузка',queued:'В очереди',running:'Перекодируется',completed:'Готово',
  completed_with_errors:'Готово с ошибками',deleting:'Удаляется',delete_failed:'Ошибка удаления',expired:'Срок хранения истёк'
}
export const TOOL_FILE_STATES:Record<ToolFileState,string>={
  uploading:'Загрузка',ready:'Ожидает обработки',publishing:'Публикация результата',completed:'Готово',failed:'Ошибка'
}
export const TOOL_PHOTO_EXT=/\.(jpe?g|png|webp|bmp|tiff?|gif|heic|heif|avif|ico|jp2|ppm|tga|pcx)$/i
export const TOOL_VIDEO_EXT=/\.(mp4|m4v|mov|qt|avi|mkv|webm|mpg|mpeg|mts|m2ts|ts|3gp|3g2|wmv|asf|flv|ogv|mxf|rm|dv)$/i
export function toolKind(file:File){return TOOL_PHOTO_EXT.test(file.name)?'photo':TOOL_VIDEO_EXT.test(file.name)?'video':null}
export function finalTool(state:ToolState){return state==='completed'||state==='completed_with_errors'}
export function activeTool(state:ToolState){return state==='uploading'||state==='queued'||state==='running'}
export function toolExpired(job:ToolJob){return job.state==='expired'||!!job.expires_at&&Date.parse(job.expires_at)<=Date.now()}
export const photoDefault=():PhotoProfile=>({target:'jpg',quality:null,size:null,force:false})
export const videoDefault=():VideoProfile=>({target:'mp4',codec:null,audio:null,quality:null,size:null,fps:null,force:false})
