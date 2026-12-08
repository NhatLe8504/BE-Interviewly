from __future__ import annotations

import asyncio
from dataclasses import replace
import difflib
import json
import time
import logging
import re
from typing import Any, Awaitable, Callable
import uuid
from datetime import datetime, timezone
import httpx
from ...infrastructure.queue.groq_limiter import GroqRateLimited, cooldown, reconcile, reserve

from ...domain.errors import DomainValidationError
from ...domain.jd_interview import (
    BlueprintSection,
    InterviewBlueprint,
    InterviewScript,
    JDQuestionV2,
    JDScriptVariantV2,
    JobAnalysis,
    ScriptItem,
    JDSectionType,
    JDStageKey,
    JDQuestionSubtype,
)
from .analyzer_service import _extract_json_from_llm
from .prompts import build_stage_pool_question_prompt, build_competency_question_prompt
from .schemas import CompetencyBatchOutputSchema, CompetencyQuestionSchema

logger = logging.getLogger(__name__)

JD_POOL_TARGETS = {"warmup": 5, "technical": 15, "closing": 5}
JD_BATCH_SIZE = 5

_WARMUP_FORBIDDEN_RE = re.compile(
    r"\b(sql|api|database|architecture|thuật toán|cơ sở dữ liệu|ci/cd|ci-cd|devops|mlops|"
    r"grpc|docker|kubernetes|k8s|redis|kafka|microservice|pipeline|unit\s*test|kiểm thử|"
    r"triển khai mô hình|tích hợp mô hình|latency|throughput|backend|frontend|sonarqube|"
    r"pytorch|tensorflow|fastapi|urlsession|combine)\b",
    re.IGNORECASE,
)


def _is_warmup_clean(item: ScriptItem) -> bool:
    """Return True if a warmup item stays strictly non-technical in subtype, question, and signals."""
    if item.subtype not in ("introduction", "behavioral"):
        return False
    haystack = " ".join([item.question_text, *(item.expected_signals or [])])
    return not _WARMUP_FORBIDDEN_RE.search(haystack)


def _is_semantically_duplicate(q1: str, q2: str, threshold: float = 0.9) -> bool:
    norm1 = re.sub(r"[^\w\s]", "", q1.lower()).strip()
    norm2 = re.sub(r"[^\w\s]", "", q2.lower()).strip()
    return difflib.SequenceMatcher(None, norm1, norm2).ratio() >= threshold


class QuestionPersistenceError(RuntimeError):
    pass


class QuestionStreamParser:
    def __init__(self) -> None:
        self.buffer = ""
        self.position = 0
        self.started = False

    def feed(self, chunk: str) -> list[dict[str, Any]]:
        self.buffer += chunk
        if not self.started:
            match = re.search(r'"questions"\s*:\s*\[', self.buffer)
            if match is None:
                return []
            self.position = match.end()
            self.started = True
        questions = []
        while True:
            while self.position < len(self.buffer) and self.buffer[self.position] in " \r\n\t,":
                self.position += 1
            if self.position >= len(self.buffer) or self.buffer[self.position] == "]":
                break
            try:
                item, end = json.JSONDecoder().raw_decode(self.buffer, self.position)
            except (json.JSONDecodeError, ValueError):
                break
            if not isinstance(item, dict):
                break
            questions.append(item)
            self.position = end
        return questions


