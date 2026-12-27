"""统一题材体系（feat/genre-system）：规范题材 + 别名映射，供项目/设定模板/条目库/SKILL 共用。

背景：此前三套词表互不相通——项目 genre（玄幻/都市/悬疑/历史/科幻/言情/武侠/其他）、
设定模板 genre（玄幻/架空历史/高武）、全局条目库池（仙侠/历史/高武/通用）。
本模块是唯一权威：写入前用 normalize() 归一，展示/过滤按规范题材走。
"""

# 规范题材（项目 genre 与前端下拉的统一取值）
CANONICAL_GENRES = ("玄幻", "仙侠", "高武", "历史", "都市", "悬疑", "科幻", "言情", "武侠", "其他")

# 别名 → 规范题材（含旧前端选项、设定模板旧值、常见同义写法）
_ALIASES: dict[str, str] = {
    # 玄幻家族
    "玄幻": "玄幻", "东方玄幻": "玄幻", "异世大陆": "玄幻", "奇幻": "玄幻",
    "西方奇幻": "玄幻", "魔幻": "玄幻", "玄幻奇幻": "玄幻",
    # 仙侠/修真
    "仙侠": "仙侠", "修真": "仙侠", "修仙": "仙侠", "洪荒": "仙侠", "仙侠修真": "仙侠",
    # 高武
    "高武": "高武", "都市高武": "高武", "高武世界": "高武", "武道": "高武",
    # 历史（架空历史归入历史家族）
    "历史": "历史", "架空历史": "历史", "古代历史": "历史", "历史军事": "历史",
    "权谋": "历史", "古代权谋": "历史",
    # 都市
    "都市": "都市", "现代都市": "都市", "都市生活": "都市", "都市异能": "都市",
    # 悬疑
    "悬疑": "悬疑", "悬疑推理": "悬疑", "推理": "悬疑", "灵异": "悬疑", "惊悚": "悬疑",
    # 科幻
    "科幻": "科幻", "科幻末世": "科幻", "末世": "科幻", "星际": "科幻", "赛博": "科幻",
    # 言情
    "言情": "言情", "现代言情": "言情", "古代言情": "言情", "甜宠": "言情",
    # 武侠
    "武侠": "武侠", "传统武侠": "武侠",
    # 兜底
    "其他": "其他", "其它": "其他", "通用": "其他",
}

# 规范题材 → 全局条目库池（仙侠/历史/高武/通用；其余题材只吃通用池）
_POOL_OF: dict[str, str] = {
    "玄幻": "仙侠", "仙侠": "仙侠", "武侠": "仙侠",
    "高武": "高武",
    "历史": "历史",
}


def normalize(raw: str | None) -> str | None:
    """别名/旧值 → 规范题材；空值或未知题材返回 None。"""
    s = str(raw or "").strip()
    if not s:
        return None
    return _ALIASES.get(s)


def canonical_or_other(raw: str | None) -> str:
    """归一为规范题材；未知/空值归入「其他」。"""
    return normalize(raw) or "其他"


def pool_genre(raw: str | None) -> str:
    """项目题材 → 全局条目库池（未知/未设只吃通用池）。"""
    return _POOL_OF.get(normalize(raw), "通用")


def family_match(genre_a: str | None, genre_b: str | None) -> bool:
    """两个题材是否同族（用于 SKILL 门控 / 模板匹配）。

    同规范值直接命中；否则同属一个非通用条目库池（如 玄幻/仙侠/武侠 同属仙侠池）视为同族。
    """
    na, nb = normalize(genre_a), normalize(genre_b)
    if not na or not nb:
        return False
    if na == nb:
        return True
    pa, pb = _POOL_OF.get(na, "通用"), _POOL_OF.get(nb, "通用")
    return pa == pb and pa != "通用"


def skill_allowed(skill_genres, project_genre: str | None) -> bool:
    """SKILL 是否适用于该项目题材。

    - SKILL genres 为空 = 全部题材通用（向后兼容旧 SKILL）；
    - 项目未设/未知题材时，题材专属 SKILL 不注入（宁可少注入也不注入错题材）；
    - 其余按 family_match 判断（玄幻项目可用标了仙侠/修真的 SKILL）。
    """
    gs = [str(g).strip() for g in (skill_genres or []) if str(g).strip()]
    if not gs:
        return True
    if not normalize(project_genre):
        return False
    return any(family_match(project_genre, g) for g in gs)


def setting_template_matches(template_genre: str | None, project_genre: str | None) -> bool:
    """设定模板是否适用于该项目题材（「通用」模板对所有题材开放）。"""
    raw_t = str(template_genre or "").strip()
    if raw_t in ("通用", "其他", "其它"):
        return True
    return family_match(template_genre, project_genre)
