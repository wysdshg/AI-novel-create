"""作品（项目）真实 CRUD（§1 分作品隔离）。

- 新建作品：生成 uuid 主键，落库 projects 表；
- 列表：分页返回，附 chapter_count（已写章节数）；
- 详情 / 修改 / 删除（级联清空该作品下所有业务数据）。
所有操作按 project_id 隔离，保证不同小说数据互不干扰。
"""
import logging
import uuid
from sqlalchemy import select, func
from sqlalchemy.orm import Session

from app.models.orm import (
    ProjectORM, CharacterORM, SkillORM, RelationORM, FactionORM,
    ForeshadowORM, ChapterORM, DiscussionMessageORM, OutlineORM,
    VolumeORM, ArticleORM, ReferenceDocORM, LocationORM,
    ChapterMemoryORM, StageSummaryORM, DiscussionLoadLogORM,
    ArticlePlanORM, PlanCastingORM, PlannedCharORM,
)
from app.services import genre as genre_svc


logger = logging.getLogger(__name__)


def _to_dict(orm: ProjectORM, chapter_count: int = 0) -> dict:
    return {
        "id": orm.id,
        "name": orm.name,
        "genre": orm.genre,
        "summary": orm.summary,
        "status": orm.status,
        "db_backend": orm.db_backend,
        "chapter_count": chapter_count,
        "setting_ids": orm.setting_ids,
    }


def _count_chapters(db: Session, project_id: str) -> int:
    return db.scalar(
        select(func.count()).select_from(ChapterORM).where(ChapterORM.project_id == project_id)
    ) or 0


def _bind_setting_templates(db: Session, genre: str | None) -> list[str] | None:
    """按规范题材自动绑定设定模板 id；异常时返回 None（不阻断建项目）。"""
    if not genre_svc.normalize(genre):
        return None
    try:
        from app.services import setting_template_crud
        return [t["id"] for t in setting_template_crud.list_for_genre(db, genre)]
    except Exception as e:  # noqa: BLE001
        logger.warning(f"[project_crud] 自动绑定设定模板失败: {type(e).__name__}: {e}")
        return None


def create_project(db: Session, data: dict) -> dict:
    raw_genre = data.get("genre")
    canon = genre_svc.normalize(raw_genre)
    genre_val = canon or (str(raw_genre).strip() if raw_genre else None) or None
    setting_ids = data.get("setting_ids")
    if setting_ids is None and canon:
        # 选题材自动绑定匹配的设定模板（历史 ↔ 架空历史、玄幻 ↔ 仙侠家族等）
        bound = _bind_setting_templates(db, canon)
        if bound is not None:
            setting_ids = bound
    orm = ProjectORM(
        id=str(uuid.uuid4()),
        name=data["name"],
        genre=genre_val,
        summary=data.get("summary"),
        status=data.get("status", "draft"),
        db_backend=data.get("db_backend", "sqlite"),
        setting_ids=setting_ids,
    )
    db.add(orm)
    db.commit()
    db.refresh(orm)
    return _to_dict(orm, chapter_count=0)


def list_projects(db: Session, page: int = 1, page_size: int = 20) -> tuple[list, int]:
    total = db.scalar(select(func.count()).select_from(ProjectORM)) or 0
    stmt = select(ProjectORM).order_by(ProjectORM.created_at.desc()).limit(page_size).offset((page - 1) * page_size)
    rows = db.scalars(stmt).all()
    items = [
        _to_dict(r, chapter_count=_count_chapters(db, r.id)) for r in rows
    ]
    return items, total


def get_project(db: Session, project_id: str) -> dict | None:
    orm = db.get(ProjectORM, project_id)
    if orm is None:
        return None
    return _to_dict(orm, chapter_count=_count_chapters(db, project_id))


