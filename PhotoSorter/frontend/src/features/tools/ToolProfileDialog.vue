<script setup lang="ts">
import {computed,ref,watch,onMounted,onUnmounted} from 'vue'
import {bytes} from '../../utils/format'
import {photoDefault,videoDefault,toolKind} from '../../types/tools'
import type {PhotoProfile,VideoProfile,ToolCapabilities} from '../../types/tools'
import UploadDialog from '../../components/upload/UploadDialog.vue'
import UiButton from '../../components/ui/UiButton.vue'
const props=defineProps<{files:File[];caps:ToolCapabilities}>()
const emit=defineEmits<{(e:'close'):void;(e:'submit',photo:PhotoProfile,video:VideoProfile):void}>()
const photo=ref(photoDefault()),video=ref(videoDefault())
const photoCustomSize=ref(false),videoCustomSize=ref(false),photoCustomQuality=ref(false),videoCustomQuality=ref(false),customFps=ref(false)
const pw=ref(1920),ph=ref(1080),vw=ref(1920),vh=ref(1080),pq=ref(95),vq=ref(80),fps=ref(30)
const error=ref('')
const photoCount=computed(()=>props.files.filter(f=>toolKind(f)==='photo').length)
const videoCount=computed(()=>props.files.length-photoCount.value)
const total=computed(()=>props.files.reduce((sum,f)=>sum+f.size,0))
const formats=computed(()=>Object.keys(props.caps.videos))
const options=computed(()=>props.caps.videos[video.value.target])
const codecs:Record<string,string>={h264:'H.264',hevc:'H.265',vp8:'VP8',vp9:'VP9',mpeg4:'MPEG-4',aac:'AAC',mp3:'MP3',opus:'Opus',vorbis:'Vorbis',pcm_s16le:'PCM',flac:'FLAC'}
const supportsPhotoQuality=computed(()=>['jpg','webp'].includes(photo.value.target))
if(!props.caps.photos.includes(photo.value.target))photo.value.target=props.caps.photos[0]||''
if(!formats.value.includes(video.value.target))video.value.target=formats.value[0]||''
watch(()=>video.value.target,()=>{video.value.codec=null;video.value.audio=null})
function key(e:KeyboardEvent){if(e.key==='Escape')emit('close')}
onMounted(()=>document.addEventListener('keydown',key))
onUnmounted(()=>document.removeEventListener('keydown',key))
function submit(){
  error.value=''
  const validSize=(w:number,h:number,even=false)=>Number.isInteger(w)&&Number.isInteger(h)&&w>=2&&h>=2&&(!even||w%2===0&&h%2===0)
  if(photoCount.value&&(!photo.value.target||photoCustomSize.value&&!validSize(pw.value,ph.value))){
    error.value='Проверьте формат и разрешение фотографии';return
  }
  if(videoCount.value&&(!video.value.target||videoCustomSize.value&&!validSize(vw.value,vh.value,true)||customFps.value&&(!Number.isFinite(fps.value)||fps.value<1||fps.value>120))){
    error.value='Проверьте формат, чётные размеры и частоту кадров видео';return
  }
  const p:PhotoProfile={...photo.value,quality:photoCount.value&&supportsPhotoQuality.value&&photoCustomQuality.value?pq.value:null,
    size:photoCount.value&&photoCustomSize.value?[pw.value,ph.value]:null}
  const v:VideoProfile={...video.value,quality:videoCount.value&&videoCustomQuality.value?vq.value:null,
    size:videoCount.value&&videoCustomSize.value?[vw.value,vh.value]:null,fps:videoCount.value&&customFps.value?fps.value:null}
  emit('submit',photoCount.value?p:photoDefault(),videoCount.value?v:videoDefault())
}
</script>
<template>
  <UploadDialog title="Настройки перекодирования" heading-id="tool-profile-heading" close-label="Отмена" @close="emit('close')">
    <form class="stack" @submit.prevent="submit">
      <div class="row wrap meta"><strong>{{files.length}} файлов</strong><span>Фото: {{photoCount}}</span><span>Видео: {{videoCount}}</span><span>{{bytes(total)}}</span></div>
      <details class="tool-selected">
        <summary>Выбранные файлы</summary>
        <div v-for="(file,i) in files" :key="i" class="row between meta wrap"><span>{{file.name}}</span><span>{{bytes(file.size)}}</span></div>
      </details>
      <section v-if="photoCount" class="panel stack">
        <h3>Фотографии</h3>
        <label class="field">Конечный формат<select v-model="photo.target" required><option v-for="format in caps.photos" :key="format" :value="format">{{format.toUpperCase()}}</option></select></label>
        <label class="row wrap"><input v-model="photo.force" type="checkbox"/>Принудительно перекодировать совместимые файлы</label>
        <p class="meta">По умолчанию сохраняется разрешение, используется высокое качество. Прозрачность в JPG и BMP заменяется белым фоном.</p>
        <details class="advanced stack">
          <summary>Дополнительные параметры фото</summary>
          <div v-if="supportsPhotoQuality" class="stack">
            <label class="row wrap"><input v-model="photoCustomQuality" type="checkbox"/>Задать качество</label>
            <label v-if="photoCustomQuality" class="field">Качество · {{pq}}<input v-model.number="pq" type="range" min="1" max="100"/></label>
          </div>
          <label class="row wrap"><input v-model="photoCustomSize" type="checkbox"/>Ограничить разрешение</label>
          <div v-if="photoCustomSize" class="grid2"><label class="field">Ширина<input v-model.number="pw" type="number" min="2" required/></label><label class="field">Высота<input v-model.number="ph" type="number" min="2" required/></label></div>
          <p v-if="photoCustomSize" class="meta">Пропорции сохраняются, фотография не увеличивается.</p>
        </details>
      </section>
      <section v-if="videoCount" class="panel stack">
        <h3>Видео</h3>
        <label class="field">Конечный контейнер<select v-model="video.target" required><option v-for="format in formats" :key="format" :value="format">{{format.toUpperCase()}}</option></select></label>
        <label class="row wrap"><input v-model="video.force" type="checkbox"/>Принудительно перекодировать совместимые файлы</label>
        <p class="meta">Разрешение и частота кадров сохраняются по умолчанию. Совместимые потоки копируются без повторного сжатия, когда это возможно.</p>
        <details class="advanced stack">
          <summary>Дополнительные параметры видео</summary>
          <div class="grid2">
            <label class="field">Видеокодек<select v-model="video.codec"><option :value="null">Автоматически</option><option v-for="codec in options?.video||[]" :key="codec" :value="codec">{{codecs[codec]||codec}}</option></select></label>
            <label class="field">Аудиокодек<select v-model="video.audio"><option :value="null">Автоматически</option><option v-for="codec in options?.audio||[]" :key="codec" :value="codec">{{codecs[codec]||codec}}</option></select></label>
          </div>
          <label class="row wrap"><input v-model="videoCustomQuality" type="checkbox"/>Задать качество</label>
          <label v-if="videoCustomQuality" class="field">Качество · {{vq}}<input v-model.number="vq" type="range" min="1" max="100"/></label>
          <label class="row wrap"><input v-model="videoCustomSize" type="checkbox"/>Задать максимальное разрешение</label>
          <div v-if="videoCustomSize" class="grid2"><label class="field">Ширина<input v-model.number="vw" type="number" min="2" step="2" required/></label><label class="field">Высота<input v-model.number="vh" type="number" min="2" step="2" required/></label></div>
          <label class="row wrap"><input v-model="customFps" type="checkbox"/>Задать частоту кадров</label>
          <label v-if="customFps" class="field">Кадров/с<input v-model.number="fps" type="number" min="1" max="120" step="any" required/></label>
        </details>
      </section>
      <p class="meta">Файлы отправятся только после подтверждения. Результаты временные и не расходуют личную квоту.</p>
      <p v-if="error" class="alert error" role="alert">{{error}}</p>
      <UiButton kind="primary" type="submit" :disabled="!!photoCount&&!caps.photos.length||!!videoCount&&!formats.length">Перекодировать</UiButton>
    </form>
  </UploadDialog>
</template>
<style scoped>
.tool-selected{max-height:180px;overflow:auto;overflow-wrap:anywhere}.tool-selected summary,.advanced summary{cursor:pointer;margin-bottom:8px}
.advanced[open]>*+*{margin-top:12px}.panel h3{margin:0}.field select{width:100%;min-width:0}
</style>
