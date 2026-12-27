# 改进路线详解（2026-12-27 · 审计发现 → 后续分支）

> 状态: planned | 建立: 2026-12-27 | 更新: 2026-12-27 | 关联: handoff-context-audit-20261227.md

本文把审计验收时讨论的每个后续分支的**现状证据、设计要点、验收标准**写清楚，供新对话直接开工。行号以 main `5ea02ed` 为准。

## 审计实测底账（第 8 章一次请求 total_chars=24437）

| 块 | 字数 | 问题 |
|---|---:|---|
| task 本章任务 | 7596 | 真任务仅前约 300 字，其余是硬编码 fewshot/方法论 |
| skills | 5351 | 含「修真世界观写作纪律」八九十节约 3000+ 字（本作架空历史） |
| globalref | 1554 | 全是玄幻技能词表 + 造物尺度（本作零用处） |
| world | 1095 | 三层概览重复约 700 字，卷概要是篇概要拼接 |
| characters | 915 | 模板张冠李戴 + 空卡 |
| graphrag | 1487 | 与 characters 人物简介重复 |
| foreshadows | 545 | 15 条未回收、多条重复 |
| references | 2569 | 全篇章节摘要，与 recent_memory 重叠，随章数膨胀 |
| 其他（system/humanize/plan/entities/recent/prev） | ~2700 | entities 仅 64 字（只有 2 势力，地点/关系空） |

runtime：第 8 章总耗时 107.5s / 首字延迟 92.9s / 思考 13052 字；第 7 章 171.7s / 156.2s / 思考 22881 字（被 2 万上限截断）。思考占 90% 时间。

## 0. fix/plan-template-content（待解决清单 A/B）

- **A 模板只送骨架**：`plan_crud._plan_prompt`（L274-304）只注入 `name/logline/rhythm + 各 phase 的 beat 名`，不送 variants 的走法 desc（起承转合）——2026-09-13 为省 token 做的瘦身（理由：structure JSON 4062~6620 字）。AI 参考不到。改：按 phase 送「走法概要」（desc 或代表 variant 四段走法），控字数、可配开关；审计 `_record_plan_audit` 的 templates 块同步为实际发送内容。
- **B 思考关闭**：`plot_import._ds_post`（L715-732）固定 `thinking: {"type":"disabled"}`；`plan_crud` L19 注释同。改：篇规划打开思考，同时给足 max_tokens（reasoning 与 content 共预算）、放宽 timeout；审计 runtime `enable_thinking` 如实记录；加配置开关。
- 验收：审计 scene=plan 看到走法内容 + enable_thinking=true。

## 1. feat/genre-system（统一题材体系）

> 2026-12-27：已在分支 `feat/genre-system` 实现（待验收）——`services/genre.py` 统一词表/别名/池映射；项目建/改自动绑定设定模板；题材自动识别 API（LLM+规则兜底）；SKILL `genres` 字段 + dispatch 门控；前端新建识别/概览纠偏/SKILL 题材编辑；生产库通用池清理（319 物品 + 187 技能移仙侠池）+ 修真 SKILL 标玄幻/仙侠。

**证据**
- 三套词表互不相通：① 项目 `projects.genre`（前端选项：玄幻/都市/悬疑/历史/科幻/言情/武侠/其他，仅存值，**无任何自动识别代码**）；② 设定模板 `setting_templates.genre`（玄幻/架空历史/高武，库里已有「架空历史设定」5272 字，含宋代官制/科举/赋税/物价）；③ 全局条目库（仙侠/历史/高武/通用）。映射写死在 `global_ref_crud.py` L239-247：`玄幻→仙侠`、`历史→历史`、其余→通用；前端选项里没有「架空历史」，直接填会落到通用池。
- 数据实查：`global_items` 历史 8 条、`global_skills` 历史 0 条、尺度表（`global_item_scales`/`global_skill_scales`）只有仙侠有（4+2 条），历史/架空历史尺度为空；通用池 575+226 条需检查是否混入玄幻词。
- 当前书 `genre=玄幻` 实际写架空历史权谋盐政 → world 挂玄幻设定模板、globalref 注入玄幻词表、修真 SKILL 常驻。
- 设定模板正文默认不注入：world 块只有目录行 + `LOAD_SETTING` 按需；修真八九十节是 `custom_skills`（name=修真世界观写作纪律，priority 260，无题材字段）从设定模板拆出常驻，`skill_dispatch` 只按 trigger/互斥过滤，无题材门控。

**设计**
1. 统一规范题材 + 别名映射表，三处共用（架空历史归入历史家族）。
2. 自动识别：新建小说用 LLM 从标题/简介/第一章推断「题材 + 推荐设定模板 + 适用 SKILL」，用户确认；已建项目给「重新识别题材」纠偏入口。
3. 题材联动：选题材自动绑定设定模板；SKILL 加适用题材字段并在 dispatch 过滤；条目库按题材 + 按需/按类别注入；历史尺度库为空时不要注入尺度段（或补数据）。
4. 修真世界观 SKILL：倾向迁回设定模板走 LOAD_SETTING 按需加载，或标 `genre=玄幻`。

**验收**：新建书题材自动识别正确；审计里 world 模板行 / globalref / skills 与题材一致。

## 2. refactor/context-slim（上下文瘦身）

