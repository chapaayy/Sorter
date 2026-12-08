<script setup lang="ts">
import {useSessionStore} from '../../stores/session'
const session=useSessionStore()
import {computed} from 'vue'
import type {QueueTask} from '../../types/workQueue'
import type {TaskEstimate} from '../../utils/queueEstimates'
import {queueTime} from '../../utils/queueEstimates'
import {STATE_RU,hasBlockingFailure,isPrep} from '../../utils/queuePresentation'
import {date} from '../../utils/format'
import {deletionProgress} from '../../utils/deletionProgress'
import {useDeletionStore} from '../../stores/deletion'
import CompactTaskCard from '../../components/ui/CompactTaskCard.vue'

const props=defineProps<{task:QueueTask;position?:number;estimate?:TaskEstimate;busy?:boolean}>()
const emit=defineEmits<{
 (e:'action',task:QueueTask,kind:'stop'|'retry'|'skip'):void
 (e:'details',task:QueueTask):void
}>()
const deletion=useDeletionStore()
const removal=computed(()=>deletionProgress(props.task.batch_delete_state,props.task.batch_deletion_progress,
  !!props.task.batch_id&&deletion.pending(props.task.batch_id)))
const preparing=computed(()=>isPrep(props.task))
const tools=computed(()=>props.task.kind==='tool_conversion')
const media=computed(()=>props.task.kind==='media_preparation'||tools.value)
const removingRef=computed(()=>props.task.kind==='reference_deletion')
const canStop=computed(()=>(!media.value||tools.value)&&!removingRef.value&&
  (props.task.state==='running'||props.task.state==='queued'))
