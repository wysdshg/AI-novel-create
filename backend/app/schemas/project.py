"""作品（项目）实体（对应 API接口规范.md §1）。"""
from pydantic import BaseModel, Field
from typing import Optional, List
from datetime import datetime


class ProjectBase(BaseModel):
    name: str = Field(..., max_length=120, description="作品名称")
    genre: Optional[str] = Field(None, description="类型：玄幻/都市/悬疑…")
    summary: Optional[str] = Field(None, description="简介")
    status: str = Field("draft", description="draft|writing|paused|finished")


class ProjectCreate(ProjectBase):
    db_backend: str = Field("sqlite", description="sqlite|mysql")
    setting_ids: Optional[List[str]] = Field(None, description="选中的全局设定库 ID 列表")


class ProjectUpdate(BaseModel):
    name: Optional[str] = None
    genre: Optional[str] = None
    summary: Optional[str] = None
    status: Optional[str] = None
    setting_ids: Optional[List[str]] = None


class GenreDetectRequest(BaseModel):
    """新建小说时的题材识别请求（无需先建项目）。"""
    name: str = Field("", max_length=120)
    summary: str = Field("", max_length=2000)
    text: str = Field("", max_length=5000, description="可选的正文片段（如第一章开头）")


class Project(ProjectBase):
    id: str
    db_backend: str = "sqlite"
    created_at: datetime
    updated_at: datetime
    chapter_count: int = 0
    setting_ids: Optional[List[str]] = None
