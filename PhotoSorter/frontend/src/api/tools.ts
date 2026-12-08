import {api,post,del,patch} from './client'
export type ToolProfile={target:string;quality?:number;size?:[number,number];force?:boolean;codec?:string;audio?:string;fps?:number}
export type ToolManifest={id:string;filename:string;kind:'image'|'video';size:number}
export type ToolFile=ToolManifest&{received:number;finalized:boolean;output_name:string;source_format?:string|null;output_size:number|null;error:string|null;action:string|null}
export type ToolJob={id:string;owner_id:number|null;owner_name?:string;profile:{photo:ToolProfile;video:ToolProfile};state:string;created_at:string;finished_at:string|null;expires_at:string|null;files_count:number;finalized_count:number;input_bytes:number;received_bytes:number;waiting_queue:boolean;output_bytes:number;failed_count:number;completed_count:number;media_progress_percent?:number;media_current_file?:string;media_eta_seconds?:number;queue_position?:number;error:string|null;files?:ToolFile[]}
export type ToolProfiles={photo:string[];video:Record<string,[string[],string[]]>}
export const toolPath=(id:string)=>'/tools/conversion/'+id
export const toolsApi={
 profiles:()=>api<ToolProfiles>('/tools/profiles'),
 list:(offset=0)=>api<{jobs:ToolJob[]}>('/tools/conversion?limit=50&offset='+offset),
 detail:(id:string)=>api<ToolJob>(toolPath(id)),
 create:(id:string,photo:ToolProfile,video:ToolProfile,files:ToolManifest[],signal:AbortSignal)=>api<ToolJob>('/tools/conversion',{method:'POST',body:JSON.stringify({id,photo,video,files}),signal}),
 remove:(id:string)=>del<{ok:boolean}>(toolPath(id)),
 retry:(id:string)=>post<{ok:boolean}>(toolPath(id)+'/retry',{}),
 retention:()=>api<{hours:number}>('/tools/retention'),
 saveRetention:(hours:number)=>patch<{hours:number}>('/tools/retention',{hours})
}
