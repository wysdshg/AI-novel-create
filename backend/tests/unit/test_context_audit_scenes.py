"""上下文审计多场景单测（feat/context-audit）：plan / character / ingest 埋点。"""
import json
from types import SimpleNamespace

import pytest

from app.models.orm import (
    ArticleORM, ArticlePlanORM, ContextAuditORM, ModelConfigORM,
    PlannedCharORM, PlotTemplateORM, ProjectORM, VolumeORM,
)
from app.services import app_config, plan_crud
from app.services import plot_template_crud as tpl
from app.routers import plans as plans_router


def _enable(test_db, level="full"):
    app_config.set_value(test_db, app_config.KEY_AUDIT_CAPTURE, level)


@pytest.fixture()
def proj(test_db):
    p = ProjectORM(id="p1", name="审计测试", genre="玄幻")
    v = VolumeORM(id="v1", project_id="p1", name="第一卷", summary="卷概要")
    a = ArticleORM(id="a1", project_id="p1", volume_id="v1", name="第一篇", summary="篇概要")
    test_db.add_all([p, v, a])
    test_db.commit()
    return {"pid": p.id, "aid": a.id}


def test_plan_scene_audit(test_db, proj, monkeypatch):
    _enable(test_db)
    monkeypatch.setattr(plan_crud, "ds_key", lambda db: "ds-key")
    monkeypatch.setattr(plan_crud, "ms_key", lambda db: "ms-key")
    payload = json.dumps({"lines": [
        {"no": 1, "beat": "开局", "summary": "主角被退婚当众羞辱。", "new_chars": [],
         "recall_chars": [], "target_words": 3000, "hook": "神秘老者", "template_ref": ""},
        {"no": 2, "beat": "机缘", "summary": "主角在密室发现老者遗物。", "new_chars": [],
         "recall_chars": [], "target_words": 3000, "hook": "戒指", "template_ref": ""},
    ], "notes": "说明"}, ensure_ascii=False)
    monkeypatch.setattr(plan_crud, "_plan_post", lambda k, c, **kw: payload)

    plan_crud.generate_plan(test_db, proj["pid"], proj["aid"], hint="退婚流开局")

    rows = test_db.query(ContextAuditORM).filter_by(scene="plan").all()
    assert len(rows) == 1
    row = rows[0]
    keys = [b["key"] for b in row.blocks]
    assert "plan_prompt" in keys and "hint" in keys and "plan_output" in keys
    assert row.runtime["status"] == "ok" and row.runtime["duration_ms"] >= 0
    assert row.article_id == proj["aid"]


def test_plan_scene_audit_records_failure(test_db, proj, monkeypatch):
    _enable(test_db)
    monkeypatch.setattr(plan_crud, "ds_key", lambda db: "ds-key")
    monkeypatch.setattr(plan_crud, "ms_key", lambda db: "ms-key")
    monkeypatch.setattr(plan_crud, "_plan_post", lambda k, c, **kw: "不是 JSON")
    with pytest.raises(RuntimeError):
        plan_crud.generate_plan(test_db, proj["pid"], proj["aid"])
    row = test_db.query(ContextAuditORM).filter_by(scene="plan").one()
    assert row.runtime["status"] == "error"


def test_character_scene_audit(test_db, proj, monkeypatch):
    _enable(test_db)
    plan = ArticlePlanORM(id="pl1", project_id="p1", article_id="a1", plan={"lines": []})
    pc = PlannedCharORM(id="pc1", plan_id="pl1", project_id="p1", article_id="a1",
                        name="王景琰", slot="挚友", slot_desc="主角的引路挚友",
                        first_appearance=1, status="pending")
    trow = PlotTemplateORM(
        id="t1", name="引路型挚友", scale="character", genre_tags=["角色模板"],
        logline="引路", status="active",
        structure={"cast": [{"slot": "核心配角位", "desc": "引主角入门的同门挚友",
                              "mode": "助力", "ranks": ["长辈"], "traits": {"warmth": 4},
                              "beats": [], "srcs": []}]})
    test_db.add_all([plan, pc, trow])
    test_db.commit()
    c = trow.structure["cast"][0]
    hit = SimpleNamespace(chunk_text=tpl.archetype_text(c), score=0.91, source_id="t1")
    monkeypatch.setattr(plans_router.vector_index, "search_similar",
                        lambda *a, **kw: [hit])

    r = plans_router.get_planned_char_archetypes("p1", "a1", "pc1", test_db)
    assert len(r["data"]["archetypes"]) == 1
    row = test_db.query(ContextAuditORM).filter_by(scene="character").one()
    keys = [b["key"] for b in row.blocks]
    assert "char_request" in keys and "archetype_candidates" in keys
    assert row.runtime["candidate_count"] == 1
    assert "王景琰" in row.blocks[0]["content"]


def test_ingest_scene_audit(test_db, proj, monkeypatch):
    _enable(test_db)
    import app.services.ingestion as ing
    from app.schemas.chapter import ChapterCreate
    from app.services import chapter_crud

    m = ModelConfigORM(id="mc-mem", name="假·记忆模型", vendor="deepseek",
                       model_name="fake-memory", api_base="http://fake", api_key="k",
                       role="memory", status="active")
    test_db.add(m)
    test_db.commit()

    class _Fake:
        vendor = "deepseek"
        model_name = "fake-memory"
        last_usage = {"prompt_tokens": 10, "completion_tokens": 5}

        def chat(self, messages, **kw):
            return '{"summary": "主角进山遇袭，夜宿破庙。"}'

    monkeypatch.setattr(ing, "get_adapter", lambda vendor, cfg: _Fake())
    ch = chapter_crud.create_chapter(
        test_db, proj["pid"],
        ChapterCreate(chapter_no=1, title="第一章", content="雨落在青石板上。" * 30,
                      word_count=240, article_id=proj["aid"]),
    )
    ing.ingest_chapter(test_db, proj["pid"], ch, extract=True, aggregate=False)
    row = test_db.query(ContextAuditORM).filter_by(scene="ingest").one()
    keys = [b["key"] for b in row.blocks]
    assert "ingest_system" in keys and "ingest_chapter" in keys and "ingest_output" in keys
    assert row.runtime["status"] == "ok" and row.runtime["parsed_ok"] is True
    assert row.chapter_id == ch.id
