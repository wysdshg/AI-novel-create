"""上下文审计（feat/context-audit）：把每次生成实际发给模型的上下文块结构化留档。

设计取舍：
- **一次生成一行，追加写**：同一章会反复重生成，按章 upsert 会把历史冲掉；
  靠 `trace_id` 与用量日志 / 章节版本留档对齐，前端才能标出「当前采用」的那次。
- **只存结构化块列表**，不存整段拼好的 prompt：每个块记 key/title/priority/chars/
  included/truncated/reason，full 档额外存正文（单块超过 MAX_BLOCK_CHARS 截断并标记）。
- **三档采集**（`debug.capture_prompts`）：off（默认，不落库）/ meta / full。
  默认关，只在调试时打开；每项目只保留最近 `debug.capture_keep` 条，写入时顺手清理。
- **审计是观测增强**：所有入口吞异常只记 warning，绝不拖垮生成主链路。
"""
import logging
import uuid
from datetime import datetime, timezone

from sqlalchemy.orm import Session

from app.models.orm import ContextAuditORM
from app.services import app_config

logger = logging.getLogger(__name__)

LEVELS = ("off", "meta", "full")
SCENES = ("chapter", "discussion", "plan", "character", "ingest")
MAX_BLOCK_CHARS = 8000
MAX_THINKING_CHARS = 20000
DEFAULT_KEEP = 200


def capture_level(db: Session) -> str:
    """当前采集档位（off / meta / full），非法值按 off 处理。"""
    raw = str(app_config.get(db, app_config.KEY_AUDIT_CAPTURE, "off") or "off").strip().lower()
    return raw if raw in LEVELS else "off"


def keep_limit(db: Session) -> int:
    try:
        n = int(app_config.get(db, app_config.KEY_AUDIT_KEEP, DEFAULT_KEEP) or DEFAULT_KEEP)
    except (TypeError, ValueError):
        n = DEFAULT_KEEP
    return max(1, n)


def _sanitize_block(b: dict, level: str) -> dict:
    """单个块归一化。meta 档丢弃 content；full 档保留正文并限制单块长度。"""
    content = b.get("content")
    text = content if isinstance(content, str) else ""
    chars = b.get("chars")
    if not isinstance(chars, int):
        chars = len(text)
    out = {
        "key": str(b.get("key") or ""),
        "title": str(b.get("title") or ""),
        "priority": int(b.get("priority") or 0),
        "chars": chars,
        "included": bool(b.get("included", True)),
        "truncated": bool(b.get("truncated", False)),
        "reason": str(b.get("reason") or ""),
    }
    if level == "full":
        if len(text) > MAX_BLOCK_CHARS:
            out["content"] = text[:MAX_BLOCK_CHARS]
            out["content_cut"] = True
        else:
            out["content"] = text
    return out


def _sanitize_runtime(rt: dict | None) -> dict | None:
    """运行时状态归一化：思考过程超长截断并标记（审计表只在调试采集开启时落库）。"""
    if not rt:
        return None
    out = dict(rt)
    think = out.get("thinking")
    if isinstance(think, str) and len(think) > MAX_THINKING_CHARS:
        out["thinking"] = think[:MAX_THINKING_CHARS]
        out["thinking_cut"] = True
    return out


def _cleanup(db: Session, project_id: str, keep: int) -> int:
    """只保留该项目最近 keep 条，返回删除条数。"""
    stale = (
        db.query(ContextAuditORM.id)
        .filter_by(project_id=project_id)
        .order_by(ContextAuditORM.created_at.desc(), ContextAuditORM.id.desc())
        .offset(keep)
        .all()
    )
    ids = [r[0] for r in stale]
    if ids:
        db.query(ContextAuditORM).filter(ContextAuditORM.id.in_(ids)).delete(
            synchronize_session=False)
    return len(ids)


