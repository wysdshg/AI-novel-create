<template>
  <div class="plan-page">
    <!-- 页头 -->
    <div class="pv-head">
      <h2 class="pv-title">篇规划</h2>
      <p class="pv-sub">
        以「篇」（8~15 章）为单位做结构规划：模板检索生成计划 → 向量选角 →
        新角色引入单确认 → 篇间交接检查，拍板后逐章生成时按行注入任务。
      </p>
    </div>

    <!-- 选择条 -->
    <div class="pv-bar">
      <el-select
        v-model="novelId"
        placeholder="选择作品"
        style="width: 220px"
        @change="onNovelChange"
      >
        <el-option v-for="n in store.novels" :key="n.id" :label="n.name" :value="n.id" />
      </el-select>
      <el-select
        v-model="articleId"
        placeholder="选择篇"
        style="width: 260px"
        :disabled="!novelId"
        @change="onArticleChange"
      >
        <el-option v-for="a in articleOptions" :key="a.id" :label="a.label" :value="a.id" />
      </el-select>

      <el-button type="primary" :disabled="!novelId || !articleId" @click="genVisible = true">
        <el-icon><MagicStick /></el-icon> 生成计划
      </el-button>

      <!-- 7.5 批量生成入口：拍板后才亮 -->
      <el-button
        v-if="locked && rows.length"
        type="success"
        :disabled="batch.active || batch.starting"
        @click="startBatch()"
      >
        <el-icon><VideoPlay /></el-icon>
        {{ batchResumeLabel }}
      </el-button>

      <template v-if="plan">
        <el-tag :type="plan.status === 'confirmed' ? 'success' : 'info'" effect="plain">
          {{ plan.status === 'confirmed' ? '已拍板' : '草稿' }}
        </el-tag>
        <el-tag v-for="t in plan.template_names" :key="t" effect="plain" type="warning" size="small">
          {{ t }}
        </el-tag>
        <span v-if="plan.origin" class="pv-origin">{{ originLabel(plan.origin) }}</span>
      </template>
    </div>

    <!-- 空态 -->
    <el-empty v-if="!novelId" description="先在左侧选择一本小说（或在此选择）" />
    <el-empty v-else-if="!articleOptions.length" description="当前作品还没有「篇」，先在侧栏的小说下添加" />
    <el-empty v-else-if="!articleId" description="选择一个篇，查看 / 生成它的章节计划" />
    <el-empty v-else-if="!plan" description="该篇还没有计划 —— 点上方「生成计划」开始">
      <el-button type="primary" @click="genVisible = true">生成计划</el-button>
    </el-empty>

    <template v-else>
      <!-- 批量生成面板（7.5）：逐章循环生成整篇，每章落库 + 章对话线程留痕 -->
      <div v-if="batchVisible" class="pv-section pv-batch">
        <div class="pv-section-head">
          <h3 class="pv-section-title">
            本篇批量生成（{{ batchDoneCount }} / {{ rows.length }} 章）
            <el-tag v-if="batch.active" type="primary" effect="light" size="small">
              {{ batch.paused ? '将在本章完成后暂停' : '生成中…' }}
            </el-tag>
            <el-tag v-else-if="batchPausedTag" type="warning" effect="plain" size="small">已暂停</el-tag>
          </h3>
          <div class="pv-section-actions">
            <el-button v-if="batch.active" size="small" :disabled="batch.paused" @click="pauseBatch">
              暂停（本章跑完停）
            </el-button>
            <el-button
              v-if="batch.active || batchPausedTag"
              size="small"
              type="danger"
              plain
              @click="stopBatch"
            >
              终止
            </el-button>
            <el-button v-if="batchFailedCount" size="small" type="warning" plain :disabled="batch.active"
                       @click="retryFailed">
              重试失败（{{ batchFailedCount }}）
            </el-button>
          </div>
        </div>

        <el-table :data="batchRows" size="small" border class="pv-table">
          <el-table-column label="#" width="46" align="center">
            <template #default="{ row }">{{ row.no }}</template>
          </el-table-column>
          <el-table-column label="节拍" width="130">
            <template #default="{ row }">{{ row.beat || '—' }}</template>
          </el-table-column>
          <el-table-column label="状态" width="150">
            <template #default="{ row }">
              <el-tag v-if="row._st === 'preset'" size="small" type="info" effect="plain">已有（跳过）</el-tag>
              <el-tag v-else-if="row._st === 'running'" size="small" type="primary" effect="light">生成中…</el-tag>
              <el-tag v-else-if="row._st === 'done'" size="small" type="success" effect="plain">
                完成{{ row._words ? ` · ${row._words} 字` : '' }}
              </el-tag>
              <el-tooltip v-else-if="row._st === 'failed'" :content="row._error || '生成失败'" placement="top">
                <el-tag size="small" type="danger" effect="plain">失败（悬停看原因）</el-tag>
              </el-tooltip>
              <span v-else class="pv-batch-idle">待生成</span>
            </template>
          </el-table-column>
          <el-table-column label="备注" min-width="180">
            <template #default="{ row }">
              <span v-if="row._note" class="pv-batch-note">{{ row._note }}</span>
              <span v-else-if="row._st === 'done' && row._chapterId" class="pv-batch-note">已存入本篇 · 章对话已留痕</span>
            </template>
          </el-table-column>
          <el-table-column label="操作" width="100" align="center">
            <template #default="{ $index }">
              <el-button
                v-if="$index === batch.currentIndex && batch.active"
                size="small" text type="danger" @click="stopBatch"
              >
                停止本章
              </el-button>
              <el-button
                v-else-if="['failed'].includes(batchRows[$index]._st) && !batch.active"
                size="small" text type="primary" @click="retryOne($index)"
              >
                重试本行
              </el-button>
            </template>
          </el-table-column>
        </el-table>

        <!-- 当前章流式正文 -->
        <div v-if="batch.active && batch.streamText" class="pv-batch-stream">
          <div class="pv-batch-stream-title">
            正在生成：第 {{ currentRow?.no }} 行 · {{ currentRow?.beat || '' }}
          </div>
          <pre ref="streamBox" class="pv-batch-stream-text">{{ batch.streamText }}</pre>
        </div>
      </div>

      <!-- 连续性警告（7.3.5） -->
      <el-alert
        v-if="carryoverNames.length"
        type="warning"
        :closable="false"
        class="pv-alert"
      >
        <template #title>
          篇间交接：这些角色在上篇末尾在场，本篇计划里没有任何交代 ——
          建议三选一：交代离场 / 安排出场 / 确认忽略
        </template>
        <div class="pv-carry-list">
          <el-tag
            v-for="name in carryoverNames"
            :key="name"
            type="warning"
            effect="light"
            class="pv-carry-tag"
          >
            {{ name }}
            <span v-if="carryoverChapters[name] != null" class="pv-carry-ch">
              最后出场：第{{ carryoverChapters[name] }}章
            </span>
          </el-tag>
        </div>
      </el-alert>

      <!-- 回归理由材料包 -->
      <el-collapse v-if="reentryList.length" class="pv-reentry">
        <el-collapse-item :title="`回归理由材料包（${reentryList.length} 个蛰伏/离场角色被本篇召回）`">
          <div v-for="m in reentryList" :key="m.character_id" class="pv-reentry-card">
            <div class="pv-reentry-head">
              <b>{{ m.name }}</b>
              <el-tag size="small" :type="priorityType(m.priority)" effect="plain">
                {{ priorityLabel(m.priority) }}
              </el-tag>
              <span v-if="m.last_seen_chapter != null" class="pv-reentry-meta">
                最后出场：第{{ m.last_seen_chapter }}章
              </span>
            </div>
            <ul v-if="(m.foreshadows || []).length" class="pv-reentry-list">
              <li v-for="(f, i) in m.foreshadows" :key="'f' + i">
                【未回收伏笔】{{ f.description || f.summary || JSON.stringify(f) }}
              </li>
            </ul>
            <ul v-if="(m.world_events || []).length" class="pv-reentry-list">
              <li v-for="(w, i) in m.world_events" :key="'w' + i">
                【缺席期事件】{{ w.summary || JSON.stringify(w) }}
              </li>
            </ul>
            <div v-if="!(m.foreshadows || []).length && !(m.world_events || []).length" class="pv-reentry-none">
              暂无现成材料 —— 需要纯新编回归理由（质量最差，建议补伏笔后重算）
            </div>
          </div>
        </el-collapse-item>
      </el-collapse>

      <!-- 计划表格 -->
      <div class="pv-section">
        <div class="pv-section-head">
          <h3 class="pv-section-title">章节计划（{{ plan.lines.length }} 行）</h3>
          <div class="pv-section-actions">
            <el-button
              :disabled="plan.status === 'confirmed'"
              @click="savePlan"
            >
              <el-icon><Check /></el-icon> 保存修改
            </el-button>
            <el-button
              type="primary"
              :disabled="plan.status === 'confirmed'"
              @click="confirmPlan"
            >
              <el-icon><Stamp /></el-icon> 拍板确认
            </el-button>
          </div>
        </div>
        <el-alert
          v-if="droppedTips.length"
          type="info"
          :closable="true"
          class="pv-alert"
        >
          <template #title>
            超过每篇 3 个新角色限额，以下引入单被剔除：{{ droppedTips.join('、') }}
          </template>
        </el-alert>

        <el-table :data="rows" border stripe class="pv-table" size="small">
          <el-table-column label="#" width="46" align="center">
            <template #default="{ row }">{{ row.no }}</template>
          </el-table-column>
          <el-table-column label="节拍" width="120">
            <template #default="{ row }">
              <el-input v-model="row.beat" size="small" :disabled="locked" />
            </template>
          </el-table-column>
          <el-table-column label="剧情概要" min-width="260">
            <template #default="{ row }">
              <el-input
                v-model="row.summary"
                size="small"
                type="textarea"
                :rows="2"
                autosize
                :disabled="locked"
              />
            </template>
          </el-table-column>
          <el-table-column label="召回角色" width="150">
            <template #default="{ row }">
              <div class="pv-tags">
                <el-tag v-for="c in splitNames(row._recall)" :key="c" size="small" effect="plain">
                  {{ c }}
                </el-tag>
              </div>
              <el-input
                v-model="row._recall"
                size="small"
                placeholder="逗号分隔"
                :disabled="locked"
              />
            </template>
          </el-table-column>
          <el-table-column label="新角色" width="150">
            <template #default="{ row }">
              <div class="pv-tags">
                <el-tag v-for="c in splitNames(row._new)" :key="c" size="small" type="warning" effect="plain">
                  {{ c }}
                </el-tag>
              </div>
              <el-input
                v-model="row._new"
                size="small"
                placeholder="逗号分隔"
                :disabled="locked"
              />
            </template>
          </el-table-column>
          <el-table-column label="字数" width="90">
            <template #default="{ row }">
              <el-input-number v-model="row.target_words" size="small" :min="200" :step="100"
                               controls-position="right" :disabled="locked" style="width: 100%" />
            </template>
          </el-table-column>
          <el-table-column label="钩子" min-width="140">
            <template #default="{ row }">
              <el-input v-model="row.hook" size="small" :disabled="locked" />
            </template>
          </el-table-column>
          <el-table-column label="操作" width="110" align="center" fixed="right">
            <template #default="{ row }">
              <el-button size="small" text type="primary" :loading="row._refining"
                         @click="refineRow(row)">
                AI 改这行
              </el-button>
            </template>
          </el-table-column>
        </el-table>
      </div>

      <!-- 选角面板（7.3） -->
      <div ref="castingSection" class="pv-section">
        <div class="pv-section-head">
          <h3 class="pv-section-title">角色选角（{{ castings.length }} 个槽位）</h3>
          <div class="pv-section-actions">
            <el-button size="small" :loading="recomputing" @click="recomputeCasting">
              <el-icon><Refresh /></el-icon> 重算选角
            </el-button>
          </div>
        </div>
        <el-alert
          v-if="unmatchedSlots.length"
          type="info"
          :closable="false"
          class="pv-alert"
        >
          <template #title>
            {{ unmatchedSlots.length }} 个槽位没有匹配到角色（{{ unmatchedSlots.join('、') }}）——
            可在下方手动指定，或与「新角色引入单」关联（引入单是来补这些空位的）
          </template>
        </el-alert>

        <div class="pv-cast-grid">
          <div
            v-for="c in castings"
            :key="c.id"
            class="pv-cast-card"
            :class="{ 'is-empty': !c.character_id, 'is-manual': c.source === 'manual' }"
          >
            <div class="pv-cast-slot">
              <b>{{ c.slot }}</b>
              <el-tag v-if="c.source === 'manual'" size="small" type="success" effect="plain">手改</el-tag>
              <el-tag v-if="c.needs_reentry_note" size="small" type="warning" effect="plain">
                需回归理由
              </el-tag>
            </div>
            <div class="pv-cast-desc">{{ c.slot_desc || '—' }}</div>
            <div class="pv-cast-role">
              <template v-if="c.character_name">
                <span class="pv-cast-name">{{ c.character_name }}</span>
                <el-button size="small" text type="danger" @click="clearSlot(c)">清空</el-button>
              </template>
              <span v-else class="pv-cast-name is-none">未匹配</span>
            </div>
            <div v-if="c.score != null" class="pv-cast-score">
              <div class="pv-cast-score-bar">
                <div class="pv-cast-score-fill" :style="scoreStyle(c.score)"></div>
                <div class="pv-cast-score-thresh" title="自动匹配阈值 0.58"></div>
              </div>
              <span class="pv-cast-score-num">{{ c.score.toFixed(3) }}</span>
            </div>
            <el-select
              :model-value="c.character_id || ''"
              size="small"
              filterable
              placeholder="手动指定角色"
              class="pv-cast-select"
              @change="(cid) => setSlot(c, cid)"
            >
              <el-option label="（清空槽位）" value="" />
              <el-option v-for="ch in characters" :key="ch.id" :label="ch.name" :value="ch.id" />
            </el-select>
          </div>
          <el-empty v-if="!castings.length" description="没有选角记录（老模板没有 cast 槽位，或计划生成时未匹配）" />
        </div>
      </div>

      <!-- 新角色引入单面板（7.3.5） -->
      <div class="pv-section">
        <div class="pv-section-head">
          <h3 class="pv-section-title">新角色引入单（{{ plannedChars.length }} 条）</h3>
          <el-radio-group v-model="pcFilter" size="small">
            <el-radio-button value="all">全部</el-radio-button>
            <el-radio-button value="pending">待确认</el-radio-button>
            <el-radio-button value="confirmed">已建卡</el-radio-button>
            <el-radio-button value="dismissed">已忽略</el-radio-button>
          </el-radio-group>
        </div>
        <el-alert
          v-if="unboundPlanned.length"
          type="warning"
          :closable="false"
          class="pv-alert"
        >
          <template #title>
            {{ unboundPlanned.length }} 条引入单未绑定功能位 —— 绑定后才知道「这个新角色是来干什么的」
          </template>
        </el-alert>

        <el-table :data="filteredPlanned" border size="small" class="pv-table">
          <el-table-column label="角色名" width="130">
            <template #default="{ row }">
              <b>{{ row.name }}</b>
            </template>
          </el-table-column>
          <el-table-column label="状态" width="90" align="center">
            <template #default="{ row }">
              <el-tag size="small" :type="pcStatusType(row.status)" effect="plain">
                {{ pcStatusLabel(row.status) }}
              </el-tag>
            </template>
          </el-table-column>
          <el-table-column label="绑定功能位" min-width="180">
            <template #default="{ row }">
              <el-select
                :model-value="row.slot || ''"
                size="small"
                :disabled="row.status !== 'pending'"
                placeholder="选择槽位（或留空）"
                @change="(slot) => bindSlot(row, slot)"
              >
                <el-option label="（不绑定）" value="" />
                <el-option v-for="s in slotOptions" :key="s" :label="s" :value="s" />
              </el-select>
            </template>
          </el-table-column>
          <el-table-column label="首登场" width="110" align="center">
            <template #default="{ row }">
              <span>第 {{ row.first_appearance }} 行</span>
              <el-tooltip content="篇内行号（该章尚未写出，无全局章号）；建卡后真实出场章由写后摄取派生" placement="top">
                <el-icon class="pv-q"><QuestionFilled /></el-icon>
              </el-tooltip>
            </template>
          </el-table-column>
          <el-table-column label="角色卡回链" width="110" align="center">
            <template #default="{ row }">
              <span v-if="row.character_id" class="pv-linked">已建卡</span>
              <span v-else class="pv-unlinked">—</span>
            </template>
          </el-table-column>
          <el-table-column label="操作" width="170" align="center" fixed="right">
            <template #default="{ row }">
              <template v-if="row.status === 'pending'">
                <el-button size="small" type="primary" @click="openConfirmChar(row)">确认建卡</el-button>
                <el-button size="small" text type="info" @click="dismissPlanned(row)">忽略</el-button>
              </template>
              <el-button
                v-else-if="row.status === 'dismissed'"
                size="small"
                text
                @click="restorePlanned(row)"
              >
                恢复待确认
              </el-button>
              <span v-else class="pv-linked">—</span>
            </template>
          </el-table-column>
        </el-table>
      </div>
    </template>

    <!-- 生成计划弹窗 -->
    <el-dialog v-model="genVisible" title="生成本篇章计划" width="560px">
      <el-form label-width="90px">
        <el-form-item label="参考模板">
          <el-select
            v-model="genForm.template_id"
            filterable
            clearable
            placeholder="自动匹配（留空则按口述或卷概要检索骨架）"
            style="width: 100%"
            :loading="skeletonLoading"
          >
            <el-option v-for="t in skeletonOptions" :key="t.id" :label="t.name" :value="t.id">
              <div class="pv-tpl-opt">
                <span class="pv-tpl-name">{{ t.name }}</span>
                <span class="pv-tpl-sub">{{ t.logline || '' }}</span>
              </div>
            </el-option>
          </el-select>
          <span class="pv-gen-tip">选定后锁定该骨架，跳过检索；留空由系统匹配</span>
        </el-form-item>
        <div v-if="noOverviewWarn" class="pv-gen-warn">
          本篇无卷概览/篇概览，自动匹配可能不准 —— 建议写句口述，或到「概览」页补写
        </div>
        <el-form-item label="口述要求">
          <el-input v-model="genForm.hint" type="textarea" :rows="3"
                    placeholder="可选。最高优先级，例如：主角在这篇要突破，反派第一次正面出场" />
          <div class="pv-hint-tools">
            <el-button size="small" :loading="refiningHint" @click="doRefineHint">
              {{ hintBtnLabel }}
            </el-button>
            <span class="pv-gen-tip">{{ refiningHint ? '8B 正在拟口述…' : '先出一句口述，填回这里由你改' }}</span>
          </div>
        </el-form-item>
        <el-form-item label="章数">
          <el-input-number v-model="genForm.n_chapters" :min="2" :max="40" />
        </el-form-item>
        <el-form-item label="跳过模板">
          <el-switch v-model="genForm.force_free" />
          <span class="pv-gen-tip">开启后不做模板检索，完全自由规划</span>
        </el-form-item>
      </el-form>
      <template #footer>
        <el-button @click="genVisible = false">取消</el-button>
        <el-button type="primary" :loading="generating" @click="doGenerate">
          {{ generating ? '生成中（模型规划，约 1~2 分钟）…' : '开始生成' }}
        </el-button>
      </template>
    </el-dialog>

    <!-- 确认建卡弹窗 -->
    <el-dialog v-model="confirmCharVisible" title="确认引入 → 建卡进角色库" width="520px">
      <div class="pv-confirm-name">
        新角色：<b>{{ confirmingRow?.name }}</b>
        <template v-if="confirmingRow?.slot">（{{ confirmingRow.slot }}）</template>
      </div>
      <!-- S1（03 §8.5）：功能位参考卡 —— 原型库 top-3，只作尺度参照；无命中整块隐藏 -->
      <div v-if="archetypeCards.length" class="pv-archetype-box">
        <div class="pv-archetype-title">功能位参考（来自套路库的原型）</div>
        <div v-for="(a, i) in archetypeCards" :key="i" class="pv-archetype-card">
          <div class="pv-archetype-text">{{ a.text }}</div>
          <div class="pv-archetype-foot">
            <span v-if="a.template" class="pv-archetype-src">出自：{{ a.template }}</span>
            <el-button size="small" text type="primary" @click="useArchetypeDraft(a)">用作草稿</el-button>
          </div>
        </div>
        <div class="pv-archetype-guard">只参考功能位与性格强度，具体设定请本书自创</div>
      </div>
      <el-form label-width="90px">
        <el-form-item label="角色类型">
          <el-input v-model="confirmForm.role_type" placeholder="配角 / 反派 / 引路人…（默认配角）" />
        </el-form-item>
        <el-form-item label="性格">
          <el-input v-model="confirmForm.personality" placeholder="可选" />
        </el-form-item>
        <el-form-item label="背景">
          <el-input v-model="confirmForm.background" type="textarea" :rows="2" placeholder="可选" />
        </el-form-item>
        <el-form-item label="简介">
          <el-input
            v-model="confirmForm.brief"
            type="textarea" :rows="2"
            :placeholder="confirmingRow?.slot ? `补「${confirmingRow.slot}」功能位的新角色` : '可选'"
          />
        </el-form-item>
      </el-form>
      <template #footer>
        <el-button @click="confirmCharVisible = false">取消</el-button>
        <el-button type="primary" :loading="confirming" @click="doConfirmChar">确认建卡</el-button>
      </template>
    </el-dialog>
  </div>
