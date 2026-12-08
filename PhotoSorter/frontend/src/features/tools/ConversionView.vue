<script setup lang="ts">
import {computed,onMounted,ref} from 'vue'
import {toolsApi} from '../../api/tools'
import {usePolling} from '../../composables/usePolling'
import {useUploadCenterStore} from '../../stores/uploadCenter'
import {useNoticeStore} from '../../stores/notice'
import {newUploadId} from '../../utils/upload'
import {errorText} from '../../utils/format'
import {activeTool,toolKind} from '../../types/tools'
import type {ToolJob,ToolCapabilities,PhotoProfile,VideoProfile} from '../../types/tools'
import PageHeader from '../../components/ui/PageHeader.vue'
import UiButton from '../../components/ui/UiButton.vue'
import ConfirmDialog from '../../components/ui/ConfirmDialog.vue'
import LoadingSkeleton from '../../components/ui/LoadingSkeleton.vue'
import EmptyState from '../../components/ui/EmptyState.vue'
import ToolProfileDialog from './ToolProfileDialog.vue'
import ToolJobCard from './ToolJobCard.vue'

const upload=useUploadCenterStore(),notice=useNoticeStore()
const jobs=ref<ToolJob[]>([]),total=ref(0),limit=50,offset=ref(0),loading=ref(true),busy=ref(false),error=ref('')
const caps=ref<ToolCapabilities|null>(null),selected=ref<File[]>([]),input=ref<HTMLInputElement|null>(null),dragging=ref(false)
const deleting=ref<ToolJob|null>(null)
let refreshing=false
const active=computed(()=>jobs.value.some(j=>activeTool(j.state)||j.state==='deleting'))
async function refresh(){
  if(refreshing)return
  refreshing=true
  try{const response=await toolsApi.list(limit,offset.value);jobs.value=response.jobs;total.value=response.total
    if(!jobs.value.length&&offset.value>0){offset.value=Math.max(0,offset.value-limit)}
  }catch(e){error.value=errorText(e)}finally{loading.value=false;refreshing=false}
}
onMounted(()=>void refresh())
usePolling(refresh,()=>active.value?1000:5000)
async function select(files:File[]){
  if(!files.length)return
  error.value=''
  try{
    if(files.length>1000)throw new Error('Можно выбрать не более 1000 файлов')
    if(files.reduce((sum,f)=>sum+f.size,0)>10*1024**3)throw new Error('Общий размер задания не должен превышать 10 ГиБ')
    for(const file of files){
      const kind=toolKind(file)
      if(!kind)throw new Error('Неподдерживаемый тип: '+file.name)
      if(!file.size||file.size>(kind==='photo'?60*1024**2:2*1024**3))throw new Error('Недопустимый размер файла: '+file.name)
    }
    if(!caps.value)caps.value=await toolsApi.capabilities()
    selected.value=files
  }catch(e){error.value=errorText(e)}
}
function choose(event:Event){const target=event.target as HTMLInputElement;void select(Array.from(target.files||[]));target.value=''}
function drop(event:DragEvent){dragging.value=false;void select(Array.from(event.dataTransfer?.files||[]))}
function submit(photo:PhotoProfile,video:VideoProfile){
  const entries=selected.value.map(file=>({id:newUploadId(),file}))
  if(!entries.length)return
  upload.enqueue({kind:'tools',jobId:newUploadId(),name:'Перекодирование',entries,photo,video})
  selected.value=[];offset.value=0;void refresh()
}
async function remove(){
  const job=deleting.value
  if(!job||busy.value)return
  busy.value=true
  try{
    const transfer=upload.rows.find(r=>r.kind==='tools'&&r.batchId===job.id)
    if(transfer){await upload.cancel(transfer.id)}
    else await toolsApi.remove(job.id)
    deleting.value=null;notice.add('Запрошено удаление задания.','info');await refresh()
  }catch(e){error.value=errorText(e)}finally{busy.value=false}
}
async function page(next:number){offset.value=next;await refresh()}
</script>
<template>
  <PageHeader eyebrow="ИНСТРУМЕНТЫ" title="Перекодирование" subtitle="Фото и видео · единая очередь обработки">
    <template #actions><RouterLink class="btn" to="/tools">Все инструменты</RouterLink><UiButton @click="refresh">Обновить</UiButton></template>
  </PageHeader>
  <div class="stack">
    <p v-if="error" class="alert error" role="alert">{{error}}</p>
    <section class="panel drop-zone" :class="{dragging}" @dragover.prevent="dragging=true" @dragleave.prevent="dragging=false" @drop.prevent="drop">
      <h2>Выберите фотографии и видео</h2>
      <p class="meta">Перетащите файлы сюда или выберите их с компьютера или телефона.</p>
      <input ref="input" type="file" multiple accept="image/*,video/*,.heic,.heif,.mkv,.avi,.tiff,.bmp,.avif,.webm" hidden @change="choose"/>
      <UiButton kind="primary" @click="input?.click()">Выбрать файлы</UiButton>
      <p class="meta">До 1000 файлов, 60 МиБ на фото, 2 ГиБ на видео и 10 ГиБ на задание. Временное хранилище не расходует личную квоту.</p>
    </section>
    <div class="row between wrap"><h2>Задания</h2><span class="meta">{{total}} всего</span></div>
    <LoadingSkeleton v-if="loading" variant="tasks" label="Загружаем задания"/>
    <EmptyState v-else-if="!jobs.length&&!error" title="Заданий пока нет"/>
    <ToolJobCard v-for="(job,index) in jobs" :key="job.id" :number="offset+index+1" :job="job" @remove="deleting=$event"/>
    <div v-if="total>limit" class="row between wrap"><UiButton small :disabled="offset===0" @click="page(Math.max(0,offset-limit))">Назад</UiButton><span class="meta">{{offset+1}}–{{offset+jobs.length}} из {{total}}</span><UiButton small :disabled="offset+jobs.length>=total" @click="page(offset+limit)">Дальше</UiButton></div>
  </div>
  <ToolProfileDialog v-if="selected.length&&caps" :files="selected" :caps="caps" @close="selected=[]" @submit="submit"/>
  <ConfirmDialog v-if="deleting" :busy="busy" danger :title="activeTool(deleting.state)?'Отменить задание?':'Удалить задание?'"
    message="Все загруженные и перекодированные файлы будут удалены. Восстановить их будет невозможно."
    :confirm-label="activeTool(deleting.state)?'Отменить задание':'Удалить'" @cancel="deleting=null" @confirm="remove"/>
</template>
<style scoped>
.drop-zone{border-style:dashed;display:grid;justify-items:center;text-align:center;gap:10px;padding:28px 16px}
.drop-zone h2,.drop-zone p{margin:0}.drop-zone.dragging{background:var(--panel-alt);border-color:var(--text)}
</style>
