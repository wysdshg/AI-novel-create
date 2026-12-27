"""篇规划服务（Phase 7.2，2026-09-11）：「篇 = 规划单元」的落地。

流程：作者创建篇时给口述（可空）→ 检索模板 + 装配本书上下文 → LLM 出**章节级计划**
（`chapter_plan`：每章的 beat / 要点 / 新角色 / 召回角色 / 目标字数 / 章尾钩子）
→ 作者**逐行修改或 AI 只改一行**（`refine_line`）→ 拍板（`confirm`）
→ 生成时由 `layers.layer_chapter_plan` 把「本章任务」注入上下文。

三条防幻觉闸门（生成计划时）：
- `recall_chars`（召回老角色）→ 后端到 `characters` 表校验，查无此人即剔除；
- `new_chars`（引新角色）→ 只进 `planned_chars`，拍板后走既有的待确认实体机制，不直接写角色库；
- 未找到模板 → `origin="free"`（自由规划），不硬凑。

Phase 7.3.5（2026-09-13）新增两块，全部**零 LLM 成本**：
- **新角色引入链路**：`_run_planned_chars` 把 `new_chars` 落成 `plan_chars` 表的
  pending 引入单（限额 ≤3、首登场行号自动填），作者确认后建卡进角色库；
- **篇间交接差集**：`carryover_check` 取"上一次写作位置"最后 3 章的角色并集，
  与本篇计划引用做差集 → **警告**（非报错），让作者三选一（交代离场/安排出场/忽略）。

模型：默认 Qwen/Qwen3.8-Flash-Next（配置 `plan.model` 可切 `deepseek` 用 DeepSeek-Flash）；
默认开启思考（配置 `plan.enable_thinking` 可关）——计划是强语义任务（升档），调用次数少。
思考内容（reasoning）会收集进审计 runtime.thinking，不再丢弃。
"""
import copy
import json
import logging
import random
import time
import uuid
import re
from datetime import datetime

from sqlalchemy import or_
from sqlalchemy.orm import Session

from app.models.orm import (
    ArticlePlanORM, ArticleORM, ChapterMemoryORM, ChapterORM,
    CharacterORM, ForeshadowORM, PlannedCharORM, VolumeORM,
)
from app.services.plot_import import (
    _ds_post, _ms_post, ds_key, ms_key, make_usage_cb, parse_json_loose, sf_chat,
)
from app.services import app_config
from app.services import casting_crud
from app.services import plot_template_crud as tpl_crud

logger = logging.getLogger(__name__)

# 一篇新角色上限（docs/03 §7.3.5 约束②：LLM 没有成本感，不设限会一篇造五个）
PLANNED_CHAR_LIMIT = 8          # S2②（2026-09-17）：3 → 8（治"黑袍人"病——一篇常驻人口 3 → 6-8）
PLANNED_CHAR_LIMIT_STAGE_CHANGE = 12   # S2②：舞台切换（换地图/进入新舞台）篇放宽到 12


# ---------------------------------------------------------------------------
# 上下文装配（精简版：口述 + 模板 + 卷/前情/角色/伏笔）
# ---------------------------------------------------------------------------
def _book_context(db: Session, project_id: str, article_id: str) -> dict:
    """收集规划所需的本书上下文（全部容错：缺什么跳什么）。"""
    ctx: dict = {"volume_summary": "", "article_summary": "", "prev_arc": "", "characters": [], "foreshadows": []}
    try:
        art = db.query(ArticleORM).filter_by(id=article_id).first()
        if art is not None:
            ctx["article_title"] = art.name or ""
            # DEV-F9c：卷概要常为空（作者没写/新卷），兜底检索的主查询会退化成品名
            # （本项目篇名叫「第一篇」，语义空洞）→ 顺手收集篇简介当第二优先级的查询串。
            ctx["article_summary"] = (art.summary or "")[:200]
            vol = db.query(VolumeORM).filter_by(id=art.volume_id).first() if art.volume_id else None
            if vol is not None:
                ctx["volume_summary"] = (vol.summary or "")[:500]
    except Exception as e:  # noqa: BLE001
        logger.warning(f"[plan] 卷上下文缺失: {type(e).__name__}: {e}")
    try:
        # ⚠️ 必须排序 + 过滤（Phase 7.3 ③，2026-09-13 修）：
        # 原实现是裸的 `characters.limit(40)` —— **无排序、无筛选**，导致死角色、
        # 失踪角色、三百章没出现过的角色，与主角**平等地**进规划上下文
        # （docs/03 §7.3.5 实测记录：`plan_crud.py:49-50`）。
        # 现在：已死角色剔除；其余按「最近出场」倒序（活跃角色优先占 40 个名额）。
        chars = (db.query(CharacterORM)
                 .filter_by(project_id=project_id)
                 .filter(CharacterORM.status != "dead")
                 .order_by(CharacterORM.last_seen_chapter.desc().nullslast(),
                           CharacterORM.created_at.asc())
                 .limit(40).all())
        ctx["characters"] = [c.name for c in chars if c.name]
    except Exception as e:  # noqa: BLE001
        logger.warning(f"[plan] 角色上下文缺失: {type(e).__name__}: {e}")
    try:
        fos = (db.query(ForeshadowORM)
               .filter_by(project_id=project_id)
               .limit(15).all())
        ctx["foreshadows"] = [
            f"{f.description}（埋于第{f.buried_chapter or '?'}章，状态 {f.status or '—'}）"
            for f in fos if f.description
        ]
    except Exception as e:  # noqa: BLE001
        logger.warning(f"[plan] 伏笔上下文缺失: {type(e).__name__}: {e}")
    try:
        prev_ch = (db.query(ChapterORM)
                   .filter_by(project_id=project_id)
                   .order_by(ChapterORM.chapter_no.desc())
                   .first())
        if prev_ch is not None and prev_ch.content:
            ctx["prev_arc"] = (prev_ch.content or "")[-800:]
    except Exception as e:  # noqa: BLE001
        logger.warning(f"[plan] 前情上下文缺失: {type(e).__name__}: {e}")
    return ctx


def _templates_for_plan(db: Session, hint: str) -> tuple[list[dict], list[str], dict]:
    """按口述检索模板（top-4）；检索不可用/无结果 → 空列表（自由规划）。

    返回值第三项是 DEV-P3a ① 的精确键账（`key_match`），供 `raw_ai` 留痕。
    """
    try:
        # DEV-F9a（2026-10-03）：加 scale=arc —— F8 引入 265 条 scale=character 角色模板
        # 与情节骨架同表（plot_templates），不过滤会混进篇规划参考池（角色模板没有可注入的
        # 情节节拍，注入不出东西）。角色模板归建卡链（char_archetype 路）。
        r = tpl_crud.search(db, query=hint or "", top_k=4, scale=tpl_crud.SCALE_ARC)
        return r["items"], [t["id"] for t in r["items"]], (r.get("key_match") or {})
    except Exception as e:  # noqa: BLE001
        logger.warning(f"[plan] 模板检索失败: {type(e).__name__}: {e}")
        return [], [], {}


# ---------------------------------------------------------------------------
# 四分支选模板（DEV-F9b，2026-10-03 定稿）
#   ①作者显式选 → 锁定注入（标「作者指定」，跳过检索）
#   ②无选 + 有口述 → 口述检索 top-4（现状，回归保护）
#   ③无选 + 无口述 → 多路兜底检索（卷概要 / 篇名 / 活跃角色）
#   ④兜底仍空或检索挂了 → 随机抽骨架当灵感触发器（名单记 raw_ai）
# ---------------------------------------------------------------------------
def _locked_template(db: Session, template_id: str) -> dict | None:
    """取作者显式选定的骨架；只认 scale=arc 且 status=active，否则返回 None（按无选处理）。"""
    try:
        o = tpl_crud.get(db, template_id)
    except Exception as e:  # noqa: BLE001
        logger.warning(f"[plan] 指定模板读取失败: {type(e).__name__}: {e}")
        return None
    if o is None or o.scale != tpl_crud.SCALE_ARC or (o.status or "") != "active":
        return None
    return tpl_crud._to_dict(o)