</template>

<script setup>
import { computed, onMounted, ref, reactive, nextTick, watch } from 'vue'
import { ElMessage, ElMessageBox } from 'element-plus'
import { useProjectStore } from '@/store/project'
import { planApi } from '@/api/plan'
import { plotTemplateApi } from '@/api/plotTemplate'
import { castingApi } from '@/api/casting'
import { characterApi } from '@/api/database'
import { chapterApi, generateChapterStream } from '@/api/chapter'
import { discussionAppend } from '@/api/discussion'

const store = useProjectStore()

// —— 选择状态（与 store 双向同步：进页面带出侧栏已选的小说/篇） ——
const novelId = ref(store.currentNovelId || '')
const articleId = ref(store.currentArticle?.id || '')

const plan = ref(null)
const castings = ref([])
const plannedChars = ref([])
const characters = ref([])          // 本书角色（手改选角 / 确认建卡回显用）
const pcFilter = ref('all')

const generating = ref(false)
const recomputing = ref(false)
const confirming = ref(false)
const genVisible = ref(false)
const refiningHint = ref(false)
const confirmCharVisible = ref(false)
const confirmingRow = ref(null)
const archetypeCards = ref([])   // S1：建卡弹窗的「功能位参考」卡（原型库 top-3）
const droppedTips = ref([])

