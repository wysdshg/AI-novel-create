"""feat/genre-system：统一题材词表 / 自动识别 / 设定模板与 SKILL 联动 / 条目库映射。"""
import json

from app.models.orm import CustomSkillORM, SettingTemplateORM
from app.services import (
    custom_skill_crud, genre as genre_svc, global_ref_crud as gr,
    project_crud, setting_template_crud, skill_dispatch,
)
from app.schemas.custom_skill import CustomSkillCreate


def _tpl(tid, name, genre):
    return SettingTemplateORM(id=tid, name=name, genre=genre,
                              summary=f"{name}说明", content="正文")


def _skill(sid, name, genres=None, **kw):
    return CustomSkillORM(
        id=sid, name=name, prompt_body=kw.get("prompt_body", f"{name}正文"),
        trigger=kw.get("trigger", "chapter"), enabled=True,
        category=kw.get("category", "通用"), priority=kw.get("priority", 100),
        tags=[], genres=list(genres or []),
    )


# ---------------------------------------------------------------------------
# 规范词表与别名映射
# ---------------------------------------------------------------------------
class TestGenreNormalize:
    def test_canonical_and_aliases(self):
        assert genre_svc.normalize("玄幻") == "玄幻"
        assert genre_svc.normalize("架空历史") == "历史"
        assert genre_svc.normalize("修真") == "仙侠"
        assert genre_svc.normalize("古代权谋") == "历史"
        assert genre_svc.normalize("  ") is None
        assert genre_svc.normalize("不存在的题材") is None

    def test_pool_genre(self):
        assert genre_svc.pool_genre("玄幻") == "仙侠"
        assert genre_svc.pool_genre("武侠") == "仙侠"
        assert genre_svc.pool_genre("修真") == "仙侠"
        assert genre_svc.pool_genre("架空历史") == "历史"
        assert genre_svc.pool_genre("历史") == "历史"
        assert genre_svc.pool_genre("高武") == "高武"
        assert genre_svc.pool_genre("都市") == "通用"
        assert genre_svc.pool_genre(None) == "通用"

    def test_global_ref_pool_uses_alias(self, test_db):
        """架空历史 → 历史池（不再落到通用池）。"""
        gr.add_item(test_db, name="火铳", category="武器", brief="历史火器", genre="历史")
        gr.add_item(test_db, name="飞剑", category="武器", brief="仙侠飞剑", genre="仙侠")
        test_db.commit()
        blk = gr.build_injection_block(test_db, genre="架空历史")
        assert "火铳" in blk and "飞剑" not in blk

    def test_setting_template_matching(self):
        assert genre_svc.setting_template_matches("架空历史", "历史")
        assert genre_svc.setting_template_matches("玄幻", "仙侠")   # 同修真家族
        assert genre_svc.setting_template_matches("通用", "都市")
        assert not genre_svc.setting_template_matches("玄幻", "都市")
        assert not genre_svc.setting_template_matches("玄幻", None)


# ---------------------------------------------------------------------------
# 设定模板联动 + 建项目自动绑定
# ---------------------------------------------------------------------------
class TestProjectGenreBinding:
    def _seed(self, test_db):
        test_db.add_all([
            _tpl("t_xh", "玄幻小说设定", "玄幻"),
            _tpl("t_ls", "架空历史设定", "架空历史"),
            _tpl("t_ty", "通用设定", "通用"),
        ])
        test_db.commit()

    def test_list_for_genre_family(self, test_db):
        self._seed(test_db)
        ids = [t["id"] for t in setting_template_crud.list_for_genre(test_db, "历史")]
        assert "t_ls" in ids and "t_ty" in ids and "t_xh" not in ids
        ids2 = [t["id"] for t in setting_template_crud.list_for_genre(test_db, "仙侠")]
        assert "t_xh" in ids2 and "t_ty" in ids2

    def test_create_project_auto_binds_setting_template(self, test_db):
        self._seed(test_db)
        p = project_crud.create_project(test_db, {"name": "权谋书", "genre": "架空历史"})
        assert p["genre"] == "历史", "旧别名写入前要归一为规范题材"
        assert set(p["setting_ids"]) == {"t_ls", "t_ty"}, "选题材自动绑定同族模板 + 通用模板"

    def test_create_project_explicit_settings_kept(self, test_db):
        self._seed(test_db)
        p = project_crud.create_project(test_db, {
            "name": "自定义", "genre": "玄幻", "setting_ids": ["t_ls"]})
        assert p["setting_ids"] == ["t_ls"]

    def test_create_project_unknown_genre_no_bind(self, test_db):
        self._seed(test_db)
        p = project_crud.create_project(test_db, {"name": "未知", "genre": "g"})
        assert p["setting_ids"] is None, "未知题材不自动绑定（保持旧全量语义）"

    def test_update_project_genre_rebinds(self, test_db):
        self._seed(test_db)
        p = project_crud.create_project(test_db, {"name": "书", "genre": "玄幻"})
        assert "t_xh" in p["setting_ids"]
        p2 = project_crud.update_project(test_db, p["id"], {"genre": "历史"})
        assert p2["genre"] == "历史"
        assert "t_ls" in p2["setting_ids"] and "t_xh" not in p2["setting_ids"]