def _fallback_queries(ctx: dict) -> tuple[str, list[str]]:
    """无口述时的多路兜底查询串：主查询按「卷概要 > 篇简介 > 篇名」逐级取，截 200 字。"""
    main = ((ctx.get("volume_summary") or "").strip()
            or (ctx.get("article_summary") or "").strip())[:200]
    extra: list[str] = []
    title = (ctx.get("article_title") or "").strip()
    if title:
        extra.append(title)
    names = [n for n in (ctx.get("characters") or []) if n][:8]
    if names:
        extra.append("、".join(names))
    if not main:
        main = extra[0] if extra else ""
    return main, [q for q in extra if q != main]


def _random_skeletons(db: Session) -> list[dict]:
    """随机灵感降级：从现役骨架池抽 4~5 条（灵感触发器定位，不追求可复现）。"""
    try:
        pool = tpl_crud.list_full(db, scale=tpl_crud.SCALE_ARC, status="active")
    except Exception as e:  # noqa: BLE001
        logger.warning(f"[plan] 随机骨架池读取失败: {type(e).__name__}: {e}")
        return []
    if not pool:
        return []
    return random.sample(pool, min(len(pool), random.randint(4, 5)))


def _picked_skeleton(templates: list[dict], lines: list[dict]) -> str | None:
    """随机降级后模型实际借鉴了哪一条（template_ref 里出现骨架名即算），供 raw_ai 记账。"""
    refs = " ".join(str(ln.get("template_ref") or "") for ln in lines)
    for t in templates:
        if t.get("name") and t["name"] in refs:
            return t["name"]
    return None


def _pick_templates(db: Session, hint: str, ctx: dict, *,
                    template_id: str | None = None,
                    force_free: bool = False) -> tuple[list[dict], list[str], str, dict]:
    """四分支主入口 → (模板, 模板 id, 分支名, 记账)。

    记账 dict 的内容随分支不同（DEV-P3a ① 起）：
      · author  → `{}`
      · hint    → `{"key_match": {...}}`（有精确键推断时；`search` 返回什么就记什么）
      · fallback→ `{"queries": [...], "random_ids": [...], "key_match": {...}?}`
    `generate_plan` 据此写 `raw_ai["key_match"]` / `raw_ai["fallback"]`。
    """
    if force_free:
        return [], [], "free", {}
    if template_id:
        t = _locked_template(db, template_id)
        if t is not None:
            return [t], [t["id"]], "author", {}
        logger.warning(f"[plan] 指定模板不可用（需 scale=arc 且 status=active），"
                       f"按自动匹配处理: {template_id}")
    if (hint or "").strip():
        # ⚠️ 必须走 `_templates_for_plan`：它带 scale=arc（F9a 加的，挡 265 张 character
        #    角色模板）且有 try/except 兜底。别在这里直接调 `tpl_crud.search` —— 我踩过：
        #    漏 scale 会让角色模板混进篇规划参考池，检索抛错还会炸掉整个计划生成。
        items, ids, km = _templates_for_plan(db, hint)
        return items, ids, "hint", ({"key_match": km} if km else {})

    main, extra = _fallback_queries(ctx)
    account: dict = {"queries": [q for q in [main] + extra if q], "random_ids": []}
    items: list[dict] = []
    try:
        r = tpl_crud.search(db, query=main, queries=extra,
                            scale=tpl_crud.SCALE_ARC, top_k=4)
        items = r.get("items") or []
        if r.get("key_match"):
            account["key_match"] = r["key_match"]
    except Exception as e:  # noqa: BLE001
        logger.warning(f"[plan] 无口述兜底检索失败（转随机灵感）: {type(e).__name__}: {e}")
    if items:
        return items, [t["id"] for t in items], "fallback", account
    rnd = _random_skeletons(db)
    if not rnd:
        return [], [], "free", account
    account["random_ids"] = [t["id"] for t in rnd]
    return rnd, account["random_ids"], "random", account


# ---------------------------------------------------------------------------
# 8B 口述增强 / 帮写（DEV-F9b B4：产物必须回到口述框让作者改，不做隐藏管道）
# ---------------------------------------------------------------------------
def _skeleton_brief(t: dict) -> str:
    """骨架压成一行给 8B 当参考（名 + logline + 节拍名，够它知道本篇走什么结构）。"""
    beats = [b.get("beat") for ph in (t.get("structure") or {}).get("phases") or []
             for b in (ph.get("beats") or []) if b.get("beat")]
    return f"《{t['name']}》{t.get('logline') or ''}｜节拍：{'、'.join(beats) or '—'}"


def _refine_hint_prompt(ctx: dict, tpl: dict | None, hint: str, mode: str) -> str:
    ask = ("作者已经写了一句简单的口述，请在保住它的剧情方向与专有名词的前提下把它扩写成标准口述。"
           if mode == "enhance" and (hint or "").strip()
           else "作者还没写口述，请依据参考骨架与本篇上下文拟一句标准口述。")
    return (
        "你是网文剧情策划助手。请把「本篇剧情口述」写成标准口述。\n"
        "标准口述 = 一句话（40~80 字），说清「谁在本篇要做什么、与谁冲突、结果把局面推成什么样」。\n\n"
        f"{ask}\n\n"
        f"参考骨架：{(_skeleton_brief(tpl) if tpl else '（作者未指定，按本篇上下文自行设计）')}\n"
        f"本篇篇名：{ctx.get('article_title') or '（未命名）'}\n"
        f"卷概要：{ctx.get('volume_summary') or '（无）'}\n"
        f"上一章结尾：…{(ctx.get('prev_arc') or '')[-400:]}\n"
        + (f"作者现有口述：{hint}\n" if (hint or "").strip() else "")
        + "\n输出要求：只输出那一句口述正文，从第一个字开始就是口述本身。"
    )


def refine_hint(db: Session, project_id: str, article_id: str, *,
                template_id: str | None = None, hint: str = "",
                mode: str = "enhance") -> dict:
    """用网关 qwen3-8B（关思考）增强或代写口述；**只返回文本**，不落库、不触发生成。"""
    ctx = _book_context(db, project_id, article_id)
    tpl = _locked_template(db, template_id) if template_id else None
    raw = sf_chat(db, _refine_hint_prompt(ctx, tpl, hint, mode),
                  scene="sf_refine_hint", max_tokens=300, temperature=0.4)
    text = (raw or "").strip().strip('"').strip('「」').strip()
    if not text:
        raise RuntimeError("口述增强失败：模型未返回内容")
    return {"hint": text, "mode": mode,
            "template_id": (tpl or {}).get("id"), "template_name": (tpl or {}).get("name")}


def resident_quota(active_count: int) -> int:
    """S4（03 §8.8）最简形态：常驻角色建议配额 —— **由活跃角色数推算，不手工配**。

    N = 活跃角色数 + 2（留新人空间），夹在 [6, 12]。
    这只是给规划 prompt 的一句**建议**（非硬性配额、非配置表——03 定稿：那会变成调参地狱）。
    """
    return max(6, min(12, int(active_count or 0) + 2))


PLAN_VARIANT_BUDGET_DEFAULT = 1800
PLAN_VARIANTS_PER_BEAT = 2
PLAN_THINKING_MAX_TOKENS_DEFAULT = 16000
PLAN_THINKING_TIMEOUT = 900
PLAN_NO_THINKING_MAX_TOKENS = 6000
PLAN_NO_THINKING_TIMEOUT = 300
PLAN_MODELS = ("qwen", "deepseek")
PLAN_MODEL_DEFAULT = "qwen"