def record(db: Session, *, project_id: str, blocks: list[dict], scene: str = "chapter",
           article_id: str | None = None, chapter_id: str | None = None,
           chapter_no: int | None = None, trace_id: str | None = None,
           batch_id: str | None = None, budget_level: str | None = None,
           total_chars: int | None = None, level: str | None = None,
           runtime: dict | None = None) -> str | None:
    """落一条上下文审计，返回审计 id；off 档或失败返回 None。

    `blocks` 每项至少含 key/title/priority/chars/included/truncated/reason/content。
    `runtime`：本次生成的运行时状态（模型/状态/耗时/首字延迟/思考过程/用量/错误）。
    `level` 不传时读配置 `debug.capture_prompts`。
    """
    lvl = (level or capture_level(db) or "off").strip().lower()
    if lvl == "off":
        return None
    if lvl not in LEVELS:
        lvl = "meta"
    try:
        clean = [_sanitize_block(b, lvl) for b in (blocks or []) if isinstance(b, dict)]
        if total_chars is None:
            total_chars = sum(b["chars"] for b in clean if b["included"])
        row = ContextAuditORM(
            id=uuid.uuid4().hex,
            project_id=project_id,
            article_id=article_id,
            chapter_id=chapter_id,
            chapter_no=chapter_no,
            trace_id=trace_id,
            scene=scene if scene in SCENES else "chapter",
            batch_id=batch_id,
            capture_level=lvl,
            budget_level=budget_level,
            total_chars=int(total_chars or 0),
            blocks=clean,
            runtime=_sanitize_runtime(runtime),
            created_at=datetime.now(timezone.utc).replace(tzinfo=None),
        )
        db.add(row)
        db.flush()
        _cleanup(db, project_id, keep_limit(db))
        db.commit()
        return row.id
    except Exception as e:  # noqa: BLE001 — 审计失败不能拖垮生成主链路
        logger.warning(f"[context_audit] 记录失败（已忽略）: {type(e).__name__}: {e}")
        try:
            db.rollback()
        except Exception:  # noqa: BLE001
            pass
        return None


def _to_summary(row: ContextAuditORM) -> dict:
    blocks = row.blocks or []
    rt = row.runtime or {}
    return {
        "id": row.id,
        "project_id": row.project_id,
        "article_id": row.article_id,
        "chapter_id": row.chapter_id,
        "chapter_no": row.chapter_no,
        "trace_id": row.trace_id,
        "scene": row.scene,
        "batch_id": row.batch_id,
        "capture_level": row.capture_level,
        "budget_level": row.budget_level,
        "total_chars": row.total_chars,
        "block_count": len(blocks),
        "included_count": sum(1 for b in blocks if b.get("included", True)),
        "dropped_count": sum(1 for b in blocks if not b.get("included", True)),
        # 运行时摘要（列表页展示用；完整 runtime 在详情接口里）
        "status": rt.get("status"),
        "model_name": rt.get("model_name"),
        "duration_ms": rt.get("duration_ms"),
        "ttft_ms": rt.get("ttft_ms"),
        "created_at": row.created_at.isoformat() if row.created_at else None,
    }


def list_audits(db: Session, project_id: str, *, scene: str | None = None,
                chapter_id: str | None = None, article_id: str | None = None,
                batch_id: str | None = None, limit: int = 50,
                offset: int = 0) -> dict:
    """按项目列审计记录（不含块正文，按时间倒序）。"""
    q = db.query(ContextAuditORM).filter_by(project_id=project_id)
    if scene:
        q = q.filter_by(scene=scene)
    if chapter_id:
        q = q.filter_by(chapter_id=chapter_id)
    if article_id:
        q = q.filter_by(article_id=article_id)
    if batch_id:
        q = q.filter_by(batch_id=batch_id)
    total = q.count()
    rows = (
        q.order_by(ContextAuditORM.created_at.desc(), ContextAuditORM.id.desc())
        .offset(max(0, offset))
        .limit(max(1, min(limit, 200)))
        .all()
    )
    return {"total": total, "items": [_to_summary(r) for r in rows]}


def get_audit(db: Session, audit_id: str) -> dict | None:
    """取单条审计详情（含完整块列表）。"""
    row = db.query(ContextAuditORM).filter_by(id=audit_id).first()
    if row is None:
        return None
    out = _to_summary(row)
    out["blocks"] = row.blocks or []
    out["runtime"] = row.runtime or None
    return out