def update_project(db: Session, project_id: str, data: dict) -> dict | None:
    orm = db.get(ProjectORM, project_id)
    if orm is None:
        return None
    data = dict(data or {})
    if data.get("genre") is not None:
        raw = str(data["genre"]).strip()
        data["genre"] = genre_svc.normalize(raw) or raw or None
        # 改题材且未显式指定设定库 → 按新题材重新绑定设定模板
        if data["genre"] and "setting_ids" not in data:
            bound = _bind_setting_templates(db, data["genre"])
            if bound is not None:
                data["setting_ids"] = bound
    for k, v in data.items():
        if v is not None and hasattr(orm, k):
            setattr(orm, k, v)
    db.commit()
    db.refresh(orm)
    return _to_dict(orm, chapter_count=_count_chapters(db, project_id))


# ---------------------------------------------------------------------------
# 题材自动识别（feat/genre-system）：LLM 优先，失败/无 Key 走关键词规则兜底
# ---------------------------------------------------------------------------
_RULE_KEYWORDS: list[tuple[str, tuple[str, ...]]] = [
    ("历史", ("架空历史", "权谋", "朝堂", "盐政", "科举", "皇帝", "王朝", "古代",
             "太子", "奏折", "衙门", "官场", "官盐", "私盐", "盐工", "盐仓",
             "漕帮", "漕运", "公堂", "官府", "州府", "押解", "查封", "知县",
             "推官", "知府", "朝廷", "军饷", "粮饷")),
    ("仙侠", ("修仙", "修真", "灵气", "宗门", "丹药", "飞剑", "筑基", "金丹",
             "渡劫", "仙师", "灵石")),
    ("玄幻", ("斗气", "魔法", "异世", "武魂", "玄幻", "魔兽", "血脉")),
    ("高武", ("高武", "武道", "武馆", "气血", "武者")),
    ("武侠", ("江湖", "武林", "侠客", "内力", "门派", "剑客")),
    ("科幻", ("星际", "飞船", "机甲", "赛博", "末世", "人工智能", "基因")),
    ("悬疑", ("悬疑", "推理", "命案", "凶手", "侦探", "密室")),
    ("言情", ("言情", "甜宠", "总裁", "恋爱", "暗恋")),
    ("都市", ("都市", "职场", "公司", "校园")),
]


def _rule_detect_genre(text: str) -> tuple[str, str]:
    """关键词规则兜底：按命中数打分，同分取 _RULE_KEYWORDS 里靠前的题材。"""
    scores: dict[str, int] = {}
    hits_of: dict[str, list[str]] = {}
    for canon, kws in _RULE_KEYWORDS:
        hit = [k for k in kws if k in text]
        if hit:
            scores[canon] = len(hit)
            hits_of[canon] = hit
    if not scores:
        return "其他", "未命中题材关键词，暂归「其他」"
    order = [c for c, _ in _RULE_KEYWORDS]
    best = max(scores, key=lambda c: (scores[c], -order.index(c)))
    return best, f"命中关键词：{'、'.join(hits_of[best][:5])}"


def _detect_genre_prompt(name: str, summary: str, text: str, templates: list[dict]) -> str:
    tpl_lines = "\n".join(
        f"- id={t['id']} | {t['name']}（题材 {t['genre']}）{t.get('summary') or ''}"
        for t in templates) or "（暂无设定模板）"
    excerpt = (text or "").strip()[:1200]
    return (
        "你是网文题材分类助手。根据下面的小说信息判断它属于哪个题材，并挑选最匹配的设定模板。\n"
        f"可选题材（只能从中选一个）：{'、'.join(genre_svc.CANONICAL_GENRES)}\n\n"
        f"小说名：{name or '（未命名）'}\n"
        f"简介：{(summary or '').strip()[:800] or '（无）'}\n"
        + (f"正文片段：{excerpt}\n" if excerpt else "")
        + f"\n可选设定模板：\n{tpl_lines}\n\n"
        '输出 JSON（不要 markdown 代码块、不要额外说明）：'
        '{"genre":"题材","setting_template_ids":["模板id"],"reason":"判断依据（50字内）"}'
    )