// F9b 四分支：参考模板下拉的选项 = 现役情节骨架（角色模板不参与篇规划检索）
const skeletonOptions = ref([])
const skeletonLoading = ref(false)

const genForm = reactive({ hint: '', n_chapters: 8, force_free: false, template_id: '' })
const confirmForm = reactive({ role_type: '', personality: '', background: '', brief: '' })

// 有底稿（作者已写了口述）才让 8B 扩写；空着就让它依据骨架与前情代写。
// 按钮文案跟着 mode 走：一句空口述无从"增强"，写「AI 增强口述」会骗人。
const hintMode = computed(() => (genForm.hint.trim() ? 'enhance' : 'draft'))
const hintBtnLabel = computed(() => (hintMode.value === 'enhance' ? 'AI 增强口述' : 'AI 帮我写口述'))

// 无口述时自动匹配的主查询 = 卷概览 > 篇概览 > 篇名（DEV-F9c）。篇名在本项目常是「第一篇」
// 这类空洞词，两者都没料就先提醒作者，别让离谱召回看起来像系统坏了。
const noOverviewWarn = computed(() => {
  for (const v of store.structure.volumes || []) {
    const a = (v.articles || []).find((x) => x.id === articleId.value)
    if (!a) continue
    return !(v.summary || '').trim() && !(a.summary || '').trim()
  }
  return false
})

