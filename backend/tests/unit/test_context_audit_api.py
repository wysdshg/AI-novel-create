"""上下文审计查询 API 单测（列表过滤 / 详情 / 404）。"""
import uuid

import pytest
from fastapi import HTTPException

from app.models.orm import ContextAuditORM
from app.routers import context_audit as api
from app.services import context_audit as svc


def _seed(test_db):
    rows = []
    for i, scene in enumerate(("chapter", "chapter", "discussion")):
        aid = svc.record(
            test_db, project_id="p1", scene=scene, blocks=[
                {"key": "world", "title": "世界观", "chars": 10, "content": "世界" * 5},
                {"key": "memory", "title": "记忆", "chars": 5, "included": False,
                 "reason": "预算已耗尽"},
            ], chapter_no=i + 1, trace_id=f"t{i}", chapter_id="c1" if i == 0 else None,
            batch_id="b1" if i < 2 else None, level="full",
        )
        rows.append(aid)
    return rows


def test_list_and_detail(test_db):
    ids = _seed(test_db)
    res = api.list_audits("p1", limit=50, offset=0, db=test_db)
    assert res["code"] == 0
    data = res["data"]
    assert data["total"] == 3 and len(data["items"]) == 3
    # 列表不含块正文
    assert all("blocks" not in it for it in data["items"])

    res2 = api.list_audits("p1", scene="chapter", batch_id="b1", limit=50, offset=0, db=test_db)
    assert res2["data"]["total"] == 2

    detail = api.get_audit(ids[0], db=test_db)["data"]
    assert detail["blocks"][0]["content"] == "世界" * 5
    assert detail["blocks"][1]["included"] is False


def test_get_missing_raises_404(test_db):
    with pytest.raises(HTTPException) as ei:
        api.get_audit(uuid.uuid4().hex, db=test_db)
    assert ei.value.status_code == 404


def test_pagination(test_db):
    _seed(test_db)
    res = api.list_audits("p1", limit=2, offset=2, db=test_db)
    assert res["data"]["total"] == 3 and len(res["data"]["items"]) == 1