class ParallelQuestionGenerator:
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
        self._groq_fallback_sem: asyncio.Semaphore | None = None

    def _get_groq_semaphore(self) -> asyncio.Semaphore:
        if self._groq_fallback_sem is None:
            self._groq_fallback_sem = asyncio.Semaphore(1)
        return self._groq_fallback_sem

    def _is_primary_groq(self) -> bool:
        return "groq.com" in self.base_url

    async def _generate_stage_pool(
        self,
        stage_key: str,
        role: str,
        seniority: str,
        industry: str,
        question_count: int,
        difficulty: int,
        responsibilities: list[str],
        required_skills: list[str],
        domain_knowledge: list[str],
        evidence: list[dict[str, Any]],
        constraints: list[str],
        language: str,
        batch_index: int = 0,
        variant_index: int = 0,
        previous_questions: list[str] | None = None,
        on_rate_limit: Callable[[str, int], Awaitable[None]] | None = None,
        on_question: Callable[[ScriptItem], Awaitable[None]] | None = None,
    ) -> list[ScriptItem]:
        subtypes = {
            "warmup": ["introduction"],
            "technical": ["domain_knowledge", "scenario", "behavioral"],
            "closing": ["closing"],
        }.get(stage_key, ["domain_knowledge"])

        prompt = build_stage_pool_question_prompt(
            role=role,
            seniority=seniority,
            industry=industry,
            stage_key=stage_key,
            subtypes=subtypes,
            question_count=question_count,
            difficulty=difficulty,
            responsibilities=responsibilities,
            required_skills=required_skills,
            domain_knowledge=domain_knowledge,
            evidence=evidence,
            constraints=constraints,
            language=language,
        )

        focus_items = list(dict.fromkeys([x for x in (responsibilities + required_skills + domain_knowledge) if x and x.strip()]))
        if stage_key == "warmup":
            focus = (
                "self-introduction, career background overview, motivation for applying, "
                "personal strengths, and general teamwork style (NO technical tools or processes)"
            )
        elif stage_key == "closing":
            focus = "expectations, reflection and candidate questions"
        else:
            # Partition focus items into disjoint slices and assign distinct technical angles per batch
            # so parallel DeepSeek batches never generate duplicate questions.
            angle_by_batch = {
                0: "Core technical concepts, fundamentals, and system/solution design (prefer subtype: domain_knowledge)",
                1: "Production troubleshooting, incident handling, edge cases, and trade-off decisions (prefer subtype: scenario)",
                2: "Real-world behavioral experiences using STAR, testing/quality, optimization, and cross-team execution (prefer subtype: behavioral)",
            }
            angle = angle_by_batch.get(batch_index % 3, angle_by_batch[0])
            if focus_items:
                slice_items = [item for idx_i, item in enumerate(focus_items) if idx_i % 3 == (batch_index % 3)]
                chosen_topics = ", ".join((slice_items or focus_items)[:3])
                focus = f"{angle}. Target JD topics EXCLUSIVELY for this batch: {chosen_topics}"
            else:
                focus = f"{angle}. Role: {role}"
        prompt += f"\nBatch {batch_index + 1}, variant {variant_index + 1}. Focus on: {focus}. Produce distinct questions, not rephrasings of generic introductions or closings."
        if previous_questions:
            prompt += "\nAlready accepted questions; do not repeat their intent or paraphrase them:\n" + "\n".join(f"- {question[:140]}" for question in previous_questions[-25:])
        items: list[ScriptItem] = []
        candidates = [(self.api_key, self.model, self.base_url)]
        if self.fallback_api_key and self.fallback_api_key != self.api_key:
            candidates.append((self.fallback_api_key, self.fallback_model, self.fallback_base_url))
        candidates = [(k, m, u) for k, m, u in candidates if k]

        for idx, (active_key, active_model, active_url) in enumerate(candidates):
            is_groq = "groq.com" in active_url
            is_deepseek = "deepseek.com" in active_url
            try:
                headers = {
                    "Authorization": f"Bearer {active_key}",
                    "Content-Type": "application/json",
                }
                payload: dict[str, Any] = {
                    "model": active_model,
                    "messages": [
                        {"role": "system", "content": "You are a professional talent assessment specialist and interviewer who only outputs valid JSON."},
                        {"role": "user", "content": prompt},
                    ],
                    "temperature": 0.35,
                    "max_tokens": 3500,
                }
                if is_deepseek:
                    payload["thinking"] = {"type": "disabled"}
                started = time.monotonic()
                if is_groq:
                    await self._get_groq_semaphore().acquire()
                try:
                    async with httpx.AsyncClient(timeout=40.0) as client:
                        if is_groq:
                            await reserve(active_model, prompt, payload["max_tokens"])
                        payload["stream"] = True
                        payload["stream_options"] = {"include_usage": True}
                        parser = QuestionStreamParser()
                        usage = {}
                        async with client.stream("POST", f"{active_url}/chat/completions", headers=headers, json=payload) as resp:
                            if resp.status_code == 429 and is_groq:
                                raise await cooldown(active_model, resp.headers, (await resp.aread()).decode(errors="replace"))
                            resp.raise_for_status()
                            async for line in resp.aiter_lines():
                                if not line.startswith("data: ") or line == "data: [DONE]":
                                    continue
                                event = json.loads(line[6:])
                                usage = event.get("usage") or usage
                                for choice in event.get("choices") or []:
                                    for raw_question in parser.feed(choice.get("delta", {}).get("content") or ""):
                                        try:
                                            question = CompetencyQuestionSchema(**raw_question)
                                            if not question.question_text.strip() or not question.rationale.strip():
                                                continue
                                        except Exception:
                                            logger.warning("Invalid streamed JD question in %s batch %d", stage_key, batch_index)
                                            continue
                                        section_type = {"warmup": "introduction", "closing": "closing"}.get(stage_key, "technical")
                                        item = ScriptItem(
                                            order_index=len(items) + 1, section_type=section_type,
                                            competency_name=question.competency_name or role,
                                            question_text=question.question_text, rationale=question.rationale,
                                            difficulty=question.difficulty or difficulty,
                                            expected_signals=question.expected_signals or ["Ứng viên trình bày rõ ràng, có căn cứ thực tế."],
                                            red_flags=question.red_flags or ["Ứng viên trả lời lan man, sai bản chất nghiệp vụ."],
                                            sample_good_answer=question.sample_good_answer,
                                            follow_up_probes=question.follow_up_probes, stage_key=stage_key,
                                            subtype=question.subtype or subtypes[0],
                                            jd_evidence_ids=[ev_id for ev_id in question.jd_evidence_ids if ev_id in {ev["id"] for ev in evidence}],
                                            source="generated",
                                        )
                                        items.append(item)
                                        if on_question:
                                            try:
                                                await on_question(item)
                                            except Exception as exc:
                                                raise QuestionPersistenceError("Could not persist a streamed JD question") from exc
                        if is_groq:
                            await reconcile(active_model, prompt, payload["max_tokens"], usage)
                finally:
                    if is_groq:
                        self._get_groq_semaphore().release()
                logger.info("JD batch %s:%d streamed %d questions via %s in %.1fs", stage_key, batch_index,
                            len(items), active_model, time.monotonic() - started)
                if items or idx + 1 >= len(candidates):
                    break
            except QuestionPersistenceError:
                raise
            except GroqRateLimited:
                if idx + 1 < len(candidates):
                    continue
                raise
            except Exception as exc:
                logger.warning("Stage pool generation failed for %s via %s: %s", stage_key, active_url, exc)
                if idx + 1 < len(candidates) and not items:
                    logger.warning("Falling back to backup LLM for %s batch %d", stage_key, batch_index)
                    continue

        # Fallback if LLM generated fewer questions than requested
        needed = question_count - len(items)
        if needed > 0:
            fallback_items = self._build_curated_neutral_questions(
                stage_key=stage_key,
                role=role,
                seniority=seniority,
                industry=industry,
                responsibilities=responsibilities,
                required_skills=required_skills,
                evidence=evidence,
                count=needed,
                start_index=len(items) + 1,
                difficulty=difficulty,
            )
            items.extend(fallback_items)

        return items

    def _build_curated_neutral_questions(
        self,
        stage_key: str,
        role: str,
        seniority: str,
        industry: str,
        responsibilities: list[str],
        required_skills: list[str],
        evidence: list[dict[str, Any]],
        count: int,
        start_index: int,
        difficulty: int = 3,
    ) -> list[ScriptItem]:
        """
        Sinh câu hỏi fallback trung tính theo đúng ngành nghề và vai trò trong JD.
        TUYỆT ĐỐI KHÔNG ép buộc kiến trúc phần mềm, Redis hay SQL nếu không phải IT.
        """
        primary_skill = required_skills[0] if required_skills else "nhiệm vụ chuyên môn trọng tâm"
        secondary_skill = required_skills[1] if len(required_skills) > 1 else "quy trình làm việc tiêu chuẩn"
        primary_resp = responsibilities[0] if responsibilities else "công việc hàng ngày theo JD"
        secondary_resp = responsibilities[1] if len(responsibilities) > 1 else "các nghiệp vụ liên quan"

        ev_id_1 = evidence[0]["id"] if evidence else "ev_1"
        ev_id_2 = evidence[1]["id"] if len(evidence) > 1 else ev_id_1

        templates_by_stage: dict[str, list[dict[str, Any]]] = {
            "warmup": [
                {
                    "q": f"Chào bạn! Bạn hãy giới thiệu ngắn gọn về hành trình làm việc và những kinh nghiệm tổng quan giúp bạn tự tin ứng tuyển vị trí {role} ({seniority})?",
                    "r": "Đánh giá phong thái mở đầu, khả năng tóm tắt thế mạnh cá nhân phù hợp với JD.",
                    "subtype": "introduction",
                    "diff": 1,
                    "ev_ids": [ev_id_1],
                    "signals": ["Trình bày súc tích nền tảng học vấn và kinh nghiệm liên quan", "Định hướng phát triển rõ ràng"],
                    "red_flags": ["Kể lể lan man không liên quan vị trí ứng tuyển", "Không nắm rõ vai trò mình đã làm"],
                    "probes": ["Điều gì trong công việc trước đây khiến bạn cảm thấy tự hào nhất?", "Lý do bạn chọn ứng tuyển vào vai trò này là gì?"],
                },
                {
                    "q": f"Điều gì khiến bạn quan tâm đến vị trí {role} và mong muốn đồng hành cùng đội ngũ của chúng tôi?",
                    "r": "Đánh giá động lực ứng tuyển và mức độ tìm hiểu của ứng viên về vai trò.",
                    "subtype": "introduction",
                    "diff": 1,
                    "ev_ids": [ev_id_1],
                    "signals": ["Thể hiện lý do quan tâm rõ ràng tới vị trí", "Mục tiêu cá nhân phù hợp với định hướng công việc"],
                    "red_flags": ["Không rõ lý do ứng tuyển hoặc trả lời chung chung"],
                    "probes": ["Bạn kỳ vọng điều gì nhất trong môi trường làm việc mới?"],
                },
                {
                    "q": f"Đối với vị trí {role}, bạn nhận thấy đâu là điểm mạnh lớn nhất của mình và điểm nào bạn mong muốn hoàn thiện thêm?",
                    "r": "Kiểm tra mức độ tự nhận thức và độ chuẩn bị tâm lý của ứng viên.",
                    "subtype": "introduction",
                    "diff": 2,
                    "ev_ids": [ev_id_1],
                    "signals": ["Nhận thức rõ thế mạnh cá nhân", "Cầu tiến, có kế hoạch bù đắp khoảng trống kỹ năng"],
                    "red_flags": ["Tự phụ hoặc hoàn toàn không biết điểm yếu của bản thân"],
                    "probes": ["Bạn đã có kế hoạch cụ thể nào để phát triển kỹ năng đó chưa?"],
                },
                {
                    "q": "Trong môi trường làm việc nhóm, bạn thường thích phong cách phối hợp và giao tiếp với đồng nghiệp như thế nào?",
                    "r": "Tìm hiểu phong cách giao tiếp và mức độ hòa nhập văn hóa đội ngũ.",
                    "subtype": "introduction",
                    "diff": 1,
                    "ev_ids": [ev_id_1],
                    "signals": ["Chia sẻ rõ phong cách giao tiếp và hợp tác", "Thể hiện tinh thần cởi mở, lắng nghe"],
                    "red_flags": ["Thụ động hoặc khó hợp tác với người khác"],
                    "probes": ["Bạn thấy điều gì giúp một nhóm làm việc ăn ý nhất?"],
                },
                {
                    "q": "Mục tiêu nghề nghiệp của bạn trong 1 đến 2 năm tới là gì và vị trí này đóng vai trò như thế nào trong lộ trình đó?",
                    "r": "Đánh giá tầm nhìn và cam kết gắn bó của ứng viên.",
                    "subtype": "introduction",
                    "diff": 1,
                    "ev_ids": [ev_id_1],
                    "signals": ["Nêu được mục tiêu phát triển rõ ràng", "Liên kết được mục tiêu với vị trí ứng tuyển"],
                    "red_flags": ["Không có định hướng rõ ràng"],
                    "probes": ["Kỹ năng nào bạn muốn ưu tiên trau dồi nhất sắp tới?"],
                },
            ],
            "technical": [
                {
                    "q": f"Trong công việc thực tế với vai trò {role}, bạn đã triển khai hoặc xử lý '{primary_skill}' như thế nào để đảm bảo tính chuẩn xác và hiệu quả cao nhất?",
                    "r": f"Đánh giá độ sâu chuyên môn và kinh nghiệm thực chiến với kỹ năng {primary_skill} nêu trong JD.",
                    "subtype": "domain_knowledge",
                    "diff": difficulty,
                    "ev_ids": [ev_id_1],
                    "signals": ["Nêu rõ quy trình hoặc phương pháp thực hiện", "Hiểu các quy định/tiêu chuẩn chuyên môn", "Biết kiểm tra tính đúng đắn của kết quả"],
                    "red_flags": ["Chỉ nêu lý thuyết chung chung không có trải nghiệm thực tế", "Làm việc cảm tính thiếu quy chuẩn"],
                    "probes": [f"Khi áp dụng {primary_skill}, bạn thường chú ý những rủi ro nào nhất?", "Cách bạn đối soát kết quả công việc ra sao?"],
                },
                {
                    "q": f"Khi đảm nhận trách nhiệm '{primary_resp}', nếu xảy ra sự cố phát sinh ngoài dự kiến hoặc sai sót từ khâu trước đó, bạn sẽ thực hiện các bước xử lý và khắc phục như thế nào?",
                    "r": f"Kiểm tra năng lực giải quyết tình huống nghiệp vụ và quản lý rủi ro đối với {primary_resp}.",
                    "subtype": "scenario",
                    "diff": min(5, difficulty + 1),
                    "ev_ids": [ev_id_1],
                    "signals": ["Bình tĩnh phân tích nguyên nhân gốc rễ", "Ưu tiên phương án hạn chế tối đa thiệt hại", "Rút kinh nghiệm và cải tiến quy trình"],
                    "red_flags": ["Đổ lỗi cho bộ phận khác", "Lúng túng không có giải pháp khắc phục cụ thể"],
                    "probes": ["Làm thế nào để sự cố tương tự không tái diễn?", "Bạn thông báo cho cấp trên hoặc các bên liên quan vào lúc nào?"],
                },
                {
                    "q": f"Hãy chia sẻ về một lần bạn phải xử lý khối lượng công việc '{secondary_resp}' rất lớn với thời hạn gấp gáp. Bạn đã ưu tiên nhiệm vụ và phối hợp với các bên như thế nào?",
                    "r": "Đánh giá kỹ năng quản lý thời gian, khả năng chịu áp lực và phối hợp làm việc theo mô hình STAR.",
                    "subtype": "behavioral",
                    "diff": difficulty,
                    "ev_ids": [ev_id_2],
                    "signals": ["Áp dụng khung STAR: bối cảnh, nhiệm vụ, hành động rõ ràng và kết quả đo lường được", "Kỹ năng lập kế hoạch ưu tiên việc quan trọng", "Giao tiếp chủ động"],
                    "red_flags": ["Kể lể mơ hồ không nêu rõ hành động cá nhân", "Bỏ cuộc hoặc để vỡ kế hoạch tiến độ"],
                    "probes": ["Nếu khối lượng công việc vượt quá khả năng xử lý, bạn sẽ đàm phán ra sao?", "Bài học lớn nhất bạn rút ra từ trải nghiệm đó là gì?"],
                },
                {
                    "q": f"Đối với yêu cầu '{secondary_skill}', bạn đánh giá những tiêu chí nào là quan trọng nhất để coi một kết quả công việc đạt chuẩn xuất sắc?",
                    "r": f"Kiểm tra sự thấu hiểu tiêu chuẩn chất lượng chuyên môn ngành {industry}.",
                    "subtype": "domain_knowledge",
                    "diff": difficulty,
                    "ev_ids": [ev_id_2],
                    "signals": ["Nêu rõ tiêu chuẩn chất lượng chuyên môn", "Tư duy tối ưu hóa hiệu suất"],
                    "red_flags": ["Làm việc chống đối chỉ cần xong việc"],
                    "probes": ["Làm sao bạn đo lường được hiệu quả của tiêu chí đó?"],
                },
                {
                    "q": f"Nếu phải thiết kế hoặc cải tiến một quy trình liên quan đến '{primary_skill}' từ đầu cho dự án của {role}, bạn sẽ bắt đầu từ bước nào và đánh giá rủi ro ra sao?",
                    "r": f"Đánh giá tư duy hệ thống và khả năng lập kế hoạch kỹ thuật với {primary_skill}.",
                    "subtype": "scenario",
                    "diff": min(5, difficulty + 1),
                    "ev_ids": [ev_id_1],
                    "signals": ["Phân tích yêu cầu và ràng buộc trước khi thiết kế", "Xác định điểm nghẽn và phương án dự phòng"],
                    "red_flags": ["Nhảy thẳng vào triển khai thiếu đánh giá tác động"],
                    "probes": ["Bạn sẽ đo lường thành công của cải tiến đó bằng chỉ số nào?"],
                },
                {
                    "q": f"Khi phối hợp với các thành viên khác để hoàn thành mục tiêu '{secondary_resp}', bạn xử lý bất đồng quan điểm chuyên môn như thế nào?",
                    "r": "Đánh giá kỹ năng phản biện xây dựng và làm việc nhóm trong tình huống chuyên môn.",
                    "subtype": "behavioral",
                    "diff": difficulty,
                    "ev_ids": [ev_id_2],
                    "signals": ["Dùng dữ liệu và tiêu chí khách quan để thống nhất phương án", "Tôn trọng góc nhìn đa chiều"],
                    "red_flags": ["Bảo thủ hoặc né tránh xung đột làm chậm tiến độ"],
                    "probes": ["Kết quả cuối cùng của lần phối hợp đó là gì?"],
                },
                {
                    "q": f"Trong quá trình kiểm thử, rà soát hoặc nghiệm thu công việc gắn với '{primary_resp}', lỗi nào bạn thấy dễ bị bỏ sót nhất và cách phòng tránh của bạn là gì?",
                    "r": "Đánh giá tính cẩn trọng và tư duy kiểm soát chất lượng.",
                    "subtype": "domain_knowledge",
                    "diff": difficulty,
                    "ev_ids": [ev_id_1],
                    "signals": ["Nêu được checklist kiểm tra cụ thể", "Có kinh nghiệm xử lý edge case"],
                    "red_flags": ["Chủ quan, phụ thuộc hoàn toàn vào người kiểm tra sau"],
                    "probes": ["Bạn đã từng gặp sự cố thực tế từ lỗi đó chưa?"],
                },
                {
                    "q": f"Hãy kể lại một tình huống bạn phải tự tìm hiểu nhanh một công cụ hoặc kiến thức mới về '{secondary_skill}' để kịp tiến độ. Bạn đã tiếp cận như thế nào?",
                    "r": "Đánh giá khả năng tự học và thích nghi với yêu cầu công việc mới.",
                    "subtype": "behavioral",
                    "diff": max(1, difficulty - 1),
                    "ev_ids": [ev_id_2],
                    "signals": ["Có phương pháp học có cấu trúc và áp dụng ngay vào bài toán thực tế", "Biết tận dụng tài liệu chuẩn và đồng đội"],
                    "red_flags": ["Học thụ động hoặc mất quá nhiều thời gian thử-sai"],
                    "probes": ["Điều gì giúp bạn nắm bắt nhanh nhất trong lần đó?"],
                },
            ],
            "closing": [
                {
                    "q": f"Trước khi kết thúc buổi phỏng vấn, bạn có câu hỏi hoặc điều gì muốn trao đổi thêm với chúng tôi về môi trường làm việc, lộ trình phát triển của vị trí {role}, hay kỳ vọng đối với bạn trong 3 tháng đầu tiên không?",
                    "r": "Đánh giá mức độ quan tâm nghiêm túc, sự chuẩn bị chu đáo của ứng viên đối với vai trò.",
                    "subtype": "closing",
                    "diff": 1,
                    "ev_ids": [ev_id_1],
                    "signals": ["Đặt câu hỏi có chiều sâu về công việc, đội ngũ và định hướng phát triển", "Thể hiện sự gắn bó và trách nhiệm"],
                    "red_flags": ["Không có câu hỏi nào", "Chỉ hỏi về quyền lợi mà không tìm hiểu về công việc"],
                    "probes": ["Điều gì là ưu tiên lớn nhất của bạn khi bắt đầu một môi trường mới?"],
                },
                {
                    "q": f"Nếu được nhận vào vị trí {role}, bạn kỳ vọng đóng góp điều gì giá trị nhất cho đội ngũ trong 30 đến 90 ngày đầu tiên?",
                    "r": "Đánh giá tinh thần chủ động và định hướng tạo giá trị sớm.",
                    "subtype": "closing",
                    "diff": 1,
                    "ev_ids": [ev_id_1],
                    "signals": ["Nêu được kế hoạch hòa nhập rõ ràng", "Hiểu mục tiêu ngắn hạn của vai trò"],
                    "red_flags": ["Trả lời thụ động chờ giao việc hoàn toàn"],
                    "probes": ["Bạn cần sự hỗ trợ gì từ quản lý trực tiếp trong tháng đầu?"],
                },
                {
                    "q": f"Có điểm mạnh hay kinh nghiệm nào phù hợp với vị trí {role} mà trong buổi trao đổi hôm nay bạn chưa có dịp chia sẻ hết không?",
                    "r": "Tạo cơ hội để ứng viên bổ sung dấu ấn cá nhân nổi bật nhất.",
                    "subtype": "closing",
                    "diff": 1,
                    "ev_ids": [ev_id_1],
                    "signals": ["Tóm tắt súc tích giá trị nổi bật còn lại", "Gắn kết trực tiếp với nhu cầu JD"],
                    "red_flags": ["Lặp lại y nguyên câu giới thiệu ban đầu"],
                    "probes": ["Kinh nghiệm đó giúp ích cụ thể gì cho công việc sắp tới?"],
                },
                {
                    "q": f"Bạn đánh giá yếu tố nào của đội ngũ hoặc văn hóa làm việc là quan trọng nhất để bạn phát huy tốt nhất năng lực ở vị trí {role}?",
                    "r": "Kiểm tra mức độ phù hợp văn hóa (culture fit) và kỳ vọng làm việc lâu dài.",
                    "subtype": "closing",
                    "diff": 1,
                    "ev_ids": [ev_id_1],
                    "signals": ["Chia sẻ chân thành về môi trường giúp làm việc hiệu quả", "Tư duy hợp tác tích cực"],
                    "red_flags": ["Đòi hỏi thiếu thực tế hoặc mâu thuẫn với tính chất công việc"],
                    "probes": ["Bạn thích nhận phản hồi công việc theo tần suất như thế nào?"],
                },
                {
                    "q": "Về thời gian có thể bắt đầu công việc và những mong muốn trao đổi thêm về quy trình tiếp theo, bạn có lưu ý nào dành cho ban tuyển dụng không?",
                    "r": "Xác nhận tính sẵn sàng và sự chủ động của ứng viên ở bước cuối.",
                    "subtype": "closing",
                    "diff": 1,
                    "ev_ids": [ev_id_1],
                    "signals": ["Thông tin rõ ràng về mức độ sẵn sàng", "Thái độ chuyên nghiệp, lịch sự"],
                    "red_flags": ["Mơ hồ về khả năng nhận việc"],
                    "probes": ["Bạn có đang cân nhắc thêm cơ hội nào khác cùng thời điểm không?"],
                },
            ],
        }

        stage_templates = templates_by_stage.get(stage_key, templates_by_stage["technical"])
        generated: list[ScriptItem] = []

        for i in range(count):
            tpl = stage_templates[i % len(stage_templates)]
            section_type = "technical"
            if stage_key == "warmup":
                section_type = "introduction"
            elif stage_key == "closing":
                section_type = "closing"

            generated.append(
                ScriptItem(
                    order_index=start_index + i,
                    section_type=section_type,
                    competency_name=f"{industry} - {role}",
                    question_text=tpl["q"],
                    rationale=tpl["r"],
                    difficulty=tpl["diff"],
                    expected_signals=tpl["signals"],
                    red_flags=tpl["red_flags"],
                    sample_good_answer="Trả lời trọng tâm, nêu rõ hành động thực tế và kết quả cụ thể.",
                    follow_up_probes=tpl["probes"],
                    stage_key=stage_key,
                    subtype=tpl.get("subtype", "domain_knowledge"),
                    jd_evidence_ids=tpl.get("ev_ids", [ev_id_1]),
                    source="reviewed_fallback",
                )
            )

        return generated

    async def generate_stage_pools(
        self,
        blueprint: InterviewBlueprint,
        analysis: JobAnalysis,
        language: str = "vi",
        difficulty_offset: int = 0,
        on_batch: Callable[[str, int, dict[str, list[ScriptItem]]], Awaitable[None]] | None = None,
        previous_questions: list[str] | None = None,
        on_rate_limit: Callable[[str, int], Awaitable[None]] | None = None,
        initial_pools: dict[str, list[ScriptItem]] | None = None,
        completed_batches: set[str] | None = None,
    ) -> dict[str, list[ScriptItem]]:
        evidence = [{"id": ev.id, "quote": ev.quote, "section": ev.section} for ev in analysis.evidence]
        pools: dict[str, list[ScriptItem]] = {stage: list((initial_pools or {}).get(stage, [])) for stage in JD_POOL_TARGETS}
        accepted_questions = list(previous_questions or []) + [item.question_text for items in pools.values() for item in items]
        completed_batches = completed_batches or set()
        difficulty = max(1, min(5, blueprint.target_difficulty + difficulty_offset))
        domain = analysis.professional_domain or analysis.industry or "Chuyên môn"
        pool_lock = asyncio.Lock()

        async def accept_question(stage: str, batch_index: int, item: ScriptItem) -> None:
            notify_snapshot: dict[str, list[ScriptItem]] | None = None
            async with pool_lock:
                if len(pools[stage]) >= JD_POOL_TARGETS[stage]:
                    return
                if stage == "warmup" and not _is_warmup_clean(item):
                    return
                if any(_is_semantically_duplicate(item.question_text, existing, threshold=0.75)
                       for existing in accepted_questions):
                    return
                pools[stage].append(replace(item, order_index=len(pools[stage]) + 1))
                accepted_questions.append(item.question_text)
                if on_batch:
                    notify_snapshot = {k: list(v) for k, v in pools.items()}
            if notify_snapshot is not None and on_batch:
                await on_batch(stage, batch_index, notify_snapshot)

        async def run_one_batch(stage: str, index: int, count: int) -> None:
            async with pool_lock:
                before_count = len(pools[stage])
                prev_snapshot = list(accepted_questions)
            remaining = max(0, min(count, JD_POOL_TARGETS[stage] - before_count))
            if remaining <= 0:
                return
            items = await self._generate_stage_pool(
                stage_key=stage, role=blueprint.target_role, seniority=blueprint.seniority,
                industry=domain, question_count=remaining,
                difficulty=1 if stage == "closing" else max(1, difficulty - (stage == "warmup")),
                responsibilities=analysis.responsibilities, required_skills=analysis.required_skills,
                domain_knowledge=analysis.domain_knowledge, evidence=evidence,
                constraints=analysis.constraints + [f"Employer sector (context only): {analysis.industry}"],
                language=language, batch_index=index,
                variant_index=1 if difficulty_offset else 0,
                previous_questions=prev_snapshot,
                on_rate_limit=on_rate_limit,
                on_question=lambda item: accept_question(stage, index, item),
            )
            async with pool_lock:
                for item in items:
                    if len(pools[stage]) >= JD_POOL_TARGETS[stage]:
                        break
                    if stage == "warmup" and not _is_warmup_clean(item):
                        continue
                    if not any(_is_semantically_duplicate(item.question_text, existing, threshold=0.75) for existing in accepted_questions):
                        pools[stage].append(item)
                        accepted_questions.append(item.question_text)
                pools[stage] = [replace(item, order_index=position) for position, item in enumerate(pools[stage][:JD_POOL_TARGETS[stage]], start=1)]
                notify_snapshot = {k: list(v) for k, v in pools.items()} if on_batch else None
            if notify_snapshot is not None and on_batch:
                await on_batch(stage, index, notify_snapshot)

        batches = [
            (stage, index, min(JD_BATCH_SIZE, target - index * JD_BATCH_SIZE))
            for stage, target in JD_POOL_TARGETS.items()
            for index in range((target + JD_BATCH_SIZE - 1) // JD_BATCH_SIZE)
            if f"{stage}:{index}" not in completed_batches
        ]
        if batches:
            if not self._is_primary_groq():
                logger.info("DeepSeek active: generating %d JD batches in parallel", len(batches))
                await asyncio.gather(*(run_one_batch(stage, index, count) for stage, index, count in batches))
            else:
                logger.info("Groq active: generating %d JD batches sequentially", len(batches))
                for stage, index, count in batches:
                    await run_one_batch(stage, index, count)

        for stage, target in JD_POOL_TARGETS.items():
            needed = target - len(pools.get(stage, []))
            if needed > 0:
                fallback_items = self._build_curated_neutral_questions(
                    stage_key=stage,
                    role=blueprint.target_role,
                    seniority=blueprint.seniority,
                    industry=domain,
                    responsibilities=analysis.responsibilities,
                    required_skills=analysis.required_skills,
                    evidence=evidence,
                    count=needed,
                    start_index=len(pools[stage]) + 1,
                    difficulty=difficulty,
                )
                for item in fallback_items:
                    await accept_question(stage, max(0, (target - 1) // JD_BATCH_SIZE), item)
            pools[stage] = [replace(item, order_index=position) for position, item in enumerate(pools[stage][:target], start=1)]

        return pools

    @staticmethod
    def _validate_pool_size(pools: dict[str, list[ScriptItem]], warnings: list[str]) -> bool:
        complete = True
        for stage, target in JD_POOL_TARGETS.items():
            actual = len(pools.get(stage, []))
            min_required = max(1, int(target * 0.8))
            if actual < target:
                warnings.append(f"{stage}: only {actual}/{target} distinct JD questions were generated.")
            if actual < min_required:
                complete = False
        return complete

    async def generate_script_variants(
        self,
        job_id: str,
        blueprint: InterviewBlueprint,
        analysis: JobAnalysis,
        language: str = "vi",
        num_variants: int = 1,
        on_batch: Callable[[int, str, int, dict[str, list[ScriptItem]]], Awaitable[None]] | None = None,
        on_rate_limit: Callable[[str, int], Awaitable[None]] | None = None,
        initial_pools: dict[str, list[ScriptItem]] | None = None,
        completed_batches: set[str] | None = None,
    ) -> list[JDScriptVariantV2]:
        """Sinh các biến thể bộ đề độc lập, có thể chọn lọc."""
        # Variant 1: standard blueprint difficulty
        async def report_first(stage: str, batch_index: int, pools: dict[str, list[ScriptItem]]) -> None:
            if on_batch:
                await on_batch(1, stage, batch_index, pools)

        pools_v1 = await self.generate_stage_pools(blueprint, analysis, language=language, difficulty_offset=0, on_batch=report_first, on_rate_limit=on_rate_limit, initial_pools=initial_pools, completed_batches=completed_batches)
        v1_passed, v1_warnings, v1_score = QualityGateValidator.validate_pools(pools_v1, analysis)
        v1_passed = self._validate_pool_size(pools_v1, v1_warnings) and v1_passed

        v1 = JDScriptVariantV2(
            variant_id=f"var_{uuid.uuid4().hex[:10]}",
            job_id=job_id,
            schema_version=2,
            context_version=1,
            status="validated" if v1_passed else "draft",
            stage_pools={
                stage: [QuestionAggregator.serialize_item(item) for item in items]
                for stage, items in pools_v1.items()
            },
            warnings=v1_warnings,
            quality_score=v1_score,
            created_at=datetime.now(timezone.utc).isoformat(),
        )

        variants = [v1]

        # Variant 2 if requested and JD has enough detail
        if num_variants >= 2 and (len(analysis.required_skills) >= 2 or len(analysis.responsibilities) >= 3):
            # Variant 2 with slightly different focus or depth
            async def report_second(stage: str, batch_index: int, pools: dict[str, list[ScriptItem]]) -> None:
                if on_batch:
                    await on_batch(2, stage, batch_index, pools)

            previous = [item.question_text for items in pools_v1.values() for item in items]
            pools_v2 = await self.generate_stage_pools(blueprint, analysis, language=language, difficulty_offset=1 if blueprint.target_difficulty < 5 else -1, on_batch=report_second, previous_questions=previous)
            v2_passed, v2_warnings, v2_score = QualityGateValidator.validate_pools(pools_v2, analysis)
            v2_passed = self._validate_pool_size(pools_v2, v2_warnings) and v2_passed

            # Check semantic overlap with Variant 1
            v1_q_texts = [item.question_text for stage_items in pools_v1.values() for item in stage_items]
            v2_q_texts = [item.question_text for stage_items in pools_v2.values() for item in stage_items]
            overlap = 0
            for q2 in v2_q_texts:
                if any(_is_semantically_duplicate(q2, q1, threshold=0.75) for q1 in v1_q_texts):
                    overlap += 1

            # Only include Variant 2 if it's sufficiently distinct (< 60% duplicate)
            if not v2_q_texts or (overlap / len(v2_q_texts)) < 0.6:
                v2 = JDScriptVariantV2(
                    variant_id=f"var_{uuid.uuid4().hex[:10]}",
                    job_id=job_id,
                    schema_version=2,
                    context_version=1,
                    status="validated" if v2_passed else "draft",
                    stage_pools={
                        stage: [QuestionAggregator.serialize_item(item) for item in items]
                        for stage, items in pools_v2.items()
                    },
                    warnings=v2_warnings,
                    quality_score=v2_score,
                    created_at=datetime.now(timezone.utc).isoformat(),
                )
                variants.append(v2)

        return variants

    async def generate_all_questions_parallel(
        self,
        blueprint: InterviewBlueprint,
        analysis: JobAnalysis,
        language: str = "vi",
    ) -> list[ScriptItem]:
        """Tương thích ngược với luồng cũ: trả về danh sách phẳng ScriptItem."""
        pools = await self.generate_stage_pools(blueprint, analysis, language=language)
        flat_items: list[ScriptItem] = []
        idx = 1
        for stage_key in ["warmup", "technical", "closing"]:
            for item in pools.get(stage_key, []):
                flat_items.append(
                    ScriptItem(
                        order_index=idx,
                        section_type=item.section_type,
                        competency_name=item.competency_name,
                        question_text=item.question_text,
                        rationale=item.rationale,
                        difficulty=item.difficulty,
                        expected_signals=item.expected_signals,
                        red_flags=item.red_flags,
                        sample_good_answer=item.sample_good_answer,
                        follow_up_probes=item.follow_up_probes,
                        stage_key=item.stage_key,
                        subtype=item.subtype,
                        jd_evidence_ids=item.jd_evidence_ids,
                        source=item.source,
                    )
                )
                idx += 1
        return flat_items


class QuestionAggregator:
    @staticmethod
    def serialize_item(item: ScriptItem) -> dict[str, Any]:
        return {
            "order_index": item.order_index,
            "section_type": item.section_type,
            "competency_name": item.competency_name,
            "question_text": item.question_text,
            "rationale": item.rationale,
            "difficulty": item.difficulty,
            "expected_signals": item.expected_signals,
            "red_flags": item.red_flags,
            "sample_good_answer": item.sample_good_answer,
            "follow_up_probes": item.follow_up_probes,
            "stage_key": item.stage_key,
            "subtype": item.subtype,
            "jd_evidence_ids": item.jd_evidence_ids,
            "source": item.source,
        }

    @staticmethod
    def deduplicate_items(items: list[ScriptItem]) -> list[ScriptItem]:
        unique: list[ScriptItem] = []
        for item in items:
            if not any(_is_semantically_duplicate(item.question_text, ex.question_text) for ex in unique):
                unique.append(item)
        return unique

    @classmethod
    def aggregate_and_deduplicate(
        cls,
        raw_items: list[ScriptItem],
        blueprint: InterviewBlueprint,
    ) -> InterviewScript:
        unique_items = cls.deduplicate_items(raw_items)

        # Ordering: warmup (1) -> technical (2) -> closing (3)
        stage_priority = {"warmup": 1, "technical": 2, "closing": 3}
        section_priority = {
            JDSectionType.introduction.value: 1,
            JDSectionType.technical.value: 2,
            JDSectionType.scenario.value: 3,
            JDSectionType.behavioral.value: 4,
            JDSectionType.closing.value: 5,
        }

        sorted_items = sorted(
            unique_items,
            key=lambda x: (
                stage_priority.get(getattr(x, "stage_key", "technical"), 2),
                section_priority.get(x.section_type, 99),
                -x.difficulty,
            ),
        )

        final_items: list[ScriptItem] = []
        for index, item in enumerate(sorted_items, start=1):
            final_items.append(
                ScriptItem(
                    order_index=index,
                    section_type=item.section_type,
                    competency_name=item.competency_name,
                    question_text=item.question_text,
                    rationale=item.rationale,
                    difficulty=item.difficulty,
                    expected_signals=item.expected_signals,
                    red_flags=item.red_flags,
                    sample_good_answer=item.sample_good_answer,
                    follow_up_probes=item.follow_up_probes,
                    stage_key=getattr(item, "stage_key", "technical"),
                    subtype=getattr(item, "subtype", "domain_knowledge"),
                    jd_evidence_ids=getattr(item, "jd_evidence_ids", []),
                    source=getattr(item, "source", "generated"),
                )
            )

        script_id = f"script_{uuid.uuid4().hex[:12]}"
        return InterviewScript(
            script_id=script_id,
            total_questions=len(final_items),
            estimated_minutes=blueprint.total_duration_minutes,
            items=final_items,
        )


class QualityGateValidator:
    @staticmethod
    def validate_pools(
        pools: dict[str, list[ScriptItem]],
        analysis: JobAnalysis,
    ) -> tuple[bool, list[str], float]:
        """
        Kiểm định chất lượng bộ đề theo cơ chế fail-closed.
        Trả về (passed, warnings, quality_score).
        Nếu không đạt tiêu chuẩn tối thiểu, passed = False (KHÔNG cho phép xuất bản COMPLETED).
        """
        warnings: list[str] = []
        score = 1.0

        warmup_items = pools.get("warmup", [])
        tech_items = pools.get("technical", [])
        closing_items = pools.get("closing", [])

        # 1. Stage availability
        if len(warmup_items) == 0:
            warnings.append("Thiếu câu hỏi chặng Khởi động (warmup).")
            score -= 0.2
        if len(tech_items) < 3:
            warnings.append("Chặng Chuyên môn (technical) cần tối thiểu 3 câu hỏi.")
            score -= 0.4
        if len(closing_items) == 0:
            warnings.append("Thiếu câu hỏi chặng Kết thúc (closing).")
            score -= 0.1

        total_questions = len(warmup_items) + len(tech_items) + len(closing_items)
        if total_questions < 5:
            warnings.append(f"Tổng số câu hỏi của bộ đề ({total_questions}) quá ít, chưa đủ cho buổi phỏng vấn tiêu chuẩn.")
            score -= 0.2

        # 2. Evidence coverage check
        all_items = warmup_items + tech_items + closing_items
        evidence_linked_count = sum(1 for item in all_items if getattr(item, "jd_evidence_ids", []))
        evidence_ratio = 0.0
        if all_items:
            evidence_ratio = evidence_linked_count / len(all_items)
            if evidence_ratio < 0.4:
                warnings.append(f"Tỷ lệ câu hỏi liên kết trực tiếp với bằng chứng JD thấp ({int(evidence_ratio * 100)}%).")
                score -= 0.2

        # 3. Role / Seniority check
        if not analysis.job_title or len(analysis.job_title.strip()) < 3:
            warnings.append("Chức danh công việc chưa rõ ràng, cần ứng viên xem xét lại.")
            score -= 0.3

        if analysis.seniority == "unknown":
            warnings.append("JD chưa xác định được cấp độ kinh nghiệm (seniority). Ứng viên nên chọn cấp độ trước khi bắt đầu.")
            # This is a warning for review, not completely blocking if questions are good
            score -= 0.1

        # 4. Fail-closed decision:
        # Crucial requirements: Must have at least 1 warmup, at least 3 technical questions, and at least 5 total questions.
        passed = (len(tech_items) >= 3 and len(warmup_items) >= 1 and total_questions >= 4 and score >= 0.5 and evidence_ratio >= 0.4)
        final_score = max(0.0, min(1.0, round(score, 2)))

        return passed, warnings, final_score

    @staticmethod
    def validate_script(
        script: InterviewScript,
        analysis: JobAnalysis,
    ) -> tuple[bool, list[str]]:
        """Hàm legacy hỗ trợ pipeline cũ."""
        warnings: list[str] = []
        if script.total_questions < 4:
            warnings.append("Tổng số câu hỏi ít hơn khuyến nghị (tối thiểu 4 câu).")

        combined_text = " ".join(
            (item.question_text + " " + item.rationale + " " + " ".join(item.expected_signals)).lower()
            for item in script.items
        )

        matched_skills = [
            skill for skill in analysis.required_skills
            if re.search(r"\b" + re.escape(skill.lower()) + r"\b", combined_text)
        ]

        if analysis.required_skills:
            coverage_pct = len(matched_skills) / len(analysis.required_skills)
            if coverage_pct < 0.3:
                warnings.append(f"Độ phủ kỹ năng bắt buộc đạt {int(coverage_pct * 100)}%. Có thể bổ sung thêm câu hỏi chuyên sâu.")

        passed = len(warnings) == 0 and script.total_questions >= 4
        return passed, warnings
