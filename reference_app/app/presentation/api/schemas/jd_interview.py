from __future__ import annotations

from typing import Any
from pydantic import BaseModel, Field


class JDTextSubmissionIn(BaseModel):
    text: str = Field(..., min_length=30, description="Nội dung Job Description")
    duration_minutes: int = Field(default=45, ge=15, le=90, description="Thời lượng phỏng vấn mục tiêu (phút)")
    difficulty: int | None = Field(default=None, ge=1, le=5, description="Độ khó mong muốn (1-5)")
    language: str = Field(default="vi", description="Ngôn ngữ phỏng vấn (vi hoặc en)")
    is_public: bool = Field(default=False, description="Chia sẻ công khai với cộng đồng")


class JDUrlSubmissionIn(BaseModel):
    url: str = Field(..., description="Đường link công khai của tin tuyển dụng")
    duration_minutes: int = Field(default=45, ge=15, le=90, description="Thời lượng phỏng vấn mục tiêu (phút)")
    difficulty: int | None = Field(default=None, ge=1, le=5, description="Độ khó mong muốn (1-5)")
    language: str = Field(default="vi", description="Ngôn ngữ phỏng vấn (vi hoặc en)")
    is_public: bool = Field(default=False, description="Chia sẻ công khai với cộng đồng")


class JDJobStatusOut(BaseModel):
    job_id: str
    status: str
    stage: str
    progress_pct: int
    created_at: str | None = None
    completed_questions: int = 0
    total_questions: int = 25
    partial_questions: list[dict[str, Any]] = Field(default_factory=list)
    result: dict[str, Any] | None = None
    error: str | None = None
    warnings: list[str] = Field(default_factory=list)
    can_edit: bool = False


class JDJobSummaryOut(BaseModel):
    job_id: str
    status: str
    stage: str
    progress_pct: int
    source_type: str
    role: str
    seniority: str
    company_name: str
    focus_areas: list[str] = Field(default_factory=list)
    total_questions: int = 0
    estimated_minutes: int = 45
    session_id: int | None = None
    created_at: str | None = None
    is_public: bool = False
    error: str | None = None
    origin_job_id: str | None = None
    company_logo_url: str | None = None
    company_banner_url: str | None = None
    skills: list[str] = Field(default_factory=list)
    is_custom_jd: bool = False
    schema_version: int = 1


class JDStartSessionIn(BaseModel):
    mode: str = Field(default="text", description="text hoặc voice")
    barge_in_enabled: bool = Field(default=False)
    variant_id: str | None = Field(default=None, description="Mã biến thể bộ đề muốn sử dụng")
    selected_stages: list[str] | None = Field(default=None, description="Danh sách các chặng đã chọn (warmup, technical, closing)")
    stage_configs: list[dict[str, Any]] | None = None
    duration_minutes: int | None = Field(default=None, ge=15, le=90)
    planned_question_ids: list[str] | None = Field(default=None, description="Danh sách câu hỏi dự kiến hỏi trong phiên")


class JDReviewContextIn(BaseModel):
    role_title: str | None = Field(default=None, description="Tên chức danh công việc sau khi xem xét")
    seniority: str | None = Field(default=None, description="Cấp độ kinh nghiệm (intern, fresher, junior, mid, senior, lead)")
    professional_domain: str | None = Field(default=None, description="Chuyên môn của vị trí phỏng vấn")
    industry: str | None = Field(default=None, description="Ngành nghề / lĩnh vực (vd: Kế toán - Tài chính, Phát triển phần mềm...)")
    company: str | None = Field(default=None, description="Tên công ty")
    responsibilities: list[str] | None = Field(default=None, description="Danh sách trách nhiệm chính")
    required_skills: list[str] | None = Field(default=None, description="Danh sách kỹ năng chính")


class JDSelectVariantIn(BaseModel):
    variant_id: str = Field(..., description="ID của biến thể bộ đề muốn chọn làm mặc định")
