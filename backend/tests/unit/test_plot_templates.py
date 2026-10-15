"""Phase 7.1 情节模板库：CRUD / beat 级切块 / 三层检索。

覆盖重点：
- **结构拍平与切块**：beat 是检索的粒度单位，拍平顺序与变体文本必须正确；
- **向量路径**：monkeypatch 假向量 + Brute store，验证 beat 级索引 → 检索 → RRF 聚合回模板；
- **multi-query**：显式多查询（"学院大比"+"秘境寻宝"）两路都能召回；
- **fallback**：向量不可用时关键词兜底（不硬报错）；标签过滤在两条路径下都必须生效。
"""
import pytest
from datetime import datetime
from pydantic import ValidationError

from app.routers.plot_templates import TemplateSearch, TemplateUpsert
from app.services import plot_template_crud as tpl
from app.services import vector_index

DIM = 64


def _vec(kind: int) -> list[float]:
    v = [0.0] * DIM
    v[kind % DIM] = 1.0
    return v


def _mk_structure():
    return {
        "phases": [
            {"phase": "开局", "beats": [
                {"beat": "规则公布", "variants": [
                    {"src": "A书", "how": "赌约立局，先输一场"},
                    {"src": "B书", "how": "配角内战卷入"},
                ]},
            ]},
            {"phase": "高潮", "beats": [
                {"beat": "决战", "variants": [{"src": "C书", "how": "以巧破力"}]},
            ]},
        ]
    }


@pytest.fixture()
def tpl_a(test_db):
    return tpl.create(test_db, {
        "name": "学院大比", "scale": "arc",
        "genre_tags": ["玄幻", "校园"],
        "logline": "封闭赛场内的阶梯竞争",
        "structure": _mk_structure(),
        "source_stats": {"books": 3},
    })


def tpl_b_factory(test_db):
    return tpl.create(test_db, {
        "name": "秘境寻宝", "scale": "arc",
        "genre_tags": ["玄幻"],
        "logline": "受限空间内的探索与争夺",
        "structure": {"phases": [{"phase": "开局", "beats": [
            {"beat": "进入遗迹", "variants": [{"src": "D书", "how": "探宝团内讧"}]},
        ]}]},
    })


def _enable_vector(monkeypatch, kind_by_text: dict):
    """强制向量通道开启：可控假向量（按文本探测返回不同方向的向量）+ Brute store。"""
    from app.services.vector_store import BruteVectorStore
    monkeypatch.setattr(vector_index, "enabled", lambda db: True)
    monkeypatch.setattr(vector_index, "get_store", lambda db: BruteVectorStore())

    def fake_embed(texts, db=None):
        out = []
        for t in texts:
            kind = 99   # 默认方向（谁都不像）
            for keyword, probe_kind in kind_by_text.items():
                if keyword in t:
                    kind = probe_kind
                    break
            out.append(_vec(kind))
        return out

    monkeypatch.setattr(vector_index.embedding_client, "embed_texts", fake_embed)


# ---------------------------------------------------------------------------
# CRUD / 结构拍平
# ---------------------------------------------------------------------------
class TestCrud:
    def test_beats_flatten_order(self, test_db, tpl_a):
        beats = tpl.structure_beats(tpl_a)
        assert [b["beat"] for b in beats] == ["规则公布", "决战"]
        assert [b["phase"] for b in beats] == ["开局", "高潮"]
        assert beats[0]["variants"][0] == {"src": "A书", "how": "赌约立局，先输一场"}

    def test_beat_chunks_format(self, test_db, tpl_a):
        chunks = tpl.beat_chunks(tpl_a)
        assert len(chunks) == 2
        assert chunks[0].startswith("学院大比｜开局｜规则公布")
        assert "（A书）赌约立局" in chunks[0]
        assert "（C书）以巧破力" in chunks[1]

    def test_get_and_list_filters(self, test_db, tpl_a):
        assert tpl.get(test_db, tpl_a.id).name == "学院大比"
        # DEV-TPLLIST2（2026-10-15）：list_templates 返回 {"items", "total} dict
        r = tpl.list_templates(test_db, scale="arc")
        assert len(r["items"]) == 1 and r["total"] == 1
        r = tpl.list_templates(test_db, scale="segment")
        assert r["items"] == [] and r["total"] == 0
        r = tpl.list_templates(test_db, status="draft")
        assert len(r["items"]) == 1 and r["total"] == 1

    def test_update_reindexes(self, test_db, tpl_a, monkeypatch):
        calls: list[str] = []
        monkeypatch.setattr(tpl, "index_template", lambda db, t: calls.append(t.id) or 0)
        got = tpl.update(test_db, tpl_a.id, {"name": "学院大比·改", "status": "reviewed"})
        assert got.name == "学院大比·改" and got.status == "reviewed"
        assert calls == [tpl_a.id]   # 结构变更 → 必须重建向量

    def test_delete(self, test_db, tpl_a):
        assert tpl.delete(test_db, tpl_a.id) is True
        assert tpl.get(test_db, tpl_a.id) is None
        assert tpl.delete(test_db, tpl_a.id) is False


