<script setup lang="ts">
import {computed,onMounted,ref,watch} from 'vue'
import {useRoute,useRouter} from 'vue-router'
import {toolsApi} from '../../api/tools'
import {ApiError} from '../../api/client'
import {usePolling} from '../../composables/usePolling'
import {useUploadCenterStore} from '../../stores/uploadCenter'
import {useSessionStore} from '../../stores/session'
import {useNoticeStore} from '../../stores/notice'
import {bytes,date,errorText} from '../../utils/format'
import {approxDuration} from '../../utils/queueEstimates'
import {TOOL_STATES,TOOL_FILE_STATES,finalTool,activeTool,toolExpired} from '../../types/tools'
import type {ToolDetail,ToolFile,ToolEntry} from '../../types/tools'
import PageHeader from '../../components/ui/PageHeader.vue'
import UiButton from '../../components/ui/UiButton.vue'
import LoadingSkeleton from '../../components/ui/LoadingSkeleton.vue'
import ConfirmDialog from '../../components/ui/ConfirmDialog.vue'
const route=useRoute(),router=useRouter(),upload=useUploadCenterStore(),session=useSessionStore(),notice=useNoticeStore()
const job=ref<ToolDetail|null>(null),loading=ref(true),busy=ref(false),error=ref(''),confirm=ref(false),resuming=ref(false)
const choices=ref<Record<string,File>>({})
const id=computed(()=>String(route.params.jobId||''))
const own=computed(()=>!!job.value&&String(job.value.owner_id)===String(session.user?.id))
const expired=computed(()=>!!job.value&&toolExpired(job.value))
const available=computed(()=>!!job.value&&finalTool(job.value.state)&&!expired.value)
const pending=computed(()=>job.value?.files.filter(f=>f.state==='uploading')||[])
const completed=computed(()=>job.value?.files.filter(f=>f.state==='completed')||[])
const failed=computed(()=>job.value?.files.filter(f=>f.state!=='completed'&&f.state!=='uploading')||[])
const totalBytes=computed(()=>job.value?.files.reduce((n,f)=>n+f.declared_size,0)||0)
const receivedBytes=computed(()=>job.value?.files.reduce((n,f)=>n+f.received,0)||0)
const outputBytes=computed(()=>completed.value.reduce((n,f)=>n+(f.output_bytes||0),0))
const progress=computed(()=>job.value?.state==='uploading'&&totalBytes.value?100*receivedBytes.value/totalBytes.value:job.value?.progress||0)
const scheduled=computed(()=>upload.isBatchScheduled(id.value))
const clock=ref(Date.now())
const remaining=computed(()=>job.value?.expires_at?Math.max(0,(Date.parse(job.value.expires_at)-clock.value)/1000):null)
let refreshing=false
async function refresh(){
  if(refreshing)return
  refreshing=true
  const requested=id.value
  try{const next=await toolsApi.detail(requested);if(requested===id.value){job.value=next;clock.value=Date.now()}}
  catch(e){
    if(requested!==id.value)return
    if(e instanceof ApiError&&e.status===404&&job.value?.state==='deleting'){
      notice.add('Задание и временные файлы удалены.','ok');await router.replace('/tools/conversion')
    }else if(e instanceof ApiError&&e.status===404&&job.value){await router.replace('/tools/conversion')}
    else error.value=errorText(e)
  }finally{loading.value=false;refreshing=false}
}
onMounted(()=>void refresh())
watch(id,()=>{job.value=null;choices.value={};loading.value=true;void refresh()})
usePolling(refresh,()=>job.value&&activeTool(job.value.state)||job.value?.state==='deleting'?1000:5000)
function pick(item:ToolFile,event:Event){
  const target=event.target as HTMLInputElement
  const file=target.files?.[0]
  if(!file)return
  if(file.name!==item.name||file.size!==item.declared_size){error.value='Выберите оригинал с тем же именем и размером: '+item.name;target.value='';return}
  choices.value={...choices.value,[item.id]:file};error.value=''
}
function pickMany(event:Event){
  const target=event.target as HTMLInputElement,files=Array.from(target.files||[])
  const next={...choices.value};const used=new Set<string>()
  for(const file of files){
    const candidates=pending.value.filter(item=>item.name===file.name&&item.declared_size===file.size)
    if(candidates.length===1&&!used.has(candidates[0]!.id)){next[candidates[0]!.id]=file;used.add(candidates[0]!.id)}
    else if(candidates.length>1)error.value='Есть одинаковые имена и размеры. Выберите такие оригиналы отдельно по строкам.'
  }
  choices.value=next;target.value=''
}
function resume(){
  if(!job.value||scheduled.value||!own.value)return
  const entries:ToolEntry[]=pending.value.flatMap(f=>choices.value[f.id]?[{id:f.id,file:choices.value[f.id]!}]:[])
  if(!entries.length)return
  upload.enqueue({kind:'tools',jobId:job.value.id,name:job.value.name,entries,photo:job.value.photo_profile,video:job.value.video_profile,resume:true})
  choices.value={};resuming.value=false
}
async function retry(){
  if(!job.value||busy.value)return
  busy.value=true;error.value=''
  try{await toolsApi.retry(job.value.id);await refresh()}catch(e){error.value=errorText(e)}finally{busy.value=false}
}
async function remove(){
  if(!job.value||busy.value)return
  busy.value=true;error.value=''
  try{
    const transfer=upload.rows.find(r=>r.kind==='tools'&&r.batchId===id.value)
    if(transfer)await upload.cancel(transfer.id)
    else await toolsApi.remove(id.value)
    job.value={...job.value,state:'deleting'}
    confirm.value=false;await refresh()
  }catch(e){error.value=errorText(e)}finally{busy.value=false}
}
</script>
<template>
  <PageHeader eyebrow="ИНСТРУМЕНТЫ" :title="job?.name||'Задание перекодирования'">
    <template #actions><RouterLink class="btn" to="/tools/conversion">К заданиям</RouterLink><UiButton @click="refresh">Обновить</UiButton></template>
  </PageHeader>
  <div class="stack">
    <p v-if="error" class="alert error" role="alert">{{error}}</p>
    <LoadingSkeleton v-if="loading&&!job" variant="lines" label="Загружаем задание"/>
    <template v-if="job">
      <section class="panel stack" :class="{'deletion-panel':job.state==='deleting'||job.state==='delete_failed'}">
        <div class="row between wrap"><h2>{{expired&&job.state!=='deleting'?'Срок хранения истёк':TOOL_STATES[job.state]}}</h2><span class="meta">{{date(job.created_at)}} · {{job.files.length}} файлов</span></div>
        <p v-if="job.error" class="alert error" role="alert">{{job.error}}</p>
        <p v-if="job.state==='queued'" class="meta">Позиция в общей очереди: {{job.queue_position??'уточняется'}}</p>
        <p v-if="job.current_file" class="meta">Текущий файл: {{job.current_file}}</p>
        <p v-if="job.state==='deleting'" role="status">Останавливаем операции и удаляем временные файлы. Задание исчезнет после подтверждённой сервером очистки.</p>
        <template v-if="activeTool(job.state)">
          <div class="row between meta"><span>{{job.state==='uploading'?bytes(receivedBytes)+' / '+bytes(totalBytes):completed.length+' из '+job.files.length+' готово'}}</span><strong>{{Math.floor(progress)}}%</strong></div>
          <div class="progress-track" role="progressbar" :aria-valuenow="Math.floor(progress)" aria-valuemin="0" aria-valuemax="100"><span class="progress-fill" :style="{width:progress+'%'}"/></div>
          <p v-if="job.state==='running'" class="meta">{{job.eta_seconds==null?'Время уточняется':'Осталось '+approxDuration(job.eta_seconds)}}</p>
        </template>
        <div class="grid2">
          <div><span class="meta">Исходный размер</span><h3>{{bytes(totalBytes)}}</h3></div>
          <div><span class="meta">Готовые результаты</span><h3>{{bytes(outputBytes)}}</h3></div>
        </div>
        <div v-if="job.expires_at&&!expired" class="meta">Хранение до {{date(job.expires_at)}} · осталось {{approxDuration(remaining)}}</div>
        <div class="row wrap">
          <a v-if="available&&completed.length" class="btn primary" :href="toolsApi.download(job.id)">Скачать всё ZIP</a>
          <UiButton v-if="available&&job.state==='completed_with_errors'&&own&&(failed.length||job.error)" :loading="busy" @click="retry">{{failed.length?'Повторить неудачные файлы':'Повторить восстановление'}}</UiButton>
          <UiButton v-if="job.state==='uploading'&&own&&pending.length&&!scheduled" @click="resuming=!resuming">Докачать файлы</UiButton>
          <UiButton v-if="scheduled" @click="upload.showQueue()">Центр загрузок</UiButton>
          <UiButton v-if="job.state!=='deleting'" kind="danger" :disabled="busy" @click="confirm=true">{{activeTool(job.state)?'Отменить':job.state==='delete_failed'?'Повторить удаление':'Удалить'}}</UiButton>
        </div>
      </section>
      <section v-if="resuming&&job.state==='uploading'&&own&&!scheduled" class="panel stack">
        <h3>Выберите исходные файлы повторно</h3>
        <p class="meta">Подтверждённое смещение будет проверено сервером. Файлы с одинаковым именем и размером выбирайте отдельно.</p>
        <input type="file" multiple @change="pickMany"/>
        <div v-for="item in pending" :key="item.id" class="tool-file stack-sm">
          <strong>{{item.ordinal+1}}. {{item.name}}</strong><span class="meta">{{bytes(item.received)}} / {{bytes(item.declared_size)}}</span>
          <input type="file" :aria-label="'Выбрать оригинал '+item.name" @change="pick(item,$event)"/>
          <span v-if="choices[item.id]" class="meta">Выбран: {{choices[item.id]?.name}}</span>
        </div>
        <UiButton kind="primary" :disabled="!Object.keys(choices).length" @click="resume">Продолжить загрузку</UiButton>
      </section>
      <section class="panel stack">
        <h3>Параметры</h3>
        <div v-if="job.files.some(f=>f.media_kind==='photo')" class="meta">Фото: {{job.photo_profile.target.toUpperCase()}} · {{job.photo_profile.size?.join(' × ')||'исходное разрешение'}} · {{job.photo_profile.quality??'высокое качество'}}{{job.photo_profile.force?' · принудительно':''}}</div>
        <div v-if="job.files.some(f=>f.media_kind==='video')" class="meta">Видео: {{job.video_profile.target.toUpperCase()}} · {{job.video_profile.codec||'авто'}} / {{job.video_profile.audio||'авто'}} · {{job.video_profile.size?.join(' × ')||'исходное разрешение'}} · {{job.video_profile.fps??'исходная частота'}}{{job.video_profile.force?' · принудительно':''}}</div>
      </section>
      <section class="panel stack">
        <div class="row between wrap"><h3>Файлы</h3><span class="meta">{{completed.length}} готово<template v-if="finalTool(job.state)&&failed.length"> · ошибок {{failed.length}}</template></span></div>
        <div v-for="file in job.files" :key="file.id" class="tool-file">
          <div class="stack-sm">
            <strong>{{file.name}}</strong>
            <span class="meta">{{file.source_ext.toUpperCase()}} → {{file.target_ext.toUpperCase()}} · {{bytes(file.declared_size)}}<template v-if="file.output_bytes!==null"> → {{bytes(file.output_bytes)}}</template></span>
            <span class="meta">{{file.output_name}} · {{TOOL_FILE_STATES[file.state]}}<template v-if="file.action==='keep'"> · без перекодирования</template><template v-else-if="file.action==='remux'"> · без повторного сжатия</template></span>
            <span v-if="file.error" class="alert error">{{file.error}}</span>
          </div>
          <a v-if="available&&file.state==='completed'" class="btn small" :href="toolsApi.download(job.id,file.id)">Скачать</a>
        </div>
      </section>
    </template>
  </div>
  <ConfirmDialog v-if="confirm&&job" danger :busy="busy" :title="activeTool(job.state)?'Отменить задание?':'Удалить задание?'"
    message="Все загруженные и перекодированные файлы будут удалены. Восстановить их будет невозможно."
    :confirm-label="activeTool(job.state)?'Отменить задание':'Удалить'" @cancel="confirm=false" @confirm="remove"/>
</template>
<style scoped>
.tool-file{display:flex;align-items:center;justify-content:space-between;gap:12px;border-bottom:1px solid var(--border-subtle);padding:10px 0;overflow-wrap:anywhere;min-width:0}
.tool-file>.stack-sm{min-width:0}.deletion-panel{border-color:#b94a48}.tool-file a{flex-shrink:0}
@media(max-width:600px){.tool-file{align-items:flex-start;flex-wrap:wrap}}
</style>
