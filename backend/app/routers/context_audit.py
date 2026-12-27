"""上下文审计查询 API（feat/context-audit 第 4 步）。

| 方法 | 路径 | 用途 |
|---|---|---|
| GET | `/projects/{pid}/context-audits` | 列审计记录（scene/chapter_id/article_id/batch_id 过滤 + 分页） |
| GET | `/context-audits/{aid}` | 单条详情（含结构化块列表） |

审计由生成链路自动落库（见 `routers/chapter.py` 的 `_record_audit`），
默认档位 `off` 不采集；本模块只管查询，不提供写接口。
"""
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.orm import Session

from app.core.database import get_session
from app.core.response import ok
from app.services import context_audit as svc

router = APIRouter(tags=["上下文审计"])


@router.get("/projects/{project_id}/context-audits", summary="列出上下文审计记录")
def list_audits(
    project_id: str,
    scene: Optional[str] = None,
    chapter_id: Optional[str] = None,
    article_id: Optional[str] = None,
    batch_id: Optional[str] = None,
    limit: int = Query(50, ge=1, le=200),
    offset: int = Query(0, ge=0),
    db: Session = Depends(get_session),
):
    return ok(svc.list_audits(
        db, project_id, scene=scene, chapter_id=chapter_id,
        article_id=article_id, batch_id=batch_id, limit=limit, offset=offset,
    ))


@router.get("/context-audits/{audit_id}", summary="上下文审计详情（含块列表）")
def get_audit(audit_id: str, db: Session = Depends(get_session)):
    d = svc.get_audit(db, audit_id)
    if d is None:
        raise HTTPException(status_code=404, detail="审计记录不存在")
    return ok(d)