# ---------------------------------------------------------------------------
# 列表投影 _to_list_dict（DEV-TPLLIST v3，2026-10-14）
# 11 键 = _to_dict 减 structure/pitfalls/rhythm（8）+ 三派生计数（beat/phase/cast）；
# 三计数口径必须与前端原消费逐字等价，空值兜底全 0。
# ---------------------------------------------------------------------------
class TestToListDict:
    EXPECTED_KEYS = {
        "id", "name", "scale", "genre_tags", "logline", "source_stats",
        "status", "created_at", "beat_count", "phase_count", "cast_count",
    }

    def test_field_set_11_keys(self, test_db, tpl_a):
        d = tpl._to_list_dict(tpl_a)
        assert set(d.keys()) == self.EXPECTED_KEYS
        # 三大字段确已剔除（列表不再驮 structure 全文）
        assert "structure" not in d
        assert "pitfalls" not in d
        assert "rhythm" not in d

    def test_beat_count_formula(self, test_db, tpl_a):
        # tpl_a 结构：开局 1 beat + 高潮 1 beat = 2（与前端「遍历 phases 累加 beats」等价）
        assert tpl._to_list_dict(tpl_a)["beat_count"] == 2

    def test_phase_count_formula(self, test_db, tpl_a):
        # 前端口径：(t.structure?.phases || []).length
        assert tpl._to_list_dict(tpl_a)["phase_count"] == 2

    def test_cast_count_formula(self, test_db, tpl_a):
        # 前端口径：(t.structure?.cast || []).length；tpl_a 无 cast → 0，
        # 带 cast 的模板按槽位数计（顺带覆盖 structure 无 phases 键的兜底）
        assert tpl._to_list_dict(tpl_a)["cast_count"] == 0
        t = tpl.create(test_db, {
            "name": "带角色位", "scale": "arc",
            "structure": {"cast": [{"slot": "引路人"}, {"slot": "对手"}]},
        })
        d = tpl._to_list_dict(t)
        assert d["cast_count"] == 2
        assert d["phase_count"] == 0 and d["beat_count"] == 0

    def test_structure_empty_fallbacks(self, test_db, tpl_a):
        # 兜底 ①：structure = {} → 三计数全 0
        t = tpl.create(test_db, {"name": "空结构", "scale": "arc", "structure": {}})
        d = tpl._to_list_dict(t)
        assert d["beat_count"] == 0 and d["phase_count"] == 0 and d["cast_count"] == 0
        # 兜底 ②：structure = None（直接改 ORM，绕过 create 的 or {} 归一）→ 三计数全 0
        tpl_a.structure = None
        test_db.commit()
        test_db.refresh(tpl_a)
        d = tpl._to_list_dict(tpl_a)
        assert d["beat_count"] == 0 and d["phase_count"] == 0 and d["cast_count"] == 0

    def test_list_templates_uses_projection(self, test_db, tpl_a):
        # 接线守卫：list_templates 必须返回投影（无 structure、带三计数），
        # 详情链路 _to_dict 不受影响（仍带 structure）
        r = tpl.list_templates(test_db, scale="arc")
        assert len(r["items"]) == 1 and r["total"] == 1
        assert "structure" not in r["items"][0]
        assert r["items"][0]["beat_count"] == 2 and r["items"][0]["phase_count"] == 2
        assert "structure" in tpl._to_dict(tpl_a)

    def test_list_full_vs_list_templates_divergence(self, test_db, tpl_a):
        # v4（D1 守卫，Blocker A 教训）：list_full 走 _to_dict 返回完整 11 字段，
        # 供篇规划分支④（_random_skeletons → _plan_prompt 靠 structure/rhythm 注入）；
        # list_templates 投影。两者绝不能混——投影漏接进内部消费方 = 静默退化。
        proj = tpl.list_templates(test_db, scale="arc")["items"]
        full = tpl.list_full(test_db, scale="arc")
        assert len(proj) == 1 and len(full) == 1
        assert proj[0]["id"] == full[0]["id"] == tpl_a.id
        assert "structure" not in proj[0] and "rhythm" not in proj[0]
        assert "structure" in full[0] and full[0]["structure"]["phases"]
        assert "rhythm" in full[0]

    def test_source_stats_trimmed_in_projection_only(self, test_db):
        # v4（G2 守卫）：投影版 source_stats 只含 3 消费子键（member_arcs 等死重剔除）；
        # list_full / _to_dict 不修剪（篇规划与详情链路拿全量）
        t = tpl.create(test_db, {
            "name": "带全量stats", "scale": "arc",
            "source_stats": {"book_names": ["甲书"], "books": 1,
                             "member_arcs": ["arc-1", "arc-2"],
                             "class": "夺宝", "sub_event": "群雄竞宝"},
        })
        proj = tpl.list_templates(test_db, scale="arc")["items"]
        full = tpl.list_full(test_db, scale="arc")
        assert set(proj[0]["source_stats"].keys()) == {"book_names", "books"}
        assert "member_arcs" in full[0]["source_stats"]
        assert "class" in full[0]["source_stats"] and "sub_event" in full[0]["source_stats"]
        assert t.id == proj[0]["id"] == full[0]["id"]


