from __future__ import annotations

import json
import logging
import re
from typing import Any
import httpx
from ...infrastructure.queue.groq_limiter import GroqRateLimited, cooldown, reconcile, reserve

from ...domain.errors import DomainValidationError
from ...domain.jd_interview import (
    BlueprintSection,
    InterviewBlueprint,
    JDEvidence,
    JobAnalysis,
    NormalizedJD,
    JDSectionType,
    JDSeniorityLevel,
)
from .prompts import (
    PROMPT_VERSIONS,
    build_jd_analysis_system_prompt,
    build_jd_analysis_user_prompt,
)
from .schemas import JobAnalysisExtractionSchema

logger = logging.getLogger(__name__)


def _extract_json_from_llm(raw_text: str) -> dict[str, Any]:
    if not raw_text:
        return {}
    clean = raw_text.strip()
    try:
        return json.loads(clean)
    except Exception:
        pass

    # Match ```json ... ```
    m = re.search(r"```(?:json)?\s*(\{[\s\S]*?\})\s*```", clean)
    if m:
        try:
            return json.loads(m.group(1))
        except Exception:
            pass

    # Match outermost curly braces
    first_brace = clean.find("{")
    last_brace = clean.rfind("}")
    if first_brace != -1 and last_brace > first_brace:
        try:
            return json.loads(clean[first_brace : last_brace + 1])
        except Exception:
            pass

    return {}


