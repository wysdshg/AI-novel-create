"""上下文审计第 3 步：章节生成链路落库接线。

覆盖：meta 档生成成功 → context_audits 落一行（trace_id/chapter_id/batch_id 对齐）；
chapter_variants.metrics 带 trace_id；默认 off 不写库；失败路径也落审计。
"""
import asyncio
import json
import uuid

import pytest

from app.models.orm import (
    ArticleORM, ChapterVariantORM, ContextAuditORM, DiscussionMessageORM,
    ModelConfigORM, ProjectORM, VolumeORM,
)
from app.routers import chapter as chapter_router
from app.schemas.chapter import GenerateRequest
from app.services import app_config


class _OkAdapter:
    last_usage = None

    def __init__(self, *_a, **_kw):
        pass

    def stream_dual(self, *_a, **_kw):
        yield ("thinking", "先想想这一章的走向。")
        yield ("content", "山门外雾气未散。")
        yield ("content", "少年握紧木牌，一步一步走上石阶。")
        yield ("content", "石阶尽头是两扇斑驳的朱门。")
        yield ("content", "门内传来钟声，惊起檐下一群灰雀。")

    def stream(self, *_a, **_kw):
        yield ("content", "山门外雾气未散。")


class _BoomAdapter:
    def __init__(self, *_a, **_kw):
        pass

    def stream_dual(self, *_a, **_kw):
        raise RuntimeError("模拟上游连接失败")

    def stream(self, *_a, **_kw):
        raise RuntimeError("模拟上游连接失败")

    def chat(self, *_a, **_kw):
        raise RuntimeError("模拟上游连接失败")


def _consume(resp):
    async def _drain():
        chunks = []
        async for raw in resp.body_iterator:
            chunks.append(raw.decode("utf-8") if isinstance(raw, bytes) else raw)
        return "".join(chunks)

    text = asyncio.run(_drain())
    events = []
    for block in text.split("\n\n"):
        event, buf = None, ""
        for line in block.splitlines():
            if line.startswith("event:"):
                event = line[len("event:"):].strip()
            elif line.startswith("data:"):
                buf += line[len("data:"):].strip()
        if event:
            try:
                events.append((event, json.loads(buf) if buf else {}))
            except json.JSONDecodeError:
                events.append((event, {}))
    return events


def _seed(test_db):
    pid = uuid.uuid4().hex
    test_db.add(ProjectORM(id=pid, name="审计测试", genre="测试"))
    vid = uuid.uuid4().hex
    test_db.add(VolumeORM(id=vid, project_id=pid, name="第一卷"))
    aid = uuid.uuid4().hex
    test_db.add(ArticleORM(id=aid, project_id=pid, name="第一篇", volume_id=vid))
    test_db.add(ModelConfigORM(
        id=uuid.uuid4().hex, name="假模型", vendor="openai_compat",
        api_base="http://127.0.0.1:1/v1", api_key="sk-test",
        model_name="fake", is_default=True, status="active",
    ))
    app_config.set_value(test_db, app_config.KEY_INGEST_ENABLED, False)
    test_db.commit()
    return pid, aid


def _run(test_db, pid, aid):
    body = GenerateRequest(chapter_no=1, article_id=aid, title="第1章 审计",
                           from_discussion=False, batch_id="batch-xyz")
    resp = chapter_router.generate_chapter(pid, body, test_db)
    return _consume(resp)


@pytest.fixture()
def fake_ok(monkeypatch):
    monkeypatch.setattr(chapter_router, "get_adapter", lambda *a, **k: _OkAdapter())


@pytest.fixture()
def fake_boom(monkeypatch):
    monkeypatch.setattr(chapter_router, "get_adapter", lambda *a, **k: _BoomAdapter())


def test_off_by_default_writes_no_audit(test_db, fake_ok):
    pid, aid = _seed(test_db)
    events = _run(test_db, pid, aid)
    assert "saved" in [e for e, _ in events]
    assert test_db.query(ContextAuditORM).count() == 0


def test_meta_capture_records_audit_and_trace_id(test_db, fake_ok):
    pid, aid = _seed(test_db)
    app_config.set_value(test_db, app_config.KEY_AUDIT_CAPTURE, "meta")
    events = _run(test_db, pid, aid)
    done = dict(events)["done"]
    saved = dict(events)["saved"]

    rows = test_db.query(ContextAuditORM).all()
    assert len(rows) == 1
    row = rows[0]
    assert row.scene == "chapter"
    assert row.trace_id == done["trace_id"]
    assert row.chapter_id == saved["chapter_id"]
    assert row.batch_id == "batch-xyz"
    assert row.capture_level == "meta"
    assert row.blocks and any(b["key"] == "system_base" for b in row.blocks)
    assert all("content" not in b for b in row.blocks)

    var = test_db.query(ChapterVariantORM).filter_by(chapter_id=saved["chapter_id"]).first()
    assert var is not None
    assert var.metrics.get("trace_id") == done["trace_id"]
    assert var.metrics.get("batch_id") == "batch-xyz"
    assert done["audit_id"] == row.id

    # 运行时状态：模型/状态/耗时/首字延迟/思考过程
    rt = row.runtime
    assert rt is not None
    assert rt["status"] == "ok" and rt["model_name"] == "fake"
    assert rt["duration_ms"] >= 0 and rt["ttft_ms"] is not None
    assert "先想想这一章的走向" in rt["thinking"]
    assert rt["thinking_chars"] == len(rt["thinking"])
    assert rt["word_count"] > 0

    # 该章对话线程里推了一张「上下文参考」卡片，点击可打开审计详情
    card = (test_db.query(DiscussionMessageORM)
            .filter_by(chapter_id=saved["chapter_id"]).all())
    audit_cards = [m for m in card if (m.meta or {}).get("type") == "context_audit"]
    assert len(audit_cards) == 1
    assert audit_cards[0].meta["audit_id"] == row.id
    assert audit_cards[0].meta["trace_id"] == done["trace_id"]


def test_failure_path_also_records_audit(test_db, fake_boom):
    pid, aid = _seed(test_db)
    app_config.set_value(test_db, app_config.KEY_AUDIT_CAPTURE, "full")
    events = _run(test_db, pid, aid)
    names = [e for e, _ in events]
    assert "error" in names and "saved" not in names
    rows = test_db.query(ContextAuditORM).all()
    assert len(rows) == 1
    assert rows[0].chapter_id is None
    assert rows[0].capture_level == "full"
    assert any("content" in b for b in rows[0].blocks)
