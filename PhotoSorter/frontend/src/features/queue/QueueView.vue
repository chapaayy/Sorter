<script setup lang="ts">
import {computed,onMounted,ref,watch} from 'vue'
import {useRoute} from 'vue-router'
import {workQueueApi} from '../../api/workQueue'
import {runApi} from '../../api/runs'
import {toolsApi} from '../../api/tools'
import {usePolling} from '../../composables/usePolling'
import {useNoticeStore} from '../../stores/notice'
import {errorText} from '../../utils/format'
import type {QueueTask} from '../../types/workQueue'
import {hasBlockingFailure} from '../../utils/queuePresentation'
import {estimateQueue} from '../../utils/queueEstimates'
import PageHeader from '../../components/ui/PageHeader.vue'
import UiButton from '../../components/ui/UiButton.vue'
import LoadingSkeleton from '../../components/ui/LoadingSkeleton.vue'
import EmptyState from '../../components/ui/EmptyState.vue'
import ConfirmDialog from '../../components/ui/ConfirmDialog.vue'
import QueueTaskRow from './QueueTaskRow.vue'
import QueueTaskDetail from './QueueTaskDetail.vue'

const notice=useNoticeStore(),route=useRoute()
const tasks=ref<QueueTask[]>([]),history=ref<QueueTask[]>([]),historyTotal=ref(0)
const activeTotal=ref(0),busy=ref(''),error=ref('')
const historyMode=ref(route.query.view==='history'),search=ref('')
const detail=ref<string|null>(null)
const confirm=ref<{task:QueueTask;action:'stop'|'retry'|'skip'}|null>(null)
const active=computed(()=>[...tasks.value].sort((a,b)=>a.seq-b.seq))
const filteredHistory=computed(()=>history.value.filter(item=>(
  (item.batch_name||'')+' '+item.seq+' '+(item.kind==='reference_preparation'?'образцы':(item.kind==='media_preparation'||item.kind==='tool_conversion')?'перекодирование файлов инструменты':'фотографии')
).toLowerCase().includes(search.value.toLowerCase())))
// Only acknowledge outcomes actually present in the opened history, not merely
// a click on the history button or a failed history request.
watch([historyMode,filteredHistory],([opened,rows])=>{
  if(opened&&!document.hidden)window.dispatchEvent(new CustomEvent('map:queue-history-viewed',{
    detail:rows.flatMap(task=>{
      if(task.kind==='fo_processing'&&task.fo_run_id)return [task.fo_run_id]
      if(task.kind==='media_preparation')return ['media:'+task.seq]
      if(task.kind==='reference_preparation'&&task.reference_job_id)return ['reference:'+task.reference_job_id]
      if(task.kind==='reference_deletion'&&task.reference_deletion_id)return ['reference-delete:'+task.reference_deletion_id]
      return []
    })
  }))
},{flush:'post'})
const blocking=computed(()=>active.value.find(hasBlockingFailure))
const clock=ref(Date.now()),loadingMore=ref(false),initialLoading=ref(true)
const estimates=computed(()=>estimateQueue(active.value,history.value,clock.value))
let refreshing=false
async function refresh(includeHistory=true){
  if(refreshing)return
  refreshing=true
  try{
    const [q,h]=await Promise.all([
      workQueueApi.list('active',200),
      includeHistory?workQueueApi.list('history',100):null
    ])
    const updated=tasks.value.some(task=>!q.tasks.some(next=>next.seq===task.seq))
    tasks.value=q.tasks;activeTotal.value=q.total
    const recent=h??(updated?await workQueueApi.list('history',100):null)
    if(recent){history.value=recent.tasks;historyTotal.value=recent.total}
    clock.value=Date.now()
    error.value=''
  }catch(e){error.value=errorText(e)}finally{initialLoading.value=false;refreshing=false}
}
onMounted(()=>void refresh())
const hasWork=()=>tasks.value.some(task=>task.state==='running'||task.state==='queued')
usePolling(()=>refresh(historyMode.value||!hasWork()),()=>!historyMode.value&&hasWork()?1000:4000)
async function moreHistory(){
  if(loadingMore.value||history.value.length>=historyTotal.value)return
  loadingMore.value=true
  try{
    const next=await workQueueApi.list('history',100,history.value.length)
    history.value.push(...next.tasks)
    historyTotal.value=next.total
  }catch(e){error.value=errorText(e)}finally{loadingMore.value=false}
}
async function submit(){
  const target=confirm.value
  if(!target||busy.value)return
  const key=target.task.tool_job_id||target.task.reference_job_id||target.task.fo_run_id||''
  busy.value=key
  try{
    if(target.task.kind==='tool_conversion'){
      if(target.action!=='stop'||!target.task.tool_job_id)throw new Error('Неверное действие для инструмента')
      await toolsApi.remove(target.task.tool_job_id)
    }else if(target.task.kind==='fo_processing'){
      if(target.action!=='stop'||!target.task.fo_run_id)throw new Error('Неверное действие для ФО')
      await runApi.stop(target.task.fo_run_id)
    }else{
      const jobId=target.task.reference_job_id
      if(!jobId)throw new Error('Подготовка не найдена')
      if(target.action==='retry')await workQueueApi.retry(jobId,crypto.randomUUID())
      else if(target.action==='skip')await workQueueApi.skip(jobId,crypto.randomUUID())
      else await workQueueApi.stop(jobId)
    }
    notice.add(target.task.kind==='tool_conversion'?'Запрошена полная отмена задания':target.action==='retry'?'Подготовка возвращена в очередь':
      target.action==='skip'?'Обновление образцов явно пропущено':'Запрошена остановка','ok')
    confirm.value=null
    await refresh()
  }catch(e){error.value=errorText(e)}
  finally{busy.value=''}
}
function message(){
  if(!confirm.value)return ''
  if(confirm.value.task.kind==='tool_conversion')return 'Все загруженные и перекодированные файлы будут удалены. Восстановить их будет невозможно.'
  return confirm.value.action==='retry'
    ?'Повторная подготовка сохранит исходное место в очереди. Следующие ФО дождутся результата.'
    :confirm.value.action==='skip'
    ?'Новые образцы НЕ будут опубликованы. Следующие ФО продолжатся со старой версией библиотеки.'
    :'Текущее задание будет остановлено. Фотографии и уже полученные результаты не удаляются.'
}
</script>
<template>
<PageHeader eyebrow="ЗАДАНИЯ" title="Очередь">
  <template #actions>
    <UiButton @click="historyMode=!historyMode">{{historyMode?'Активные задачи':'История · '+historyTotal}}</UiButton>
    <UiButton @click="refresh()">Обновить</UiButton>
  </template>