const MIN_SCORE = 0.58   // 与后端 casting_crud 同源（标定表 outputs/选角阈值标定.md）

const locked = computed(() => plan.value?.status === 'confirmed')
const castingSection = ref(null)

// 篇选项：当前小说结构下的所有篇（跨卷）
const articleOptions = computed(() => {
  const out = []
  for (const vol of store.structure.volumes || []) {
    for (const a of vol.articles || []) out.push({ id: a.id, label: `${vol.name} / ${a.name}` })
  }
  return out
})

// —— 连续性数据（7.3.5，plan JSON 里带出） ——
// ⚠️ carryover_names 是**生成时刻的快照**（08-B4②）：用户随后改计划把某人安排出场
// （或手改行内出场者），横幅还喊「本篇计划里没有任何交代」就是误报。
// → 按**当前计划行**实时过滤：名字出现在任意行的安排出场/新角色里即视为已交代。
const scheduledNames = computed(() => {
  const s = new Set()
  for (const r of rows.value) {
    for (const n of splitNames(r._recall)) s.add(n)
    for (const n of splitNames(r._new)) s.add(n)
  }
  return s
})
const carryoverNames = computed(() =>
  (plan.value?.carryover?.carryover_names || [])
    .filter((n) => !scheduledNames.value.has(n)))
const carryoverChapters = computed(() => {
  const map = {}
  for (const c of plan.value?.carryover?.last_chapters || []) {
    if (c?.name) map[c.name] = c.chapter_no
  }
  return map
})
const reentryList = computed(() => plan.value?.reentry_materials || [])

// —— casting 派生 ——
const unmatchedSlots = computed(() =>
  castings.value.filter((c) => !c.character_id).map((c) => c.slot)
)
const slotOptions = computed(() => castings.value.map((c) => c.slot))
const unboundPlanned = computed(() =>
  plannedChars.value.filter((p) => p.status === 'pending' && !p.slot)
)
const filteredPlanned = computed(() =>
  pcFilter.value === 'all'
    ? plannedChars.value
    : plannedChars.value.filter((p) => p.status === pcFilter.value)
)

// —— 计划行编辑态（deep copy + 逗号分隔辅助字段） ——
const rows = ref([])
function hydrateRows(lines) {
  rows.value = (lines || []).map((l) => ({
    ...l,
    _new: (l.new_chars || []).join('，'),
    _recall: (l.recall_chars || []).join('，'),
    _refining: false,
  }))
}
function collectRows() {
  return rows.value.map((r) => ({
    no: r.no,
    beat: (r.beat || '').trim(),
    summary: (r.summary || '').trim(),
    new_chars: splitNames(r._new),
    recall_chars: splitNames(r._recall),
    target_words: r.target_words || 2000,
    hook: (r.hook || '').trim(),
    template_ref: r.template_ref || '',
  }))
}
const splitNames = (s) =>
  String(s || '').split(/[，,、]/).map((x) => x.trim()).filter(Boolean)

// —— 加载 ——
async function loadAll() {
  if (!novelId.value || !articleId.value) {
    plan.value = null
    castings.value = []
    plannedChars.value = []
    return
  }
  try {
    const [p, c, pc, ch] = await Promise.all([
      planApi.get(novelId.value, articleId.value),
      castingApi.list(novelId.value, articleId.value),
      planApi.listPlannedChars(novelId.value, articleId.value),
      characterApi.list(novelId.value),
    ])
    plan.value = p
    hydrateRows(p?.lines)
    castings.value = Array.isArray(c) ? c : (c?.castings || [])
    plannedChars.value = Array.isArray(pc) ? pc : (pc?.items || [])
    characters.value = Array.isArray(ch) ? ch : (ch?.items || [])
    droppedTips.value = []
  } catch { /* 拦截器已报错 */ }
}

async function onNovelChange(id) {
  if (guardBatchBusy()) {
    novelId.value = store.currentNovelId   // 回弹选择器
    return
  }
  if (id !== store.currentNovelId) {
    await store.selectNovel(id)
  }
  articleId.value = ''
  plan.value = null
  castings.value = []
  plannedChars.value = []
}

onMounted(() => {
  // 侧栏已选小说时确保结构已加载（刷新页面后 store 从 localStorage 恢复，结构可能还没拉）
  if (novelId.value) {
    store.loadStructure(novelId.value).finally(() => {
      if (articleId.value) loadAll()
    })
  }
})