def _template_blocks_text(templates: list[dict], mode: str = "hint", *,
                          include_variants: bool = True,
                          variant_budget: int = PLAN_VARIANT_BUDGET_DEFAULT) -> str:
    """模板 → 注入规划 prompt 的文本块（骨架节拍 + 按预算裁剪的走法概要）。

    节拍名始终保留（模型要靠它填 `template_ref`）；走法取 variants 的 `desc`
    （起承转合四段，缺失时退回 `how`），按 phase/beat 附在节拍名下方。
    每个模板的走法总字数不超过 `variant_budget`，超出截断并标注，避免整坨 JSON 撑爆 prompt。
    """
    t_blocks = []
    for t in templates:
        st = t.get("structure") or {}
        mark = "（作者指定）" if mode == "author" else ""
        lines = [f"《{t['name']}》{mark}—— {t.get('logline') or ''}（节奏 {t.get('rhythm') or '—'}）"]
        used = 0
        cut = False
        budget = max(0, int(variant_budget or 0))
        for ph in st.get("phases") or []:
            lines.append(f"  【{ph.get('phase') or '—'}】")
            for b in ph.get("beats") or []:
                lines.append(f"    · {b.get('beat') or '—'}")
                if not include_variants or cut:
                    continue
                walks: list[str] = []
                for v in b.get("variants") or []:
                    if not isinstance(v, dict):
                        continue
                    desc = str(v.get("desc") or v.get("how") or "").strip()
                    if desc:
                        walks.append(desc)
                    if len(walks) >= PLAN_VARIANTS_PER_BEAT:
                        break
                for i, w in enumerate(walks, 1):
                    remain = budget - used
                    if remain <= 0:
                        cut = True
                        break
                    if len(w) > remain:
                        w = w[:max(1, remain - 1)] + "…"
                        cut = True
                    used += len(w)
                    prefix = f"走法{i}" if len(walks) > 1 else "走法"
                    lines.append(f"      {prefix}：{w}")
        if cut:
            lines.append("    （走法概要已达字数上限，其余略）")
        t_blocks.append("\n".join(lines))
    return "\n\n".join(t_blocks) if t_blocks else "（无匹配模板，请根据口述与上下文自由设计本篇结构）"


def _template_section(templates: list[dict], mode: str = "hint", *,
                      include_variants: bool = True,
                      variant_budget: int = PLAN_VARIANT_BUDGET_DEFAULT) -> str:
    """模板区完整文本（标题 + 各模板块）；prompt 与审计共用同一份，保证所见即所发。"""
    t_text = _template_blocks_text(templates, mode=mode,
                                   include_variants=include_variants,
                                   variant_budget=variant_budget)
    if mode == "author":
        t_head = "【作者指定的参考模板（作者选定，请以此为本篇结构主线）】"
    elif mode == "random":
        t_head = ("【随机候选骨架（灵感触发器：作者未选模板、检索也无命中，故随机抽取）】\n"
                  "请结合上下文判断最贴合的 1 个作为主参考，其余可选；"
                  "把实际借鉴的节拍写进对应行的 template_ref。")
    else:
        t_head = "【候选模板（借鉴结构，不要照抄；与口述冲突时以口述为准）】"
    return f"{t_head}\n{t_text}"


def _plan_prompt(ctx: dict, templates: list[dict], hint: str,
                 n_chapters: int, resident_quota: int | None = None,
                 *, mode: str = "hint", template_section: str | None = None,
                 include_variants: bool = True,
                 variant_budget: int = PLAN_VARIANT_BUDGET_DEFAULT) -> str:
    """构造规划 prompt。

    模板注入 = 骨架（`name / logline / rhythm` + 各 phase 的节拍名）+ **走法概要**
    （variants 的起承转合 desc，按 phase/beat 附在节拍名下）。
    2026-09-13 曾为省 token 只送骨架，2026-12-27 审计验收确认 AI 参考不到模板走法，
    改回按预算注入：每模板走法 ≤ `variant_budget` 字（默认 1800，可配），超出截断标注；
    整坨 structure JSON 与 cast 明细仍不送。开关 `plan.template_variants`。

    保留 `beat 名` 是刻意的：模型要靠节拍名去填 `template_ref` 字段，这一层不能砍。

    `mode`（DEV-F9b 四分支）只改模板区的**说法**，注入格式不变：
    `author` = 作者显式选定（标「作者指定」，优先级高于检索候选）；
    `random` = 随机灵感候选（由模型自己挑最贴合的 1 个）；其余 = 检索候选。
    `template_section` 传入时直接使用（调用方与审计共用同一份文本）。
    """
    if template_section is None:
        template_section = _template_section(
            templates, mode=mode, include_variants=include_variants,
            variant_budget=variant_budget)

    ctx_lines = [
        f"篇名：{ctx.get('article_title') or '（未命名）'}",
        f"卷概要：{ctx.get('volume_summary') or '（无）'}",
        f"本书角色（可召回）：{'、'.join(ctx.get('characters') or []) or '（暂无）'}",
        f"未回收伏笔：{'；'.join(ctx.get('foreshadows') or []) or '（无）'}",
        f"最近正文结尾：…{(ctx.get('prev_arc') or '')[-3500:]}",
    ]

    return (
        f"你是网文结构师。请为本篇规划**逐章计划**（共 {n_chapters} 章），"
        "每章是一个「场」：有冲突、有推进、有结尾钩子。\n\n"
        "🔴 **反抄袭铁律（最高优先级）**：下面的模板内容**只借鉴节拍结构**（冲突如何升级、"
        "爽点如何释放），**严禁照抄其表层内容**——模板原文中出现的任何人名、地名、宗门/势力名、"
        "功法/法宝/血脉名、称号与具体桥段（如某宗退婚、某玉佩传承），一律不得出现在你的计划里，"
        "必须替换为自创的、符合本书世界观的名称与设定。输出中若出现源书专名视为不合格。\n\n"
        "🎭 **选角规则**：模板中的代称（如 友·配角1、敌·宗门2、主角）是**来源书的槽位编号**，"
        "不代表具体角色，**不要在你的计划中使用这些代称**。请把每个节拍实际需要的角色，"
        "映射到本书真实角色（从下方角色列表中选，如 主角→本书主角名），没有合适的就放 "
        "`new_chars` 标为新角色。计划的 `recall_chars`/`new_chars` 一律写**本书真实角色名**。\n\n"
        "👥 **新角色命名规则（S2①，治「黑袍人」病）**：\n"
        "  · `new_chars` 里**必须写具体姓名**（2~4 字中文名，符合本书世界观）；\n"
        "  · **严禁把代称当名字**：黑袍人 / 神秘人 / 路人甲 / 蒙面汉子 / 灰衣老者 一类一律不合格；\n"
        "  · 🔓 例外——剧情**刻意隐藏身份**的角色：允许暂用代称，但**必须带「（待揭晓）」后缀**\n"
        "    （如 \"黑袍人（待揭晓）\"），系统会标记待揭晓并在真名出现时归并；\n"
        # 🔴 DEV-P3a ②：举例名会被模型当素材直接用 —— P3 实测 prompt 里的示例「柳青岩」
        #    原样出现在 new_chars 与正文里，成了真角色。故改成一眼假的占位符 + 明令禁止照抄。
        "  · 格式示例（**只是占位符，禁止直接使用**）：如 「示例人名甲」「示例人名乙」；\n"
        "    实际名字必须符合本书世界观自创。\n"
        "  · 新角色要有戏份设计：首次出现的那一行必须给他具体的行动/对话，不许只挂名。\n\n"
        "🗺 **舞台判断（S2②）**：请在输出里加一个 `\"stage_change\"` 字段（true/false）——\n"
        "本篇是否**换了地图 / 进入全新舞台**（新宗门、新城市、新秘境、时间跳跃后的新阶段）。\n"
        "为 true 时：新角色名额放宽到 12 个，且**第 1~2 章必须先完成主要新角色的登场铺设**"
        "（先铺人，再写事——不许新角色在第 5 章才冒出来）。\n\n"
        "⚖ **人口基线（提示性，不阻塞）**：召回角色数 + 新角色数 < 6 时，请在 `notes` 里"
        "提醒作者「本篇可用角色偏少，建议补充新角色或召回旧角色」。\n\n"
        + (f"👤 **常驻角色建议**：本篇建议常驻约 {resident_quota} 人"
           "（按现有活跃角色数推算，**建议非硬性配额**）。\n"
           "  · 常驻角色 **≠ 每章都必须出场**——没戏份的角色不要硬安排事件；\n"
           "  · 不在常驻名单 **≠ 本篇不出现**——旧角色可通过他人回忆、他人提及自然引入。\n\n"
           if resident_quota else "")
        + f"作者口述（最高优先级，必须尊重）：{hint or '（未提供，参考模板与上下文设计）'}\n\n"
        f"【本书上下文】\n" + "\n".join(ctx_lines) +
        f"\n\n{template_section}\n\n"
        "输出 JSON（不要 markdown 代码块、不要任何额外说明）：\n"
        '{"lines":[{"no":1,"beat":"节拍名（4~8字）","summary":"本章剧情要点（60~120字，'
        '说清冲突与结果）","new_chars":["可引新角色"],"recall_chars":["召回老角色"],'
        '"target_words":3000,"hook":"章尾钩子（15字内）","template_ref":"借鉴的模板节拍"}],'
        '"stage_change":false,"notes":"给作者的整体说明（50字内）"}'
    )