# ---------------------------------------------------------------------------
# 检索 · fallback（向量不可用）
# ---------------------------------------------------------------------------
class TestSearchFallback:
    def test_keyword_hit(self, test_db, tpl_a):
        r = tpl.search(test_db, query="学院")
        assert r["mode"] == "fallback_tags"
        assert r["items"] and r["items"][0]["name"] == "学院大比"
        assert any(b["beat"] == "规则公布" for b in r["items"][0]["matched_beats"])

    def test_keyword_miss(self, test_db, tpl_a):
        r = tpl.search(test_db, query="修仙炼丹")
        assert r["items"] == []

    def test_tag_filter_blocks(self, test_db, tpl_a):
        r = tpl.search(test_db, query="学院", tags=["都市"])
        assert r["items"] == []      # 标签不匹配 → 过滤掉

    def test_empty_query(self, test_db, tpl_a):
        r = tpl.search(test_db, query="")
        assert r["items"] == []


# ---------------------------------------------------------------------------
# 检索 · 向量路径
# ---------------------------------------------------------------------------
class TestSearchVector:
    def test_index_then_hit(self, test_db, tpl_a, monkeypatch):
        tpl_b = tpl_b_factory(test_db)
        _enable_vector(monkeypatch, {"学院": 0, "秘境": 1})
        tpl.index_template(test_db, tpl_a)   # create 阶段无 key 索引静默失败 → 此处补索引
        tpl.index_template(test_db, tpl_b)
        r = tpl.search(test_db, query="学院大比")
        assert r["mode"] == "vector"
        assert r["items"], "应至少召回一个模板"
        assert r["items"][0]["name"] == "学院大比"
        assert tpl_b.id not in [i["id"] for i in r["items"]]   # 方向不同，不应被排前

    def test_multi_query_rrf(self, test_db, tpl_a, monkeypatch):
        """显式多查询：两个方向各查一路，两个模板都应召回（混合口述场景）。"""
        tpl_b = tpl_b_factory(test_db)
        _enable_vector(monkeypatch, {"学院": 0, "秘境": 1})
        tpl.index_template(test_db, tpl_a)
        tpl.index_template(test_db, tpl_b)
        r = tpl.search(test_db, query="", queries=["学院大比", "秘境寻宝"])
        names = [i["name"] for i in r["items"]]
        assert "学院大比" in names and "秘境寻宝" in names

    def test_matched_beats_carry_variants(self, test_db, tpl_a, monkeypatch):
        _enable_vector(monkeypatch, {"学院": 0, "秘境": 1})
        tpl.index_template(test_db, tpl_a)
        r = tpl.search(test_db, query="学院大比")
        beats = r["items"][0]["matched_beats"]
        assert beats and any(
            v["src"] == "A书" for b in beats for v in b["variants"]
        )

    def test_tag_filter_with_vector(self, test_db, tpl_a, monkeypatch):
        tpl_b = tpl_b_factory(test_db)
        _enable_vector(monkeypatch, {"学院": 0, "秘境": 1})
        tpl.index_template(test_db, tpl_a)
        tpl.index_template(test_db, tpl_b)
        r = tpl.search(test_db, query="学院大比", tags=["都市"])
        assert r["items"] == []      # 向量召回后标签闸门仍然生效

    def test_scale_filter_with_vector(self, test_db, tpl_a, monkeypatch):
        _enable_vector(monkeypatch, {"学院": 0, "秘境": 1})
        r = tpl.search(test_db, query="学院大比", scale="segment")
        assert r["items"] == []      # arc 模板不冒充 segment