# ---------------------------------------------------------------------------
# 自动识别题材（LLM 优先 + 规则兜底）
# ---------------------------------------------------------------------------
class TestDetectGenre:
    def _seed(self, test_db):
        test_db.add_all([
            _tpl("t_xh", "玄幻小说设定", "玄幻"),
            _tpl("t_ls", "架空历史设定", "架空历史"),
        ])
        test_db.commit()

    def test_llm_result_used(self, test_db, monkeypatch):
        self._seed(test_db)
        import app.services.plot_import as pi
        monkeypatch.setattr(pi, "ms_key", lambda db: "ms-key")

        def fake_post(key, prompt, **kw):
            assert "可选题材" in prompt and "t_ls" in prompt
            return json.dumps({"genre": "架空历史", "setting_template_ids": ["t_ls"],
                               "reason": "盐政权谋"}, ensure_ascii=False)

        monkeypatch.setattr(pi, "_ms_post", fake_post)
        r = project_crud.detect_genre(test_db, name="权谋书", summary="宋代盐政")
        assert r["source"] == "llm"
        assert r["genre"] == "历史"
        assert r["setting_template_ids"] == ["t_ls"]
        assert r["reason"] == "盐政权谋"

    def test_invalid_template_id_filtered_and_fallback(self, test_db, monkeypatch):
        self._seed(test_db)
        import app.services.plot_import as pi
        monkeypatch.setattr(pi, "ms_key", lambda db: "ms-key")
        monkeypatch.setattr(pi, "_ms_post", lambda key, prompt, **kw: json.dumps(
            {"genre": "历史", "setting_template_ids": ["不存在的id"], "reason": "x"},
            ensure_ascii=False))
        r = project_crud.detect_genre(test_db, name="权谋书", summary="盐政")
        assert r["genre"] == "历史"
        assert r["setting_template_ids"] == ["t_ls"], "无效 id 被过滤后按题材兜底匹配"

    def test_llm_failure_falls_back_to_rules(self, test_db, monkeypatch):
        self._seed(test_db)
        import app.services.plot_import as pi
        monkeypatch.setattr(pi, "ms_key", lambda db: "ms-key")

        def boom(key, prompt, **kw):
            raise RuntimeError("网关挂了")

        monkeypatch.setattr(pi, "_ms_post", boom)
        r = project_crud.detect_genre(
            test_db, name="盐政风云", summary="主角卷入朝堂权谋与盐政改革")
        assert r["source"] == "rule"
        assert r["genre"] == "历史"
        assert "t_ls" in r["setting_template_ids"]

    def test_rule_history_beats_polluted_xianxia_words(self, test_db, monkeypatch):
        """历史关键词足够多时，不应被旧玄幻模板残留的「筑基」误判成仙侠。"""
        self._seed(test_db)
        import app.services.plot_import as pi
        monkeypatch.setattr(pi, "ms_key", lambda db: None)
        r = project_crud.detect_genre(
            test_db, name="王从天降",
            summary="众人押解残部至州府，查封季家，揭露私运官盐案，最终在州府公堂击败对手。"
                    "旧稿残留筑基期设定。")
        assert r["genre"] == "历史"

    def test_detect_project_uses_first_chapter(self, test_db, monkeypatch):
        from app.models.orm import ChapterORM, ProjectORM
        self._seed(test_db)
        p = project_crud.create_project(test_db, {"name": "书", "genre": "玄幻"})
        test_db.add(ChapterORM(id="c1", project_id=p["id"], chapter_no=1, title="第一章",
                               content="朝堂之上，皇帝与太子争论盐政。"))
        test_db.commit()
        import app.services.plot_import as pi
        monkeypatch.setattr(pi, "ms_key", lambda db: "ms-key")
        monkeypatch.setattr(pi, "_ms_post", lambda *a, **k: (_ for _ in ()).throw(
            RuntimeError("no llm")))
        r = project_crud.detect_project_genre(test_db, p["id"])
        assert r["project_id"] == p["id"]
        assert r["current_genre"] == "玄幻"
        assert r["genre"] == "历史"