> 2026-12-27：已合入 main（`8926893`）——task 7567→269 字、fewshot 迁预置 SKILL「正文形态与常识示范」、卷/全书级 LLM 概览压缩（`memory.volume_aggregate_every` 默认 4）+ 三层概览去重、GraphRAG/参考资料/角色/近期记忆去重与上限、entities 地点兜底、globalref 每类 5 个；实测 28299→17876（玄幻）/14691（历史）字。详见 `.flow/docs/handoff-context-slim-20261227.md`。

- **task 瘦身**：`builder.py` L312-499 硬编码 fewshot（分段形态示范/对话形态示范/描写对照示范/语体表对照/感官与行为常识/人情世故与身份差/角色认知边界），且与 skills 重复（对话规则/防复读/节奏引擎各写一遍）；迁到 SKILL 或示例字段，task 只留本章任务（要点/节拍/字数/钩子/新角色）。
- **概览**：`ingestion.aggregate_overview` L713-790 auto 时只有篇级 LLM 压缩，卷/小说级 `_concat_summary` 拼接（cap 600/800）；改卷级 LLM 压缩（篇收尾/每 N 章触发控成本）+ 注入去重。
- **globalref** 按需/按类别（与 1 联动）。
- **块间去重**：characters vs graphrag；references vs recent_memory；entities 覆盖不足（只有 2 势力，地点/关系空）需查实体抽取/注入。
- **验收**：24437 → ~8000 字量级，首字延迟下降。

## 3. feat/foreshadow-plan（伏笔与钩子生命周期）

- **现状**：foreshadows 块 15 条未回收（8 章），重复多（红绳来源×2、红绳主谋×2、铜符×3、季家×2）；篇规划 prompt（`plan_crud` L323）「每章是一个场：有冲突、有推进、有结尾钩子」+ hook 必填，所以「章尾钩子（必须埋）」每章都有；摄取每章自动抽新伏笔，无去重/上限；SKILL 里伏笔只有零星一句，节奏引擎已写「钩子不是每章必须」——矛盾点在规划 schema 与摄取。
- **设计**：篇规划输出 `foreshadow_plan: [{action: plant|resolve, desc, chapter_no}]`（输入给未回收伏笔清单 + 本篇口述，一篇 1~2 埋/收）；`foreshadows` 表加计划篇/章/状态字段；章节生成只注入本章被指定的项；摄取改为只核对计划 + 新伏笔走 pending；清理现有重复数据。
- **验收**：foreshadows 块 545 → 0~2 条；钩子不再每章强制。

## 4. feat/char-flow（角色建卡改造）

- **现状**：篇规划 `new_chars` 只有姓名（`plan_crud` L331-380）；建卡弹窗原型候选后端 `top_k=12`（`plans.py` L109，前端注释写 top-3）；前端 `fillFromArchetype`（`PlanView.vue` L1235-1251）直接抄第 1 张模板（background=模板位阶、brief=desc 前 100 字、personality 12 维直译）→ `confirm_planned_char` 落库。审计 characters 错配证据：沈砚青=释修者禅杖超度（主角还标配角）、陈疤=吴老六同卡「六品炼药师」、孙伯年=赵王/沙丘之囚（史书线）、郑长史=鲍叔之友/齐相（史书线）、裴元朗=求法者/交易修士、柳青岩/程守拙空卡。
- **设计四步**：① 篇规划顺带输出结构化新角色需求 `{name, 定位, 作用, 期望设定}`；② 按需求 + 题材检索 3 个模板候选；③ 选中后二次 LLM 生成适配本书的 `brief/background/personality`（输入：小说设定 + 已有角色防撞车 + 本篇规划 + 角色需求 + 选中模板），三个候选都写草稿最好、至少最高分；④ 作者确认落卡。简介分「公开生平」（来历/为何在此/当前目的）+「待揭晓问题」（只记问题不写答案，防剧透）；模板只作参考；一致性校验；后续摄取增量走 pending 审批。
- **验收**：审计 scene=character 记录需求/候选/二次生成；新卡符合本书题材。

## 5. feat/agent-tools（工具层 + 走向推荐重建）

- **工具层**：查角色模板/伏笔/前情/设定/参考文档/情节骨架；function calling + schema 校验 + 结果回灌；SKILL 做「目录 + 模型自选加载」（现为规则调度 `skill_dispatch`）。当前仅有 `LOAD_REFS/LOAD_SETTING` 行内文本协议（`discussion.py`），`ToolCallSelection` 占位未实现（`reference_selector.py`）。
- **走向推荐**：2026-09-13 主动下线自动推送（`app_config` 默认 False，prompt 字段和推送代码保留）；现用 `role=memory` 小模型、temperature 0.2、关思考、只输入本章正文、塞在写后记忆抽取大 JSON 里、产出无下游消费。改：独立调用 + 专用 prompt + 输入（本章正文 + 结尾钩子 + 未回收伏笔 + 活跃角色状态 + 篇计划剩余 + 情节模板检索 top-k）+ 输出 3 条带依据方向 + 采纳/拒绝回流。
- **globalref 工具化**：全局条目库/造物尺度改工具按需查，取消常驻注入。

## 其他遗留（低优先）

- MyAPI 网关降级待办：9377 不可用时前端明确提示 + 后端静默降级直连密钥（modelscope/deepseek/siliconflow，注意硅基 key 在 `retrieval.siliconflow_key`）。
- 网关死亡期间 embedding 被跳过，必要时跑 reindex 幂等补齐。
- 旧表旧字段清理（plot_templates.scale 混存、relations 退役表）、前端导航收口、备份还原/存档点、原子资产抽检等。