# ---------------------------------------------------------------------------
# 生成 / 修改 / 拍板
# ---------------------------------------------------------------------------
def _valid_lines(lines) -> list[dict]:
    out = []
    for x in lines or []:
        try:
            no = int(x.get("no"))
        except (TypeError, ValueError):
            continue
        if not (x.get("summary") or x.get("beat")):
            continue
        out.append({
            "no": no,
            "beat": str(x.get("beat") or "").strip(),
            "summary": str(x.get("summary") or "").strip(),
            "new_chars": [str(c) for c in (x.get("new_chars") or [])],
            "recall_chars": [str(c) for c in (x.get("recall_chars") or [])],
            "target_words": int(x.get("target_words") or 3000),
            "hook": str(x.get("hook") or "").strip(),
            "template_ref": str(x.get("template_ref") or "").strip(),
        })
    out.sort(key=lambda x: x["no"])
    return out


def _plan_post(key: str, prompt: str, *, provider: str = PLAN_MODEL_DEFAULT,
               max_tokens: int, timeout: int, thinking: bool = False,
               on_usage=None, reasoning_out: list[str] | None = None) -> str:
    """篇规划单次调用分发：qwen → 魔搭 Qwen3.8-Flash-Next，deepseek → DeepSeek-Flash。"""
    if provider == "deepseek":
        return _ds_post(key, prompt, max_tokens=max_tokens, timeout=timeout,
                        thinking=thinking, on_usage=on_usage,
                        reasoning_out=reasoning_out)
    return _ms_post(key, prompt, max_tokens=max_tokens, timeout=timeout,
                    thinking=thinking, on_usage=on_usage,
                    reasoning_out=reasoning_out)


def _plan_llm_with_retry(ctx: dict, templates: list[dict], hint: str,
                         n_chapters: int, resident_quota: int | None, mode: str,
                         *, key: str, attempts: int = 2,
                         prompt_text: str | None = None,
                         enable_thinking: bool = False,
                         max_tokens: int = PLAN_NO_THINKING_MAX_TOKENS,
                         timeout: int = PLAN_NO_THINKING_TIMEOUT,
                         provider: str = PLAN_MODEL_DEFAULT,
                         reasoning_out: list[str] | None = None) -> dict:
    """调模型出计划，**解析失败自动重试 1 次**（DEV-P3a ③）。

    P3 实测：首次调用返回的行解析不出来 → 直接 400 给作者看；同一 prompt 重跑即成功。
    模型输出是随机的，一次抖动不该让作者白点一次「生成计划」。
    只重试 1 次（不是无限重试）：仍失败说明是真问题，该报错让作者/PM 看见。

    `enable_thinking`（2026-12-27 加）：篇规划开思考时由调用方同步给足
    `max_tokens`（reasoning 与 content 共用预算）与 `timeout`。

    返回 `parse_json_loose` 的结果 + `_attempts`（实际用了几次）+ `_raw`（最后一次原始
    输出，落 `raw_ai["last"]` 用）+ `_thinking`（最后一次思考内容）。均为下划线私有键，
    调用方 pop 掉。

    `provider`（2026-12-27 加）：qwen（默认，Qwen3.8-Flash-Next）/ deepseek（DeepSeek-Flash）。
    `reasoning_out` 传入可变列表时，失败路径也能拿到最后一次尝试的思考内容供审计。
    """
    last_raw = ""
    prompt = prompt_text if prompt_text is not None else _plan_prompt(
        ctx, templates, hint, n_chapters, resident_quota, mode=mode)
    _buf = reasoning_out if reasoning_out is not None else []
    scene = "ds_plan" if provider == "deepseek" else "ms_plan"
    for i in range(1, attempts + 1):
        last_raw = _plan_post(
            key, prompt, provider=provider, max_tokens=max_tokens, timeout=timeout,
            thinking=enable_thinking, on_usage=make_usage_cb(scene),
            reasoning_out=_buf) or ""
        data = parse_json_loose(last_raw) or {}
        if _valid_lines(data.get("lines")):
            if i > 1:
                logger.warning(f"[plan] 第 {i} 次尝试才解析出有效行（第 1 次模型输出不可用）")
            return {**data, "_attempts": i, "_raw": last_raw,
                    "_thinking": "".join(_buf)}
        if i < attempts:
            logger.warning(f"[plan] 第 {i}/{attempts} 次模型未输出有效行 → 自动重试 1 次（同参）")
    raise RuntimeError(f"计划生成失败：重试 {attempts - 1} 次后仍拿不到有效行；"
                       f"raw 前 200 字: {last_raw[:200]!r}")


def _record_plan_audit(db: Session, project_id: str, article_id: str, prompt_text: str,
                       ctx: dict, templates: list[dict], hint: str, mode: str,
                       account: dict, elapsed: float, *, status: str = "ok",
                       error: str | None = None, attempts: int | None = None,
                       output_preview: str | None = None,
                       template_text: str | None = None,
                       enable_thinking: bool = False,
                       max_tokens: int | None = None,
                       timeout: int | None = None,
                       provider: str = PLAN_MODEL_DEFAULT,
                       thinking: str | None = None) -> None:
    """篇规划上下文审计（feat/context-audit 多场景 · scene=plan）。

    记录本次规划实际发出去的东西：完整 prompt / 作者口述 / 模板参考（骨架+走法，
    与实际注入一致）/ 本书上下文 / 模型输出 / runtime。
    默认 off 不落库；任何失败只 warning，绝不影响规划主流程。
    """
    try:
        from app.services import context_audit
        from app.services import plot_import as _pi
        if provider == "deepseek":
            model_name = _pi.GW_DS_MODEL if getattr(_pi, "GW_ACTIVE", False) else _pi.DS_MODEL
            vendor = "deepseek"
        else:
            model_name = _pi.GW_MS_MODEL if getattr(_pi, "GW_ACTIVE", False) else _pi.MS_MODEL
            vendor = "modelscope"
        t_text = template_text if template_text is not None else (
            "\n".join(f"· 《{t.get('name')}》 {t.get('logline') or ''}"
                      for t in (templates or []))
            or "（无匹配模板 → 自由规划）")
        ctx_text = "\n".join([
            f"篇名：{ctx.get('article_title') or '（未命名）'}",
            f"卷概要：{ctx.get('volume_summary') or '（无）'}",
            f"角色（可召回）：{'、'.join(ctx.get('characters') or []) or '（暂无）'}",
            f"未回收伏笔：{'；'.join(ctx.get('foreshadows') or []) or '（无）'}",
            f"最近正文结尾：…{(ctx.get('prev_arc') or '')[-3500:]}",
        ])

        def _blk(key: str, title: str, content: str, priority: int,
                 included: bool = True, reason: str = "") -> dict:
            content = content or ""
            return {"key": key, "title": title, "priority": priority,
                    "chars": len(content), "included": included, "truncated": False,
                    "reason": reason, "content": content}

        blocks = [
            _blk("plan_prompt", "篇规划 prompt（完整）", prompt_text, 1000),
            _blk("hint", "作者口述", hint or "", 1000),
            _blk("templates", "检索到的模板（骨架 + 走法）", t_text, 900,
                 included=bool(templates), reason="" if templates else "无匹配模板"),
            _blk("plan_context", "本书上下文（卷/篇/角色/伏笔/前情结尾）", ctx_text, 800),
            _blk("plan_output", "模型输出", output_preview or "", 700,
                 included=bool(output_preview)),
        ]
        context_audit.record(
            db, project_id=project_id, blocks=blocks, scene="plan", article_id=article_id,
            runtime={
                "model_name": model_name, "vendor": vendor,
                "provider": provider,
                "enable_thinking": bool(enable_thinking),
                "thinking": thinking or "",
                "max_tokens": max_tokens,
                "timeout": timeout,
                "status": status, "error": error,
                "duration_ms": int(elapsed * 1000),
                "attempts": attempts,
                "mode": mode,
                "template_count": len(templates or []),
                "template_names": [t.get("name") for t in (templates or [])],
                "key_match": bool(account.get("key_match")),
            },
        )
    except Exception as e:  # noqa: BLE001 — 审计失败不影响规划
        logger.warning(f"[plan] 上下文审计落库失败（不影响规划）: {type(e).__name__}: {e}")


