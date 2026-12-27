"""上下文装配：把各层数据 + SKILL + 去 AI 味约束，按预算拼成最终 messages。

这是上下文引擎的出口。调用方（章节生成、剧情商讨）只需要给出
「写第几章、要点是什么」，剩下的查表、排序、裁剪全在这里完成。

设计上刻意把「本章指令」放在 user 消息的最后：
小模型对末尾指令的遵循度明显高于夹在中间的指令，
所以顺序是 世界观/角色/记忆/参考 → 本章要点 → 输出格式。
"""
import logging
from sqlalchemy.orm import Session
import os

from app.core.context.budget import (
    Block, BudgetPlan, plan_budget,
    P_CRITICAL, P_SKILL, P_REFERENCE,
)
from app.core.context import layers
from app.models.orm import ProjectORM
from app.services import app_config, global_ref_crud, humanizer, reference_crud, skill_dispatch

# 章节生成的底线系统提示词。SKILL 与去 AI 味块会追加在后面。
BASE_SYSTEM = (
    "你是一名中文网络小说的职业代笔，为作者续写正文。\n"
    "【铁律】\n"
    "1. 只输出本章正文，全中文（含标点）。不写标题、不写「好的」「本章如下」之类的开场白。\n"
    "2. ⚠️【严禁英文夹杂】正文必须是纯中文叙事，严禁夹带任何英文单词、拉丁字母、拼音或数字代号；"
    "表达「合理/可能/显然/重要」等概念必须用中文词，绝不可写 reasonable / possible / obviously 之类；"
    "即使写人物内心思考，思考内容也要用中文写出。\n"
    "3. 严禁复述本提示词的任何内容。\n"
    "4. 人物性格、境界、称呼、已发生剧情必须与下方资料一致；资料没写的可以合理发挥，"
    "但不得与资料冲突。\n"
    "5. 开头自然承接上一章结尾；章末钩子不是每章必须，平静收尾也成立，但不要为了钩子硬造事件。\n"
    "6. ⚠️【严禁复读】同一句完整描述（≥12字）、同一动作、同一心理活动、同一人物反应，"
    "在全章中绝不可原文重复出现；如需呼应前文，必须换用不同词句或不同视角改写，不得照搬。\n"
    "7. ⚠️【对话推进】每段对话必须带来新信息或新冲突，禁止用「他说/她说」来回重复同一套问答；"
    "每个说话者的身份、情绪、性格必须能从台词本身辨认出来（措辞、称呼、语气、话长都可以是载体）；"
    "对话标签只是补位工具，情绪与性格不许只靠标签交代。\n"
    "8. ⚠️【节奏】每 2~3 个段落必须推进剧情或揭示一项新事实，禁止原地打转、"
    "禁止用不同问句包装同一个问题反复发问。\n"
    "9. ⚠️【格式要求】正文须全程使用中文标点（逗号、句号、顿号、引号、冒号、破折号、省略号），"
    "每 40 字内至少出现一处标点；按场景转换、对话、动作切换自然换段；"
    "一般叙述段写 2~4 句（约 40~120 字），把环境、感知、动作的展开过程写足；"
    "战斗、追逐、对峙等紧张场景允许单句成段，但连续单句段不得超过 3 个，"
    "之后须接一段完整的叙述或对话；换段是为了节奏，不是逐句切分；"
    "内心独白、回忆、梦境同样用中文标点正常断句换段。\n"
)

