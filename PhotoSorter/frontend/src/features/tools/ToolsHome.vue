<script setup lang="ts">
import PageHeader from '../../components/ui/PageHeader.vue'
import UiIcon from '../../components/ui/UiIcon.vue'
</script>
<template>
  <PageHeader eyebrow="РАБОЧЕЕ ПРОСТРАНСТВО" title="Инструменты" subtitle="Отдельные инструменты для работы с файлами"/>
  <div class="tools-grid">
    <RouterLink class="panel tool-tile" to="/tools/conversion">
      <div class="tile-icon"><UiIcon name="tools" :size="30"/></div>
      <h2>Перекодирование</h2>
      <p class="meta">Конвертация фотографий и видео в другие форматы.</p>
      <span class="tile-link">Открыть инструмент →</span>
    </RouterLink>
  </div>
</template>
<style scoped>
.tools-grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(min(100%,260px),340px));gap:16px}
.tool-tile{color:inherit;text-decoration:none;display:grid;gap:12px;padding:22px;min-width:0}
.tool-tile:hover{border-color:var(--text);text-decoration:none}.tool-tile h2,.tool-tile p{margin:0}
.tile-icon{display:grid;place-items:center;width:58px;height:58px;background:var(--panel-alt);border-radius:12px;border:1px solid var(--border-subtle)}
.tile-link{font-size:13px;font-weight:600;margin-top:8px}
</style>