</PageHeader>
<div v-if="error" class="alert error" role="alert" style="margin-bottom:15px">{{error}}</div>
<div v-if="blocking" class="alert error" role="alert" style="margin-bottom:16px">
  <strong>Требуется исправить подготовку образцов.</strong>
  Следующие ФО ждут повторения или явного пропуска обновления.
</div>
<template v-if="!historyMode">
  <div v-if="active.length" class="stack" aria-label="Текущие задания">
    <QueueTaskRow v-for="task in active" :key="task.seq"
      :task="task" :position="task.queue_position??undefined" :estimate="estimates.get(task.seq)"
      :busy="!!busy&&(busy===task.reference_job_id||busy===task.fo_run_id||busy===task.tool_job_id)"
      @action="(t,action)=>confirm={task:t,action}"
      @details="t=>detail=t.reference_job_id"/>
    <div v-if="activeTotal>active.length" class="meta">
      Показаны первые {{active.length}} из {{activeTotal}} задач.
    </div>
  </div>
  <LoadingSkeleton v-else-if="initialLoading" variant="tasks" label="Загружаем очередь"/>
  <EmptyState v-else-if="!error" title="Нет активных заданий"/>
</template>
<template v-else>
  <div class="toolbar">
    <input v-model="search" class="search" placeholder="Поиск по истории…" aria-label="Поиск истории"/>
    <span class="meta">{{historyTotal}} заданий в истории</span>
  </div>
  <div v-if="filteredHistory.length" class="stack">
    <QueueTaskRow v-for="(task,index) in filteredHistory" :key="task.seq" :task="task"
      :position="index+1" @details="t=>detail=t.reference_job_id"/>
  </div>
  <LoadingSkeleton v-else-if="initialLoading" variant="tasks" label="Загружаем историю"/>
  <EmptyState v-else-if="!error" :title="history.length?'Ничего не найдено':'История пока пуста'"/>
  <div v-if="history.length<historyTotal" class="pagination">
    <UiButton small :loading="loadingMore" @click="moreHistory">Показать ещё</UiButton>
  </div>
</template>
<QueueTaskDetail v-if="detail" :job-id="detail" @close="detail=null"/>
<ConfirmDialog v-if="confirm" :busy="!!busy"
  :title="confirm.task.kind==='tool_conversion'?'Отменить задание?':confirm.action==='retry'?'Повторить подготовку?':confirm.action==='skip'?'Пропустить обновление образцов?':'Остановить задачу?'"
  :message="message()" :danger="confirm.action!=='retry'"
  :confirm-label="confirm.task.kind==='tool_conversion'?'Отменить задание':confirm.action==='retry'?'Повторить':confirm.action==='skip'?'Пропустить обновление':'Остановить'"
  @cancel="confirm=null" @confirm="submit"/>
</template>
