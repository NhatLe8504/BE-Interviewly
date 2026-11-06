from __future__ import annotations

from typing import Any
from pydantic import BaseModel, Field, field_validator


class JDEvidenceItemSchema(BaseModel):
    id: str = Field(..., description="ID định danh bằng chứng (vd: ev_1)")
    quote: str = Field(..., description="Đoạn trích dẫn ngắn từ JD làm bằng chứng")
    section: str = Field(default="", description="Phần/mục chứa bằng chứng trong JD")


class JobAnalysisExtractionSchema(BaseModel):
    job_title: str = Field(..., description="Tên chức danh công việc chính xác")
    company_name: str | None = Field(default=None, description="Tên công ty tuyển dụng nếu có")
    seniority: str = Field(
        default="unknown",
        description="Cấp độ kinh nghiệm: intern, fresher, junior, mid, senior, lead, staff, principal, unknown",
    )
    industry: str = Field(default="Chung", description="Lĩnh vực / ngành nghề (vd: Kế toán - Tài chính, Phát triển phần mềm, Marketing...)")
    professional_domain: str = Field(default="", description="Chuyên môn của vị trí, độc lập với lĩnh vực của công ty")
    domain_confidence: float = Field(default=0.9, ge=0.0, le=1.0, description="Độ tin cậy nhận diện ngành nghề")
    employment_type: str | None = Field(default=None, description="Toàn thời gian, bán thời gian, remote...")
    location: str | None = Field(default=None, description="Địa điểm làm việc")
    responsibilities: list[str] = Field(default_factory=list, description="Danh sách trách nhiệm chính")
    required_skills: list[str] = Field(default_factory=list, description="Kỹ năng bắt buộc")
    preferred_skills: list[str] = Field(default_factory=list, description="Kỹ năng ưu tiên / điểm cộng")
    technologies: list[str] = Field(default_factory=list, description="Công nghệ, ngôn ngữ, công cụ, framework nếu có")
    domain_knowledge: list[str] = Field(default_factory=list, description="Kiến thức ngành, nghiệp vụ")
    constraints: list[str] = Field(default_factory=list, description="Các ràng buộc/yêu cầu đặc biệt trong JD")
    soft_skills: list[str] = Field(default_factory=list, description="Kỹ năng mềm, giao tiếp, làm việc nhóm")
    technical_signals: list[str] = Field(default_factory=list, description="Dấu hiệu cho thấy ứng viên thành thạo chuyên môn")
    behavioral_signals: list[str] = Field(default_factory=list, description="Dấu hiệu về thái độ và văn hóa phù hợp")
    evidence: list[JDEvidenceItemSchema] = Field(default_factory=list, description="Danh sách bằng chứng trích dẫn trực tiếp từ JD")
    analysis_status: str = Field(default="ready", description="ready | needs_review | failed")
    warnings: list[str] = Field(default_factory=list, description="Cảnh báo phát hiện trong quá trình phân tích")
    confidence_score: float = Field(default=1.0, ge=0.0, le=1.0, description="Độ tin cậy của việc trích xuất")

    @field_validator("seniority")
    @classmethod
    def validate_seniority(cls, val: str) -> str:
        if not val:
            return "unknown"
        cleaned = val.strip().lower()
        valid = {"intern", "fresher", "junior", "mid", "senior", "lead", "staff", "principal", "unknown"}
        if cleaned in valid:
            return cleaned
        if "lead" in cleaned or "trưởng" in cleaned or "quản lý" in cleaned or "manager" in cleaned:
            return "lead"
        if "senior" in cleaned or "chính" in cleaned or "cao cấp" in cleaned:
            return "senior"
        if "mid" in cleaned or "chuyên viên" in cleaned:
            return "mid"
        if "fresher" in cleaned:
            return "fresher"
        if "intern" in cleaned or "thực tập" in cleaned:
            return "intern"
        if "junior" in cleaned:
            return "junior"
        return "unknown"


class CompetencyQuestionSchema(BaseModel):
    competency_name: str = Field(..., description="Tên năng lực đánh giá")
    question_text: str = Field(..., description="Nội dung câu hỏi phỏng vấn")
    rationale: str = Field(..., description="Mục đích và lý do hỏi câu này từ JD")
    difficulty: int = Field(default=3, ge=1, le=5, description="Độ khó từ 1 đến 5")
    expected_signals: list[str] = Field(default_factory=list, description="Những tín hiệu mong đợi trong câu trả lời")
    red_flags: list[str] = Field(default_factory=list, description="Những cảnh báo hoặc lỗi sai nghiêm trọng")
    sample_good_answer: str | None = Field(default=None, description="Câu trả lời mẫu theo loại câu hỏi")
    follow_up_probes: list[str] = Field(default_factory=list, description="2-3 câu hỏi phụ đào sâu tình huống")
    stage_key: str = Field(default="technical", description="warmup | technical | closing")
    subtype: str = Field(default="domain_knowledge", description="introduction | domain_knowledge | scenario | behavioral | closing")
    jd_evidence_ids: list[str] = Field(default_factory=list, description="ID các đoạn bằng chứng JD liên quan")
    source: str = Field(default="generated", description="generated | reviewed_fallback")


class CompetencyBatchOutputSchema(BaseModel):
    competency_name: str
    questions: list[CompetencyQuestionSchema] = Field(default_factory=list)


class JDStagePoolOutputSchema(BaseModel):
    stage_key: str = Field(..., description="warmup | technical | closing")
    questions: list[CompetencyQuestionSchema] = Field(default_factory=list)


class JDContextUpdateIn(BaseModel):
    role_title: str | None = Field(default=None, description="Tên chức danh công việc sau khi người dùng xác nhận/sửa")
    seniority: str | None = Field(default=None, description="Cấp độ kinh nghiệm")
    industry: str | None = Field(default=None, description="Lĩnh vực / ngành nghề")
    company: str | None = Field(default=None, description="Tên công ty tuyển dụng")
    responsibilities: list[str] | None = Field(default=None, description="Danh sách trách nhiệm chính")
    required_skills: list[str] | None = Field(default=None, description="Kỹ năng bắt buộc")
