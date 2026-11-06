from __future__ import annotations

import pytest
from app.application.jd_interview.analyzer_service import InterviewPlannerService
from app.domain.jd_interview import JobAnalysis, JDSeniorityLevel


def test_blueprint_neutral_accounting_role() -> None:
    analysis = JobAnalysis(
        job_title="Chuyên viên Kế toán Thuế",
        seniority=JDSeniorityLevel.mid.value,
        responsibilities=["Quyết toán thuế", "Lập báo cáo tài chính"],
        required_skills=["Thuế TNDN", "Excel", "MISA"],
        industry="Kế toán - Tài chính",
    )

    blueprint = InterviewPlannerService.build_blueprint(analysis, total_duration_minutes=45)

    assert blueprint.target_role == "Chuyên viên Kế toán Thuế"
    assert blueprint.seniority == "mid"
    assert blueprint.target_difficulty == 3
    assert len(blueprint.sections) == 3
    assert blueprint.sections[0].section_type == "introduction"
    assert blueprint.sections[1].section_type == "technical"
    assert blueprint.sections[2].section_type == "closing"

    # Total questions across 3 sections should be 9 for 45 mins (2 + 6 + 1)
    total_q = sum(s.question_count for s in blueprint.sections)
    assert total_q == 9

    # Competencies should reflect accounting, not software architecture
    comp_str = " ".join(blueprint.competencies).lower()
    assert "kế toán" in comp_str or "thuế" in comp_str
    assert "clean architecture" not in comp_str


def test_blueprint_duration_adaptation() -> None:
    analysis = JobAnalysis(
        job_title="Chuyên viên Marketing",
        seniority=JDSeniorityLevel.junior.value,
        responsibilities=["Chạy ads", "Viết content"],
        required_skills=["Facebook Ads", "SEO"],
        industry="Marketing - Truyền thông",
    )

    # 30-minute interview
    bp_30 = InterviewPlannerService.build_blueprint(analysis, total_duration_minutes=30)
    assert sum(s.question_count for s in bp_30.sections) == 6  # 1 + 4 + 1

    # 60-minute interview
    bp_60 = InterviewPlannerService.build_blueprint(analysis, total_duration_minutes=60)
    assert sum(s.question_count for s in bp_60.sections) == 12  # 2 + 8 + 2
