<script setup lang="ts">
import {computed,onMounted,onUnmounted,ref,watch} from 'vue'
import {useRoute,useRouter} from 'vue-router'
import {ApiError} from '../../api/client'
import {toolsApi,toolPath} from '../../api/tools'
import type {ToolJob,ToolManifest,ToolProfile,ToolProfiles} from '../../api/tools'
import {useUploadCenterStore} from '../../stores/uploadCenter'
import {usePolling} from '../../composables/usePolling'
import {bytes,date,duration,errorText} from '../../utils/format'
import {newUploadId} from '../../utils/upload'
import PageHeader from '../../components/ui/PageHeader.vue'
import UiIcon from '../../components/ui/UiIcon.vue'
import UiSelect from '../../components/ui/UiSelect.vue'
import UiButton from '../../components/ui/UiButton.vue'
import CompactTaskCard from '../../components/ui/CompactTaskCard.vue'
import ConfirmDialog from '../../components/ui/ConfirmDialog.vue'
import EmptyState from '../../components/ui/EmptyState.vue'
import UploadDialog from '../../components/upload/UploadDialog.vue'
const route=useRoute(),router=useRouter(),upload=useUploadCenterStore()
const jobs=ref<ToolJob[]>([]),detail=ref<ToolJob|null>(null),profiles=ref<ToolProfiles|null>(null)
const error=ref(''),busy=ref(false),selected=ref<File[]>([]),form=ref(false),more=ref(false),pageOffset=ref(0),confirm=ref<string|null>(null)
const photo=ref<ToolProfile>({target:'jpg'}),video=ref<ToolProfile>({target:'mp4'})
const iw=ref(0),ih=ref(0),vw=ref(0),vh=ref(0)
const listPage=computed(()=>route.path==='/tools')
const detailId=computed(()=>String(route.params.jobId||''))
const isVideo=(file:File)=>/^video\//i.test(file.type)||/\.(mp4|m4v|mov|qt|avi|mkv|webm|mpg|mpeg|mpe|m2v|mts|m2ts|ts|3gp|3g2|wmv|asf|flv|f4v|ogv|vob|mxf|rmvb|dv)$/i.test(file.name)
const photos=computed(()=>selected.value.filter(f=>!isVideo(f)).length)
const videos=computed(()=>selected.value.length-photos.value)
const total=computed(()=>selected.value.reduce((n,f)=>n+f.size,0))
const options=(values:string[])=>values.map(value=>({value,label:value.toUpperCase()}))
const videoOptions=computed(()=>profiles.value?.video[video.value.target]||[[],[]])
const status:Record<string,string>={uploading:'Загрузка',queued:'В очереди',running:'Перекодирование',completed:'Завершено',completed_with_errors:'С ошибками',deleting:'Удаляется',delete_failed:'Ошибка удаления',expired:'Срок хранения истёк'}
function tone(j:ToolJob):'success'|'running'|'queued'|'deleting'|'danger'|'warning'|'neutral'{return j.state==='completed'?'success':j.state==='running'?'running':j.state==='queued'?'queued':j.state==='deleting'?'deleting':j.state==='delete_failed'?'danger':j.state==='completed_with_errors'?'warning':'neutral'}
function label(j:ToolJob){return j.waiting_queue?'Ожидает места в очереди':status[j.state]||j.state}
function progress(j:ToolJob){return j.state==='uploading'&&j.input_bytes>0?Math.min(100,Math.floor(100*j.received_bytes/j.input_bytes)):j.state==='queued'?0:j.media_progress_percent??null}
function readable(j:ToolJob){return ['completed','completed_with_errors'].includes(j.state)&&!!j.expires_at&&Date.parse(j.expires_at)>Date.now()}
function remaining(j:ToolJob){if(!j.expires_at)return '—';const m=Math.ceil((Date.parse(j.expires_at)-Date.now())/60000);return m<=0?'Истёк':Math.floor(m/60)+' ч '+m%60+' мин'}
async function refresh(){
 if(listPage.value)return
 try{
  if(detailId.value){const id=detailId.value;const data=await toolsApi.detail(id);if(detailId.value===id)detail.value=data}
  else {const data=await toolsApi.list(pageOffset.value);jobs.value=data.jobs;more.value=data.jobs.length===50}
  if(!form.value)error.value=''
 }catch(e){if(detailId.value&&e instanceof ApiError&&e.status===404){detail.value=null;await router.replace('/tools/conversion')}else error.value=errorText(e)}
}
async function changePage(delta:number){pageOffset.value=Math.max(0,pageOffset.value+delta);await refresh()}
function escape(e:KeyboardEvent){if(e.key==='Escape'&&!e.defaultPrevented&&form.value){e.preventDefault();close()}}
onMounted(async()=>{document.addEventListener('keydown',escape);try{profiles.value=await toolsApi.profiles()}catch(e){error.value=errorText(e)}await refresh()})
onUnmounted(()=>document.removeEventListener('keydown',escape))
watch(()=>route.path,()=>{detail.value=null;void refresh()})
usePolling(refresh,3000)
watch(()=>video.value.target,()=>{video.value.codec=undefined;video.value.audio=undefined})
function choose(files:File[]){if(files.length){selected.value=files;form.value=true;error.value=''}}
function inputFiles(e:Event){const input=e.target as HTMLInputElement;choose(Array.from(input.files||[]));input.value=''}
function drop(e:DragEvent){choose(Array.from(e.dataTransfer?.files||[]))}
function close(){form.value=false;selected.value=[]}
function start(){
 if(!profiles.value||!selected.value.length)return
 try{
  const p={...photo.value},v={...video.value}
  if(iw.value||ih.value){if(iw.value<2||ih.value<2)throw new Error('Укажите обе стороны изображения');p.size=[iw.value,ih.value]}
  if(vw.value||vh.value){if(vw.value<2||vh.value<2||vw.value%2||vh.value%2)throw new Error('Укажите чётные размеры видео');v.size=[vw.value,vh.value]}
  if(!['jpg','webp'].includes(p.target)||!p.quality)delete p.quality
  if(!v.quality)delete v.quality
  if(!v.fps)delete v.fps
  const manifest:ToolManifest[]=selected.value.map(file=>({id:newUploadId(),filename:file.name,kind:isVideo(file)?'video':'image',size:file.size}))
  upload.enqueue({kind:'tools',jobId:newUploadId(),photo:p,video:v,manifest,selected:selected.value.map((file,i)=>({id:manifest[i]!.id,file}))});close()
 }catch(e){error.value=errorText(e)}
}
function resume(e:Event){
 const input=e.target as HTMLInputElement,chosen=Array.from(input.files||[]);input.value=''
 const j=detail.value
 if(!j||!j.files)return
 if(upload.isBatchScheduled(j.id)){upload.showQueue();return}
 try{
  const matched=j.files.filter(f=>!f.finalized).map(f=>{
   const i=chosen.findIndex(file=>file.name===f.filename&&file.size===f.size)
   if(i<0)throw new Error('Не выбран исходный файл: '+f.filename)
   return {id:f.id,file:chosen.splice(i,1)[0]!}
  })
  upload.enqueue({kind:'tools',jobId:j.id,photo:j.profile.photo,video:j.profile.video,manifest:j.files,selected:matched,resume:true})
 }catch(e){error.value=errorText(e)}
}
async function remove(){
 const id=confirm.value;if(!id)return
 busy.value=true
 try{
  const queued=upload.rows.find(r=>r.kind==='tools'&&r.batchId===id)
  if(queued)await upload.cancel(queued.id);else await toolsApi.remove(id)
  confirm.value=null;await refresh()
 }catch(e){error.value=errorText(e)}finally{busy.value=false}
}
async function retry(){if(!detail.value)return;busy.value=true;try{await toolsApi.retry(detail.value.id);await refresh()}catch(e){error.value=errorText(e)}finally{busy.value=false}}
</script>
<template>
 <PageHeader eyebrow="ИНСТРУМЕНТЫ" :title="listPage?'Инструменты':'Перекодирование'">
  <template #actions><RouterLink v-if="!listPage" class="btn" :to="detailId?'/tools/conversion':'/tools'">Назад</RouterLink></template>
 </PageHeader>
 <div v-if="error" class="alert error" role="alert">{{error}}</div>
 <RouterLink v-if="listPage" to="/tools/conversion" class="panel stack" style="display:block;text-decoration:none">
  <UiIcon name="tools" :size="28"/><h2>Перекодирование</h2><p class="meta">Конвертация фотографий и видео в другие форматы.</p>
 </RouterLink>
 <div v-else-if="!detailId" class="stack">
  <section class="panel stack" @dragover.prevent @drop.prevent="drop">
   <h2>Выберите фотографии и видео</h2><p class="meta">Перетащите файлы сюда или выберите их с устройства.</p>
   <input type="file" multiple accept="image/*,video/*,.heic,.heif,.mkv,.avi,.tiff,.bmp,.webm,.mov,.mpg,.mpeg" @change="inputFiles"/>
  </section>
  <CompactTaskCard v-for="(j,i) in jobs" :key="j.id" :number="i+1" title="Перекодирование файлов" :status="label(j)" :tone="tone(j)" :progress="progress(j)" :indeterminate="j.state==='deleting'" :stage="j.state==='uploading'?'Загружено '+j.finalized_count+' из '+j.files_count:j.media_current_file||('Готово '+j.completed_count+' из '+j.files_count)" :time-label="j.state==='running'?duration(j.media_eta_seconds):remaining(j)" :time-detail="j.state==='running'?'Осталось':j.expires_at?'До удаления':undefined">
   <template #meta><span>{{date(j.created_at)}}</span><span>{{j.files_count}} файлов</span><span>{{j.profile.photo?.target.toUpperCase()}} / {{j.profile.video?.target.toUpperCase()}}</span><span>{{bytes(j.output_bytes)}}</span><span v-if="j.owner_name">{{j.owner_name}}</span></template>
   <template #actions><RouterLink class="task-card-action" :to="'/tools/conversion/'+j.id">Открыть</RouterLink></template>
  </CompactTaskCard>
  <EmptyState v-if="!jobs.length" title="Нет заданий перекодирования"/>
  <div class="row wrap"><UiButton v-if="pageOffset" @click="changePage(-50)">Назад</UiButton><UiButton v-if="more" @click="changePage(50)">Дальше</UiButton></div>
 </div>
 <section v-else-if="detail" class="panel stack">
  <div class="row between wrap"><h2>{{label(detail)}}</h2><span class="meta">{{date(detail.created_at)}} · {{detail.files_count}} файлов</span></div>
  <p class="meta">Готово {{detail.completed_count}} · ошибок {{detail.failed_count}} · {{bytes(detail.output_bytes)}}<template v-if="detail.queue_position"> · позиция {{detail.queue_position}}</template></p>
  <div v-if="['uploading','queued','running'].includes(detail.state)" class="progress-track"><span class="progress-fill" :style="{width:(progress(detail)||0)+'%'}"/></div>
  <p v-if="detail.state==='uploading'" class="meta">{{bytes(detail.received_bytes)}} / {{bytes(detail.input_bytes)}} · {{detail.finalized_count}} из {{detail.files_count}} файлов</p>
  <p v-if="detail.state==='running'&&detail.media_eta_seconds!=null" class="meta">Осталось примерно {{duration(detail.media_eta_seconds)}}</p>
  <p v-if="detail.media_current_file" class="meta">{{detail.media_current_file}}</p>
  <p v-if="detail.error" class="alert error">{{detail.error}}</p>
  <div class="row wrap">
   <a v-if="readable(detail)&&detail.completed_count" class="btn primary" :href="'/api'+toolPath(detail.id)+'/download'">Скачать ZIP</a>
   <UiButton v-if="readable(detail)&&detail.failed_count" :loading="busy" @click="retry">Повторить ошибки</UiButton>
   <UiButton v-if="detail.state!=='deleting'" kind="danger" @click="confirm=detail.id">{{['uploading','queued','running'].includes(detail.state)?'Отменить':'Удалить'}}</UiButton>
   <UiButton v-if="upload.isBatchScheduled(detail.id)" @click="upload.showQueue()">Загрузка</UiButton>
  </div>
  <label v-if="detail.state==='uploading'&&!upload.isBatchScheduled(detail.id)&&detail.files?.some(f=>!f.finalized)" class="field">Продолжить загрузку: повторно выберите исходные файлы<input type="file" multiple @change="resume"/></label>
  <div v-for="f in detail.files" :key="f.id" class="row between wrap" style="padding:10px 0;border-bottom:1px solid var(--border-subtle)">
   <div style="overflow-wrap:anywhere"><strong>{{f.filename}}</strong><div class="meta">{{f.source_format||'Исходный файл'}} · {{bytes(f.size)}} → {{f.output_name}} · {{f.output_size===null?'—':bytes(f.output_size)}}</div><div v-if="f.error" class="alert error">{{f.error}}</div></div>
   <a v-if="readable(detail)&&f.output_size!==null" class="btn small" :href="'/api'+toolPath(detail.id)+'/files/'+f.id">Скачать</a>
  </div>
  <p v-if="detail.expires_at" class="meta">Срок хранения: {{date(detail.expires_at)}}</p>
 </section>
 <UploadDialog v-if="form" title="Перекодирование" heading-id="tool-conversion-heading" hide-footer @close="close">
  <p class="meta">{{selected.length}} файлов · {{photos}} фото · {{videos}} видео · {{bytes(total)}}</p>
  <div style="max-height:120px;overflow:auto" class="stack-sm"><div v-for="(f,i) in selected" :key="i" class="meta">{{f.name}} · {{bytes(f.size)}}</div></div>
  <template v-if="profiles">
   <section v-if="photos" class="stack-sm"><h3>Фотографии</h3><UiSelect v-model="photo.target" label="Формат фотографии" :options="options(profiles.photo)"/>
    <label v-if="['jpg','webp'].includes(photo.target)" class="field">Качество (пусто — без повторного сжатия совместимых файлов)<input v-model.number="photo.quality" type="number" min="1" max="100" placeholder="95"/></label>
   </section>
   <section v-if="videos" class="stack-sm"><h3>Видео</h3><UiSelect v-model="video.target" label="Контейнер" :options="options(Object.keys(profiles.video))"/>
    <label class="field">Видеокодек<UiSelect :model-value="video.codec||videoOptions[0][0]||''" label="Видеокодек" :options="options(videoOptions[0])" @update:model-value="video.codec=$event"/></label>
    <label class="field">Аудиокодек<UiSelect :model-value="video.audio||videoOptions[1][0]||''" label="Аудиокодек" :options="options(videoOptions[1])" @update:model-value="video.audio=$event"/></label>
    <label class="field">Качество (пусто — без повторного сжатия совместимых файлов)<input v-model.number="video.quality" type="number" min="1" max="100" placeholder="80"/></label>
   </section>
   <details class="stack-sm"><summary>Дополнительные параметры</summary>
    <template v-if="photos"><label class="field">Максимальная ширина фото<input v-model.number="iw" type="number" min="0"/></label><label class="field">Максимальная высота фото<input v-model.number="ih" type="number" min="0"/></label><label><input v-model="photo.force" type="checkbox"/> Принудительно перекодировать фото</label></template>
    <template v-if="videos"><label class="field">Ширина видео<input v-model.number="vw" type="number" min="0" step="2"/></label><label class="field">Высота видео<input v-model.number="vh" type="number" min="0" step="2"/></label><label class="field">FPS (пусто — исходная)<input v-model.number="video.fps" type="number" min="1" max="120"/></label><label><input v-model="video.force" type="checkbox"/> Принудительно перекодировать видео</label></template>
   </details>
   <div v-if="error" class="alert error">{{error}}</div>
   <div class="row wrap"><UiButton kind="primary" @click="start">Перекодировать</UiButton><UiButton @click="close">Отмена</UiButton></div>
  </template>
 </UploadDialog>
 <ConfirmDialog v-if="confirm" title="Полностью удалить задание?" message="Передача и обработка будут остановлены. Все оригиналы, готовые файлы и ZIP будут удалены без возможности восстановления." danger confirm-label="Удалить" :busy="busy" @confirm="remove" @cancel="confirm=null"/>
</template>