def generate_plan(db: Session, project_id: str, article_id: str, *,
                  hint: str = "", n_chapters: int = 8,
                  force_free: bool = False,
                  template_id: str | None = None) -> dict:
    """生成本篇的章节级计划（覆盖该篇的旧 draft）。

    模板来源见 `_pick_templates`（DEV-F9b 四分支：作者指定 / 口述检索 / 无口述多路兜底 /
    随机灵感）；`raw_ai["fallback"]` 记兜底账，`raw_ai["key_match"]` 记 DEV-P3a 的
    精确键推断与重排依据 —— 「这次模板是谁按什么依据选出来的」可查。
    """
    plan_provider = str(app_config.get(
        db, app_config.KEY_PLAN_MODEL, PLAN_MODEL_DEFAULT) or PLAN_MODEL_DEFAULT).strip().lower()
    if plan_provider not in PLAN_MODELS:
        plan_provider = PLAN_MODEL_DEFAULT
    if plan_provider == "deepseek":
        key = ds_key(db)
        if not key:
            raise RuntimeError("未配置 DeepSeek Key（app_configs.llm.deepseek_key）")
    else:
        key = ms_key(db)
        if not key:
            raise RuntimeError("未配置魔搭/网关 Key（app_configs.llm.modelscope_key 或 llm.gateway_key）")

    ctx = _book_context(db, project_id, article_id)
    templates, t_ids, mode, account = _pick_templates(
        db, hint, ctx, template_id=template_id, force_free=force_free)
    origin = "template" if templates else "free"

    # S4（03 §8.8 最简形态）：常驻角色建议配额 = 活跃角色数 + 2，夹 [6,12]（推算，不手工配）
    chars_all = db.query(CharacterORM).filter_by(project_id=project_id).all()
    active_count = sum(1 for c in chars_all if (c.status or "alive") == "alive")
    quota = resident_quota(active_count)

    include_variants = bool(app_config.get(
        db, app_config.KEY_PLAN_TEMPLATE_VARIANTS, True))
    try:
        variant_budget = int(app_config.get(
            db, app_config.KEY_PLAN_TEMPLATE_BUDGET, PLAN_VARIANT_BUDGET_DEFAULT)
            or PLAN_VARIANT_BUDGET_DEFAULT)
    except (TypeError, ValueError):
        variant_budget = PLAN_VARIANT_BUDGET_DEFAULT
    _tpl_section = _template_section(templates, mode=mode,
                                     include_variants=include_variants,
                                     variant_budget=variant_budget)

    plan_thinking = bool(app_config.get(db, app_config.KEY_PLAN_THINKING, True))
    if plan_thinking:
        try:
            plan_max_tokens = int(app_config.get(
                db, app_config.KEY_PLAN_THINKING_MAX_TOKENS,
                PLAN_THINKING_MAX_TOKENS_DEFAULT) or PLAN_THINKING_MAX_TOKENS_DEFAULT)
        except (TypeError, ValueError):
            plan_max_tokens = PLAN_THINKING_MAX_TOKENS_DEFAULT
        plan_timeout = PLAN_THINKING_TIMEOUT
    else:
        plan_max_tokens = PLAN_NO_THINKING_MAX_TOKENS
        plan_timeout = PLAN_NO_THINKING_TIMEOUT
    _audit_llm_kw = dict(enable_thinking=plan_thinking, max_tokens=plan_max_tokens,
                         timeout=plan_timeout, template_text=_tpl_section,
                         provider=plan_provider)

    _t_plan = time.monotonic()
    _plan_prompt_text = _plan_prompt(ctx, templates, hint, n_chapters, quota, mode=mode,
                                     template_section=_tpl_section)
    _thinking_buf: list[str] = []
    try:
        data = _plan_llm_with_retry(ctx, templates, hint, n_chapters, quota, mode, key=key,
                                    prompt_text=_plan_prompt_text,
                                    enable_thinking=plan_thinking,
                                    max_tokens=plan_max_tokens, timeout=plan_timeout,
                                    provider=plan_provider, reasoning_out=_thinking_buf)
    except Exception as e:
        _record_plan_audit(db, project_id, article_id, _plan_prompt_text, ctx, templates,
                           hint, mode, account, time.monotonic() - _t_plan,
                           status="error", error=f"{type(e).__name__}: {e}",
                           thinking="".join(_thinking_buf), **_audit_llm_kw)
        raise
    _plan_elapsed = time.monotonic() - _t_plan
    _plan_attempts = data.pop("_attempts", None)
    raw = data.pop("_raw", "") or ""
    _plan_thinking = data.pop("_thinking", "") or "".join(_thinking_buf)
    lines = _valid_lines(data.get("lines"))
    if not lines:
        _record_plan_audit(db, project_id, article_id, _plan_prompt_text, ctx, templates,
                           hint, mode, account, _plan_elapsed, status="error",
                           error="模型未输出有效行", attempts=_plan_attempts,
                           output_preview=raw, thinking=_plan_thinking, **_audit_llm_kw)
        raise RuntimeError(f"计划生成失败：模型未输出有效行；raw 前 200 字: {raw[:200]!r}")
    _record_plan_audit(db, project_id, article_id, _plan_prompt_text, ctx, templates,
                       hint, mode, account, _plan_elapsed, status="ok",
                       attempts=_plan_attempts, output_preview=raw,
                       thinking=_plan_thinking, **_audit_llm_kw)
    # S2②：舞台切换判断（换地图/新舞台 → 新角色名额放宽 + 前 2 章先铺人）
    stage_change = bool(data.get("stage_change"))

    # 防幻觉闸门：召回角色必须在 characters 表里真实存在
    valid_names = {c.name for c in db.query(CharacterORM)
                   .filter_by(project_id=project_id).all() if c.name}
    unknown: list[str] = []
    for ln in lines:
        kept = []
        for name in ln["recall_chars"]:
            if name in valid_names:
                kept.append(name)
            else:
                unknown.append(name)
        ln["recall_chars"] = kept
    if unknown:
        logger.warning(f"[plan] 召回角色查无此人（已剔除）: {unknown}")

    # 出场校验（Phase 7.3 ③）：**必须在落库前跑** —— 它会从 recall_chars 里剔除
    # 已死角色；放落库后跑的话，剔除结果只改了本地列表、DB 里仍是脏数据。
    blocked_dead: list[str] = []
    try:
        check = casting_crud.check_appearances(db, project_id, lines)
        blocked_dead = check.get("blocked_dead") or []
        if blocked_dead:
            logger.warning(f"[plan] 已死角色被从召回列表剔除: {blocked_dead}")
    except Exception as e:  # noqa: BLE001
        logger.warning(f"[plan] 出场校验失败（不影响计划）: {type(e).__name__}: {e}")

    # 同一篇只保留一条当前计划：旧 draft 直接覆盖；confirmed 的会归档进 raw_ai 历史
    old = (db.query(ArticlePlanORM)
           .filter_by(project_id=project_id, article_id=article_id)
           .order_by(ArticlePlanORM.updated_at.desc()).first())
    raw_ai = {"last": raw}
    # DEV-P3a ①：精确键推断与重排依据（哪张模板是因为「大类+子事件精确命中」被提前的）
    if account.get("key_match"):
        raw_ai["key_match"] = account["key_match"]
    # DEV-F9b：无口述兜底实际用了哪些查询串、随机抽了哪几条骨架（含模型最终借鉴的那条）留账
    if account.get("queries") or account.get("random_ids"):
        raw_ai["fallback"] = {"queries": account.get("queries") or [],
                              "random_ids": account.get("random_ids") or []}
        if account.get("random_ids"):
            raw_ai["fallback"]["picked"] = _picked_skeleton(templates, lines)
        if account.get("key_match"):
            raw_ai["fallback"]["key_match"] = account["key_match"]
    if old is not None and old.status == "confirmed":
        hist = (old.raw_ai or {}).get("history") or []
        hist.append({"plan": old.plan, "archived_at": datetime.utcnow().isoformat()})
        raw_ai["history"] = hist[-5:]

    if old is not None:
        old.template_ids = t_ids
        old.template_names = [t["name"] for t in templates]
        old.plan = {"lines": lines, "notes": str(data.get("notes") or ""),
                    "stage_change": stage_change}
        old.origin = origin
        old.raw_ai = raw_ai
        old.status = "draft"
        old.updated_at = datetime.utcnow()
        db.commit()
        db.refresh(old)
        return _finalize_plan(db, project_id, article_id, old, lines,
                              unknown, templates, blocked_dead, stage_change)

    o = ArticlePlanORM(
        id=uuid.uuid4().hex,
        project_id=project_id,
        article_id=article_id,
        template_ids=t_ids,
        template_names=[t["name"] for t in templates],
        plan={"lines": lines, "notes": str(data.get("notes") or ""),
              "stage_change": stage_change},
        origin=origin,
        raw_ai=raw_ai,
        status="draft",
        created_at=datetime.utcnow(),
        updated_at=datetime.utcnow(),
    )
    db.add(o)
    db.commit()
    db.refresh(o)
    return _finalize_plan(db, project_id, article_id, o, lines,
                          unknown, templates, blocked_dead, stage_change)


