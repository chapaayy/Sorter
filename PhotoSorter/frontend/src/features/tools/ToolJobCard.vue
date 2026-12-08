<script setup lang="ts">
import {computed} from 'vue'
import CompactTaskCard from '../../components/ui/CompactTaskCard.vue'
import {bytes,date} from '../../utils/format'
import {approxDuration} from '../../utils/queueEstimates'
import {TOOL_STATES,activeTool,finalTool,toolExpired} from '../../types/tools'
import type {ToolJob} from '../../types/tools'
const props=defineProps<{job:ToolJob;number:number}>()
const emit=defineEmits<{(e:'remove',job:ToolJob):void}>()
const expired=computed(()=>toolExpired(props.job))
const tone=computed(()=>{
  switch(props.job.state){
    case 'deleting':return 'deleting'
    case 'delete_failed':return 'danger'
    case 'completed':return expired.value?'neutral':'success'
    case 'completed_with_errors':return expired.value?'neutral':'warning'
    case 'running':return 'running'
    case 'queued':return 'queued'
    default:return 'neutral'
  }
})
const progress=computed(()=>props.job.state==='uploading'
  ?props.job.declared_bytes?100*(props.job.received_bytes||0)/props.job.declared_bytes:0
  :props.job.state==='deleting'||props.job.state==='delete_failed'||expired.value?null:props.job.progress)
const remaining=computed(()=>props.job.expires_at?Math.max(0,(Date.parse(props.job.expires_at)-Date.now())/1000):null)
const time=computed(()=>props.job.state==='running'?approxDuration(props.job.eta_seconds):expired.value?'Истёк':remaining.value!==null?approxDuration(remaining.value):'—')
const stage=computed(()=>props.job.current_file||props.job.error||(
  props.job.state==='uploading'?'Передано '+bytes(props.job.received_bytes)+' из '+bytes(props.job.declared_bytes):
  finalTool(props.job.state)?'Готово '+(props.job.completed_count||0)+' из '+(props.job.total_count||0):
  TOOL_STATES[props.job.state]))
</script>
<template>
  <CompactTaskCard :number="number" :title="job.name" icon="tools" :tone="tone"
    :status="expired?'Срок истёк':job.state==='queued'&&job.queue_position?'В очереди №'+job.queue_position:TOOL_STATES[job.state]"
    :stage="stage" :progress="progress" :indeterminate="job.state==='deleting'" :active="job.state==='running'"
    :progress-motion-key="job.state==='running'?job.id:null"
    :time-label="time" :time-detail="job.state==='running'?(job.eta_seconds==null?'Время уточняется':'Осталось'):job.expires_at?'Хранение':undefined">
    <template #meta>
      <span>{{job.total_count||0}} файлов</span><span>{{job.photo_profile.target.toUpperCase()}} / {{job.video_profile.target.toUpperCase()}}</span>
      <span>{{date(job.created_at)}}</span><span v-if="job.owner_name">{{job.owner_name}}</span>
      <span v-if="job.output_bytes">{{bytes(job.output_bytes)}}</span><span v-if="job.failed_count">Ошибок: {{job.failed_count}}</span>
    </template>
    <template #actions>
      <RouterLink class="task-card-action" :to="'/tools/conversion/'+job.id">Открыть</RouterLink>
    </template>
    <template #menu>
      <RouterLink :to="'/tools/conversion/'+job.id">Подробности</RouterLink>
      <button type="button" class="is-danger" @click="emit('remove',job)">{{activeTool(job.state)?'Отменить':job.state==='delete_failed'?'Повторить удаление':'Удалить'}}</button>
    </template>
  </CompactTaskCard>
</template>