class TestScaleWhitelist:
    """DEV-F9c（2026-10-03）：路由层 scale 白名单必须含 character。

    角色模板与骨架同表同端点，模板库页详情抽屉保存是**整条 PUT**（body 带 scale=character），
    白名单漏了它 → 改个状态也 422；检索端点的 scale 过滤同理（粒度下拉可选角色模板）。
    """

    @pytest.mark.parametrize("scale", ["arc", "segment", "character"])
    def test_three_scales_accepted(self, scale):
        assert TemplateUpsert(name="蛮横抢宝型首领", scale=scale).scale == scale
        assert TemplateSearch(query="夺宝", scale=scale).scale == scale

    def test_default_is_arc(self):
        assert TemplateUpsert(name="秘境夺宝").scale == "arc"

    def test_bogus_scale_rejected(self):
        with pytest.raises(ValidationError):
            TemplateUpsert(name="x", scale="novel")


# ---------------------------------------------------------------------------
# 分页 + 过滤下沉 + facets（DEV-TPLLIST2，2026-10-15）
# 🔴 头号纪律：limit=0（默认）= 不限全量——PlanView 骨架下拉等不传 limit 的
#    调用方行为零变化（第一刀 blocker A 同款事故防线，见 test_limit_zero_guard）。
# 过滤口径与前端逐字等价：tag 双形态（genre_tags OR 子事件名）、book 双形态
# （book_names 数组 OR 单数 book）；Python 层过滤，禁 SQL json_each/LIKE（04-E24）。
# ---------------------------------------------------------------------------
@pytest.fixture()
def corpus(test_db):
    """受控语料：19 条 arc/active（12+6+1）+ 2 segment + 1 draft。

    - 第一组 12：name=`寻仇报复--暗中布局-i`，genre_tags=[寻仇报复]，book_names=[凡人修仙传]
    - 第二组 6：name=`宗门审判--当众清算·旧怨了结-i`，genre_tags=[宗门审判]，book=寒门枭士（单数形态）
    - 跨界 1：name=`传承获得--交易夺取·换得功法-1`，genre_tags=[传承获得,v4生成]，两书都有
    - segment×2 / draft×1：book_names=[其他书]——供 scale/status/facets 排除性验证
    """
    for i in range(12):
        tpl.create(test_db, {
            "name": f"寻仇报复--暗中布局-{i + 1}", "scale": "arc",
            "status": "active",
            "genre_tags": ["寻仇报复"],
            "source_stats": {"book_names": ["凡人修仙传"]},
        })
    for i in range(6):
        tpl.create(test_db, {
            "name": f"宗门审判--当众清算·旧怨了结-{i + 1}", "scale": "arc",
            "status": "active",
            "genre_tags": ["宗门审判"],
            "source_stats": {"book": "寒门枭士"},
        })
    tpl.create(test_db, {
        "name": "传承获得--交易夺取·换得功法-1", "scale": "arc",
        "status": "active",
        "genre_tags": ["传承获得", "v4生成"],
        "source_stats": {"book_names": ["凡人修仙传", "寒门枭士"]},
    })
    for i in range(2):
        tpl.create(test_db, {
            "name": f"情节段模板-{i + 1}", "scale": "segment",
            "status": "active",
            "genre_tags": ["其他题材"],
            "source_stats": {"book_names": ["其他书"]},
        })
    tpl.create(test_db, {
        "name": "草稿模板", "scale": "arc", "status": "draft",
        "genre_tags": ["其他题材"],
        "source_stats": {"book_names": ["其他书"]},
    })
    return test_db


