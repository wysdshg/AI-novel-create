# -*- coding: utf-8 -*-
"""refactor/context-slim 单测：概览卷级压缩触发 + 世界观三层概览去重。"""
import uuid

from app.core.context import builder, layers
from app.models.orm import (
    ArticleORM, ArticlePlanORM, ChapterMemoryORM, ChapterORM,
    ProjectORM, ReferenceDocORM, VolumeORM,
)
from app.services import (
    app_config, global_ref_crud as gr, graph_rag, ingestion, reference_crud, seed_skills,
)


def _uid():
    return uuid.uuid4().hex


def _seed_book(db, *, plan_lines=2, chapters=2, every=None):
    pid, vid, aid = _uid(), _uid(), _uid()
    db.add(ProjectORM(id=pid, name="测试书", genre="历史", summary="旧全书概要"))
    db.add(VolumeORM(id=vid, project_id=pid, name="第一卷", summary="旧卷概要"))
    db.add(ArticleORM(id=aid, volume_id=vid, project_id=pid, name="第一篇"))
    db.add(ArticlePlanORM(
        id=_uid(), project_id=pid, article_id=aid, status="confirmed",
        plan={"lines": [{"no": i + 1, "summary": f"要点{i + 1}"} for i in range(plan_lines)]},
    ))
    for i in range(chapters):
        cid = _uid()
        db.add(ChapterORM(id=cid, project_id=pid, article_id=aid,
                          chapter_no=i + 1, title=f"第{i + 1}章", content="正文", word_count=2))
        db.add(ChapterMemoryORM(
            id=_uid(), project_id=pid, chapter_id=cid, article_id=aid,
            chapter_no=i + 1, title=f"第{i + 1}章", summary=f"第{i + 1}章摘要",
        ))
    if every is not None:
        app_config.set_value(db, app_config.KEY_VOLUME_AGGREGATE_EVERY, every)
    db.commit()
    return pid, vid, aid


def _patch_llm(monkeypatch):
    calls = []

    def fake_llm(db, heading, child, target_words, model, project_id=None):
        calls.append(heading)
        return f"LLM压缩:{heading}"

    monkeypatch.setattr(ingestion, "_resolve_agg_model", lambda db, model_id=None: object())
    monkeypatch.setattr(ingestion, "_llm_compress_summary", fake_llm)
    return calls


def test_world_dedups_concatenated_summaries(test_db):
    """拼接型概览（全书=卷=篇拼接）只注入一次，不重复三层。"""
    pid, vid, aid = _uid(), _uid(), _uid()
    test_db.add(ProjectORM(id=pid, name="测试书", summary="篇一概要；篇二概要"))
    test_db.add(VolumeORM(id=vid, project_id=pid, name="第一卷", summary="篇一概要；篇二概要"))
    test_db.add(ArticleORM(id=aid, volume_id=vid, project_id=pid, name="第二篇",
                           summary="篇二概要"))
    test_db.commit()

    blk = layers.layer_world(test_db, pid, article_id=aid)
    assert blk is not None
    assert blk.content.count("篇二概要") == 1
    assert blk.content.count("篇一概要") == 1
    assert "当前篇《第二篇》概要：篇二概要" in blk.content
    assert "当前卷《第一卷》概要：篇一概要" in blk.content
    assert "全书梗概" not in blk.content


def test_aggregate_overview_auto_waits_for_trigger(test_db, monkeypatch):
    """未到触发点（未收尾 + 章节数非 N 倍数）：只压缩篇级，保留已有卷/全书概览。"""
    pid, vid, aid = _seed_book(test_db, plan_lines=3, chapters=2, every=4)
    calls = _patch_llm(monkeypatch)

    res = ingestion.aggregate_overview(test_db, pid, aid, auto=True)

    assert calls == ["篇《第一篇》"]
    assert res["volumes"] == 0 and res["project"] == 0 and res["volume_llm"] is False
    vol = test_db.query(VolumeORM).filter_by(id=vid).first()
    proj = test_db.query(ProjectORM).filter_by(id=pid).first()
    assert vol.summary == "旧卷概要" and proj.summary == "旧全书概要"


def test_aggregate_overview_auto_triggers_on_article_end(test_db, monkeypatch):
    """篇收尾（规划行数都已写完）：卷级 + 全书级同步用 LLM 压缩。"""
    pid, vid, aid = _seed_book(test_db, plan_lines=2, chapters=2, every=0)
    calls = _patch_llm(monkeypatch)

    res = ingestion.aggregate_overview(test_db, pid, aid, auto=True)

    assert "卷《第一卷》" in calls and "小说总览" in calls
    assert res["volume_llm"] is True
    vol = test_db.query(VolumeORM).filter_by(id=vid).first()
    proj = test_db.query(ProjectORM).filter_by(id=pid).first()
    assert vol.summary.startswith("LLM压缩:卷") and proj.summary.startswith("LLM压缩:小说总览")


def test_aggregate_overview_auto_triggers_every_n_chapters(test_db, monkeypatch):
    """每 N 章触发一次卷级压缩（篇未收尾也能触发，控成本）。"""
    pid, vid, aid = _seed_book(test_db, plan_lines=5, chapters=2, every=2)
    calls = _patch_llm(monkeypatch)

    res = ingestion.aggregate_overview(test_db, pid, aid, auto=True)

    assert "卷《第一卷》" in calls and "小说总览" in calls
    assert res["volume_llm"] is True