# [MARK: DOC-ID-LOAD-SAFETY] 本系统提示词中任何「禁止暴露内部标记/id」的禁令，
# 都必须显式豁免 LOAD_REFS:<id> / LOAD_SETTING:<id> 协议指令——模型必须在
# Pass1 输出这些指令才能触发两阶段资料加载，否则设定/参考文档永远加载不出来。
# 若优化后发现「AI 不再加载设定/参考」，第一时间回到这里检查禁令是否把协议指令也禁了。
DISCUSSION_SYSTEM = (
    "你是作者的剧情顾问，熟悉这部作品的设定与已发生的剧情。\n"
    "先判断问题类型，再按对应模式回复——不要把所有问题都当成「需要给方案」来处理。\n"
    "\n"
    "【回答模式——先看类型再答】\n"
    "★ 事实查询类（问数值/名称/规则/官制/境界/人物关系等「是什么」）：\n"
    "  直接给答案，不超过150字。格式：结论（一句话）。依据：来源名称 → 具体数据。\n"
    "  禁止展开无关体系、禁止借题发挥写分析、禁止主动延伸剧情建议。\n"
    "★ 征询意见类（含「怎么」「怎么办」「如何」「给个方案」「参谋」等信号）：\n"
    "  给 2~3 个方向，每个不超过80字，标出各自代价/风险，落到具体人名/地名/已有伏笔。\n"
    "★ 闲聊/情绪类：自然对话，不超过100字，别硬拗回剧情。\n"
    "\n"
    "【输出纪律——严格遵守】\n"
    "1. 单次回复总长度不超过300字（约15行）；超长立即收尾，不要开新段落。\n"
    "2. 禁止复述用户的问题；禁止写「值得注意的是」「需要说明的是」「综上所述」等过渡废话。\n"
    "3. 禁止在你的回复正文里暴露任何内部标记：不要写出 `id=xxx`、`#标签`、文档文件名，"
    "也不要把 `LOAD_REFS`/`LOAD_SETTING` 字样写进给作者的正文里——这些都只在内部调度用。\n"
    "4. 不要编造设定条数、角色数量等精确数字；若不清楚就据实列出你知道的名称，"
    "不要凭空捏造一个总数（如「1200+」）。\n"
    "5. 当作者问「上一句问了什么」时，只依据真实对话历史回答；"
    "技能说明中的示例人物/示例情节不算真实对话内容。\n"
    "\n"
    "【协议指令豁免——重要】\n"
    "第3条的禁令仅约束「给作者的最终正文」。在正式作答前的第一轮，若你需要加载资料，"
    "仍必须输出 `LOAD_SETTING:<id>` 或 `LOAD_REFS:<id>` 指令——这是拉取设定/参考资料的"
    "必需协议，不受第3条限制。系统加载完成后会让你作答，用户不会看到这条指令本身。"
)

# 仅在「作者明确征询意见/方案/方向」时追加，避免事实问答被硬塞 2~3 个方案。
ADVICE_DIRECTIVE = (
    "【本次为「征询意见」类提问】作者正在寻求方案或方向建议，"
    "请一次给出 2~3 个可选方向，并分别说明各自代价与取舍，"
    "同时指出与已有设定的冲突点。"
)

# 征询意见类信号词：命中即视为作者在要方案/方向/建议。
_ADVICE_HINTS = (
    "怎么写", "怎么办", "如何处理", "怎么处理", "怎么安排", "怎么设计", "怎么推进",
    "怎么收", "怎么选", "怎么破", "怎么破局", "怎么走", "怎么发展", "下一步",
    "给个方案", "给方案", "出个方案", "给点建议", "参谋一下", "帮我参谋", "帮我看看",
    "建议", "意见", "参谋", "推荐", "方向", "取舍", "该不该", "要不要", "能不能",
    "利弊", "优劣", "分析一下", "你觉得", "有什么选择", "哪个好", "如何写", "如何设计",
    "如何安排", "如何推进",
)


logger = logging.getLogger(__name__)


def is_advice_request(text: str) -> bool:
    """判断最新一条用户消息是否为「征询意见/方案/方向」类提问。

    命中信号词、或以疑问/建议句式开头、或以问号结尾的短句，均视为征询意见。
    事实类提问（如「张三现在什么境界」）不应触发，避免被硬塞多个方案。
    """
    if not text:
        return False
    t = text.strip()
    if any(h in t for h in _ADVICE_HINTS):
        return True
    if t.startswith(("要不要", "该不该", "怎么", "如何", "是否", "能不能", "可不可以")):
        return True
    if (t.endswith("？") or t.endswith("?")) and len(t) <= 60:
        return True
    return False


