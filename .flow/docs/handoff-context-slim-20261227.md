# 交接文档 · 上下文瘦身分支（refactor/context-slim）

> 状态: done（已合 main `8926893` 并推送） | 建立: 2026-12-27 | 更新: 2026-12-27 | 上次验证: 2026-12-27 单测 961 绿

## 为什么做

路线图第 2 项（`improvement-roadmap-20261227.md`）：审计发现第 8 章一次请求 2.4~2.8 万字上下文，其中 task 块 7596 字里约 7000 是硬编码 fewshot/方法论，与 SKILL 重复；概览卷/全书级只是拼接；graphrag/references 与 characters/recent_memory 重复；globalref 过肥；entities 地点/关系为空。目标是压体积、降首字延迟。

## 本分支已完成（5 次提交）

- **CTX-SLIM-1** `e877bd4`：`builder.py` 本章任务块只留本章任务（要点/字数/主线约束，7567→269 字）；fewshot 迁入预置 SKILL「正文形态与常识示范」（`seed_skills.py`，chapter/通用/priority 250，启动幂等安装，可编辑可禁用）；`BASE_SYSTEM` 第 5 条对齐「章末钩子不是每章必须」。
- **CTX-SLIM-2** `1411ec8`：`ingestion.aggregate_overview` 自动模式在「篇收尾（已确认规划行数已写完）」或「卷内每 N 章（新配置 `memory.volume_aggregate_every`，默认 4）」时对卷/全书级做 LLM 压缩，其余时候保留已有概览；`layers.layer_world` 把细层级原文从粗层级概览剥离（全书/卷/篇不再重复三遍）。
- **CTX-SLIM-3** `6a0e524`：`graph_rag` 新增 `include_characters=False`（builder 传 false，人物卡由角色块给，GraphRAG 只补关联物与关系网）；`pick_relevant` 新增 `exclude_chapter_nos` 剥离最近 N 章摘要；`layer_entities` 地点表为空时用最近章记忆 locations 兜底；`globalref.build_injection_block` 每类候选 8→5。
- **CTX-SLIM-4** `c321fcd`：二次瘦身——角色全量卡上限 8（主角优先、命中者按名排序）；recent_memory 去掉与摘要重复的「关键事件」行；篇章摘要限长 1200 字；GraphRAG 渲染上限收窄（技能 8/物品 10/势力地点 8/关系 15）；新 SKILL 精简至约 2440 字。
- **CTX-SLIM-5** `cc9eb04`：回归守卫单测（task <800 字且无 fewshot、新 SKILL 已注册）；新增 `backend/tests/unit/test_context_slim.py` 共 11 例，全量 961 绿。

## 关键文件

- 上下文装配：`backend/app/core/context/builder.py`、`layers.py`
- 摄取聚合：`backend/app/services/ingestion.py`、`app_config.py`
- 块间去重：`backend/app/services/graph_rag.py`、`reference_crud.py`、`global_ref_crud.py`
- 预置 SKILL：`backend/app/services/seed_skills.py`
- 测试：`backend/tests/unit/test_context_slim.py`
- 实测脚本（临时，未入库）：生产库副本上跑 `build_chapter_messages` 对比各块字数

## 实测（生产库副本，第 8 章同要点）

| 块 | 改前 | 改后（玄幻/当前库） | 改后（题材=历史） |
|---|---:|---:|---:|
| total_chars | 28299 | 17876 | 14691 |
| task | 7567 | 269 | 269 |
| skills | 5351 | 7810 | 5614 |
| graphrag | 3565 | 940 | 940 |
| references | 2730 | 1211 | 1211 |
| characters | 2096 | 1755 | 1755 |
| globalref | 1554 | 1387 | 398 |

未到路线图「~8000」的原因：剩余大头是作者已配置的写作 SKILL（历史 5614 字＝自定义 3022＋迁入示范 2443）与角色/连续性块；再砍需删改 SKILL 或等第 3/4 项。生产库《王从天降》genre 仍是「玄幻」——重新识别为「历史」可再少约 2.2k（修真世界观 SKILL 被题材门控掉）。

## 验收步骤（用户）

1. **重启后端**（`dev.py` 非热重载；启动时 `seed_skills.install` 才会把「正文形态与常识示范」装进库，否则迁出的 fewshot 不在上下文里）。
2. 生成一章 → 看上下文审计：`task` 只剩本章任务；`graphrag` 无【出场人物】；`references` 不含最近 3 章摘要；`skills` 含新 SKILL。
3. 可选：概览页「重新识别题材」→ 历史；再生成一章对比 total_chars 与 ttft_ms。
4. 首字延迟受思考长度主导（审计里 ttft 46s/思考 1.3 万字），需实跑一章确认是否下降。

## 排查发现（遗留）

- **entities 覆盖不足根因**：地点抽取仍走人工确认（`LocationORM` 为空）；关系回注要求 subject/object 在本章 characters 且当时已建角色卡，历史章节摄取时角色未入库 → `relations=0`。本次仅加地点注入兜底；根治需重摄取或并入 `feat/char-flow`。
- 通用池仍有玄幻词（不死血/龙骨/轩辕剑/龙象般若掌等 258 物品/39 技能），历史题材走 `genre.in_(["历史","通用"])` 仍会注入；属数据清理，后续可做。
- 新 SKILL「正文形态与常识示范」可在「写作技能」里编辑/禁用；若嫌大，可再压缩或改 `genres` 门控。

## 下一步（路线图第 3 项）

`feat/foreshadow-plan`：篇规划输出 `foreshadow_plan`（plant/resolve + chapter_no），foreshadows 表加计划字段，章节只注入本章指定项，摄取只核对计划 + 新伏笔走 pending，清理现有重复伏笔；验收 foreshadows 块 545→0~2 条、钩子不再每章强制。

## 新对话开场白（直接复制）

> 继续做路线图第 3 项 `feat/foreshadow-plan`（伏笔与钩子生命周期）。先读 `.flow/docs/improvement-roadmap-20261227.md` 第 3 节和 `.flow/docs/handoff-context-slim-20261227.md`；基于最新 main 开分支，不要动其他主题；完成后停下验收再合 main。约束照旧：单测 `.venv\Scripts\python.exe -m pytest backend/tests/unit`（设 `$env:NA_LOG_DIR` 指向临时目录），小步提交，CHANGELOG 记一行，PowerShell5 用 `git commit -F` 临时文件，先读文件再改。
