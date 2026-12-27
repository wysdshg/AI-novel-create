<template>
  <el-drawer
    :model-value="modelValue"
    size="620px"
    title="上下文审计 · 本次生成实际发给了模型什么"
    @update:model-value="$emit('update:modelValue', $event)"
  >
    <div v-if="loading" class="ca-state">加载中…</div>
    <div v-else-if="error" class="ca-state is-error">{{ error }}</div>
    <div v-else-if="detail" class="ca">
      <div class="ca-meta">
        <el-tag size="small" type="info">{{ sceneLabel(detail.scene) }}</el-tag>
        <el-tag v-if="detail.chapter_no" size="small">第 {{ detail.chapter_no }} 章</el-tag>
        <el-tag size="small" :type="detail.capture_level === 'full' ? 'success' : 'warning'">
          {{ detail.capture_level === 'full' ? '全文采集' : '仅元数据' }}
        </el-tag>
        <span class="ca-kv">
          共 {{ detail.block_count }} 块 · 注入 {{ detail.included_count }} · 丢弃 {{ detail.dropped_count }} · {{ detail.total_chars }} 字
        </span>
      </div>
      <div class="ca-meta ca-meta--sub">
        <span>trace_id：{{ detail.trace_id || '-' }}</span>
        <span v-if="detail.batch_id">批次：{{ detail.batch_id }}</span>
        <span v-if="detail.budget_level">预算档：{{ detail.budget_level }}</span>
        <span>{{ fmtTime(detail.created_at) }}</span>
      </div>
      <div v-if="detail.capture_level !== 'full'" class="ca-tip">
        当前为 meta 档：只记录了块名 / 字数 / 是否裁剪，未保存正文。把配置 debug.capture_prompts 设为 full 才能看到每块原文。
      </div>
      <el-collapse v-model="openKeys" class="ca-blocks">
        <el-collapse-item v-for="(b, i) in detail.blocks" :key="i" :name="i">
          <template #title>
            <div class="ca-block-head">
              <span class="ca-block-title">{{ b.title || b.key }}</span>
              <span class="ca-block-key">{{ b.key }}</span>
              <el-tag v-if="!b.included" size="small" type="danger" effect="plain">已丢弃</el-tag>
              <el-tag v-else-if="b.truncated" size="small" type="warning" effect="plain">已截断</el-tag>
              <el-tag v-else size="small" type="success" effect="plain">已注入</el-tag>
              <span class="ca-block-chars">{{ b.chars }} 字</span>
            </div>
          </template>
          <div class="ca-block-body">
            <div v-if="b.reason" class="ca-block-reason">原因：{{ b.reason }}</div>
            <div v-if="b.priority" class="ca-block-priority">优先级：{{ b.priority }}</div>
            <pre v-if="b.content" class="ca-block-content">{{ b.content }}</pre>
            <div v-else class="ca-block-nocontent">（本次采集未保存正文）</div>
          </div>
        </el-collapse-item>
      </el-collapse>
    </div>
    <div v-else class="ca-state">暂无数据</div>
  </el-drawer>
</template>

<script setup>
import { ref, watch } from 'vue'
import { contextAuditApi } from '@/api/contextAudit'

const props = defineProps({
  modelValue: { type: Boolean, default: false },
  auditId: { type: String, default: '' },
})
defineEmits(['update:modelValue'])

const loading = ref(false)
const error = ref('')
const detail = ref(null)
const openKeys = ref([])

const sceneLabel = (s) => ({
  chapter: '章节生成', discussion: '剧情商讨', plan: '篇规划',
  character: '角色创建', ingest: '写后摄取',
}[s] || s || '-')

const fmtTime = (s) => {
  if (!s) return '-'
  const d = new Date(s.endsWith('Z') ? s : s + 'Z')
  return isNaN(d.getTime()) ? s : d.toLocaleString('zh-CN', { hour12: false })
}

const load = async () => {
  if (!props.auditId) return
  loading.value = true
  error.value = ''
  detail.value = null
  openKeys.value = []
  try {
    detail.value = await contextAuditApi.get(props.auditId)
  } catch (e) {
    error.value = '加载失败：' + (e?.message || e?.detail || '未知错误')
  } finally {
    loading.value = false
  }
}

watch(
  () => [props.modelValue, props.auditId],
  ([visible]) => { if (visible) load() },
  { immediate: true }
)
</script>

<style scoped>
.ca-state { padding: 24px; color: #909399; text-align: center; }
.ca-state.is-error { color: #f56c6c; }
.ca-meta { display: flex; align-items: center; flex-wrap: wrap; gap: 6px; margin-bottom: 6px; }
.ca-kv { font-size: 12px; color: #606266; margin-left: 4px; }
.ca-meta--sub { font-size: 12px; color: #909399; gap: 14px; padding-bottom: 10px; border-bottom: 1px solid var(--el-border-color-lighter); }
.ca-tip {
  margin: 10px 0; padding: 8px 10px; font-size: 12px; color: #b88230;
  background: #fdf6ec; border: 1px solid #f5dab1; border-radius: 6px;
}
.ca-blocks { margin-top: 10px; }
.ca-block-head { display: flex; align-items: center; gap: 8px; width: 100%; overflow: hidden; }
.ca-block-title { font-weight: 600; font-size: 13px; color: #303133; flex-shrink: 0; }
.ca-block-key { font-size: 11px; color: #a8abb2; font-family: monospace; flex-shrink: 0; }
.ca-block-chars { font-size: 11px; color: #909399; margin-left: auto; padding-right: 8px; flex-shrink: 0; }
.ca-block-body { padding: 2px 0; }
.ca-block-reason { font-size: 12px; color: #f56c6c; margin-bottom: 4px; }
.ca-block-priority { font-size: 12px; color: #909399; margin-bottom: 4px; }
.ca-block-content {
  margin: 0; padding: 10px; background: #f7f8fa; border: 1px solid var(--el-border-color-lighter);
  border-radius: 6px; font-size: 12px; line-height: 1.6; white-space: pre-wrap;
  word-break: break-word; max-height: 360px; overflow-y: auto; font-family: inherit;
}
.ca-block-nocontent { font-size: 12px; color: #c0c4cc; font-style: italic; }
</style>