class TestPagination:
    """分页语义 / 边界 / 连翻无重漏 / 排序确定性。"""

    def test_pagination_semantics(self, test_db, corpus):
        r = tpl.list_templates(test_db, scale="arc", status="active", limit=5)
        assert len(r["items"]) == 5 and r["total"] == 19
        r = tpl.list_templates(test_db, scale="arc", status="active", limit=5, offset=5)
        assert len(r["items"]) == 5 and r["total"] == 19
        first_page = r["items"]
        r = tpl.list_templates(test_db, scale="arc", status="active", limit=5, offset=0)
        # 翻页不重不漏：第 2 页与第 1 页无交集
        assert not ({i["id"] for i in first_page} & {i["id"] for i in r["items"]})

    def test_pagination_boundaries(self, test_db, corpus):
        # A17：边界逐项 assert（首页 / 中页 / 尾页 / 刚好越界 / 远越界）
        cases = [(0, 5), (15, 4), (17, 2), (18, 1), (19, 0), (9999, 0)]
        for offset, expect_n in cases:
            r = tpl.list_templates(test_db, scale="arc", status="active",
                                   limit=5, offset=offset)
            assert len(r["items"]) == expect_n, f"offset={offset}"
            assert r["total"] == 19, f"offset={offset} total 必须恒定"

    def test_pagination_walk_no_dup_no_miss(self, test_db, corpus):
        # 连翻无重漏：limit=5 连翻到底，id 并集 = 19 全集、零重复
        seen: list[str] = []
        offset = 0
        while True:
            r = tpl.list_templates(test_db, scale="arc", status="active",
                                   limit=5, offset=offset)
            if not r["items"]:
                break
            assert r["total"] == 19
            seen.extend(i["id"] for i in r["items"])
            offset += 5
        assert len(seen) == 19
        assert len(set(seen)) == 19

    def test_order_updated_at_desc_with_id_tiebreaker(self, test_db, corpus):
        # 主排序 updated_at desc：把最早创建的 bump 到最新 → 必须排到最前
        a = tpl.create(test_db, {"name": "最早创建", "scale": "arc", "status": "active"})
        a.updated_at = datetime(2030, 1, 1)
        test_db.commit()
        r = tpl.list_templates(test_db, scale="arc", status="active")
        assert r["items"][0]["id"] == a.id

    def test_tiebreaker_id_deterministic(self, test_db):
        # A17：updated_at 完全并列 → id 决胜键保证跨请求（翻页）顺序确定。
        # 实测库里 arc+active 有 16 组 updated_at 并列，单列排序连翻会重/漏。
        a = tpl.create(test_db, {"name": "并列甲", "scale": "arc"})
        b = tpl.create(test_db, {"name": "并列乙", "scale": "arc"})
        fixed = datetime(2020, 1, 1, 12, 0, 0)
        a.updated_at = fixed
        b.updated_at = fixed
        test_db.commit()
        expected = [t.name for t in sorted((a, b), key=lambda x: x.id)]
        for _ in range(3):   # 连查三次，顺序必须逐次一致
            r = tpl.list_templates(test_db, scale="arc")
            assert [i["name"] for i in r["items"]] == expected

    def test_limit_zero_default_full_guard(self, test_db, corpus):
        # 🔴 第一刀 blocker A 同款事故防线：limit=0（默认）= 全量，行为零变化。
        # PlanView 骨架下拉（不传 limit）必须继续拿全量——擅自改默认值 = 停闸级事故。
        r_default = tpl.list_templates(test_db, scale="arc", status="active")
        r_explicit = tpl.list_templates(test_db, scale="arc", status="active",
                                        limit=0, offset=0)
        assert len(r_default["items"]) == 19 and r_default["total"] == 19
        assert r_explicit["items"] == r_default["items"]
        assert r_explicit["total"] == 19
        # 分页时 total 仍是过滤后全量（不受 limit/offset 影响）
        r_page = tpl.list_templates(test_db, scale="arc", status="active", limit=3)
        assert len(r_page["items"]) == 3 and r_page["total"] == 19


