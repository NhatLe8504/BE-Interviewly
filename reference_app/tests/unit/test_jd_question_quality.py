from __future__ import annotations

import pytest
from app.application.jd_interview.question_generator import (
    ParallelQuestionGenerator,
    QualityGateValidator,
    QuestionAggregator,
)
from app.domain.jd_interview import (
    JDEvidence,
    JobAnalysis,
    JDSeniorityLevel,
    ScriptItem,
)


def test_quality_gate_fails_closed_on_empty_or_sparse_pools() -> None:
    analysis = JobAnalysis(
        job_title="Kế toán viên",
        seniority=JDSeniorityLevel.junior.value,
        responsibilities=["Ghi nhận sổ sách"],
        required_skills=["Excel"],
        industry="Kế toán - Tài chính",
    )

    # Missing technical questions
    sparse_pools = {
        "warmup": [
            ScriptItem(
                order_index=1,
                section_type="introduction",
                competency_name="Warmup",
                question_text="Hãy giới thiệu bản thân?",
                rationale="Mở đầu",
                difficulty=2,
                expected_signals=["Rõ ràng"],
                red_flags=["Lan man"],
                stage_key="warmup",
                subtype="introduction",
                jd_evidence_ids=["ev_1"],
            )
        ],
        "technical": [],  # 0 questions -> must fail gate!
        "closing": [],
    }

    passed, warnings, score = QualityGateValidator.validate_pools(sparse_pools, analysis)
    assert passed is False
    assert any("tối thiểu 3 câu" in w for w in warnings)
    assert score < 0.6


def test_quality_gate_passes_on_complete_evidence_pools() -> None:
    analysis = JobAnalysis(
        job_title="Chuyên viên Kế toán Tổng hợp",
        seniority=JDSeniorityLevel.mid.value,
        responsibilities=["Kiểm tra hóa đơn", "Báo cáo thuế", "Đối chiếu công nợ"],
        required_skills=["MISA", "Luật thuế", "Báo cáo tài chính"],
        industry="Kế toán - Tài chính",
        evidence=[
            JDEvidence(id="ev_1", quote="Kiểm tra hóa đơn hợp lệ", section="Trách nhiệm"),
            JDEvidence(id="ev_2", quote="Lập tờ khai thuế", section="Yêu cầu"),
        ],
    )

    valid_pools = {
        "warmup": [
            ScriptItem(
                order_index=1, section_type="introduction", competency_name="Kế toán",
                question_text="Bạn hãy giới thiệu về kinh nghiệm làm kế toán của mình?",
                rationale="Warmup", difficulty=2, expected_signals=["Nêu kinh nghiệm"],
                red_flags=["Sai lệch"], stage_key="warmup", subtype="introduction", jd_evidence_ids=["ev_1"],
            ),
        ],
        "technical": [
            ScriptItem(
                order_index=2, section_type="technical", competency_name="Thuế",
                question_text="Khi đối chiếu hóa đơn GTGT đầu vào, bạn kiểm tra những điểm rủi ro nào?",
                rationale="Thuế", difficulty=3, expected_signals=["Kiểm tra MST"],
                red_flags=["Bỏ sót"], stage_key="technical", subtype="domain_knowledge", jd_evidence_ids=["ev_1"],
            ),
            ScriptItem(
                order_index=3, section_type="technical", competency_name="Công nợ",
                question_text="Nếu phát hiện lệch số dư công nợ giữa sổ cái và biên bản đối chiếu, bạn xử lý thế nào?",
                rationale="Công nợ", difficulty=4, expected_signals=["Kiểm tra chứng từ gốc"],
                red_flags=["Bỏ qua"], stage_key="technical", subtype="scenario", jd_evidence_ids=["ev_2"],
            ),
            ScriptItem(
                order_index=4, section_type="technical", competency_name="Áp lực",
                question_text="Kể lại một kỳ quyết toán thuế gấp mà bạn đã hoàn thành đúng hạn?",
                rationale="STAR", difficulty=3, expected_signals=["Đạt kết quả"],
                red_flags=["Trễ hạn"], stage_key="technical", subtype="behavioral", jd_evidence_ids=["ev_2"],
            ),
            ScriptItem(
                order_index=5, section_type="technical", competency_name="Phần mềm MISA",
                question_text="Bạn sử dụng phân hệ nào trong MISA nhiều nhất và tối ưu thao tác ra sao?",
                rationale="MISA", difficulty=3, expected_signals=["Thành thạo"],
                red_flags=["Chưa từng dùng"], stage_key="technical", subtype="domain_knowledge", jd_evidence_ids=["ev_1"],
            ),
        ],
        "closing": [
            ScriptItem(
                order_index=6, section_type="closing", competency_name="Closing",
                question_text="Bạn có câu hỏi nào dành cho phòng kế toán của chúng tôi không?",
                rationale="Closing", difficulty=1, expected_signals=["Quan tâm công việc"],
                red_flags=["Không hỏi"], stage_key="closing", subtype="closing", jd_evidence_ids=["ev_1"],
            ),
        ],
    }

    passed, warnings, score = QualityGateValidator.validate_pools(valid_pools, analysis)
    assert passed is True
    assert score >= 0.8
    assert len(warnings) == 0