// —— 生成 ——
// 参考模板下拉：打开弹窗时才拉现役骨架池（进页面不预支这一次请求）
async function loadSkeletons() {
  if (skeletonOptions.value.length) return
  skeletonLoading.value = true
  try {
    const r = await plotTemplateApi.list({ scale: 'arc', status: 'active' })
    const arr = Array.isArray(r) ? r : (r?.items || [])
    skeletonOptions.value = arr.map((t) => ({ id: t.id, name: t.name, logline: t.logline || '' }))
  } catch { /* 拦截器已报错 */ } finally {
    skeletonLoading.value = false
  }
}

// docs/04 C6：el-dialog 默认不销毁内部状态 → 每次打开复位「跳过模板」开关，
// 否则作者会带着上次的自由规划无感知生成出 free 计划。
watch(genVisible, (v) => {
  if (!v) return
  genForm.force_free = false
  loadSkeletons()
})

// 8B 口述增强/代写（F9b 定稿取舍：产物必须回到口述框可见可改，不做隐藏管道）
async function doRefineHint() {
  refiningHint.value = true
  try {
    const r = await planApi.refineHint(novelId.value, articleId.value, {
      mode: hintMode.value,
      hint: genForm.hint,
      template_id: genForm.template_id || null,
    })
    const text = String(r?.hint || '').trim()
    if (!text) {
      ElMessage.warning('8B 没给出口述 —— 可以手写，或换个骨架再试一次')
      return
    }
    genForm.hint = text
    ElMessage.success('口述已填进输入框，改满意了再点开始生成')
  } catch { /* 拦截器已报错，手动生成不受影响 */ } finally {
    refiningHint.value = false
  }
}

async function doGenerate() {
  generating.value = true
  try {
    await planApi.generate(novelId.value, articleId.value, {
      hint: genForm.hint,
      n_chapters: genForm.n_chapters,
      force_free: genForm.force_free,
      template_id: genForm.template_id || null,
    })
    genVisible.value = false
    genForm.hint = ''
    await loadAll()
    ElMessage.success('计划已生成 —— 记得检查选角与引入单后拍板')
  } catch { /* 拦截器已报错 */ } finally {
    generating.value = false
  }
}

// —— 行级编辑 / 拍板 ——
async function savePlan() {
  try {
    const r = await planApi.save(novelId.value, articleId.value, collectRows(), plan.value.notes)
    droppedTips.value = r?.new_chars_dropped || []
    await loadAll()
    ElMessage.success('已保存')
  } catch { /* 拦截器已报错 */ }
}

async function confirmPlan() {
  try {
    await ElMessageBox.confirm(
      '拍板后计划进入 confirmed 状态，逐章生成时按行注入任务；表格将锁定（需再改动请另起计划）。',
      '拍板确认',
      { type: 'warning', confirmButtonText: '拍板', cancelButtonText: '再看看' }
    )
  } catch { return }
  try {
    await planApi.confirm(novelId.value, articleId.value)
    await loadAll()
    ElMessage.success('已拍板')
  } catch { /* 拦截器已报错 */ }
}

async function refineRow(row) {
  let instruction = ''
  try {
    const r = await ElMessageBox.prompt(
      `对第 ${row.no} 行的修改要求（只改这一行，其余行原样）`,
      'AI 改这行',
      { inputPlaceholder: '例：把冲突强度加大，加入反派第一次正面出手', inputPattern: /\S+/,
        inputErrorMessage: '要求不能为空' }
    )
    instruction = r?.value?.trim()
  } catch { return }
  row._refining = true
  try {
    const res = await planApi.refineLine(novelId.value, articleId.value, row.no, instruction)
    const nl = res?.line || {}
    row.beat = nl.beat || row.beat
    row.summary = nl.summary || row.summary
    row.hook = nl.hook || row.hook
    row.target_words = nl.target_words || row.target_words
    row._new = (nl.new_chars || []).join('，')
    row._recall = (nl.recall_chars || []).join('，')
    droppedTips.value = res?.new_chars_dropped || []
    if (droppedTips.value.length) ElMessage.warning('该行新角色超出限额被剔除，见顶部提示')
    ElMessage.success(`第 ${row.no} 行已按要求修改`)
  } catch { /* 拦截器已报错 */ } finally {
    row._refining = false
  }
}

// —— 批量生成（7.5）：逐章跑完整篇，每章落库 + 章对话线程留痕 ——
// 复用三条已有链路，后端零改动：
//   ① 单章生成 SSE（article_id + 空 chapter_id 模式 → 后端按「本篇最大序号+1」自动接续章号）
//   ② confirmed 计划自动注入上下文（layer_chapter_plan 按 chapter_no 对行，P_CRITICAL 永不裁剪）
//   ③ discussionAppend 往指定章线程写消息（discussion_messages 落 SQLite，永久保存）
const batch = reactive({
  active: false,       // 循环进行中
  paused: false,       // 暂停标记：当前章跑完停 / 终止时立即断流
  starting: false,     // ★ 同步重入锁：从入口到确认弹窗全程持有（防双击/双弹窗导致两个循环并发）
  results: [],         // 与 rows 对齐：null | { _st: preset|running|done|failed, _words, _chapterId, _error, _note }
  currentIndex: -1,
  streamText: '',
  controller: null,    // 当前章的 AbortController（终止本章用）
  batchId: null,       // 本次批量生成批次号（随请求传后端，供上下文审计分组）
})
const streamBox = ref(null)
const batchVisible = computed(() => batch.results.some(Boolean))
const batchPausedTag = computed(() => !batch.active && batch.paused)
const batchDoneCount = computed(() =>
  batch.results.filter((r) => r?._st === 'done' || r?._st === 'preset').length
)
const batchFailedCount = computed(() => batch.results.filter((r) => r?._st === 'failed').length)
const currentRow = computed(() => rows.value[batch.currentIndex] || null)
const batchRows = computed(() =>
  rows.value.map((r, i) => ({ no: r.no, beat: r.beat, ...(batch.results[i] || {}) }))
)
const batchResumeLabel = computed(() => {
  const done = batch.results.filter((r) => r?._st === 'done' || r?._st === 'preset').length
  return done > 0
    ? `续跑本篇（${done}/${rows.value.length}）`
    : `一键生成本篇（${rows.value.length} 章）`
})

function guardBatchBusy() {
  if (batch.active) {
    ElMessage.warning('批量生成进行中，请先暂停/终止再切换')
    return true
  }
  return false
}

async function onArticleChange() {
  if (guardBatchBusy()) return
  genForm.template_id = ''   // 换篇清掉锁定的骨架：模板是上一篇选的，跨篇留着会悄悄锁住新篇
  loadAll()
}

async function existingChapterCount() {
  try {
    const list = await chapterApi.list(novelId.value, { article_id: articleId.value })
    const arr = Array.isArray(list) ? list : (list?.items || [])
    return arr.length
  } catch {
    return 0
  }
}

function batchPrompt(row) {
  const parts = []
  if (row.beat) parts.push(`标题：${row.beat}`)
  parts.push(`按已确认的篇计划写作本篇第 ${row.no}/${rows.value.length} 章`)
  if (row.summary) parts.push(`剧情要点：${row.summary}`)
  if (row.hook) parts.push(`章末钩子：${row.hook}`)
  return parts.join('\n')
}