def _finalize_plan(db: Session, project_id: str, article_id: str,
                   plan: ArticlePlanORM, lines: list[dict],
                   unknown: list[str], templates: list[dict],
                   blocked_dead: list[str], stage_change: bool = False) -> dict:
    """落库后的三连增强（全部容错、绝不拖垮主业务）：
    向量选角（7.3③）→ 新角色落地（7.3.5）→ 篇间交接差集 + 回归材料预取（7.3.5）。
    carryover / reentry_materials 同时**存进 plan JSON**（拍板/前端读计划时可见）。
    """
    casting = _run_casting(db, project_id, article_id, lines)
    planned = _run_planned_chars(db, plan, lines, casting.get("castings"),
                                 stage_change=stage_change)

    cast_names = [c["character_name"] for c in (casting.get("castings") or [])
                  if c.get("character_name")]
    carry = carryover_check(db, project_id, article_id, lines, cast_names)
    reentry = _reentry_for_plan(db, project_id, casting.get("castings") or [])

    # S2②：人口基线（**提示而非报错，不阻塞**）——召回 + 新 < 6 就在计划 JSON 里挂提示
    population_hint = None
    total_pop = len(cast_names) + len(planned.get("planned_chars") or [])
    if total_pop < 6:
        population_hint = (f"本篇可用角色偏少（选角 {len(cast_names)} + 新角色 "
                           f"{len(planned.get('planned_chars') or [])} = {total_pop} < 6），"
                           "建议补充新角色或召回旧角色")

    if (carry.get("carryover_names") or reentry or population_hint):
        # ⚠️ 深拷贝断开共享引用（7.2 踩坑：new==old → UPDATE 被静默跳过）
        old_plan = plan.plan or {}
        plan.plan = copy.deepcopy({
            "lines": lines,
            "notes": old_plan.get("notes") or "",
            "stage_change": old_plan.get("stage_change") or False,
            "population_hint": population_hint,
            "carryover": carry,
            "reentry_materials": reentry,
        })
        plan.updated_at = datetime.utcnow()
        db.commit()
    return {"plan_id": plan.id, "lines": len(lines), "unknown_chars": unknown,
            "templates": [t["name"] for t in templates],
            "blocked_dead": blocked_dead, "carryover": carry,
            "population_hint": population_hint,
            **casting, **planned}


def _reentry_for_plan(db: Session, project_id: str,
                      castings: list[dict]) -> list[dict]:
    """对「蛰伏/离场却被选中」的角色做**回归理由材料包**（7.3.5，确定性预取，零 LLM）。

    谁需要材料 casting 已算（needs_reentry_note）；哪章消失台账已算（last_seen）；
    缺席期材料 = ①未回收伏笔（收伏笔优于凭空编）②缺席期世界线事件（实体命中）。
    三步全是确定性查询 —— 用 FC 等于把确定性任务交给不确定性组件（docs/03 定稿）。
    """
    out: list[dict] = []
    for c in castings:
        if not c.get("needs_reentry_note") or not c.get("character_id"):
            continue
        try:
            m = casting_crud.reentry_material(db, project_id, c["character_id"])
        except Exception as e:  # noqa: BLE001
            logger.warning(f"[plan] 回归材料预取失败 {c.get('character_name')}: "
                           f"{type(e).__name__}: {e}")
            continue
        if m:
            m["slot"] = c.get("slot")
            out.append(m)
    return out


def _run_casting(db: Session, project_id: str, article_id: str,
                 lines: list[dict]) -> dict:
    """计划落库后跑**向量选角**（Phase 7.3 ③，2026-09-13）。

    出场校验（死角色剔除）已在落库前跑过（见 generate_plan）—— 这里只做选角。
    选角**失败即降级**（无槽位/无角色池/embedding 挂了）→ 返回 `casting_reason`
    让前端能说清"这篇为什么没选角"，而不是静默无输出。
    整个函数**绝不抛异常**：选角是增强能力，不能让它把计划生成（主业务）带崩。
    """
    out: dict = {"casting_reason": None, "castings": []}
    try:
        r = casting_crud.cast_slots_for_plan(db, project_id, article_id)
        out["castings"] = r.get("castings") or []
        out["casting_reason"] = r.get("reason")
    except Exception as e:  # noqa: BLE001
        logger.warning(f"[plan] 向量选角失败（不影响计划）: {type(e).__name__}: {e}")
        out["casting_reason"] = f"{type(e).__name__}: {str(e)[:120]}"
    return out


# ---------------------------------------------------------------------------
# 新角色引入链路 + 篇间交接（Phase 7.3.5 B 档，2026-09-13，全零 LLM 成本）
# ---------------------------------------------------------------------------
# S2① 代称黑词（2026-09-17）：这些"名字"是模型偷懒的代称，不是具体姓名。
# 命中且未标「（待揭晓）」的 new_chars 直接剔除（后校验，防模型用敷衍名字绕过 prompt 约束）。
_PLACEHOLDER_WORDS = (
    "路人甲", "路人乙", "路人", "群众", "士兵", "侍卫", "弟子们",
    "黑袍人", "神秘人", "蒙面人", "蒙面汉子", "灰衣人", "灰衣老者",
    "黑衣人", "老者", "汉子", "中年人", "青年", "少女", "少年", "某人",
)


def _is_placeholder_name(name: str) -> bool:
    """判定一个 new_char 名字是不是"敷衍代称"：命中黑词，或长度 <2，或含泛指后缀。"""
    n = (name or "").strip()
    if len(n) < 2:
        return True
    if any(w in n for w in _PLACEHOLDER_WORDS):
        return True
    return False