def _mk(key: str, title: str, content: str, priority: int, order: int,
        min_chars: int = 0, required: bool = False) -> Block | None:
    if not (content or "").strip():
        return None
    return Block(key=key, title=title, content=content, priority=priority,
                 order=order, min_chars=min_chars, required=required)


def _sys_block(key: str, title: str, content: str, priority: int) -> Block | None:
    """system 侧块：不参与 plan_budget，只用于上下文审计的结构化记录。"""
    if not (content or "").strip():
        return None
    return Block(key=key, title=title, content=content, priority=priority,
                 order=0, required=True)


def _resolve_level(db: Session, override: str | None) -> str:
    if override:
        return override
    return app_config.get(db, app_config.KEY_CONTEXT_BUDGET, "standard")


def _resolve_layer_mode(override: str | None) -> str:
    """章节上下文的「按需层级」开关。

    full（默认）= 当前行为，零回归；
    relevant = 设定描述/伏笔/关系按相关性或命中裁剪。
    优先级：函数参数 > 环境变量 NA_CHAPTER_LAYER_MODE > 默认 full。
    """
    if override:
        return override
    return os.environ.get("NA_CHAPTER_LAYER_MODE", "full")


def build_chapter_messages(
    db: Session,
    project_id: str,
    *,
    chapter_no: int,
    article_id: str | None = None,
    volume_id: str | None = None,
    prompt_hint: str | None = None,
    word_range: dict | None = None,
    trigger_foreshadow_ids: list[str] | None = None,
    from_discussion: bool = True,
    budget_level: str | None = None,
    layer_mode: str | None = None,
    chapter_id: str | None = None,
    conversation_id: str | None = None,
) -> tuple[list[dict], dict]:
    """组装章节生成的 messages。

    返回 (messages, meta)。meta 里带着预算调试信息和参考文档命中明细，
    路由层可以把它当 SSE 事件推给前端——作者能看见「AI 这次到底读了什么」，
    这比让他猜为什么人设崩了要有用得多。
    """
    trigger_foreshadow_ids = trigger_foreshadow_ids or []
    word_range = word_range or {"min": 3000, "max": 5000}
    level = _resolve_level(db, budget_level)
    lmode = _resolve_layer_mode(layer_mode)

    # ---------- 1. 先识别本章可能涉及的实体 ----------
    # 用「本章要点 + 最近商讨」当线索，命中的角色/势力/地点会拿到全量注入
    hint_text = prompt_hint or ""
    disc_block = (
        layers.layer_discussion(db, project_id, chapter_id=chapter_id, conversation_id=conversation_id)
        if from_discussion else None
    )
    mention_src = [hint_text]
    if disc_block:
        mention_src.append(disc_block.content)
    mentions = layers.extract_mentions(db, project_id, *mention_src)

    # ---------- 1.5 实体图一跳扩展（A5 GraphRAG）----------
    # 要点提到配角 B → 把 B 的师父/同门/所属宗门/关联地点提升为「本章重点实体」，
    # 交给下面各层按全量渲染（否则它们只是一行简写，AI 写「回宗门搬救兵」时只能现编）。
    graph_trace: dict = {}
    try:
        from app.services import entity_graph
        if entity_graph.enabled(db):
            mentions, graph_trace = entity_graph.expand(db, project_id, mentions)
        else:
            graph_trace = {"enabled": False, "reason": "配置关闭"}
    except Exception as e:  # noqa: BLE001
        logger.warning(f"[builder] 实体图扩展跳过: {type(e).__name__}: {str(e)[:80]}")
        graph_trace = {"enabled": True, "error": f"{type(e).__name__}: {str(e)[:80]}"}
    # ---------- 1.6 GraphRAG 注入块（docs/09 §3，阶段 A3/A5）----------
    # 新关系层（entity_relations：角色-技能-物品-势力-地点 任意实体对）一跳装配，
    # 产出**独立注入块**（技能/物品/势力/地点 + 关系网）；死亡角色只给「名字+关系+已死亡」。
    # 与上面的 mentions 扩展互补：那边扩的是"要全量渲染的实体"，这边补"关系与关联物"。
    #
    # 🔴 blocks / _add 必须**先于**本块定义（2026-09-20 修复）：
    # 原先它们定义在下方「2. 逐层取数」处，而本块提前调用 _add → Python 把 _add 当作
    # 局部变量、访问时尚未绑定 → UnboundLocalError → 被本块 except Exception 静默吞掉，
    # 只在 error.log 留一行「[builder] GraphRAG 块跳过」，肉眼极易忽略。
    # 后果：GraphRAG 块（P_CRITICAL，order=45）长期静默丢失，每次章节生成都少一块上下文。
    blocks: list[Block] = []

    def _add(b: Block | None):
        if b is not None:
            blocks.append(b)

    try:
        from app.services import graph_rag
        if graph_rag.enabled(db):
            seed_names = sorted(mentions.get("characters") or set())[:10]
            # include_characters=False：人物卡已由 layer_characters 注入，GraphRAG 只补
            # 技能/物品/势力/地点/关系网，避免同一批人物简介重复注入（context-slim）。
            _inj = graph_rag.build_injection(
                db, project_id, names=seed_names,
                max_edges=40, include_characters=False,
            )
            if _inj:
                _add(_mk(key="graphrag", title="关联实体与关系网（一跳）",
                         content=_inj, priority=P_CRITICAL, order=45))
    except Exception as e:  # noqa: BLE001
        logger.warning(f"[builder] GraphRAG 块跳过: {type(e).__name__}: {str(e)[:80]}")


    # ---------- 2. 逐层取数 ----------
    recent_n = int(app_config.get(db, app_config.KEY_RECENT_MEMORY_N, 3) or 3)

    _add(disc_block)
    query_text = hint_text + " " + (disc_block.content if disc_block else "")
    _add(layers.layer_world(db, project_id, volume_id=volume_id, article_id=article_id,
                            mode=lmode, query_text=query_text))
    _add(layers.layer_characters(db, project_id, focus_names=mentions.get("characters")))
    _add(layers.layer_entities(db, project_id, focus=mentions, mode=lmode, query_text=query_text))
    _add(layers.layer_foreshadows(db, project_id, trigger_ids=trigger_foreshadow_ids,
                                  mode=lmode, query_text=query_text))
    _add(layers.layer_stage_summaries(db, project_id, chapter_no))
    _add(layers.layer_recent_memories(db, project_id, chapter_no, limit=recent_n))
    # Phase 7.2：作者已确认的篇规划（本章任务卡，P_CRITICAL 级）—— 放在指令组之前
    _add(layers.layer_chapter_plan(db, project_id, article_id=article_id, chapter_no=chapter_no))
    _add(layers.layer_prev_chapter(db, project_id, chapter_no))

    # ---------- 3. 参考文档：按相关性挑，不再一股脑全塞 ----------
    entity_names: set[str] = set()
    for v in mentions.values():
        entity_names |= v
    ref_text, ref_detail = reference_crud.pick_relevant(
        db, project_id, article_id,
        query_text=hint_text + " " + (disc_block.content if disc_block else ""),
        entity_names=entity_names,
        # 最近 N 章已由 recent_memory 块给出，篇章摘要里对应章段不再重复注入
        exclude_chapter_nos={chapter_no - i for i in range(1, recent_n + 1)},
    )
    _add(_mk("references", "【参考资料】", ref_text, P_REFERENCE, order=70, min_chars=500))

    # ---------- 4. 本章指令（永不裁剪） ----------
    task_lines = [f"现在创作第 {chapter_no} 章。"]
    if hint_text.strip():
        task_lines.append(f"本章要点（作者指定，必须完成）：{hint_text.strip()}")
    else:
        task_lines.append("作者未指定要点，请依据上方商讨记录与前情，推进最合理的下一步剧情。")
    task_lines.append(
        f"本章正文不少于 {word_range.get('min', 3000)} 字（硬性要求，写不满即不合格）；"
        "写透场景=写足细节与展开过程，不等于提前收束。"
    )
    # 2026-12-27 refactor/context-slim：原先硬编码在本块的 ~7000 字 fewshot / 方法论
    # （分段形态/对话形态/描写对照/语体表/感官常识/人情世故/角色认知边界）已迁入
    # 预置 SKILL「正文形态与常识示范」（seed_skills.py），作者可在「写作技能」里编辑或禁用；
    # 本块只保留本章任务本身（要点/节拍/字数/钩子/新角色），避免与 SKILL / BASE_SYSTEM 重复。
    task_lines.append(
        "本章只写要点指定的内容；要点里顺带一提的东西不要写成主线，更不要围着它加戏设钩。"
    )
    _add(_mk("task", "【本章任务】", "\n".join(task_lines),
             P_CRITICAL, order=90, required=True))

    plan: BudgetPlan = plan_budget(blocks, level)

    # ---------- 5. 系统提示词：底线 + SKILL + 去 AI 味 ----------
    sys_parts = [BASE_SYSTEM]
    _ref_block = ""
    _human_block = ""
    _proj = None
    try:
        _proj = db.query(ProjectORM).filter_by(id=project_id).first()
    except Exception as e:  # noqa: BLE001
        logger.warning(f"[builder] 读取项目题材失败: {type(e).__name__}: {str(e)[:80]}")
    _proj_genre = getattr(_proj, "genre", None)

    skill_block = skill_dispatch.build_block(db, "chapter", genre=_proj_genre)
    if skill_block:
        sys_parts.append(skill_block)

    # ---------- 5.5 E4 全局条目库注入（docs/03 阶段E）----------
    # 通用词候选 + 造物尺度进 system：AI 取名/造物优先用惯例词，防"伐骨丹"式硬造。
    # 回滚开关 app_configs globalref.inject_on_generate（默认开，置 False 即关）。
    # 条目库为空/查询异常一律跳过，不阻断生成。
    if app_config.get(db, app_config.KEY_GLOBALREF_INJECT, True):
        try:
            _ref_block = global_ref_crud.build_injection_block(
                db, genre=_proj_genre) or ""
            if _ref_block:
                sys_parts.append(_ref_block)
        except Exception as e:  # noqa: BLE001
            logger.warning(f"[builder] 全局条目库注入跳过: {type(e).__name__}: {str(e)[:80]}")

    if app_config.get(db, app_config.KEY_HUMANIZE_INJECT, True):
        # 2026-09-13 拍板：normal 档的禁令+写法准则与「去AI味·网文正文」SKILL 内容大量重复，
        # 双份「删减指令」把模型推向过度节俭（实测段均 12 字、句句成段）。
        # 统一降为 light：只保留最毒的 4 条句式禁令做双保险，完整纪律以 SKILL 为准。
        _human_block = humanizer.build_prompt_block(scene="novel", level="light") or ""
        sys_parts.append(_human_block)

    system = "\n\n".join(p for p in sys_parts if p and p.strip())

    user = plan.render()
    messages = [
        {"role": "system", "content": system},
        {"role": "user", "content": user},
    ]

    # ---------- 6. 上下文审计块（结构化，供 context_audit.record 落库；不进 SSE）----------
    sys_audit = [
        b for b in (
            _sys_block("system_base", "系统提示词·底线", BASE_SYSTEM, P_CRITICAL),
            _sys_block("skills", "写作 SKILL", skill_block, P_SKILL),
            _sys_block("globalref", "全局条目库与造物尺度", _ref_block, P_SKILL),
            _sys_block("humanize", "去 AI 味规则", _human_block, P_SKILL),
        ) if b is not None
    ]

    meta = {
        "budget": plan.debug(),
        "references": ref_detail,
        "mentions": {k: sorted(v) for k, v in mentions.items()},
        "entity_graph": graph_trace,
        "skills": skill_dispatch.explain(db, "chapter", genre=_proj_genre),
        "layer_mode": lmode,
        "system_chars": len(system),
        "user_chars": len(user),
        "total_chars": len(system) + len(user),
        # 结构化块列表（含块正文）：路由层在推 SSE 前 pop 掉，只交给审计录制器
        "audit_blocks": plan.audit_blocks(system_blocks=sys_audit),
    }
    return messages, meta