async function startBatch() {
  if (!novelId.value || !articleId.value) return
  if (!locked.value) return ElMessage.warning('请先「拍板确认」计划，再批量生成')
  // ★ 重入锁必须在任何 await 之前同步置位：
  //   曾踩坑——检查在确认弹窗之前且 active 尚未置位，连点两次按钮/确认两次弹窗
  //   会同时放行两个循环 → 同一行生成两遍 → 同章号双章（2026-09-13 真机复现）
  if (batch.active || batch.starting) return
  batch.starting = true
  try {
    const existCount = await existingChapterCount()
    if (existCount >= rows.value.length) {
      ElMessage.info(
        `本篇计划共 ${rows.value.length} 行，篇内已有 ${existCount} 章 —— 已全部覆盖，无续跑空间`
      )
      return
    }
    try {
      await ElMessageBox.confirm(
        `将按已拍板计划逐章生成第 ${existCount + 1}~${rows.value.length} 行（共 ${rows.value.length - existCount} 章，每章约 3~5 分钟）。` +
        `生成期间请勿关闭页面或切换篇；已生成的章都保住了，随时可暂停。每章完成后会在该章对话线程留痕。`,
        '一键生成本篇',
        { type: 'info', confirmButtonText: '开始生成', cancelButtonText: '先不跑' }
      )
    } catch {
      return
    }
    batch.results = rows.value.map((_, i) =>
      i < existCount ? { _st: 'preset', _note: `篇内已有第 ${i + 1} 章` } : null
    )
    batch.batchId = `b_${Date.now().toString(36)}_${Math.random().toString(36).slice(2, 8)}`
    batch.paused = false
    batch.active = true
    for (let i = existCount; i < rows.value.length; i++) {
      if (batch.paused) break
      await generateOne(i)
    }
    if (batch.paused) {
      ElMessage.info(`已停止：本次完成 ${batchDoneCount.value} 章。点「续跑本篇」从断点接着跑`)
    } else if (batchFailedCount.value) {
      ElMessage.warning(
        `批量结束：成功 ${batchDoneCount.value} 章，失败 ${batchFailedCount.value} 行（可在面板里单行重试）`
      )
    } else {
      ElMessage.success(`本篇批量生成完成：共 ${batchDoneCount.value} 章，每章对话线程已留痕`)
    }
  } finally {
    batch.starting = false
    batch.active = false
    batch.currentIndex = -1
  }
}

async function generateOne(i) {
  const row = rows.value[i]
  batch.currentIndex = i
  batch.streamText = ''
  batch.results[i] = { _st: 'running' }
  const controller = new AbortController()
  batch.controller = controller
  let chapterId = null
  let words = 0
  let errMsg = ''
  let stopNote = ''
  try {
    await generateChapterStream(
      novelId.value,
      {
        chapter_no: 1,   // 占位：article_id 模式下后端自动按「本篇最大序号+1」接续（chapter.py 章节序号逻辑）
        article_id: articleId.value,
        title: row.beat || null,
        prompt_hint: batchPrompt(row),
        from_discussion: true,
        trigger_foreshadow_ids: [],
        word_range: {
          min: Math.max(800, (row.target_words || 2000) - 500),
          max: row.target_words || 3000,
        },
        temperature: 0.75,      // 与 GenerateChapterDialog 同源：低温+无惩罚是长文复读主因
        enable_thinking: true,  // 长文必须开思考防复读（chapter.py 定论）
        batch_id: batch.batchId || null,  // 同一批次的章共用一个批次号（上下文审计分组用）
      },
      (event, data) => {
        if (event === 'chunk') {
          batch.streamText += data.text || ''
          nextTick(() => {
            if (streamBox.value) streamBox.value.scrollTop = streamBox.value.scrollHeight
          })
        } else if (event === 'saved') {
          chapterId = data?.chapter_id || null
          words = data.word_count || 0
        } else if (event === 'stopped') {
          stopNote = data?.reason === 'detected_repetition'
            ? '检测到重复循环，正文已截断落库'
            : (data?.reason || '')
        } else if (event === 'error') {
          errMsg = data?.message || '生成失败'
        }
      },
      { signal: controller.signal, modelId: store.currentModelId }
    )
    if (chapterId) {
      batch.results[i] = { _st: 'done', _words: words, _chapterId: chapterId, _note: stopNote }
      await traceToThread(row, chapterId, words)
      store.loadStructure(novelId.value).catch(() => {})  // 侧栏树刷新出新章
    } else {
      batch.results[i] = { _st: 'failed', _error: errMsg || '未产出正文（未落库）' }
    }
  } catch (e) {
    if (chapterId) {
      // ★ saved 已收到 = 后端已落库，只是之后流/网络中断 —— 按完成处理并补留痕。
      //   若标 failed，用户点重试会再生成一遍 → 同计划行双章（2026-09-13 真机踩坑）。
      batch.results[i] = { _st: 'done', _words: words, _chapterId: chapterId, _note: '网络中断但正文已落库' }
      await traceToThread(row, chapterId, words)
      store.loadStructure(novelId.value).catch(() => {})
    } else if (e?.name === 'GenerationStopped') {
      batch.results[i] = { _st: 'failed', _error: '手动停止（未落库）' }
    } else {
      batch.results[i] = { _st: 'failed', _error: e?.message || String(e) }
    }
  } finally {
    batch.controller = null
  }
}

// 每章完成 → 该章对话线程留两条消息（用户拍板的留痕形式）：
// user = 生成指令（之后在该章对话里接着说「把开头改悬念点」，上下文自然衔接）；
// ai = **本章正文全文**（2026-09-20 用户拍板：不再只发一句「已完成」回执——那句话对修改本章毫无用处，
//      直接贴出正文，作者可以就地指着某段说「这段重写」）。
//      失败只影响留痕，不影响已落库的正文。
async function traceToThread(row, chapterId, words) {
  try {
    const title = row.beat || `第 ${row.no} 行`
    await discussionAppend(
      novelId.value,
      {
        role: 'user',
        content: `按已确认的篇规划生成《${title}》——本篇第 ${row.no}/${rows.value.length} 章。要点：${row.summary || '按计划推进'}`,
      },
      chapterId
    )
    // 🔴 必须从后端拉**落库版**正文，不能用流式缓冲 batch.streamText：
    //    后端落库前会跑 _dedup_trailing_repeats（防复读裁剪），落库文本与流式原文可能不一致
    //    （04-B11 的「DB 与流式不一致」就是这类静默差异）。拉不到才退回回执文案。
    let body = ''
    try {
      const ch = await chapterApi.get(novelId.value, chapterId)
      body = (ch?.content || '').trim()
    } catch { /* 拉正文失败 → 下面走回执兜底，不影响已落库正文 */ }
    await discussionAppend(
      novelId.value,
      {
        role: 'assistant',
        content: body || `✅ 已完成《${title}》（约 ${words} 字），正文已存入本篇。直接在这里继续对话即可修改这一章。`,
        meta: { type: 'chapter_done', chapter_id: chapterId },
      },
      chapterId
    )
  } catch { /* 留痕失败不影响正章 */ }
}

function pauseBatch() {
  batch.paused = true
  ElMessage.info('将在当前章生成完毕后暂停（已生成的章都保住了）')
}

function stopBatch() {
  batch.paused = true
  batch.controller?.abort()   // 立即中断当前章（中断的这章不落库）
  ElMessage.info('已终止')
}