def _run_planned_chars(db: Session, plan: ArticlePlanORM, lines: list[dict],
                       castings: list[dict] | None = None,
                       stage_change: bool = False) -> dict:
    """把计划里的 `new_chars` 落成 `plan_chars` 表的 **pending 引入单**。

    - 限额（S2②）：普通篇 ≤ `PLANNED_CHAR_LIMIT`(8)；**舞台切换篇 ≤ 12**
      （按**首次出现顺序**保留，超出的剔除并告警）；
    - **代称分流（S2①）**：带「（待揭晓）」后缀的名字 → `name_known=False` 落库
      （允许代称，但标记待揭晓、真名出现时由写后摄取归并）；其余必须是具体姓名——
      命中黑词（路人甲/黑袍人/神秘人…）且无待揭晓标记的 **直接剔除**（后校验，防模型绕过）；
    - `first_appearance` 自动填 = 首次出现的行为篇内章号（约束③的数据基础）；
    - 重生成/行编辑后重落时**只清 pending 行**：作者已确认（confirmed，角色已建卡）
      或已忽略（dismissed）的意志不因重算而蒸发，同名跳过；
    - `unmatched_slots`：casting 里没配上角色的功能位 —— 与新角色是**同一条链**
      （槽位没匹配到 → 作者在计划页"新建角色 / 改选现有角色"），但**不自动猜绑定**。
    整个函数**绝不抛异常**（与 _run_casting 同款纪律：增强能力不拖垮主业务）。
    """
    out: dict = {"planned_chars": [], "new_chars_dropped": [],
                 "unmatched_slots": [], "planned_chars_reason": None}
    try:
        # 1. 收集（按首次出现顺序，去重）+ S2① 代称分流后校验
        limit = (PLANNED_CHAR_LIMIT_STAGE_CHANGE if stage_change
                 else PLANNED_CHAR_LIMIT)
        seen: dict[str, int] = {}
        name_known: dict[str, bool] = {}
        rejected: list[str] = []
        for ln in lines:
            for nm in (ln.get("new_chars") or []):
                s = str(nm).strip()
                if not s or s in seen:
                    continue
                pending_reveal = s.endswith("（待揭晓）") or s.endswith("(待揭晓)")
                base = re.sub(r"[（(]待揭晓[)）]$", "", s).strip()
                if _is_placeholder_name(base) and not pending_reveal:
                    rejected.append(s)          # 黑词代称且没标待揭晓 → 剔除
                    continue
                seen[s] = int(ln.get("no") or 0)
                name_known[s] = not pending_reveal
        if rejected:
            logger.warning(f"[plan] new_chars 命中代称黑名单且未标「待揭晓」（已剔除）: {rejected}")
        keep = dict(list(seen.items())[:limit])
        out["new_chars_dropped"] = list(seen)[limit:]
        if out["new_chars_dropped"]:
            logger.warning(f"[plan] 新角色超出限额 {limit}"
                           f"（{'舞台切换篇' if stage_change else '普通篇'}），已剔除: "
                           f"{out['new_chars_dropped']}")

        # 2. 旧行：pending 清掉重落；confirmed/dismissed 保留（同名跳过）
        kept_names: set[str] = set()
        for o in db.query(PlannedCharORM).filter_by(plan_id=plan.id).all():
            if (o.status or "pending") == "pending":
                db.delete(o)
            else:
                kept_names.add(o.name)
        now = datetime.utcnow()
        for name, no in keep.items():
            if name in kept_names:
                continue
            db.add(PlannedCharORM(
                id=uuid.uuid4().hex,
                plan_id=plan.id,
                project_id=plan.project_id,
                article_id=plan.article_id,
                name=name,
                name_known=name_known.get(name, True),
                first_appearance=no,
                status="pending",
                created_at=now,
                updated_at=now,
            ))
        db.commit()

        # 3. casting 的 unmatched 槽位（给计划页做"新建 / 改选"的关联提示）
        for c in (castings or []):
            if not c.get("character_id") and c.get("slot"):
                out["unmatched_slots"].append(
                    {"slot": c["slot"], "slot_desc": c.get("slot_desc") or ""})

        out["planned_chars"] = [_planned_to_dict(o) for o in
                                db.query(PlannedCharORM).filter_by(plan_id=plan.id)
                                .order_by(PlannedCharORM.first_appearance.asc()).all()]
    except Exception as e:  # noqa: BLE001
        db.rollback()
        logger.warning(f"[plan] 新角色落地失败（不影响计划）: {type(e).__name__}: {e}")
        out["planned_chars_reason"] = f"{type(e).__name__}: {str(e)[:120]}"
    return out


def _planned_to_dict(o: PlannedCharORM) -> dict:
    return {
        "id": o.id,
        "name": o.name,
        "slot": o.slot,
        "slot_desc": o.slot_desc,
        "first_appearance": o.first_appearance,
        "status": o.status,
        "character_id": o.character_id,
        "name_known": bool(getattr(o, "name_known", True)),
    }


def refresh_planned_chars(db: Session, project_id: str, article_id: str) -> dict:
    """行编辑（save_lines/refine_line）后重落 pending 引入单（保持与 lines 同步）。"""
    plan = (db.query(ArticlePlanORM)
            .filter_by(project_id=project_id, article_id=article_id)
            .order_by(ArticlePlanORM.updated_at.desc()).first())
    if plan is None:
        return {"planned_chars": [], "new_chars_dropped": [],
                "unmatched_slots": [], "planned_chars_reason": None}
    lines = (plan.plan or {}).get("lines") or []
    return _run_planned_chars(db, plan, lines)


def list_planned_chars(db: Session, project_id: str, article_id: str) -> list[dict]:
    """读该篇当前计划的引入单（含 confirmed/dismissed —— 作者的决策历史要可见）。"""
    plan = (db.query(ArticlePlanORM)
            .filter_by(project_id=project_id, article_id=article_id)
            .order_by(ArticlePlanORM.updated_at.desc()).first())
    if plan is None:
        return []
    rows = (db.query(PlannedCharORM)
            .filter_by(plan_id=plan.id)
            .order_by(PlannedCharORM.first_appearance.asc()).all())
    return [_planned_to_dict(o) for o in rows]


def update_planned_char(db: Session, project_id: str, article_id: str, pc_id: str, *,
                        slot: str | None = None,
                        slot_desc: str | None = None,
                        first_appearance: int | None = None,
                        status: str | None = None) -> dict:
    """作者调整引入单：绑槽位 / 改首登场章 / 忽略（dismiss）。"""
    o = db.query(PlannedCharORM).filter_by(id=pc_id, project_id=project_id,
                                           article_id=article_id).first()
    if o is None:
        raise RuntimeError("引入单不存在")
    if slot is not None:
        o.slot = str(slot).strip() or None
    if slot_desc is not None:
        o.slot_desc = str(slot_desc).strip() or None
    if first_appearance is not None:
        o.first_appearance = int(first_appearance)
    if status is not None:
        if status not in ("pending", "dismissed", "confirmed"):
            raise RuntimeError(f"未知状态 {status}")
        o.status = status
    o.updated_at = datetime.utcnow()
    db.commit()
    return _planned_to_dict(o)


def confirm_planned_char(db: Session, project_id: str, article_id: str, pc_id: str, *,
                         attrs: dict | None = None) -> dict:
    """作者确认引入单 → 真正建卡进 `characters`（补上断掉的一环）。

    复用写后摄取确认的同一套写入纪律：**重名跳过**（同名即同人，重复建卡会让
    后续注入出现两份互相矛盾的设定）。建卡成功回链 `character_id`、置 confirmed。
    `first_appearance` 保持篇内行号 —— 全局章号等该章真写完由 last_seen 派生，不猜。
    """
    from app.schemas.database import CharacterCreate
    from app.services import character_crud

    o = db.query(PlannedCharORM).filter_by(id=pc_id, project_id=project_id,
                                           article_id=article_id).first()
    if o is None:
        raise RuntimeError("引入单不存在")
    if o.status == "confirmed" and o.character_id:
        return {"character_id": o.character_id, "name": o.name, "status": "confirmed",
                "skipped": "已确认过（幂等）"}
    a = attrs or {}
    exists = (db.query(CharacterORM)
              .filter_by(project_id=project_id, name=o.name).first())
    if exists is not None:
        # 同名角色已在库 —— 不重复建卡，直接回链确认
        o.status = "confirmed"
        o.character_id = exists.id
        o.updated_at = datetime.utcnow()
        db.commit()
        return {"character_id": exists.id, "name": o.name, "status": "confirmed",
                "skipped": "同名角色已存在（已直接回链）"}
    fields = {
        "name": o.name,
        "role_type": str(a.get("role_type") or "配角"),
        "personality": str(a.get("personality") or ""),
        "background": str(a.get("background") or ""),
        "talent": str(a.get("talent") or ""),
        "current_level": str(a.get("current_level") or ""),
        "brief": str(a.get("brief") or (f"补「{o.slot}」功能位的新角色"
                                        if o.slot else "")),
    }
    ch = character_crud.create_character(db, project_id, CharacterCreate(**fields))
    o.status = "confirmed"
    o.character_id = ch.id
    o.updated_at = datetime.utcnow()
    db.commit()
    return {"character_id": ch.id, "name": o.name, "status": "confirmed"}


