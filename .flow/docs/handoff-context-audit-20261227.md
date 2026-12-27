# 交接文档 · 上下文审计分支（feat/context-audit）

> 状态: in_progress（待用户验收后合并 main） | 建立: 2026-12-27 | 更新: 2026-12-27 | 上次验证: 2026-12-27 单测 917 绿 + 前端 build 绿

## 为什么做

生成链路此前不保留「这次到底给 AI 发了什么」，上下文体积/裁剪/首字延迟/思考过程都不可见。
用户要求把审计做成网页调试面板（按块折叠、可看原文），并覆盖多场景（章节/商讨/篇规划/建卡/摄取），
验收通过后才合并 main，后续改进（题材统一、上下文瘦身、伏笔计划、建卡改造、工具层）另开分支做。

## 本分支已完成（6 次提交，未推送远程）

- **CTX-AUDIT-1** `e74fd61`：`context_audits` 表 + `services/context_audit.py` + 配置 `debug.capture_prompts`（off/meta/full，默认 off）+ `debug.capture_keep`（默认 200）
- **CTX-AUDIT-2** `d097f91`：`budget.py` debug 补 title；`BudgetPlan.audit_blocks()` 输出结构化块（含 system 侧块）；builder 章节/商讨 `meta.audit_blocks`（SSE 前 pop）
- **CTX-AUDIT-3** `ffe1539`：`chapter.py` `_record_audit` 落库（失败路径也落）；`batch_id` 透传；`chapter_variants.metrics` 带 `trace_id`/`batch_id`
- **CTX-AUDIT-4** `31040bd`：查询 API `routers/context_audit.py`（列表/详情）；审计落库成功往该章对话推「上下文参考」卡片（`meta.type=context_audit`）；前端 `ContextAuditDrawer.vue`、`ContextAuditView.vue`、侧栏入口「上下文审计」、`ChatPanel` 卡片、`ChatView` 抽屉
- **CTX-AUDIT-4b** `46ba119`：审计页右上角「采集档位」下拉（off/meta/full，读写 `PUT /api/v1/config`）
- **CTX-AUDIT-5** `7da65d8`：`context_audits.runtime` JSON 列（模型/状态/耗时/ttft_ms/思考过程/字数/用量/扫描/错误）；抽屉「生成状态」面板；列表页耗时/首字/状态列
- **CTX-AUDIT-6**（本次）：多场景接入
  - `plan_crud.generate_plan` → scene=`plan`（完整 prompt/口述/模板骨架/上下文/模型输出/runtime；失败也记）
  - `routers/plans.py` archetypes 端点 → scene=`character`（角色需求/检索 query/3 张原型候选）
  - `services/ingestion.py` 抽取 → scene=`ingest`（抽取 system/章节输入/JSON 输出/runtime）
  - `routers/discussion.py` 项目商讨 → scene=`discussion`（builder 块 + 参考目录 + 本轮提问 + runtime；组装失败也记 builder_error）
  - 单测 +4（`test_context_audit_scenes.py`），全量 917 绿

## 关键文件

- 表/服务：`backend/app/models/orm.py`（ContextAuditORM）、`backend/app/services/context_audit.py`
- 埋点：`routers/chapter.py`、`routers/discussion.py`、`services/plan_crud.py`、`routers/plans.py`、`services/ingestion.py`
- 查询 API：`backend/app/routers/context_audit.py`（已在 `backend/main.py` 注册）
- 前端：`ContextAuditDrawer.vue`、`views/ContextAuditView.vue`、`api/contextAudit.js`、`ChatPanel.vue`、`ChatView.vue`、`router/index.js`、`layout/MainLayout.vue`
- 测试：`backend/tests/unit/test_context_audit*.py`（4 个文件）

## 怎么验收（用户步骤）

1. **重启后端**（`dev.py` 非热重载；启动时 auto_migrate 会自动加 `runtime` 列）
2. 侧栏「上下文审计」右上角确认采集档位 = `full`（或 meta）；当前库已设 `full`、keep=200
3. 依次触发：生成一章 / 篇规划生成 / 建卡弹窗（原型参考）/ 项目商讨提问 / 写后摄取（随生成自动）
4. 审计页按场景筛选能看到 plan / character / discussion / ingest 记录；点「查看」看块与 runtime
5. 通过后：`git checkout main && git merge feat/context-audit`（或让我来做），再推送远程

