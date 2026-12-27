# -*- coding: utf-8 -*-
"""refactor/context-slim 单测：概览卷级压缩触发 + 世界观三层概览去重。"""
import uuid

from app.core.context import layers
from app.models.orm import (
    ArticleORM, ArticlePlanORM, ChapterMemoryORM, ChapterORM,
    ProjectORM, VolumeORM,
)
from app.services import app_config, ingestion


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