def carryover_check(db: Session, project_id: str, article_id: str,
                    lines: list[dict], casting_names: list[str]) -> dict:
    """**篇间交接差集**（7.3.5 B 档，零 LLM）：警告非报错。

    1. 定位"上一次写作位置"：**非本篇**的全局最大 `chapter_no` 章节记忆
       （网文顺序写作，全局最新章 ≈ 上一篇末尾；排除本篇防自指）；
    2. 取其往前共 3 章记忆的 `characters` 并集 = **上场遗留名单**；
    3. 差集 = 遗留名单 − 本篇引用（recall_chars ∪ new_chars ∪ casting 选角）
       → 名单里的人本篇"人间蒸发" → 列出警告，让作者三选一：
       交代离场 / 安排出场 / 忽略。**绝不阻塞流程**。
    """
    out: dict = {"carryover_names": [], "last_chapters": [], "from_article_id": None}
    try:
        mems = (db.query(ChapterMemoryORM)
                .filter_by(project_id=project_id)
                .filter(or_(ChapterMemoryORM.article_id.is_(None),
                            ChapterMemoryORM.article_id != article_id))
                .order_by(ChapterMemoryORM.chapter_no.desc())
                .limit(3).all())
        if not mems:
            return out
        out["last_chapters"] = [m.chapter_no for m in mems]
        out["from_article_id"] = mems[0].article_id
        legacy: list[str] = []
        for m in mems:
            for n in (m.characters or []):
                s = str(n).strip()
                if s and s not in legacy:
                    legacy.append(s)
        referred: set[str] = set(casting_names or [])
        for ln in lines:
            for k in ("recall_chars", "new_chars"):
                for n in (ln.get(k) or []):
                    s = str(n).strip()
                    if s:
                        referred.add(s)
        out["carryover_names"] = [n for n in legacy if n not in referred]
    except Exception as e:  # noqa: BLE001
        logger.warning(f"[plan] 篇间交接校验失败（不影响计划）: {type(e).__name__}: {e}")
    return out


def refine_line(db: Session, project_id: str, article_id: str, *,
                line_no: int, instruction: str) -> dict:
    """AI 只改一行（行级局部修改）：其余行原样保留。"""
    key = ds_key(db)
    if not key:
        raise RuntimeError("未配置 DeepSeek Key（app_configs.llm.deepseek_key）")
    plan = (db.query(ArticlePlanORM)
            .filter_by(project_id=project_id, article_id=article_id)
            .order_by(ArticlePlanORM.updated_at.desc()).first())
    if plan is None:
        raise RuntimeError("该篇还没有计划（先跑 --stage plan 或调生成接口）")
    # ⚠️ 这里必须 deep copy：直接拿 plan.plan["lines"] 会拿到**同一个列表对象**，
    # 后续对 lines 的任何修改都会同步"污染"SQLAlchemy 记住的旧值 ——
    # 赋新值时 new==old，UPDATE 被跳过（2026-09-11 实测踩坑，refine 返回正确但库纹丝不动）。
    lines = copy.deepcopy((plan.plan or {}).get("lines") or [])
    target = next((x for x in lines if int(x.get("no") or 0) == int(line_no)), None)
    if target is None:
        raise RuntimeError(f"计划里没有第 {line_no} 行")
    neighbors = [x for x in lines if x is not target]
    prompt = (
        f"这是本篇的章节计划，需要修改第 {line_no} 行（只改这一行，输出**修改后的完整 JSON 行**）。\n"
        f"修改要求：{instruction}\n\n"
        f"【当前这一行】\n{json.dumps(target, ensure_ascii=False)}\n"
        f"【上下文（只读参考，不要输出）】\n"
        + json.dumps(neighbors[:6], ensure_ascii=False)[:1500]
        + "\n\n输出 JSON（单行对象，字段与输入相同）："
    )
    raw = _ds_post(key, prompt, max_tokens=800, on_usage=make_usage_cb("ds_refine"))
    data = parse_json_loose(raw) or {}
    data.setdefault("no", line_no)
    fixed = _valid_lines([data])
    if not fixed:
        raise RuntimeError(f"改行失败：模型输出无效；raw 前 150 字: {raw[:150]!r}")
    new_line = fixed[0]
    new_line["no"] = line_no
    for i, x in enumerate(lines):
        if int(x.get("no") or 0) == int(line_no):
            lines[i] = new_line
            break
    # ⚠️ 深拷贝：lines 与 plan.plan["lines"] 是**同一个列表对象**，SQLAlchemy 对 JSON 列
    # 用值比较判断是否 dirty —— 不拷贝的话新值==旧值（共享列表已同步变化），UPDATE 会被跳过
    # （2026-09-11 实测踩坑：refine 返回正确但库纹丝不动）。
    # 保留 carryover/reentry_materials（7.3.5 连续性数据，同 save_lines）。
    old = plan.plan or {}
    kept = {k: old[k] for k in ("carryover", "reentry_materials") if old.get(k)}
    plan.plan = copy.deepcopy({"lines": lines, "notes": old.get("notes") or "", **kept})
    plan.updated_at = datetime.utcnow()
    db.commit()
    # 7.3.5：行变了，pending 引入单同步重落（confirmed/dismissed 不动）
    planned = refresh_planned_chars(db, project_id, article_id)
    return {"line": new_line, "origin": plan.origin,
            "new_chars_dropped": planned.get("new_chars_dropped") or []}


def confirm_plan(db: Session, project_id: str, article_id: str) -> dict:
    """作者拍板：draft → confirmed（此后生成会注入本章任务）。"""
    plan = (db.query(ArticlePlanORM)
            .filter_by(project_id=project_id, article_id=article_id)
            .order_by(ArticlePlanORM.updated_at.desc()).first())
    if plan is None:
        raise RuntimeError("该篇还没有计划")
    plan.status = "confirmed"
    plan.updated_at = datetime.utcnow()
    db.commit()
    return {"plan_id": plan.id, "status": plan.status, "lines": len((plan.plan or {}).get("lines") or [])}


def get_plan(db: Session, project_id: str, article_id: str) -> dict | None:
    """取当前计划（含行列表 + 连续性数据）。

    `carryover` / `reentry_materials` 是 7.3.5 `_finalize_plan` 存进 plan JSON 的
    连续性数据，前端篇规划页（7.5）直接展示 —— 行级编辑保存时会原样保留（见 save_lines）。
    """
    plan = (db.query(ArticlePlanORM)
            .filter_by(project_id=project_id, article_id=article_id)
            .order_by(ArticlePlanORM.updated_at.desc()).first())
    if plan is None:
        return None
    data = plan.plan or {}
    lines = data.get("lines") or []
    return {
        "id": plan.id,
        "project_id": plan.project_id,
        "article_id": plan.article_id,
        "template_ids": plan.template_ids or [],
        "template_names": plan.template_names or [],
        "origin": plan.origin,
        "status": plan.status,
        "notes": data.get("notes") or "",
        "lines": lines,
        "carryover": data.get("carryover") or {},
        "reentry_materials": data.get("reentry_materials") or [],
    }


def save_lines(db: Session, project_id: str, article_id: str, *,
               lines: list[dict], notes: str | None = None) -> dict:
    """作者在表格里改完提交（行级编辑的保存动作）。"""
    plan = (db.query(ArticlePlanORM)
            .filter_by(project_id=project_id, article_id=article_id)
            .order_by(ArticlePlanORM.updated_at.desc()).first())
    if plan is None:
        raise RuntimeError("该篇还没有计划")
    fixed = _valid_lines(lines)
    # ⚠️ 深拷贝 + 保留 7.3.5 的连续性数据（carryover/reentry_materials）——
    # 直接重写 {"lines","notes"} 会把它们从 plan JSON 里洗掉（7.5 修，2026-09-13）
    old = plan.plan or {}
    kept = {}
    for key in ("carryover", "reentry_materials"):
        if old.get(key):
            kept[key] = old[key]
    plan.plan = copy.deepcopy(
        {"lines": fixed, "notes": notes if notes is not None else old.get("notes") or "", **kept})
    plan.updated_at = datetime.utcnow()
    db.commit()
    # 7.3.5：行变了，pending 引入单同步重落（confirmed/dismissed 不动）
    planned = refresh_planned_chars(db, project_id, article_id)
    return {"plan_id": plan.id, "lines": len(fixed),
            "new_chars_dropped": planned.get("new_chars_dropped") or []}


def upsert_draft_for_article(db: Session, project_id: str, article_id: str) -> dict:
    """确认前校验：篇必须存在。"""
    art = db.query(ArticleORM).filter_by(id=article_id).first()
    if art is None:
        raise RuntimeError("篇不存在")
    return {"article_id": art.id, "name": art.name}