## 待解决清单（审计验收发现，2026-12-27 用户提出）

> 2026-12-27：A/B 已在分支 `fix/plan-template-content` 实现（待用户验收后合 main）——
> A：模板按 phase/beat 注入 variants 走法概要（每模板默认 ≤1800 字，配置 `plan.template_variants` /
> `plan.template_variants_chars`），审计 templates 块与 prompt 共用同一份文本；
> B：篇规划默认开思考（配置 `plan.enable_thinking` / `plan.thinking_max_tokens`，默认 16000/600s），
> 审计 runtime 记录 `enable_thinking`/`max_tokens`/`timeout`。

### A. 篇规划模板只送骨架、缺「起承转合」内容（已修：fix/plan-template-content，待验收）
- 现状：`plan_crud._plan_prompt`（L274-304）对模板只注入 `name/logline/rhythm + 各 phase 的 beat 名`，**不送 variants 的走法 desc（起承转合内容）**——这是 2026-09-13 为省 token 做的瘦身（当时理由：structure JSON 4062~6620 字，variants 占大部分）。
- 问题：AI 拿不到模板走法，规划时起不到参考作用（审计 scene=plan 的 `templates` 块也只显示 logline）。
- 修法建议：按 phase 送「走法概要」（每 phase 的 desc 或代表 variant 的四段走法），不送整坨 JSON；控字数（约 ≤1500~2000 字/模板）、可配开关；同时更新 `_record_plan_audit` 的 `templates` 块，与实际发送内容一致。
- 归属分支：建议单独小分支 `fix/plan-template-content`（改动小、收益直接），或并入 `refactor/context-slim`。

### B. 篇规划思考默认关闭，需打开（已修：fix/plan-template-content，待验收）
- 现状：`plot_import._ds_post` 固定 `thinking: {"type":"disabled"}`（注释：2026-09-11 实测开着会吃光 2000 token 预算）；plan_crud 注释也写「thinking disabled」。
- 需求：篇规划打开思考（强语义任务，与魔搭 `_ms_post(thinking=True)` 同理）；需同时给足 `max_tokens`（reasoning 与 content 共预算，给少了 content 空）、放宽 timeout；审计 runtime 的 `enable_thinking` 要如实记录；建议加配置开关。
- 归属分支：与 A 同分支 `fix/plan-template-content`。

## 新对话开工提示（下一步路线）

> **每个分支的现状证据、设计要点、验收标准详见 [improvement-roadmap-20261227.md](improvement-roadmap-20261227.md)**，开工前必读。

审计合并后按序另开分支（每步单独验收，用审计做前后对比）：

0. `fix/plan-template-content`：待解决清单 A（模板走法内容注入）+ B（篇规划打开思考）
1. `feat/genre-system`：统一题材词表（项目/设定模板/条目库三套不一致，无自动识别）+ 自动识别/纠偏 + 题材联动（设定模板/SKILL/条目库）
2. `refactor/context-slim`：task 块瘦身（7596 字里 ~7000 是 fewshot/方法论）、概览去重压缩、globalref 按需、块间去重
3. `feat/foreshadow-plan`：篇规划出 `foreshadow_plan`（本篇埋/收哪条、哪章），章节只注入本章相关伏笔，摄取治理去重上限
4. `feat/char-flow`：篇规划输出结构化新角色需求 → 3 候选模板 → 二次 LLM 生成适配本书的公开生平/简介 → 落卡
5. `feat/agent-tools`：工具层（查角色模板/伏笔/前情/设定/参考文档）+ 走向推荐重建 + globalref 工具化

其他遗留（见 `project_memory.md`）：MyAPI 网关 9377 静默死亡 → 前端提示 + 后端静默降级直连密钥（待做）；
网关死亡期间 embedding 被跳过，必要时跑 reindex 幂等补齐。
