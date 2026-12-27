<template>
  <div class="cav">
    <div class="cav-head">
      <h3 class="cav-title">上下文审计</h3>
      <div class="cav-tools">
        <span class="cav-capture-label">采集档位</span>
        <el-select
          v-model="captureLevel"
          size="small"
          style="width: 150px"
          :loading="savingCapture"
          @change="onCaptureChange"
        >
          <el-option label="关闭（不记录）" value="off" />
          <el-option label="meta（只记元数据）" value="meta" />
          <el-option label="full（含块正文）" value="full" />
        </el-select>
        <el-select v-model="scene" size="small" style="width: 130px" @change="reload">
          <el-option label="全部场景" value="" />
          <el-option label="章节生成" value="chapter" />
          <el-option label="剧情商讨" value="discussion" />
          <el-option label="篇规划" value="plan" />
          <el-option label="角色创建" value="character" />
          <el-option label="写后摄取" value="ingest" />
        </el-select>
        <el-button size="small" :loading="loading" @click="load">刷新</el-button>
      </div>
    </div>

    <div v-if="!store.currentNovelId" class="cav-empty">请先在左侧选择一本小说</div>
    <template v-else>
      <el-table
        v-loading="loading"
        :data="items"
        size="small"
        empty-text="暂无审计记录——采集档位默认关闭，请把右上角「采集档位」切到 meta 或 full 后重新生成一章"
      >
        <el-table-column label="时间" width="160">
          <template #default="{ row }">{{ fmtTime(row.created_at) }}</template>
        </el-table-column>
        <el-table-column label="场景" width="90">
          <template #default="{ row }">{{ sceneLabel(row.scene) }}</template>
        </el-table-column>
        <el-table-column label="章" width="76">
          <template #default="{ row }">{{ row.chapter_no ? `第${row.chapter_no}章` : '-' }}</template>
        </el-table-column>
        <el-table-column label="块（注入/丢弃）" width="130">
          <template #default="{ row }">{{ row.included_count }} / {{ row.dropped_count }}</template>
        </el-table-column>
        <el-table-column label="字数" prop="total_chars" width="86" />
        <el-table-column label="耗时" width="86">
          <template #default="{ row }">{{ fmtSec(row.duration_ms) }}</template>
        </el-table-column>
        <el-table-column label="首字" width="86">
          <template #default="{ row }">{{ fmtSec(row.ttft_ms) }}</template>
        </el-table-column>
        <el-table-column label="状态" width="92">
          <template #default="{ row }">
            <el-tag v-if="row.status" size="small" :type="statusType(row.status)">{{ statusLabel(row.status) }}</el-tag>
            <span v-else>-</span>
          </template>
        </el-table-column>
        <el-table-column label="采集档" prop="capture_level" width="86" />
        <el-table-column label="trace_id" prop="trace_id" min-width="120" />
        <el-table-column label="批次" prop="batch_id" width="150" show-overflow-tooltip />
        <el-table-column label="操作" width="80" fixed="right">
          <template #default="{ row }">
            <el-button size="small" text type="primary" @click="openDetail(row)">查看</el-button>
          </template>
        </el-table-column>
      </el-table>
      <div class="cav-pager">
        <el-pagination
          background
          layout="total, prev, pager, next"
          :total="total"
          :page-size="PAGE"
          :current-page="page"
          @current-change="onPage"
        />
      </div>
    </template>

    <ContextAuditDrawer v-model="drawerVisible" :audit-id="drawerId" />
  </div>
</template>

<script setup>
import { ref, watch, onMounted } from 'vue'
import { ElMessage } from 'element-plus'
import { useProjectStore } from '@/store/project'
import { contextAuditApi } from '@/api/contextAudit'
import { assistApi } from '@/api/assist'
import ContextAuditDrawer from '@/components/ContextAuditDrawer.vue'

const store = useProjectStore()
const PAGE = 50

const scene = ref('')
const items = ref([])
const total = ref(0)
const page = ref(1)
const loading = ref(false)
const drawerVisible = ref(false)
const drawerId = ref('')
const captureLevel = ref('off')
const savingCapture = ref(false)

const loadCaptureLevel = async () => {
  try {
    const res = await assistApi.getConfig()
    captureLevel.value = res?.values?.['debug.capture_prompts'] || 'off'
  } catch { /* 读取失败保持默认 off */ }
}

const onCaptureChange = async (val) => {
  savingCapture.value = true
  try {
    await assistApi.updateConfig({ 'debug.capture_prompts': val })
    ElMessage.success(val === 'off' ? '已关闭上下文采集' : `已开启上下文采集（${val}），重新生成章节后即可查看`)
  } catch {
    await loadCaptureLevel()
  } finally {
    savingCapture.value = false
  }
}

const sceneLabel = (s) => ({
  chapter: '章节生成', discussion: '剧情商讨', plan: '篇规划',
  character: '角色创建', ingest: '写后摄取',
}[s] || s || '-')

const statusLabel = (s) => ({
  ok: '正常', error: '失败', repetition_stopped: '复读中断', no_model: '未配置模型',
}[s] || s || '-')

const statusType = (s) => ({
  ok: 'success', error: 'danger', repetition_stopped: 'warning', no_model: 'info',
}[s] || 'info')

const fmtSec = (ms) => (ms === null || ms === undefined ? '-' : `${(ms / 1000).toFixed(1)}s`)

const fmtTime = (s) => {
  if (!s) return '-'
  const d = new Date(s.endsWith('Z') ? s : s + 'Z')
  return isNaN(d.getTime()) ? s : d.toLocaleString('zh-CN', { hour12: false })
}

const load = async () => {
  if (!store.currentNovelId) return
  loading.value = true
  try {
    const res = await contextAuditApi.list(store.currentNovelId, {
      scene: scene.value || undefined,
      limit: PAGE,
      offset: (page.value - 1) * PAGE,
    })
    items.value = res?.items || []
    total.value = res?.total || 0
  } catch {
    items.value = []
    total.value = 0
  } finally {
    loading.value = false
  }
}

const reload = () => { page.value = 1; load() }
const onPage = (p) => { page.value = p; load() }
const openDetail = (row) => { drawerId.value = row.id; drawerVisible.value = true }

watch(() => store.currentNovelId, reload)
onMounted(() => { load(); loadCaptureLevel() })
</script>

<style scoped>
.cav { background: #fff; border: 1px solid var(--el-border-color-light); border-radius: 8px; padding: 16px; }
.cav-head { display: flex; align-items: center; justify-content: space-between; margin-bottom: 12px; }
.cav-title { margin: 0; font-size: 16px; color: #303133; }
.cav-tools { display: flex; align-items: center; gap: 8px; }
.cav-capture-label { font-size: 12px; color: #909399; }
.cav-empty { padding: 40px; text-align: center; color: #909399; }
.cav-pager { display: flex; justify-content: flex-end; margin-top: 12px; }
</style>
