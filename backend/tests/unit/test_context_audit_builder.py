"""上下文审计第 2 步：builder 块结构补全。

覆盖：budget.debug 带 title / audit_blocks 三态（system·保留·丢弃·截断）/
build_chapter_messages 与 build_discussion_system 返回 audit_blocks /
audit_blocks 可直接交给 context_audit.record 落库。
"""
from app.core.context import builder
from app.core.context.budget import Block, plan_budget, P_WORLD, P_REFERENCE
from app.models.orm import ProjectORM
from app.services import app_config, context_audit as ca


def _plan():
    blocks = [
        Block(key="world", title="【世界观】", content="世" * 6000, priority=P_WORLD, order=10),
        Block(key="foreshadows", title="【伏笔】", content="伏" * 3000, priority=450, order=20),
        Block(key="references", title="【参考资料】", content="参" * 5000,
              priority=P_REFERENCE, order=70, min_chars=500),
    ]
    return plan_budget(blocks, "tight")


def test_debug_carries_title_for_kept_dropped_truncated():
    d = _plan().debug()
    assert all("title" in k for k in d["kept"])
    assert d["dropped"] and d["dropped"][0]["title"] == "【伏笔】"
    assert d["truncated"] and d["truncated"][0]["title"] == "【参考资料】"


def test_audit_blocks_flags_and_content():
    plan = _plan()
    sys_block = Block(key="system_base", title="系统提示词·底线", content="底线内容",
                      priority=1000, order=0, required=True)
    out = plan.audit_blocks(system_blocks=[sys_block])
    by_key = {b["key"]: b for b in out}
    # system 块排最前且恒 included
    assert out[0]["key"] == "system_base" and out[0]["included"] is True
    # 保留块：content 是裁剪后的正文
    assert by_key["world"]["included"] is True and by_key["world"]["truncated"] is False
    assert len(by_key["world"]["content"]) == 6000
    # 截断块：included=True + truncated=True
    assert by_key["references"]["included"] is True and by_key["references"]["truncated"] is True
    # 丢弃块：included=False + 原始 content + 原因
    assert by_key["foreshadows"]["included"] is False
    assert by_key["foreshadows"]["content"] == "伏" * 3000
    assert by_key["foreshadows"]["reason"]


def test_chapter_builder_returns_audit_blocks(test_db):
    test_db.add(ProjectORM(id="p1", name="测试书", summary="全书梗概"))
    test_db.commit()
    _, meta = builder.build_chapter_messages(test_db, "p1", chapter_no=1, prompt_hint="主角初入宗门")
    ab = meta["audit_blocks"]
    keys = [b["key"] for b in ab]
    assert "system_base" in keys and "task" in keys and "world" in keys
    assert all("title" in b and "included" in b for b in ab)
    assert ab[0]["key"] == "system_base" and ab[0]["included"] is True
    assert ab[0]["content"].startswith("你是一名中文网络小说的职业代笔")
    task = next(b for b in ab if b["key"] == "task")
    assert task["included"] is True and task["truncated"] is False
    assert all("title" in k for k in meta["budget"]["kept"])


def test_discussion_builder_returns_audit_blocks(test_db):
    test_db.add(ProjectORM(id="p1", name="测试书"))
    test_db.commit()
    _, meta = builder.build_discussion_system(test_db, "p1", query_text="接下来怎么写？")
    keys = [b["key"] for b in meta["audit_blocks"]]
    assert keys[0] == "system_base"
    assert "advice" in keys


def test_audit_blocks_record_directly(test_db):
    test_db.add(ProjectORM(id="p1", name="测试书"))
    test_db.commit()
    _, meta = builder.build_chapter_messages(test_db, "p1", chapter_no=1)
    app_config.set_value(test_db, app_config.KEY_AUDIT_CAPTURE, "meta")
    aid = ca.record(test_db, project_id="p1", blocks=meta["audit_blocks"],
                    chapter_no=1, trace_id="t1", budget_level=meta["budget"]["level"])
    detail = ca.get_audit(test_db, aid)
    assert detail["block_count"] == len(meta["audit_blocks"])
    assert all("content" not in b for b in detail["blocks"])