class JDAnalyzerService:
    def __init__(
        self,
        api_key: str = "",
        model: str = "qwen/qwen3.8-27b",
        base_url: str = "https://api.groq.com/openai/v1",
        fallback_api_key: str = "",
        fallback_model: str = "qwen/qwen3.8-27b",
        fallback_base_url: str = "https://api.groq.com/openai/v1",
    ) -> None:
        self.api_key = api_key
        self.model = model or "qwen/qwen3.8-27b"
        self.base_url = "https://api.groq.com/openai/v1" if api_key.startswith("gsk_") else base_url.rstrip("/")
        self.fallback_api_key = fallback_api_key
        self.fallback_model = fallback_model or "qwen/qwen3.8-27b"
        self.fallback_base_url = (
            "https://api.groq.com/openai/v1"
            if fallback_api_key.startswith("gsk_")
            else fallback_base_url.rstrip("/")
        )

    async def _call_llm_json(self, system_prompt: str, user_prompt: str) -> dict[str, Any]:
        candidates = [(self.api_key, self.model, self.base_url)]
        if self.fallback_api_key and self.fallback_api_key != self.api_key:
            candidates.append((self.fallback_api_key, self.fallback_model, self.fallback_base_url))
        candidates = [(k, m, u) for k, m, u in candidates if k]
        if not candidates:
            return {}

        last_exc: Exception | None = None
        for idx, (api_key, model, base_url) in enumerate(candidates):
            is_groq = "groq.com" in base_url
            is_deepseek = "deepseek.com" in base_url
            headers = {
                "Authorization": f"Bearer {api_key}",
                "Content-Type": "application/json",
            }
            payload: dict[str, Any] = {
                "model": model,
                "messages": [
                    {"role": "system", "content": system_prompt + " Respond with a valid JSON object."},
                    {"role": "user", "content": user_prompt},
                ],
                "temperature": 0.1,
                "max_tokens": 4096 if is_deepseek else 2048,
            }
            if is_deepseek:
                payload["thinking"] = {"type": "disabled"}
                payload["response_format"] = {"type": "json_object"}
            try:
                async with httpx.AsyncClient(timeout=35.0) as client:
                    if is_groq:
                        await reserve(model, system_prompt + user_prompt, payload["max_tokens"])
                    resp = await client.post(
                        f"{base_url}/chat/completions",
                        headers=headers,
                        json=payload,
                    )
                    if resp.status_code == 429 and is_groq:
                        raise await cooldown(model, resp.headers, resp.text)
                    resp.raise_for_status()
                    data = resp.json()
                    if is_groq:
                        await reconcile(model, system_prompt + user_prompt, payload["max_tokens"], data.get("usage") or {})
                    content = data["choices"][0]["message"]["content"]
                    return _extract_json_from_llm(content)
            except Exception as exc:
                last_exc = exc
                if idx + 1 < len(candidates):
                    logger.warning("JDAnalyzerService provider %s failed (%s); falling back to backup LLM", base_url, exc)
                    continue
                raise
        if last_exc is not None:
            raise last_exc
        return {}

    @staticmethod
    def _professional_domain(title: str, skills: list[str], proposed: str = "") -> str:
        role = title.lower()
        patterns = (
            (r"backend|frontend|full.?stack|software|developer|engineer|devops|agentic|lập trình|kỹ sư phần mềm", "Phát triển phần mềm / AI"),
            (r"kế toán|kiểm toán|accountant|auditor|thuế", "Kế toán - Kiểm toán"),
            (r"data analyst|phân tích dữ liệu|data scientist", "Dữ liệu"),
            (r"nhân sự|human resources|recruiter", "Nhân sự"),
            (r"marketing|content|truyền thông", "Marketing"),
        )
        for pattern, domain in patterns:
            if re.search(pattern, role):
                return domain
        skills_text = " ".join(skills).lower()
        if any(term in skills_text for term in ("python", "microservice", "backend", "frontend", "lập trình")):
            return "Phát triển phần mềm / AI"
        return proposed or "Chuyên môn theo JD"

    def _fallback_heuristic_analysis(self, normalized_jd: NormalizedJD) -> JobAnalysis:
        """
        Trích xuất heuristic trung tính khi LLM không khả dụng hoặc lỗi mạng.
        TUYỆT ĐỐI KHÔNG mặc định là Software Engineer, junior hay Clean Architecture/Redis/SQL.
        """
        text = normalized_jd.cleaned_text
        lower = text.lower()
        lines = [line.strip() for line in text.splitlines() if line.strip()]

        # 1. Job title extraction
        title = ""
        # Priority 1: check explicit position / job title markers
        for line in lines[:10]:
            m = re.match(r"^(vị trí tuyển dụng|vị trí|chức danh|job title|position|role|title):\s*(.+)$", line, flags=re.I)
            if m:
                cand = m.group(2).strip()
                if 3 <= len(cand) <= 100:
                    title = cand
                    break

        # Priority 2: scan candidate lines while skipping company headers and generic metadata
        if not title:
            skip_kws = [
                "mô tả", "yêu cầu", "quyền lợi", "chế độ", "công ty", "tập đoàn", "doanh nghiệp",
                "company", "employer", "organization", "about us", "who we are", "location", "địa điểm",
            ]
            for line in lines[:6]:
                if re.match(r"^(company|công ty|tập đoàn|employer|organization|location|địa điểm):\s*", line, flags=re.I):
                    continue
                clean_line = re.sub(r"^(tuyển dụng|hiring|we are hiring):\s*", "", line, flags=re.I).strip()
                if 3 <= len(clean_line) <= 80 and not any(kw in clean_line.lower() for kw in skip_kws):
                    title = clean_line
                    break

        # If title still empty, take first non-empty line up to 70 chars
        if not title and lines:
            title = lines[0][:70]

        # 2. Industry & Domain detection
        industry = "Chuyên môn tổng hợp"
        domain_confidence = 0.5

        if any(kw in lower for kw in ["kế toán", "kiểm toán", "thuế", "hóa đơn", "công nợ", "chứng từ", "sổ sách", "báo cáo tài chính", "accounting"]):
            industry = "Kế toán - Tài chính"
            domain_confidence = 0.85
        elif any(kw in lower for kw in ["lập trình", "phần mềm", "backend", "frontend", "devops", "software engineer", "developer", "qa engineer", "fullstack"]):
            industry = "Phát triển phần mềm"
            domain_confidence = 0.85
        elif any(kw in lower for kw in ["marketing", "seo", "content", "truyền thông", "quảng cáo", "digital marketing"]):
            industry = "Marketing - Truyền thông"
            domain_confidence = 0.8
        elif any(kw in lower for kw in ["nhân sự", "tuyển dụng", "c&b", "hr", "human resources"]):
            industry = "Nhân sự"
            domain_confidence = 0.8
        elif any(kw in lower for kw in ["bán hàng", "kinh doanh", "sales", "telesales", "account manager"]):
            industry = "Kinh doanh - Bán hàng"
            domain_confidence = 0.8
        elif any(kw in lower for kw in ["pháp chế", "luật sư", "pháp lý", "hợp đồng pháp lý"]):
            industry = "Pháp lý - Luật"
            domain_confidence = 0.8
        elif any(kw in lower for kw in ["y tế", "dược sĩ", "bác sĩ", "điều dưỡng", "y khoa"]):
            industry = "Y tế - Dược phẩm"
            domain_confidence = 0.8

        # 3. Seniority extraction - ONLY if clearly present, otherwise unknown!
        seniority = JDSeniorityLevel.unknown.value
        if any(kw in lower for kw in ["thực tập", "thực tập sinh", "intern", "internship"]):
            seniority = JDSeniorityLevel.intern.value
        elif "fresher" in lower:
            seniority = JDSeniorityLevel.fresher.value
        elif any(kw in lower for kw in ["trưởng nhóm", "lead", "team lead", "tech lead", "trưởng phòng", "manager", "head"]):
            seniority = JDSeniorityLevel.lead.value
        elif any(kw in lower for kw in ["senior", "kỹ sư chính", "chuyên gia chính", "chuyên viên chính", "cao cấp"]):
            seniority = JDSeniorityLevel.senior.value
        elif any(kw in lower for kw in ["chuyên viên", "mid", "mid-level"]):
            seniority = JDSeniorityLevel.mid.value
        elif "junior" in lower:
            seniority = JDSeniorityLevel.junior.value

        # 4. Extract bullet items from text for responsibilities & skills
        extracted_bullets: list[str] = []
        for line in lines:
            m = re.match(r"^[\-\*\+•\d\.\)]\s*(.+)$", line)
            if m:
                bullet = m.group(1).strip()
                if 10 <= len(bullet) <= 200:
                    extracted_bullets.append(bullet)

        responsibilities = extracted_bullets[:5] or [lines[i] for i in range(min(3, len(lines)))]
        required_skills = extracted_bullets[5:10] or ([title] if title else ["Năng lực chuyên môn theo JD"])

        # 5. Build real evidence from extracted lines
        evidence_items: list[JDEvidence] = []
        for i, resp in enumerate(responsibilities[:4]):
            evidence_items.append(
                JDEvidence(id=f"ev_resp_{i+1}", quote=resp[:150], section="Trách nhiệm")
            )
        for i, skill in enumerate(required_skills[:4]):
            evidence_items.append(
                JDEvidence(id=f"ev_req_{i+1}", quote=skill[:150], section="Yêu cầu")
            )

        status = "ready"
        warnings: list[str] = []
        if not title or len(text) < 60:
            status = "needs_review"
            warnings.append("Văn bản JD quá ngắn hoặc thiếu thông tin chức danh tuyển dụng rõ ràng.")
        if seniority == JDSeniorityLevel.unknown.value:
            status = "needs_review"
            warnings.append("JD không nêu rõ cấp độ kinh nghiệm (seniority). Ứng viên vui lòng xác nhận cấp độ mong muốn.")

        return JobAnalysis(
            job_title=title or "Vị trí tuyển dụng theo JD",
            seniority=seniority,
            responsibilities=responsibilities,
            required_skills=required_skills,
            preferred_skills=[],
            technologies=[],
            domain_knowledge=[industry],
            soft_skills=["Giao tiếp", "Làm việc nhóm", "Trách nhiệm công việc"],
            technical_signals=["Khả năng giải quyết tình huống nghiệp vụ thực tế", "Hiểu rõ quy trình công việc theo JD"],
            behavioral_signals=["Thái độ chuyên nghiệp", "Tinh thần trách nhiệm và cam kết"],
            confidence_score=0.4 if status == "needs_review" else 0.65,
            company_name=None,
            industry=industry,
            professional_domain=self._professional_domain(title, required_skills, industry),
            domain_confidence=domain_confidence,
            constraints=[],
            evidence=evidence_items,
            analysis_status=status,
            warnings=warnings,
            generation_source="verified_fallback",
        )

    async def analyze(self, normalized_jd: NormalizedJD) -> JobAnalysis:
        cleaned_text = normalized_jd.cleaned_text.strip()
        if len(cleaned_text) < 40:
            logger.warning("JD text is too short (%d chars). Returning needs_review fallback.", len(cleaned_text))
            fb = self._fallback_heuristic_analysis(normalized_jd)
            object.__setattr__(fb, "analysis_status", "needs_review")
            return fb

        system_prompt = build_jd_analysis_system_prompt()
        user_prompt = build_jd_analysis_user_prompt(cleaned_text, normalized_jd.language)

        last_error: Exception | None = None
        for attempt in range(2):
            try:
                raw_json = await self._call_llm_json(system_prompt, user_prompt)
                if raw_json and isinstance(raw_json, dict) and ("job_title" in raw_json or "responsibilities" in raw_json):
                    schema_data = JobAnalysisExtractionSchema(**raw_json)

                    evidence_items: list[JDEvidence] = []
                    normalized_source = " ".join(cleaned_text.lower().split())
                    for ev in schema_data.evidence:
                        quote = ev.quote.strip()
                        if quote and " ".join(quote.lower().split()) in normalized_source:
                            evidence_items.append(JDEvidence(id=ev.id, quote=quote, section=ev.section or ""))

                    if not evidence_items:
                        source_lines = [line.strip().lstrip("-*+ ") for line in cleaned_text.splitlines()]
                        for idx, line in enumerate(line for line in source_lines if len(line) >= 15):
                            if len(evidence_items) >= 8:
                                break
                            evidence_items.append(JDEvidence(id=f"ev_source_{idx+1}", quote=line[:150], section="JD"))

                    status = schema_data.analysis_status or "ready"
                    warnings = list(schema_data.warnings or [])

                    if schema_data.seniority == "unknown":
                        status = "needs_review"
                        warnings.append("JD không nêu rõ cấp độ kinh nghiệm. Vui lòng xác nhận cấp độ phù hợp.")
                    if not schema_data.job_title or not schema_data.responsibilities:
                        status = "needs_review"
                        warnings.append("Cần kiểm tra lại thông tin vai trò hoặc trách nhiệm chính trước khi sinh bộ câu hỏi.")

                    return JobAnalysis(
                        job_title=schema_data.job_title or "Vị trí tuyển dụng theo JD",
                        company_name=schema_data.company_name,
                        seniority=schema_data.seniority,
                        employment_type=schema_data.employment_type,
                        location=schema_data.location,
                        responsibilities=schema_data.responsibilities or ["Đảm nhiệm các yêu cầu chuyên môn theo JD."],
                        required_skills=schema_data.required_skills or ["Kỹ năng chuyên môn chính"],
                        preferred_skills=schema_data.preferred_skills,
                        technologies=schema_data.technologies,
                        domain_knowledge=schema_data.domain_knowledge or [schema_data.industry or "Chuyên môn"],
                        soft_skills=schema_data.soft_skills,
                        technical_signals=schema_data.technical_signals,
                        behavioral_signals=schema_data.behavioral_signals,
                        confidence_score=schema_data.confidence_score,
                        industry=schema_data.industry or "Chuyên môn tổng hợp",
                        professional_domain=self._professional_domain(schema_data.job_title, schema_data.required_skills, schema_data.professional_domain),
                        domain_confidence=schema_data.domain_confidence,
                        constraints=schema_data.constraints,
                        evidence=evidence_items,
                        analysis_status=status,
                        warnings=warnings,
                        generation_source="llm",
                    )
            except GroqRateLimited:
                raise
            except Exception as exc:
                last_error = exc
                logger.warning("LLM analysis attempt %d failed: %s", attempt + 1, exc)

        logger.info("Using neutral fallback heuristic analysis for JD")
        return self._fallback_heuristic_analysis(normalized_jd)