class TestFilterPushdown:
    """tag 双形态 / book 双形态 / 组合过滤 / total 正确性（口径与前端逐字等价）。"""

    def test_tag_filter_two_forms(self, test_db, corpus):
        # 形态一 genre_tags：寻仇报复（12）/ 宗门审判（6）
        assert tpl.list_templates(test_db, tag="寻仇报复")["total"] == 12
        assert tpl.list_templates(test_db, tag="宗门审判")["total"] == 6
        # 形态二 子事件名（name 中段，去 -数字 后缀）：暗中布局（12）/ 当众清算·旧怨了结（6）
        assert tpl.list_templates(test_db, tag="暗中布局")["total"] == 12
        assert tpl.list_templates(test_db, tag="当众清算·旧怨了结")["total"] == 6
        # 未命中
        r = tpl.list_templates(test_db, tag="不存在的题材")
        assert r["total"] == 0 and r["items"] == []

    def test_book_filter_both_stats_shapes(self, test_db, corpus):
        # book_names 数组形态：凡人修仙传 = 12 暗中布局 + 1 传承获得
        assert tpl.list_templates(test_db, book="凡人修仙传")["total"] == 13
        # 单数 book 形态：寒门枭士 = 6 宗门审判 + 1 传承获得
        assert tpl.list_templates(test_db, book="寒门枭士")["total"] == 7
        # 未命中
        r = tpl.list_templates(test_db, book="不存在的书")
        assert r["total"] == 0 and r["items"] == []

    def test_combined_filters(self, test_db, corpus):
        base = dict(scale="arc", status="active")
        # 组合一：tag(genre 形态) + book
        r = tpl.list_templates(test_db, tag="寻仇报复", book="凡人修仙传", **base)
        assert r["total"] == 12
        # 组合二：tag(子事件形态) + book(单数形态)
        r = tpl.list_templates(test_db, tag="宗门审判", book="寒门枭士", **base)
        assert r["total"] == 6
        # 组合三：两组书不重叠 → 0
        r = tpl.list_templates(test_db, tag="寻仇报复", book="寒门枭士", **base)
        assert r["total"] == 0
        # 过滤 + 分页叠加：total=过滤后总量，items=窗口
        r = tpl.list_templates(test_db, tag="寻仇报复", limit=5, **base)
        assert len(r["items"]) == 5 and r["total"] == 12
        r = tpl.list_templates(test_db, tag="寻仇报复", limit=5, offset=10, **base)
        assert len(r["items"]) == 2 and r["total"] == 12

    def test_scale_status_still_apply(self, test_db, corpus):
        # 老过滤维度不受影响（scale/status 仍走 SQL 层）
        assert tpl.list_templates(test_db, scale="arc", status="active")["total"] == 19
        assert tpl.list_templates(test_db, scale="segment")["total"] == 2
        assert tpl.list_templates(test_db, status="draft")["total"] == 1