def test_aggregate_overview_manual_always_llm(test_db, monkeypatch):
    """手动刷新概览：三级全部 LLM 压缩（保持旧行为）。"""
    pid, vid, aid = _seed_book(test_db, plan_lines=5, chapters=2, every=4)
    calls = _patch_llm(monkeypatch)

    res = ingestion.aggregate_overview(test_db, pid, None, auto=False)

    assert "篇《第一篇》" in calls and "卷《第一卷》" in calls and "小说总览" in calls
    assert res["volumes"] == 1 and res["project"] == 1


def test_reference_digest_strips_chapters_covered_by_recent_memory(test_db):
    """篇章摘要里最近 N 章（已由 recent_memory 覆盖）不再重复注入。"""
    pid = _uid()
    test_db.add(ProjectORM(id=pid, name="测试书"))
    body = (
        "本篇已完成章节的剧情摘要，按章号排列。\n\n"
        "<!-- ch:1 -->\n## 第1章 旧事\n第一章摘要。\n\n"
        "<!-- ch:2 -->\n## 第2章 近事\n第二章摘要。\n\n"
        "<!-- ch:3 -->\n## 第3章 新事\n第三章摘要。"
    )
    test_db.add(ReferenceDocORM(
        id=_uid(), project_id=pid, article_id=None, filename="篇章参考",
        content_type="text/plain", size=len(body), content_text=body,
        summary="", tags=[], source="auto",
    ))
    test_db.commit()

    text, _detail = reference_crud.pick_relevant(
        test_db, pid, None, "测试", exclude_chapter_nos={2, 3})
    assert "第一章摘要" in text
    assert "第二章摘要" not in text and "第三章摘要" not in text


def test_graphrag_can_skip_character_cards(test_db):
    """builder 已注入角色块时，GraphRAG 跳过【出场人物】只留关联物与关系网。"""
    from app.models.orm import CharacterORM, EntityRelationORM, ItemORM
    pid = _uid()
    test_db.add(ProjectORM(id=pid, name="测试书"))
    c = CharacterORM(id=_uid(), project_id=pid, name="雷动", role_type="主角",
                     status="存活", personality="沉稳", brief="一句话简介")
    it = ItemORM(id=_uid(), project_id=pid, name="淬体丹", category="丹药", summary="淬炼肉身")
    test_db.add_all([c, it])
    test_db.commit()
    test_db.add(EntityRelationORM(
        id=_uid(), project_id=pid, a_id=c.id, a_type="character",
        b_id=it.id, b_type="item", relation_type="持有物品",
    ))
    test_db.commit()

    full = graph_rag.build_injection(test_db, pid, names=["雷动"])
    slim = graph_rag.build_injection(test_db, pid, names=["雷动"], include_characters=False)
    assert "【出场人物】" in full
    assert "【出场人物】" not in slim
    assert "淬体丹" in slim and "关系网" in slim


def test_entities_falls_back_to_recent_memory_locations(test_db):
    """地点表为空时用最近章记忆的 locations 兜底，entities 块不再只有势力。"""
    pid = _uid()
    test_db.add(ProjectORM(id=pid, name="测试书"))
    for no, locs in ((1, ["州府衙门", "暗河"]), (2, ["州府衙门", "渡口废祠"])):
        test_db.add(ChapterMemoryORM(
            id=_uid(), project_id=pid, chapter_id=_uid(), article_id=None,
            chapter_no=no, title=f"第{no}章", summary="摘要", locations=locs,
        ))
    test_db.commit()

    blk = layers.layer_entities(test_db, pid)
    assert blk is not None
    assert "地点（近章出现）" in blk.content
    assert "州府衙门" in blk.content


def test_globalref_candidates_capped_per_category(test_db):
    """globalref 每类候选默认只给 5 个（原 8 个，context-slim 控体积）。"""
    for i in range(8):
        gr.add_item(test_db, name=f"测试丹{chr(0x4e00 + i)}", category="丹药",
                    brief="x", genre="仙侠")
    blk = gr.build_injection_block(test_db, genre="玄幻")
    assert blk is not None
    line = next(x for x in blk.splitlines() if "物品·丹药" in x)
    assert len(line.split("：", 1)[1].split("、")) == 5


def test_chapter_task_block_only_carries_chapter_task(test_db):
    """task 块只留本章任务（要点/字数/主线约束），不再塞 fewshot 与方法论。"""
    test_db.add(ProjectORM(id="p1", name="测试书"))
    test_db.commit()
    _, meta = builder.build_chapter_messages(
        test_db, "p1", chapter_no=1, prompt_hint="主角初入州府")
    task = next(b for b in meta["audit_blocks"] if b["key"] == "task")
    content = task["content"]
    assert len(content) < 800
    assert "本章要点（作者指定，必须完成）：主角初入州府" in content
    assert "分段形态示范" not in content
    assert "写作纪律（违反即作废）" not in content


def test_fewshot_skill_seed_registered():
    """原 task 硬编码 fewshot 已迁入预置 SKILL（可编辑/可禁用）。"""
    seed = next(s for s in seed_skills.SEEDS if s["name"] == "正文形态与常识示范")
    assert seed["trigger"] == "chapter" and seed["category"] == "通用"
    assert "分段形态" in seed["prompt_body"] and "角色认知边界" in seed["prompt_body"]