def detect_genre(db: Session, *, name: str = "", summary: str = "",
                 text: str = "") -> dict:
    """识别题材 + 推荐设定模板。返回 {genre, setting_template_ids, setting_templates,
    reason, source}；LLM 不可用/输出非法时走关键词规则兜底。"""
    from app.models.orm import SettingTemplateORM
    from app.services import setting_template_crud
    try:
        rows = db.query(SettingTemplateORM).order_by(SettingTemplateORM.name).all()
        templates = [{"id": o.id, "name": o.name, "genre": o.genre or "通用",
                      "summary": o.summary or ""} for o in rows]
    except Exception as e:  # noqa: BLE001
        logger.warning(f"[genre] 读取设定模板失败: {type(e).__name__}: {e}")
        templates = []

    canon, reason, source, picked = None, "", "rule", []
    try:
        from app.services import plot_import as _pi
        key = _pi.ms_key(db)
        if not key:
            raise RuntimeError("未配置魔搭/网关 Key")
        raw = _pi._ms_post(
            key, _detect_genre_prompt(name, summary, text, templates),
            max_tokens=600, timeout=300, thinking=False,
            on_usage=_pi.make_usage_cb("ms_genre_detect"))
        data = _pi.parse_json_loose(raw or "") or {}
        g = genre_svc.normalize(data.get("genre"))
        if g:
            canon = g
            reason = str(data.get("reason") or "").strip()[:200]
            source = "llm"
            valid = {t["id"] for t in templates}
            picked = [str(i) for i in (data.get("setting_template_ids") or []) if str(i) in valid]
    except Exception as e:  # noqa: BLE001
        logger.warning(f"[genre] LLM 识别题材失败，走规则兜底: {type(e).__name__}: {str(e)[:120]}")

    combined = "\n".join(x for x in (name or "", summary or "", text or "") if x)
    if not canon:
        canon, reason = _rule_detect_genre(combined)
        source = "rule"

    if not picked:
        try:
            picked = [t["id"] for t in setting_template_crud.list_for_genre(db, canon)]
        except Exception as e:  # noqa: BLE001
            logger.warning(f"[genre] 按题材匹配设定模板失败: {type(e).__name__}: {e}")
            picked = []
    tpl_map = {t["id"]: t for t in templates}
    return {
        "genre": canon,
        "setting_template_ids": picked,
        "setting_templates": [tpl_map[i] for i in picked if i in tpl_map],
        "reason": reason,
        "source": source,
    }


def detect_project_genre(db: Session, project_id: str) -> dict | None:
    """对已建项目重新识别题材（用书名/简介 + 第一章正文片段）。"""
    orm = db.get(ProjectORM, project_id)
    if orm is None:
        return None
    text = ""
    try:
        ch = (db.query(ChapterORM).filter_by(project_id=project_id)
              .order_by(ChapterORM.chapter_no.asc()).first())
        if ch is not None and ch.content:
            text = ch.content[:1500]
    except Exception as e:  # noqa: BLE001
        logger.warning(f"[genre] 读取第一章片段失败: {type(e).__name__}: {e}")
    res = detect_genre(db, name=orm.name or "", summary=orm.summary or "", text=text)
    res["project_id"] = project_id
    res["current_genre"] = orm.genre
    return res


# 删除作品时一并清空的关联表（按 project_id 过滤，互不影响其他作品）
# 4 级结构相关（卷/篇/章）与参考、记忆、阶段摘要、加载日志均在列，避免孤儿行。
_RELATED = [
    CharacterORM, SkillORM, RelationORM, FactionORM, LocationORM,
    ForeshadowORM, ChapterORM, DiscussionMessageORM, OutlineORM,
    VolumeORM, ArticleORM, ReferenceDocORM,
    ChapterMemoryORM, StageSummaryORM, DiscussionLoadLogORM,
    ArticlePlanORM, PlanCastingORM, PlannedCharORM,
]


def delete_project(db: Session, project_id: str) -> bool:
    orm = db.get(ProjectORM, project_id)
    if orm is None:
        return False
    # 向量块（vector_chunks + vec_index）没有外键，必须显式清，否则成为孤儿
    # （2026-09-10 实测：删作品后残留 10 块）。
    try:
        from app.services import vector_store
        vector_store.remove_project_index(db, project_id)
    except Exception as e:  # noqa: BLE001
        logger.warning(f"[project_crud] 清理向量块跳过: {type(e).__name__}: {e}")
    for table in _RELATED:
        db.query(table).filter(table.project_id == project_id).delete()
    db.delete(orm)
    db.commit()
    return True