async function retryOne(i) {
  if (batch.active || batch.starting) return
  batch.starting = true
  try {
    // ★ 重试前先对齐：该行若在篇内已有对应章（上次"失败"实为已落库的幽灵章），
    //   直接改标完成，绝不重复生成（重复生成 = 同计划行双章）
    const existCount = await existingChapterCount()
    if (i < existCount) {
      batch.results[i] = { _st: 'done', _note: '篇内已有对应章（对齐补记，未重复生成）' }
      ElMessage.info(`第 ${rows.value[i]?.no || i + 1} 行在篇内已有对应章，已改标完成`)
      return
    }
    batch.active = true
    batch.paused = false
    await generateOne(i)
  } finally {
    batch.active = false
    batch.starting = false
    batch.currentIndex = -1
  }
}

async function retryFailed() {
  if (batch.active || batch.starting) return
  batch.starting = true
  batch.active = true
  batch.paused = false
  try {
    for (let i = 0; i < rows.value.length; i++) {
      if (batch.paused) break
      if (batch.results[i]?._st !== 'failed') continue
      // ★ 每行重试前都重新对齐（前面行的重试会让章数增长，行号随之推进）
      const existCount = await existingChapterCount()
      if (i < existCount) {
        batch.results[i] = { _st: 'done', _note: '篇内已有对应章（对齐补记，未重复生成）' }
        continue
      }
      await generateOne(i)
    }
  } finally {
    batch.active = false
    batch.starting = false
    batch.currentIndex = -1
  }
}

// —— 选角 ——
async function recomputeCasting() {
  recomputing.value = true
  try {
    const r = await castingApi.recompute(novelId.value, articleId.value)
    castings.value = Array.isArray(r) ? r : (r?.castings || [])
    ElMessage.success('选角已重算（manual 槽位未被覆盖）')
    // 重算后槽位/匹配可能大变，而按钮在选角区标题栏、结果也在同一屏下方
    // —— 自动滚到选角区，免得用户盯着计划表格猜哪里变了（08-B4③）
    nextTick(() => castingSection.value?.scrollIntoView({ behavior: 'smooth', block: 'start' }))
  } catch { /* 拦截器已报错 */ } finally {
    recomputing.value = false
  }
}

async function setSlot(c, characterId) {
  try {
    const r = await castingApi.set(novelId.value, articleId.value, c.slot, characterId || null)
    const updated = r
    const i = castings.value.findIndex((x) => x.id === c.id)
    if (i >= 0) castings.value[i] = { ...castings.value[i], ...(updated || {}) }
    ElMessage.success('已手改（重算不会覆盖）')
  } catch { /* 拦截器已报错 */ }
}

async function clearSlot(c) {
  await setSlot(c, null)
}

function scoreStyle(score) {
  const pct = Math.max(0, Math.min(1, score)) * 100
  return {
    width: pct + '%',
    background: score >= MIN_SCORE ? '#67c23a' : '#e6a23c',
  }
}

// —— 引入单 ——
async function bindSlot(row, slot) {
  try {
    const r = await planApi.updatePlannedChar(novelId.value, articleId.value, row.id, { slot: slot || null })
    Object.assign(row, r || {})
    ElMessage.success(slot ? `已绑定「${slot}」` : '已解除绑定')
  } catch { /* 拦截器已报错 */ }
}

async function dismissPlanned(row) {
  try {
    await planApi.updatePlannedChar(novelId.value, articleId.value, row.id, { status: 'dismissed' })
    row.status = 'dismissed'
    ElMessage.success('已忽略（可在「已忽略」里恢复）')
  } catch { /* 拦截器已报错 */ }
}

async function restorePlanned(row) {
  try {
    await planApi.updatePlannedChar(novelId.value, articleId.value, row.id, { status: 'pending' })
    row.status = 'pending'
  } catch { /* 拦截器已报错 */ }
}

function openConfirmChar(row) {
  confirmingRow.value = row
  confirmForm.role_type = ''
  confirmForm.personality = ''
  confirmForm.background = ''
  confirmForm.brief = ''
  archetypeCards.value = []
  confirmCharVisible.value = true
  // S1（03 §8.5）：拉「功能位参考」卡 + 用最匹配的原型**自动起草**四个框（作者可改）
  if (novelId.value && articleId.value && row?.id) {
    planApi.getCharArchetypes(novelId.value, articleId.value, row.id)
      .then((r) => {
        const items = r?.data?.archetypes ?? r?.archetypes ?? []
        archetypeCards.value = Array.isArray(items) ? items : []
        if (archetypeCards.value.length) fillFromArchetype(archetypeCards.value[0])
      })
      .catch(() => { archetypeCards.value = [] })
  }
}

// —— S1 原型 → 表单草稿（性格由 12 维刻度生成中文描述；只填**空**框，不覆盖作者已写的） ——
const _TRAIT_ZH = {
  altruism: ['重情义', '自私'], honor: ['守信', '背信'], mercy: ['仁慈', '狠辣'],
  resolve: ['坚毅', '易摧'], decisiveness: ['果决', '犹豫'], discipline: ['自律', '放纵'],
  risk: ['敢冒险', '求稳'], rationality: ['理性', '冲动'], guile: ['有城府', '直率'],
  idealism: ['理想主义', '务实'], warmth: ['热忱', '冷漠'], dominance: ['强势', '随和'],
}

function _personality_from_traits(traits) {
  const parts = []
  for (const [k, v] of Object.entries(traits || {})) {
    const vv = Number(v) || 0
    if (Math.abs(vv) < 4) continue                    // 0/±1 是顺势推断，不进描述
    const pair = _TRAIT_ZH[k] || [k, k]
    const word = vv > 0 ? pair[0] : pair[1]
    parts.push((Math.abs(vv) >= 7 ? '极其' : '较为') + word)
  }
  return parts.slice(0, 5).join('、')
}

function fillFromArchetype(a) {
  if (!a) return
  const ref = a.ref || {}
  const modeMap = { 助力: '配角', 见证: '配角', 阻碍: '反派', 对手: '反派' }
  if (!confirmForm.role_type && (ref.mode || a.template)) {
    confirmForm.role_type = modeMap[ref.mode] || '配角'
  }
  if (!confirmForm.personality && ref.traits) {
    confirmForm.personality = _personality_from_traits(ref.traits) || ''
  }
  if (!confirmForm.background && (ref.ranks || []).length) {
    confirmForm.background = `来历定位：${ref.ranks.join('/')}`
  }
  if (!confirmForm.brief) {
    confirmForm.brief = (ref.desc || a.text || '').slice(0, 100)
  }
}

// 「用作草稿」：用该卡**重填全部空框**（S1：已填的框不动，作者可改）
function useArchetypeDraft(a) {
  confirmForm.role_type = ''
  confirmForm.personality = ''
  confirmForm.background = ''
  confirmForm.brief = ''
  fillFromArchetype(a)
}

async function doConfirmChar() {
  confirming.value = true
  try {
    const r = await planApi.confirmPlannedChar(
      novelId.value, articleId.value, confirmingRow.value.id, { ...confirmForm })
    confirmingRow.value.status = 'confirmed'
    confirmingRow.value.character_id = r?.character_id || confirmingRow.value.character_id
    confirmCharVisible.value = false
    if (r?.skipped) {
      ElMessage.info('同名角色已存在：直接回链，不重复建卡')
    } else {
      ElMessage.success(`「${confirmingRow.value.name}」已建卡进角色库`)
    }
    // 建卡后角色列表多了新人 → 刷新（选角下拉要用）
    characterApi.list(novelId.value).then((ch) => {
      characters.value = Array.isArray(ch) ? ch : (ch?.items || [])
    }).catch(() => {})
  } catch { /* 拦截器已报错 */ } finally {
    confirming.value = false
  }
}