# ---------------------------------------------------------------------------
# SKILL 适用题材字段 + 调度门控
# ---------------------------------------------------------------------------
class TestSkillGenreGate:
    def test_skill_allowed(self):
        assert genre_svc.skill_allowed([], "历史")
        assert genre_svc.skill_allowed(None, None)
        assert genre_svc.skill_allowed(["玄幻"], "玄幻")
        assert genre_svc.skill_allowed(["玄幻"], "仙侠"), "同修真家族可命中"
        assert not genre_svc.skill_allowed(["玄幻"], "历史")
        assert not genre_svc.skill_allowed(["玄幻"], None), "未设题材不注入题材专属 SKILL"

    def test_dispatch_filters_by_genre(self, test_db):
        test_db.add_all([
            _skill("s_gen", "通用技能"),
            _skill("s_xz", "修真世界观写作纪律", genres=["玄幻", "仙侠"]),
        ])
        test_db.commit()
        active_hist = [s.id for s in skill_dispatch.collect(test_db, "chapter", genre="历史")["active"]]
        assert "s_gen" in active_hist and "s_xz" not in active_hist
        active_xz = [s.id for s in skill_dispatch.collect(test_db, "chapter", genre="玄幻")["active"]]
        assert "s_xz" in active_xz
        active_none = [s.id for s in skill_dispatch.collect(test_db, "chapter")["active"]]
        assert "s_xz" not in active_none and "s_gen" in active_none

        blk = skill_dispatch.build_block(test_db, "chapter", genre="历史")
        assert "通用技能" in blk and "修真世界观写作纪律" not in blk
        ex = skill_dispatch.explain(test_db, "chapter", genre="历史")
        assert ex["genre"] == "历史"

    def test_crud_persists_genres(self, test_db):
        s = custom_skill_crud.create_custom_skill(test_db, CustomSkillCreate(
            name="修真纪律", prompt_body="内容", genres=["玄幻", "仙侠"]))
        assert s.genres == ["玄幻", "仙侠"]
        got = custom_skill_crud.get_custom_skill(test_db, s.id)
        assert got.genres == ["玄幻", "仙侠"]


# ---------------------------------------------------------------------------
# 作品设定选择接口：setting_ids 同时接受设定库 id 与设定模板 id
# ---------------------------------------------------------------------------
class TestProjectSettingsEndpoint:
    def test_accepts_setting_template_ids(self, test_db):
        import pytest
        from fastapi import HTTPException
        from app.routers import projects as projects_router
        test_db.add(_tpl("t_ls", "架空历史设定", "架空历史"))
        p = project_crud.create_project(test_db, {"name": "书", "genre": "历史"})
        res = projects_router.update_project_settings(
            p["id"], {"setting_ids": ["t_ls"]}, db=test_db)
        assert res["data"]["setting_ids"] == ["t_ls"]
        with pytest.raises(HTTPException) as ei:
            projects_router.update_project_settings(
                p["id"], {"setting_ids": ["不存在"]}, db=test_db)
        assert ei.value.status_code == 400
