from __future__ import annotations

import pytest
from app.application.jd_interview.analyzer_service import JDAnalyzerService
from app.domain.jd_interview import NormalizedJD, JDSourceType, JDSeniorityLevel


def test_jd_accounting_vietnamese_no_it_fallback() -> None:
    accounting_jd_text = """
    Công ty TNHH Thương Mại Toàn Cầu
    Tuyển dụng: Chuyên viên Kế toán Tổng hợp
    Mô tả công việc:
    - Kiểm tra tính hợp lệ của hóa đơn, chứng từ kế toán.
    - Theo dõi, đối chiếu công nợ phải thu và phải trả khách hàng.
    - Lập báo cáo thuế GTGT, thuế TNDN, TNCN theo quý và năm.
    - Lên báo cáo tài chính và sổ sách kế toán theo chuẩn mực Việt Nam.
    Yêu cầu ứng viên:
    - Tốt nghiệp đại học chuyên ngành Kế toán, Kiểm toán hoặc Tài chính.
    - Thành thạo phần mềm kế toán MISA và Excel văn phòng.
    - Nắm vững các thông tư, quy định hiện hành về thuế.
    """
    normalized = NormalizedJD(
        source_type=JDSourceType.text.value,
        raw_content=accounting_jd_text,
        cleaned_text=accounting_jd_text,
        checksum=NormalizedJD.calculate_checksum(accounting_jd_text),
        language="vi",
    )

    analyzer = JDAnalyzerService(api_key="")
    # With no API key, it uses the fallback heuristic analysis
    analysis = analyzer._fallback_heuristic_analysis(normalized)

    # 1. Title and industry
    assert "kế toán" in analysis.job_title.lower()
    assert analysis.industry == "Kế toán - Tài chính"

    # 2. Seniority: JD does not explicitly specify junior/senior/lead -> unknown
    assert analysis.seniority in (JDSeniorityLevel.unknown.value, JDSeniorityLevel.mid.value)

    # 3. ABSOLUTELY NO IT concepts
    all_content = " ".join(
        analysis.responsibilities + analysis.required_skills + analysis.technologies + analysis.domain_knowledge
    ).lower()
    for forbidden in ["clean architecture", "sql", "redis", "docker", "software engineer", "database connection pool", "microservices"]:
        assert forbidden not in all_content, f"Found IT term '{forbidden}' in accounting JD analysis!"

    # 4. Evidence generated
    assert len(analysis.evidence) > 0
    for ev in analysis.evidence:
        assert ev.id and ev.quote


def test_jd_without_seniority_marks_unknown_and_needs_review() -> None:
    jd_text = """
    Vị trí: Nhân viên Hành chính Nhân sự
    Trách nhiệm:
    - Quản lý hồ sơ nhân viên và theo dõi chấm công hàng tháng.
    - Hỗ trợ công tác tuyển dụng và tiếp nhận nhân sự mới.
    - Soạn thảo các thông báo, quyết định hành chính của công ty.
    Yêu cầu:
    - Kỹ năng giao tiếp tốt, cẩn thận và chu đáo.
    - Thành thạo tin học văn phòng Word, Excel.
    """
    normalized = NormalizedJD(
        source_type=JDSourceType.text.value,
        raw_content=jd_text,
        cleaned_text=jd_text,
        checksum=NormalizedJD.calculate_checksum(jd_text),
        language="vi",
    )

    analyzer = JDAnalyzerService(api_key="")
    analysis = analyzer._fallback_heuristic_analysis(normalized)

    assert analysis.seniority == JDSeniorityLevel.unknown.value
    assert analysis.analysis_status == "needs_review"
    assert any("seniority" in w.lower() or "cấp độ" in w.lower() for w in analysis.warnings)


def test_jd_too_short_handled_fail_closed() -> None:
    short_text = "Tuyển nhân viên"
    normalized = NormalizedJD(
        source_type=JDSourceType.text.value,
        raw_content=short_text,
        cleaned_text=short_text,
        checksum=NormalizedJD.calculate_checksum(short_text),
        language="vi",
    )

    analyzer = JDAnalyzerService(api_key="")
    analysis = analyzer._fallback_heuristic_analysis(normalized)

    assert analysis.analysis_status == "needs_review"
    assert analysis.confidence_score <= 0.5


def test_jd_software_engineer_en() -> None:
    swe_text = """
    Company: TechCorp Vietnam
    Position: Senior Backend Engineer
    Responsibilities:
    - Design and maintain highly scalable microservices.
    - Optimize database queries and monitor system performance.
    Requirements:
    - 5+ years of experience with Python or Golang.
    - Deep understanding of distributed caching and message brokers.
    """
    normalized = NormalizedJD(
        source_type=JDSourceType.text.value,
        raw_content=swe_text,
        cleaned_text=swe_text,
        checksum=NormalizedJD.calculate_checksum(swe_text),
        language="en",
    )

    analyzer = JDAnalyzerService(api_key="")
    analysis = analyzer._fallback_heuristic_analysis(normalized)

    assert "backend" in analysis.job_title.lower() or "senior" in analysis.job_title.lower()
    assert analysis.seniority == JDSeniorityLevel.senior.value
    assert analysis.industry == "Phát triển phần mềm"
