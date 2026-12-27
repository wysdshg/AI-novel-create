"""上下文审计（feat/context-audit）单测：三档采集、内容裁剪、保留条数清理、查询过滤。"""
from datetime import datetime, timedelta

from app.models.orm import ContextAuditORM
from app.services import app_config, context_audit as ca


def _blocks():
    return [
        {"key": "world", "title": "世界观", "priority": 500, "chars": 120,
         "included": True, "truncated": False, "reason": "", "content": "世界内容" * 30},
        {"key": "references", "title": "参考资料", "priority": 200, "chars": 300,
         "included": False, "truncated": False, "reason": "预算已耗尽", "content": "参考内容" * 75},
        {"key": "memory", "title": "最近记忆", "priority": 400, "chars": 90,
         "included": True, "truncated": True, "reason": "截断", "content": "记忆" * 45},
    ]


def test_default_off_does_not_write(test_db):
    assert ca.capture_level(test_db) == "off"
    assert ca.record(test_db, project_id="p1", blocks=_blocks()) is None
    assert test_db.query(ContextAuditORM).count() == 0


def test_meta_stores_blocks_without_content(test_db):
    app_config.set_value(test_db, app_config.KEY_AUDIT_CAPTURE, "meta")
    aid = ca.record(test_db, project_id="p1", blocks=_blocks(), chapter_no=3,
                    trace_id="abc123", budget_level="standard")
    assert aid
    detail = ca.get_audit(test_db, aid)
    assert detail["capture_level"] == "meta"
    assert detail["block_count"] == 3
    assert detail["included_count"] == 2
    assert detail["dropped_count"] == 1
    assert detail["total_chars"] == 210
    for b in detail["blocks"]:
        assert "content" not in b
    assert detail["blocks"][1]["included"] is False
    assert detail["blocks"][1]["reason"] == "预算已耗尽"


def test_full_stores_content_and_caps_long_block(test_db):
    app_config.set_value(test_db, app_config.KEY_AUDIT_CAPTURE, "full")
    long_text = "长" * (ca.MAX_BLOCK_CHARS + 50)
    aid = ca.record(test_db, project_id="p1", blocks=[
        {"key": "big", "title": "超长块", "priority": 100, "content": long_text},
        {"key": "small", "title": "小块", "priority": 100, "content": "短内容"},
    ])
    detail = ca.get_audit(test_db, aid)
    big = next(b for b in detail["blocks"] if b["key"] == "big")
    small = next(b for b in detail["blocks"] if b["key"] == "small")
    assert len(big["content"]) == ca.MAX_BLOCK_CHARS
    assert big["content_cut"] is True
    assert small["content"] == "短内容"
    assert "content_cut" not in small


def test_retention_keeps_latest(test_db):
    app_config.set_value(test_db, app_config.KEY_AUDIT_CAPTURE, "meta")
    app_config.set_value(test_db, app_config.KEY_AUDIT_KEEP, 3)
    base = datetime(2026, 1, 1, 0, 0, 0)
    ids = []
    for i in range(5):
        aid = ca.record(test_db, project_id="p1", blocks=[{"key": f"k{i}", "title": "t"}])
        test_db.query(ContextAuditORM).filter_by(id=aid).update(
            {"created_at": base + timedelta(seconds=i)})
        test_db.commit()
        ids.append(aid)
    kept = {r.id for r in test_db.query(ContextAuditORM).all()}
    assert kept == set(ids[-3:])
    # 其它项目不受影响
    other = ca.record(test_db, project_id="p2", blocks=[{"key": "x", "title": "t"}])
    assert other and test_db.query(ContextAuditORM).count() == 4


def test_list_filters_and_pagination(test_db):
    app_config.set_value(test_db, app_config.KEY_AUDIT_CAPTURE, "meta")
    for i in range(4):
        ca.record(test_db, project_id="p1", blocks=[], scene="chapter",
                  chapter_id="c1", batch_id="b1" if i < 2 else None)
    ca.record(test_db, project_id="p1", blocks=[], scene="discussion")
    ca.record(test_db, project_id="p2", blocks=[], scene="chapter")

    all_p1 = ca.list_audits(test_db, "p1")
    assert all_p1["total"] == 5 and len(all_p1["items"]) == 5
    assert ca.list_audits(test_db, "p1", scene="discussion")["total"] == 1
    assert ca.list_audits(test_db, "p1", chapter_id="c1")["total"] == 4
    assert ca.list_audits(test_db, "p1", batch_id="b1")["total"] == 2
    page = ca.list_audits(test_db, "p1", limit=2, offset=4)
    assert page["total"] == 5 and len(page["items"]) == 1
    # 列表摘要不带块正文
    assert all("blocks" not in it for it in all_p1["items"])


def test_invalid_level_falls_back_off(test_db):
    app_config.set_value(test_db, app_config.KEY_AUDIT_CAPTURE, "bogus")
    assert ca.capture_level(test_db) == "off"
    assert ca.record(test_db, project_id="p1", blocks=[]) is None


def test_record_swallows_errors(test_db):
    """审计失败只记 warning 返回 None，绝不抛给调用方。"""
    app_config.set_value(test_db, app_config.KEY_AUDIT_CAPTURE, "meta")
    assert ca.record(test_db, project_id=None, blocks=[{"key": "k"}]) is None
    assert test_db.query(ContextAuditORM).count() == 0


def test_get_audit_missing_returns_none(test_db):
    assert ca.get_audit(test_db, "nope") is None


def test_runtime_saved_and_thinking_capped(test_db):
    app_config.set_value(test_db, app_config.KEY_AUDIT_CAPTURE, "meta")
    long_think = "思" * (ca.MAX_THINKING_CHARS + 10)
    aid = ca.record(test_db, project_id="p1", blocks=[], runtime={
        "status": "ok", "model_name": "m1", "duration_ms": 1200, "ttft_ms": 300,
        "thinking": long_think, "thinking_chars": len(long_think),
    })
    detail = ca.get_audit(test_db, aid)
    rt = detail["runtime"]
    assert rt["model_name"] == "m1" and rt["duration_ms"] == 1200 and rt["ttft_ms"] == 300
    assert len(rt["thinking"]) == ca.MAX_THINKING_CHARS and rt["thinking_cut"] is True
    items = ca.list_audits(test_db, "p1")["items"]
    assert items[0]["status"] == "ok"
    assert items[0]["duration_ms"] == 1200 and items[0]["ttft_ms"] == 300


def test_runtime_none_by_default(test_db):
    app_config.set_value(test_db, app_config.KEY_AUDIT_CAPTURE, "meta")
    aid = ca.record(test_db, project_id="p1", blocks=[])
    assert ca.get_audit(test_db, aid)["runtime"] is None