// —— 展示辅助 ——
const originLabel = (o) => ({ template: '模板规划', hybrid: '模板+自由', free: '自由规划' }[o] || o)
const priorityLabel = (p) => ({ foreshadow: '伏笔回收', world_events: '缺席期事件', fallback: '纯新编' }[p] || p || '—')
const priorityType = (p) => ({ foreshadow: 'success', world_events: 'primary', fallback: 'info' }[p] || 'info')
const pcStatusLabel = (s) => ({ pending: '待确认', confirmed: '已建卡', dismissed: '已忽略' }[s] || s)
const pcStatusType = (s) => ({ pending: 'warning', confirmed: 'success', dismissed: 'info' }[s] || 'info')
</script>

<style scoped>
.plan-page { max-width: 1280px; margin: 0 auto; }
.pv-head { margin-bottom: 12px; }
.pv-title { margin: 0 0 4px; font-size: 20px; }
.pv-sub { margin: 0; color: #909399; font-size: 13px; line-height: 1.6; }

.pv-bar { display: flex; align-items: center; gap: 10px; flex-wrap: wrap; margin-bottom: 14px; }
.pv-origin { color: #909399; font-size: 12px; }

.pv-alert { margin-bottom: 12px; }
.pv-carry-list { display: flex; flex-wrap: wrap; gap: 6px; margin-top: 6px; }
.pv-carry-tag { display: inline-flex; align-items: center; gap: 6px; }
.pv-carry-ch { color: #b88230; font-size: 11px; }

.pv-reentry { margin-bottom: 12px; }
.pv-reentry-card { padding: 8px 4px; border-bottom: 1px dashed var(--el-border-color-lighter); }
.pv-reentry-card:last-child { border-bottom: none; }
.pv-reentry-head { display: flex; align-items: center; gap: 8px; margin-bottom: 4px; }
.pv-reentry-meta { color: #909399; font-size: 12px; }
.pv-reentry-list { margin: 4px 0; padding-left: 18px; color: #606266; font-size: 13px; line-height: 1.7; }
.pv-reentry-none { color: #c0c4cc; font-size: 12px; font-style: italic; }

.pv-section { margin-top: 20px; }
.pv-section-head {
  display: flex; align-items: center; justify-content: space-between;
  margin-bottom: 10px;
}
.pv-section-title { margin: 0; font-size: 15px; }
.pv-section-actions { display: flex; gap: 8px; }

.pv-table { width: 100%; }
.pv-tags { display: flex; flex-wrap: wrap; gap: 4px; margin-bottom: 4px; min-height: 18px; }

/* 选角卡片 */
.pv-cast-grid {
  display: grid;
  grid-template-columns: repeat(auto-fill, minmax(280px, 1fr));
  gap: 12px;
}
.pv-cast-card {
  border: 1px solid var(--el-border-color-light);
  border-radius: 8px;
  padding: 12px;
  background: #fff;
  display: flex;
  flex-direction: column;
  gap: 8px;
}
.pv-cast-card.is-empty { border-style: dashed; background: #fafafa; }
.pv-cast-card.is-manual { border-color: #b3e19d; }
.pv-cast-slot { display: flex; align-items: center; gap: 6px; }
.pv-cast-desc {
  color: #909399; font-size: 12px; line-height: 1.5;
  min-height: 18px;
  display: -webkit-box; -webkit-line-clamp: 2; -webkit-box-orient: vertical; overflow: hidden;
}
.pv-cast-role { display: flex; align-items: center; justify-content: space-between; }
.pv-cast-name { font-size: 14px; }
.pv-cast-name.is-none { color: #c0c4cc; font-style: italic; }
.pv-cast-score { display: flex; align-items: center; gap: 8px; }
.pv-cast-score-bar {
  position: relative; flex: 1; height: 8px;
  background: #f0f2f5; border-radius: 4px; overflow: hidden;
}
.pv-cast-score-fill { height: 100%; border-radius: 4px; transition: width .3s; }
.pv-cast-score-thresh {
  position: absolute; left: 58%; top: -2px; bottom: -2px; width: 2px;
  background: #f56c6c; opacity: .55;
}
.pv-cast-score-num { font-size: 12px; color: #606266; width: 44px; text-align: right; }
.pv-cast-select { width: 100%; }

/* 引入单 */
.pv-q { color: #c0c4cc; margin-left: 4px; cursor: help; }
.pv-linked { color: #67c23a; font-size: 12px; }
.pv-unlinked { color: #c0c4cc; }

/* 生成 / 确认弹窗 */
.pv-gen-tip { margin-left: 10px; color: #c0c4cc; font-size: 12px; }
.pv-confirm-name { margin-bottom: 12px; color: #606266; }

/* F9b 生成弹窗：参考模板下拉 + 口述工具条 */
.pv-hint-tools { display: flex; align-items: center; margin-top: 6px; }
.pv-gen-warn { margin: 0 0 10px 90px; color: #e6a23c; font-size: 12px; }
.pv-tpl-opt { display: flex; flex-direction: column; line-height: 1.4; padding: 2px 0; }
.pv-tpl-name { font-size: 13px; }
.pv-tpl-sub {
  font-size: 11px; color: #909399;
  max-width: 380px; overflow: hidden; text-overflow: ellipsis; white-space: nowrap;
}

/* S1 功能位参考卡（03 §8.5） */
.pv-archetype-box {
  margin-bottom: 12px; padding: 10px;
  background: #f5f7fa; border-radius: 6px;
}
.pv-archetype-title { font-size: 12px; color: #909399; margin-bottom: 8px; }
.pv-archetype-card {
  padding: 8px; margin-bottom: 6px;
  background: #fff; border: 1px solid #e4e7ed; border-radius: 4px;
}
.pv-archetype-text { font-size: 12px; color: #303133; line-height: 1.5; }
.pv-archetype-foot {
  margin-top: 4px; display: flex; align-items: center; justify-content: space-between;
}
.pv-archetype-src { font-size: 11px; color: #c0c4cc; }
.pv-archetype-guard { font-size: 11px; color: #c0c4cc; margin-top: 4px; }

/* 批量生成面板 */
.pv-batch-idle { color: #c0c4cc; font-size: 12px; }
.pv-batch-note { color: #909399; font-size: 12px; }
.pv-batch-stream { margin-top: 12px; }
.pv-batch-stream-title {
  font-size: 13px; color: #606266; margin-bottom: 6px;
  display: flex; align-items: center; gap: 6px;
}
.pv-batch-stream-text {
  margin: 0;
  max-height: 280px;
  overflow-y: auto;
  padding: 12px 14px;
  background: var(--el-fill-color-light);
  border-radius: 8px;
  font-size: 13px;
  line-height: 1.8;
  white-space: pre-wrap;
  word-break: break-word;
  font-family: inherit;
  color: var(--el-text-color-primary);
}
</style>