class InterviewPlannerService:
    @staticmethod
    def build_blueprint(
        analysis: JobAnalysis,
        total_duration_minutes: int = 45,
        target_difficulty: int | None = None,
    ) -> InterviewBlueprint:
        # Determine target difficulty based on seniority if not overridden
        seniority_diff_map = {
            JDSeniorityLevel.intern.value: 2,
            JDSeniorityLevel.fresher.value: 2,
            JDSeniorityLevel.junior.value: 3,
            JDSeniorityLevel.mid.value: 3,
            JDSeniorityLevel.senior.value: 4,
            JDSeniorityLevel.lead.value: 5,
            JDSeniorityLevel.staff.value: 5,
            JDSeniorityLevel.principal.value: 5,
            JDSeniorityLevel.unknown.value: 3,
        }
        diff_val: int | None = None
        if target_difficulty is not None:
            if isinstance(target_difficulty, str):
                mapping = {"easy": 2, "medium": 3, "hard": 4, "expert": 5}
                if target_difficulty.isdigit():
                    diff_val = int(target_difficulty)
                else:
                    diff_val = mapping.get(target_difficulty.lower().strip(), 3)
            elif isinstance(target_difficulty, (int, float)):
                diff_val = int(target_difficulty)
            if diff_val is not None:
                diff_val = max(1, min(5, diff_val))

        diff = diff_val if diff_val is not None else seniority_diff_map.get(analysis.seniority, 3)

        # Neutral competencies based on the extracted role, industry, and skills
        industry = analysis.professional_domain or analysis.industry or "Chuyên môn"
        primary_skills = ", ".join(analysis.required_skills[:3]) if analysis.required_skills else analysis.job_title

        core_competency = f"Kiến thức cốt lõi & Nghiệp vụ chuyên ngành ({primary_skills})"
        scenario_competency = f"Xử lý tình huống & Giải quyết vấn đề ({analysis.job_title})"
        behavioral_competency = "Giao tiếp, phối hợp công việc & Tác phong nghề nghiệp"

        competencies = [core_competency, scenario_competency, behavioral_competency]

        # Calculate question counts based on duration
        # 30 mins: 1 warmup, 4 technical, 1 closing
        # 45 mins: 2 warmup, 6 technical, 1 closing
        # 60 mins: 2 warmup, 8 technical, 2 closing
        if total_duration_minutes <= 30:
            warmup_count = 1
            tech_count = 4
            closing_count = 1
        elif total_duration_minutes <= 45:
            warmup_count = 2
            tech_count = 6
            closing_count = 1
        else:
            warmup_count = 2
            tech_count = 8
            closing_count = 2

        sections = [
            BlueprintSection(
                section_type=JDSectionType.introduction.value,
                allocated_minutes=5,
                target_competencies=["Giới thiệu bản thân & Định hướng nghề nghiệp"],
                question_count=warmup_count,
                objective=f"Tạo tâm lý thoải mái và tìm hiểu tổng quan background ứng viên vị trí {analysis.job_title}.",
            ),
            BlueprintSection(
                section_type=JDSectionType.technical.value,
                allocated_minutes=max(15, int(total_duration_minutes * 0.75)),
                target_competencies=[core_competency, scenario_competency, behavioral_competency],
                question_count=tech_count,
                objective=f"Đánh giá chiều sâu kiến thức chuyên môn, phản xạ tình huống và kinh nghiệm hành vi theo đúng JD {analysis.job_title}.",
            ),
            BlueprintSection(
                section_type=JDSectionType.closing.value,
                allocated_minutes=5,
                target_competencies=["Q&A & Đúc kết"],
                question_count=closing_count,
                objective="Giải đáp thắc mắc của ứng viên và kết thúc buổi phỏng vấn chuyên nghiệp.",
            ),
        ]

        return InterviewBlueprint(
            target_role=analysis.job_title,
            seniority=analysis.seniority,
            total_duration_minutes=total_duration_minutes,
            target_difficulty=diff,
            objectives=[
                f"Đánh giá mức độ phù hợp toàn diện với vị trí {analysis.job_title} ({analysis.seniority}) ngành {industry}.",
                "Xác minh kinh nghiệm thực chiến với các kỹ năng và trách nhiệm trọng yếu trong JD.",
                "Đo lường năng lực giải quyết tình huống thực tế và độ chín chắn nghề nghiệp.",
            ],
            competencies=competencies,
            sections=sections,
            scoring_dimensions=[
                "Chuyên môn & Độ sâu nghiệp vụ (Domain & Technical Depth)",
                "Tư duy giải quyết vấn đề & Xử lý tình huống (Problem Solving & Scenarios)",
                "Giao tiếp & Cấu trúc câu trả lời (Communication & Structure)",
                "Tác phong nghề nghiệp & Độ phù hợp văn hóa (Professionalism & Cultural Fit)",
            ],
            industry=industry,
        )