class TestFacets:
    """facets 口径（任务单最终契约：books + tag_candidates{键大类, 子事件}）。"""

    def test_facets_contract(self, test_db, corpus):
        r = tpl.list_facets(test_db, scale="arc", status="active")
        # 契约键集合收紧（v2 扩容：PM 裁定 + class_subs + genre_tags_all；
        # 防顺手加键双份维护）
        assert set(r.keys()) == {"books", "tag_candidates", "class_subs", "genre_tags_all"}
        assert set(r["tag_candidates"].keys()) == {"键大类", "子事件"}
        # books 去重排序；segment/draft 的「其他书」被 scale/status 排除
        assert r["books"] == ["凡人修仙传", "寒门枭士"]
        # 键大类 = genre_tags 中等于自身 name 首段的标签（原 allTagGroups cls 组口径）
        # （sorted 按 Unicode 码点：宗 U+5B97 < 寻 U+5BFB）
        assert r["tag_candidates"]["键大类"] == ["传承获得", "宗门审判", "寻仇报复"]
        # 子事件 = name 中段去 -数字 后缀（原 subEventOptions 全量并集）
        assert r["tag_candidates"]["子事件"] == [
            "交易夺取·换得功法", "当众清算·旧怨了结", "暗中布局"]

    def test_class_subs_mapping(self, test_db, corpus):
        # v2（PM 裁定）：class_subs = {键大类: [子事件...]}——按 name 首段分组
        # 收集子事件（_sub_event_of），供前端二级联动收窄（选「秘境夺宝」只出该类）
        r = tpl.list_facets(test_db, scale="arc", status="active")
        assert r["class_subs"] == {
            "寻仇报复": ["暗中布局"],
            "宗门审判": ["当众清算·旧怨了结"],
            "传承获得": ["交易夺取·换得功法"],
        }
        # 收窄语义：各键大类候选是排序去重列表，且为全量并集（tag_candidates['子事件']）的子集
        all_subs = r["tag_candidates"]["子事件"]
        assert len(r["class_subs"]) == 3
        for cls, subs in r["class_subs"].items():
            assert subs == sorted(set(subs))            # 排序去重
            assert set(subs) <= set(all_subs)           # 全量并集的子集（收窄）

    def test_genre_tags_all_dedup_sorted(self, test_db, corpus):
        # v2（PM 裁定）：genre_tags_all = 全量（scale/status 过滤后）genre_tags
        # 并集去重排序——前端三组分组（来源/朝代/状态标记）的原料
        r = tpl.list_facets(test_db, scale="arc", status="active")
        # arc+active 语料的并集：12×[寻仇报复] + 6×[宗门审判] + [传承获得,v4生成]
        assert r["genre_tags_all"] == sorted(
            {"寻仇报复", "宗门审判", "传承获得", "v4生成"})
        # 「其他题材」（segment×2 + arc draft×1）被 scale/status 排除
        assert "其他题材" not in r["genre_tags_all"]
        # 无 status 过滤 → arc draft 的「其他题材」进入
        r_arc = tpl.list_facets(test_db, scale="arc")
        assert "其他题材" in r_arc["genre_tags_all"]
        # 全量（无过滤）→ 再加 segment 的「其他题材」（去重，只出现一次）
        r_all = tpl.list_facets(test_db)
        assert r_all["genre_tags_all"].count("其他题材") == 1

    def test_facets_depends_only_on_scale_status(self, test_db, corpus):
        # facets 只依赖 scale/status：全量（无过滤）把 segment/draft 的「其他书」算进来
        r_all = tpl.list_facets(test_db)
        assert "其他书" in r_all["books"]
        # 只按 scale 过滤（不带 status）→ draft 的「其他书」也在
        r_arc = tpl.list_facets(test_db, scale="arc")
        assert "其他书" in r_arc["books"]
        # 空库 → 空候选不炸（v2 四字段全空）
        r_empty = tpl.list_facets(test_db, scale="character")
        assert r_empty["books"] == []
        assert r_empty["tag_candidates"] == {"键大类": [], "子事件": []}
        assert r_empty["class_subs"] == {}
        assert r_empty["genre_tags_all"] == []