const progress=computed<number|null>(()=>{
  if(removal.value.deleting||removal.value.failed)return removal.value.percent
  const task=props.task
  if(task.state==='completed')return 100
  if(task.state==='queued')return 0
  if(media.value)return task.media_progress_percent??null
  if(preparing.value){
    return task.total_count&&task.total_count>0
      ?Math.round(100*(task.completed_count||0)/task.total_count):null
  }
  const overall=task.fo_progress?.overall_percent
  return typeof overall==='number'&&Number.isFinite(overall)?overall:null
})
const stage=computed(()=>{
  if(removal.value.deleting||removal.value.failed)return removal.value.stage
  if(media.value){
    const task=props.task
    if(task.stop_requested)return 'Остановка и удаление'
    if(task.state==='queued')return 'Перекодирование файлов · в очереди'
    if(task.state==='running')return 'Перекодирование файлов · '+(task.completed_count??0)+' из '+task.total_count+
      (task.media_current_file?' · '+task.media_current_file:'')
    return task.error||'Перекодирование файлов завершено'
  }
  if(removingRef.value){
    if(props.task.state==='queued')return 'Удаление образца · ожидает предыдущие задачи'
    if(props.task.state==='running')return 'Публикация библиотеки без удалённого образца'
    return props.task.error||'Удаление образца завершено'
  }
  if(hasBlockingFailure(props.task))return 'Ожидает повторения или пропуска'
  if(props.task.state==='queued'){
    if(props.task.blocked_ahead)return 'Очередь ожидает решения'
    const ahead=props.task.queue_position==null?null:props.task.queue_position-1
    return ahead===1?'Одна задача впереди':ahead!==null&&ahead>1?'Задач впереди: '+ahead:'Ожидает запуска'
  }
  if(props.task.state==='running'){
    if(props.task.stop_requested)return 'Запрошена остановка'
    if(preparing.value)return 'MegaLoc · подготовка образцов'
    const p=props.task.fo_progress
    return p?.stage==='archive'
      ?'Подготовка архива · '+Math.round(p.stage_percent??0)+'%'
      :p?.stage_label||'MegaLoc · вычисление'
  }
  if(props.task.state==='completed')return 'Обработка завершена'
  return props.task.error||STATE_RU[props.task.state]
})
const tone=computed(()=>{
  if(removal.value.deleting)return 'deleting'
  if(removal.value.failed)return 'danger'
  if(hasBlockingFailure(props.task)||props.task.state==='failed')return 'danger'
  if(props.task.state==='completed')return 'success'
  if(props.task.state==='completed_with_errors')return 'warning'
  if(props.task.state==='running')return 'running'
  if(props.task.state==='queued')return 'queued'
  return 'neutral'
})
const time=computed(()=>queueTime(props.task,props.estimate))
const count=computed(()=>preparing.value||media.value?props.task.total_count:props.task.fo_photo_count)
</script>
<template>
<CompactTaskCard :number="position??'—'" class="queue-task-row"
  :title="preparing?'Подготовка образцов':media?'Перекодирование файлов':
    removingRef?'Удаление образца'+(task.deletion_sam?' · '+task.deletion_sam:''):task.batch_name||'Фотоотчёт'"
  :thumbnail-url="preparing?null:task.fo_thumbnail_url"
  :icon="tools?'tools':preparing||removingRef?'references':'photos'"
  :status="removal.deleting?'Удаляется':removal.failed?'Ошибка удаления':task.stop_requested&&task.state==='running'?'Остановка':task.state==='queued'&&task.queue_position!=null?'В очереди №'+task.queue_position:STATE_RU[task.state]"
  :tone="tone" :progress="progress" :stage="stage" :indeterminate="removal.inProgress"
  :progress-motion-key="task.state==='running'&&!task.stop_requested&&!removal.deleting&&!removal.failed?String(task.seq):null"
  :time-label="removal.deleting||removal.failed?undefined:time.label"
  :time-detail="removal.deleting||removal.failed?undefined:time.detail"
  :active="task.state==='running'&&!removal.deleting&&!removal.failed">
  <template #meta>
    <span>{{tools?'Инструменты · '+(task.batch_name||''):preparing||removingRef?'Образцы':media?task.batch_name:'ФО'}}</span>
    <span v-if="count!=null">{{count}} {{media?"файлов":"фото"}}</span>
    <span v-if="task.kind==='fo_processing'">{{task.fo_selected_regions?.length?
      'Регионы: '+task.fo_selected_regions.join(', '):'Все регионы'}}</span>
    <span v-if="(preparing||tools)&&task.failed_count">Ошибок: {{task.failed_count}}</span>
    <span v-if="task.state!=='queued'&&task.state!=='running'">{{date(task.created_at)}}</span>
  </template>
  <template #actions>
    <button v-if="task.state==='running'&&canStop&&(tools||session.can(preparing?'queue.preparation':'queue.stop',task.owner_id))" type="button" class="task-card-action"
      :disabled="busy||!!task.stop_requested" aria-label="Остановить задачу"
      title="Остановить задачу" @click="emit('action',task,'stop')">■</button>
    <button v-if="preparing&&session.can('queue.shared')" type="button" class="task-card-action"
      @click="emit('details',task)">Подробности</button>
    <RouterLink v-else-if="tools&&task.tool_job_id" :to="'/tools/conversion/'+task.tool_job_id" class="task-card-action">Открыть задание</RouterLink>
    <RouterLink v-else-if="media&&task.batch_id&&session.can('photos.view',task.owner_id)" :to="'/fo/'+task.batch_id" class="task-card-action">Открыть ФО</RouterLink>
    <RouterLink v-else-if="task.fo_run_id&&session.can('queue.detail',task.owner_id)" :to="'/queue/runs/'+task.fo_run_id"
      class="task-card-action">Обработка</RouterLink>
  </template>
  <template #menu>
    <button v-if="preparing&&session.can('queue.shared')" type="button" @click="emit('details',task)">Открыть подробности</button>
    <RouterLink v-else-if="tools&&task.tool_job_id" :to="'/tools/conversion/'+task.tool_job_id" class="task-card-action">Открыть задание</RouterLink>
    <RouterLink v-else-if="media&&task.batch_id&&session.can('photos.view',task.owner_id)" :to="'/fo/'+task.batch_id" class="task-card-action">Открыть ФО</RouterLink>
    <RouterLink v-else-if="task.fo_run_id&&session.can('queue.detail',task.owner_id)" :to="'/queue/runs/'+task.fo_run_id">Ход обработки</RouterLink>
    <button v-if="hasBlockingFailure(task)&&session.can('queue.preparation')" type="button" :disabled="busy"
      @click="emit('action',task,'retry')">Повторить подготовку</button>
    <button v-if="preparing&&hasBlockingFailure(task)&&session.can('queue.preparation')" type="button" class="is-danger"
      :disabled="busy" @click="emit('action',task,'skip')">Пропустить обновление</button>
    <button v-if="task.state==='queued'&&canStop&&!task.stop_requested&&(tools||session.can(preparing?'queue.preparation':'queue.stop',task.owner_id))" type="button" class="is-danger"
      :disabled="busy" @click="emit('action',task,preparing?'skip':'stop')">{{tools?'Отменить задание':'Убрать из очереди'}}</button>
  </template>
</CompactTaskCard>
</template>