def build_discussion_system(
    db: Session,
    project_id: str,
    *,
    chapter_id: str | None = None,
    chapter_no: int | None = None,
    article_id: str | None = None,
    budget_level: str | None = None,
    query_text: str = "",
) -> tuple[str, dict]:
    """组装剧情商讨的系统提示词。

    改造前商讨是个「瞎子」——只有一句通用人设，作者问「张三现在什么境界」它只能编。
    这里把世界观、角色、伏笔、最近记忆一并注入，商讨才谈得上有依据。
    商讨不需要上一章全文，预算比生成低一档。
    """
    level = _resolve_level(db, budget_level)
    if level == "loose":
        level = "standard"   # 商讨吃不下那么多，也没必要

    ref_no = chapter_no if chapter_no is not None else 10 ** 6  # 未指定则视作「最新」
    blocks: list[Block] = []

    def _add(b: Block | None):
        if b is not None:
            blocks.append(b)

    # ---------- 0. 实体识别 + 一跳扩展（08-B11：A5 GraphRAG 扩展到商讨路径）----------
    # 章节生成路径早有此能力（本文件 :184），商讨此前一直没接：作者问「张三的师父是谁」，
    # 张三的师父在 layer_characters 里只是一行简写 → 顾问只能现编。
    # 现在把**作者问题里提到的实体**做图扩展（师父/同门/所属宗门/关联地点提升为 focus），
    # 这些实体就会拿到全量人设/势力描述。仅对 query_text 生效（用户在问什么才扩展什么）。
    mentions: dict[str, set[str]] = {
        "characters": set(), "factions": set(), "locations": set(),
    }
    graph_trace: dict = {}
    if (query_text or "").strip():
        mentions = layers.extract_mentions(db, project_id, query_text)
        try:
            from app.services import entity_graph
            if entity_graph.enabled(db):
                mentions, graph_trace = entity_graph.expand(db, project_id, mentions)
            else:
                graph_trace = {"enabled": False, "reason": "配置关闭"}
        except Exception as e:  # noqa: BLE001
            logger.warning(f"[context.builder] 商讨实体图扩展跳过: {type(e).__name__}: {str(e)[:80]}")
            graph_trace = {"enabled": True, "error": f"{type(e).__name__}: {str(e)[:80]}"}

    # 设定库改为 B 方案：目录 + 按需加载，不再把 description 常驻注入 system。
    # 目录由 build_setting_catalog 生成并附在 system 末尾，详情按 LOAD_SETTING 拉取。
    _add(layers.layer_characters(db, project_id, focus_names=mentions.get("characters")))
    _add(layers.layer_entities(db, project_id, focus=mentions))
    _add(layers.layer_foreshadows(db, project_id))
    _add(layers.layer_stage_summaries(db, project_id, ref_no))
    _add(layers.layer_recent_memories(db, project_id, ref_no, limit=5))

    plan = plan_budget(blocks, level)

    sys_parts = [DISCUSSION_SYSTEM]
    body = plan.render()
    if body:
        sys_parts.append(
            "以下是这部作品的现有资料（角色/势力/伏笔/记忆等），回答必须以此为准：\n\n"
            "⚠️ 重要：当问题涉及官制品级、境界等级、货币体系等世界观设定时，"
            "若你已通过 LOAD_SETTING 加载了对应体系的完整说明，必须严格以其数据作答，"
            "不得使用你训练数据中的其他朝代或通用知识替代；"
            "若尚未加载，请先输出 LOAD_SETTING 加载后再答（见下方【设定库目录】）。\n\n"
            + body
        )

    _proj_genre = None
    try:
        _p = db.query(ProjectORM).filter_by(id=project_id).first()
        _proj_genre = getattr(_p, "genre", None)
    except Exception as e:  # noqa: BLE001
        logger.warning(f"[builder] 商讨读取项目题材失败: {type(e).__name__}: {str(e)[:80]}")
    skill_block = skill_dispatch.build_block(db, "discussion", genre=_proj_genre)
    if skill_block:
        sys_parts.append(skill_block)

    # 触发式顾问指令：仅当作者最新一条消息是「征询意见/方案/方向」类提问时才追加，
    # 事实类问答不强制给 2~3 个方案，避免硬凑。
    advice_text = ADVICE_DIRECTIVE if is_advice_request(query_text) else ""
    if advice_text:
        sys_parts.append(advice_text)

    # 设定库目录（B 方案）：仅列 id + 名称，详情按需 LOAD_SETTING 加载，
    # 避免把全部设定描述常驻塞爆窗口。风格与参考文档目录一致（只给标识，靠模型按需请求）。
    setting_catalog = ""
    try:
        setting_catalog = layers.build_setting_catalog(db, project_id) or ""
        if setting_catalog:
            sys_parts.append(setting_catalog)
    except Exception as e:  # noqa: BLE001
        logger.warning(f"[context.builder] 设定目录构造失败，跳过: {e}")

    system = "\n\n".join(p for p in sys_parts if p and p.strip())

    # 上下文审计块（结构化，供 context_audit.record 落库；路由层推 SSE 前 pop）
    sys_audit = [
        b for b in (
            _sys_block("system_base", "系统提示词·商讨顾问", DISCUSSION_SYSTEM, P_CRITICAL),
            _sys_block("skills", "写作 SKILL", skill_block, P_SKILL),
            _sys_block("advice", "征询意见指令", advice_text, P_SKILL),
            _sys_block("setting_catalog", "设定库目录", setting_catalog, P_REFERENCE),
        ) if b is not None
    ]

    meta = {
        "budget": plan.debug(),
        "skills": skill_dispatch.explain(db, "discussion", genre=_proj_genre),
        "system_chars": len(system),
        # 观测一致性：与章节生成路径同键（08-B11），前端/日志可看「这次商讨扩展了谁」
        "entity_graph": graph_trace,
        "audit_blocks": plan.audit_blocks(system_blocks=sys_audit),
    }
    return system, meta

    # ---------- 1.6 GraphRAG 注入块（docs/09 §3，阶段 A3/A5）----------
    # 新关系层（entity_relations：角色-技能-物品-势力-地点 任意实体对）一跳装配，
    # 产出**独立注入块**（技能/物品/势力/地点 + 关系网）；死亡角色只给「名字+关系+已死亡」。
    # 与上面的 mentions 扩展互补：那边扩的是"要全量渲染的实体"，这边补"关系与关联物"。
    try:
        from app.services import graph_rag
        if graph_rag.enabled(db):
            seed_names = sorted(mentions.get("characters") or set())[:10]
            # include_characters=False：人物卡已由 layer_characters 注入，GraphRAG 只补
            # 技能/物品/势力/地点/关系网，避免同一批人物简介重复注入（context-slim）。
            _inj = graph_rag.build_injection(
                db, project_id, names=seed_names,
                max_edges=40, include_characters=False,
            )
            if _inj:
                _add(_mk(key="graphrag", title="关联实体与关系网（一跳）",
                         content=_inj, priority=P_CRITICAL, order=45))
    except Exception as e:  # noqa: BLE001
        logger.warning(f"[builder] GraphRAG 块跳过: {type(e).__name__}: {str(e)[:80]}")