def test_neutral_fallback_questions_contain_no_code_for_accounting() -> None:
    generator = ParallelQuestionGenerator(api_key="")
    items = generator._build_curated_neutral_questions(
        stage_key="technical",
        role="Nhân viên Kế toán",
        seniority="junior",
        industry="Kế toán - Tài chính",
        responsibilities=["Kê khai thuế", "Kiểm tra hóa đơn"],
        required_skills=["Hóa đơn điện tử", "Excel"],
        evidence=[{"id": "ev_1", "quote": "Kiểm tra hóa đơn"}],
        count=3,
        start_index=1,
        difficulty=3,
    )

    assert len(items) == 3
    combined = " ".join(item.question_text.lower() for item in items)
    for forbidden in ["clean architecture", "sql", "redis", "database connection pool", "microservices", "strangler fig"]:
        assert forbidden not in combined, f"Found IT term '{forbidden}' in accounting fallback questions!"

    for item in items:
        assert item.stage_key == "technical"
        assert item.source == "reviewed_fallback"
        assert len(item.jd_evidence_ids) > 0


def test_bank_engineer_keeps_software_profession() -> None:
    from app.application.jd_interview.analyzer_service import JDAnalyzerService

    assert JDAnalyzerService._professional_domain(
        "Agentic Engineer (Python/Go Backend & AI Agents)",
        ["Microservice Architecture", "PostgreSQL"],
        "Tài chính - Ngân hàng",
    ) == "Phát triển phần mềm / AI"


def test_large_pool_uses_job_profession_and_unique_batch_questions(monkeypatch) -> None:
    import asyncio
    import uuid
    from app.application.jd_interview.analyzer_service import InterviewPlannerService

    analysis = JobAnalysis(
        job_title="Backend Engineer", seniority="mid", industry="Tài chính - Ngân hàng",
        professional_domain="Phát triển phần mềm / AI", responsibilities=["Thiết kế API"],
        required_skills=["Python", "Microservices"],
        evidence=[JDEvidence(id="ev_1", quote="Thiết kế API", section="Trách nhiệm")],
    )
    blueprint = InterviewPlannerService.build_blueprint(analysis, total_duration_minutes=45)
    generator = ParallelQuestionGenerator(api_key="test")
    domains = []

    async def fake_batch(**kwargs):
        domains.append(kwargs["industry"])
        return [
            ScriptItem(
                order_index=index + 1, section_type="technical", competency_name="API",
                question_text=f"Explain {kwargs['stage_key']} {uuid.uuid5(uuid.NAMESPACE_DNS, str((kwargs['stage_key'], kwargs['batch_index'], index))).hex[:24]}?",
                rationale="JD", difficulty=3, expected_signals=["Explain"], red_flags=[],
                stage_key=kwargs["stage_key"], jd_evidence_ids=["ev_1"],
                subtype="introduction" if kwargs["stage_key"] == "warmup" else "domain_knowledge",
            )
            for index in range(kwargs["question_count"])
        ]

    monkeypatch.setattr(generator, "_generate_stage_pool", fake_batch)
    pools = asyncio.run(generator.generate_stage_pools(blueprint, analysis))
    assert {stage: len(items) for stage, items in pools.items()} == {
        "warmup": 5, "technical": 15, "closing": 5,
    }
    assert set(domains) == {"Phát triển phần mềm / AI"}
    assert all(len({item.question_text for item in items}) == len(items) for items in pools.values())


def test_warmup_filter_rejects_devops_mlops_and_prompt_forbids_technical_signals() -> None:
    from app.application.jd_interview.prompts import build_stage_pool_question_prompt
    from app.application.jd_interview.question_generator import _is_warmup_clean

    prompt = build_stage_pool_question_prompt(
        role="Senior AI Engineer",
        seniority="fresher",
        industry="Phát triển phần mềm / AI",
        stage_key="warmup",
        subtypes=["introduction"],
        question_count=5,
        difficulty=1,
        responsibilities=["Triển khai gRPC"],
        required_skills=["CI/CD", "MLOps"],
        domain_knowledge=["Ngân hàng"],
        evidence=[{"id": "ev_1", "quote": "AI Engineer", "section": "Title"}],
        constraints=[],
        language="vi",
    )
    assert "CI/CD" in prompt and "MLOps" in prompt and "TUYỆT ĐỐI KHÔNG" in prompt

    leaked = ScriptItem(
        order_index=1,
        section_type="introduction",
        competency_name="Teamwork",
        question_text="Bạn phối hợp với team như thế nào khi tích hợp mô hình AI?",
        rationale="Teamwork",
        difficulty=2,
        expected_signals=["Mô tả quy trình DevOps/MLOps", "Sử dụng CI/CD"],
        red_flags=[],
        stage_key="warmup",
        subtype="behavioral",
        jd_evidence_ids=["ev_1"],
    )
    assert _is_warmup_clean(leaked) is False

    clean = ScriptItem(
        order_index=2,
        section_type="introduction",
        competency_name="Giới thiệu",
        question_text="Điều gì khiến bạn muốn ứng tuyển vị trí AI Engineer tại công ty?",
        rationale="Động lực",
        difficulty=1,
        expected_signals=["Nêu rõ lý do quan tâm tới vị trí"],
        red_flags=[],
        stage_key="warmup",
        subtype="introduction",
        jd_evidence_ids=["ev_1"],
    )
    assert _is_warmup_clean(clean) is True
