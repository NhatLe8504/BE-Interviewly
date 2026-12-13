from __future__ import annotations

import asyncio
import json
import math
import re
from typing import AsyncIterator
import httpx

from ...application.voice.ports import LLMVoiceStreamPort
from ...application.evaluation.ports import RubricEvaluationData, RubricEvaluatorPort
from ...application.interview.ports import LLMInterviewerPort
from .prompt_templates import (
    build_follow_up_user_prompt,
    build_interviewer_system_prompt,
    build_rubric_evaluator_system_prompt,
    build_rubric_evaluator_user_prompt,
)



def _extract_json_data(text: str) -> dict:
    if not text:
        return {}
    clean = text.strip()
    try:
        return json.loads(clean)
    except Exception:
        pass
    m = re.search(r"`(?:json)?\s*(\{.*?\})\s*`", clean, re.DOTALL)
    if m:
        try:
            return json.loads(m.group(1))
        except Exception:
            pass
    m = re.search(r"(\{.*\})", clean, re.DOTALL)
    if m:
        try:
            return json.loads(m.group(1))
        except Exception:
            pass
    return {}
class OpenAILLMAdapter(LLMInterviewerPort, RubricEvaluatorPort, LLMVoiceStreamPort):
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

    def _resolved_model(self, api_key: str | None = None, model: str | None = None) -> str:
        """Resolve active model name, mapping legacy or empty names to the unified Groq Qwen model."""
        active_key = self.api_key if api_key is None else api_key
        active_model = self.model if model is None else model
        if active_key.startswith("gsk_") and ("deepseek" in active_model or not active_model):
            return "qwen/qwen3.8-27b"
        if "deepseek-v4-flash-0731" in active_model:
            return active_model.replace(":free", "")
        return active_model or "qwen/qwen3.8-27b"

    def _provider_candidates(self) -> list[tuple[str, str, str]]:
        candidates = [(self.api_key, self.model, self.base_url)]
        if self.fallback_api_key and self.fallback_api_key != self.api_key:
            candidates.append((self.fallback_api_key, self.fallback_model, self.fallback_base_url))
        return [(k, m, u) for k, m, u in candidates if k]

    def generate_first_question(
        self, role: str, level: str, language: str = "vi",
    ) -> str:
        if not self.api_key:
            if language == "vi":
                return f"Chào bạn, rất vui được gặp bạn trong buổi phỏng vấn vị trí {role} ({level}). Bạn có thể giới thiệu ngắn gọn về bản thân và một dự án tiêu biểu mà bạn tự hào nhất không?"
            return f"Hello, welcome to this interview for {role} ({level}). Could you briefly introduce yourself and describe a project you are most proud of?"

        system = build_interviewer_system_prompt(role=role, level=level, language=language)
        user = "Hãy đặt câu hỏi mở đầu buổi phỏng vấn cho ứng viên."
        try:
            return self._chat_completion([
                {"role": "system", "content": system},
                {"role": "user", "content": user},
            ])
        except Exception:
            if language == "vi":
                return f"Chào bạn, rất vui được gặp bạn trong buổi phỏng vấn vị trí {role} ({level}). Bạn có thể giới thiệu ngắn gọn về bản thân và một dự án tiêu biểu mà bạn tự hào nhất không?"
            return f"Hello, welcome to this interview for {role} ({level}). Could you briefly introduce yourself and describe a project you are most proud of?" 

    def generate_follow_up(
        self,
        history: list[dict[str, str]],
        last_question: str,
        last_answer: str,
        turn_number: int,
        role: str,
        level: str,
        language: str = "vi",
        is_final_turn: bool = False,
        seed_intent: str | None = None,
    ) -> str:
        if not self.api_key:
            if is_final_turn:
                return "Cảm ơn bạn rất nhiều vì đã chia sẻ rất chi tiết. Buổi phỏng vấn đã hoàn tất, bạn có câu hỏi nào dành cho công ty chúng tôi không?"
            return f"Ở câu hỏi trước bạn có nhắc đến '{last_answer[:40]}...'. Bạn có thể giải thích sâu hơn về giải pháp kỹ thuật cụ thể và khó khăn lớn nhất bạn gặp phải khi triển khai phần này không?"

        system = build_interviewer_system_prompt(role=role, level=level, language=language)
        user = build_follow_up_user_prompt(
            history=history,
            last_question=last_question,
            last_answer=last_answer,
            turn_number=turn_number,
            is_final_turn=is_final_turn,
            seed_intent=seed_intent,
        )
        messages = [{"role": "system", "content": system}]
        messages.extend(history[-6:])
        messages.append({"role": "user", "content": user})
        try:
            return self._chat_completion(messages)
        except Exception:
            if is_final_turn:
                return "Cảm ơn bạn rất nhiều vì đã chia sẻ rất chi tiết. Buổi phỏng vấn đã hoàn tất, bạn có câu hỏi nào dành cho công ty chúng tôi không?"
            return f"Ở câu hỏi trước bạn có nhắc đến '{last_answer[:40]}...'. Bạn có thể giải thích sâu hơn về giải pháp kỹ thuật cụ thể và khó khăn lớn nhất bạn gặp phải khi triển khai phần này không?" 

    async def stream_question(
        self,
        prompt: str,
        system_prompt: str | None = None,
    ) -> AsyncIterator[str]:
        if not self.api_key:
            # Emulate token streaming
            tokens = prompt.split(" ")
            for token in tokens:
                yield token + " "
                await asyncio.sleep(0.04)
            return

        messages = []
        if system_prompt:
            messages.append({"role": "system", "content": system_prompt})
        messages.append({"role": "user", "content": prompt})

        for api_key, model, base_url in self._provider_candidates():
            headers = {
                "Authorization": f"Bearer {api_key}",
                "Content-Type": "application/json",
                "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36",
                "HTTP-Referer": "https://interviewly.ai",
                "X-Title": "Interviewly AI Coach",
            }
            payload = {
                "model": self._resolved_model(api_key, model),
                "messages": messages,
                "stream": True,
                "temperature": 0.7,
            }
            try:
                emitted = False
                async with httpx.AsyncClient(timeout=30.0) as client:
                    async with client.stream(
                        "POST",
                        f"{base_url}/chat/completions",
                        headers=headers,
                        json=payload,
                    ) as response:
                        response.raise_for_status()
                        async for line in response.aiter_lines():
                            if line.startswith("data: "):
                                data_str = line[6:].strip()
                                if data_str == "[DONE]":
                                    break
                                try:
                                    chunk = json.loads(data_str)
                                    delta = chunk["choices"][0]["delta"].get("content", "")
                                    if delta:
                                        emitted = True
                                        yield delta
                                except Exception:
                                    continue
                if emitted:
                    return
            except Exception:
                continue

    def evaluate(
        self,
        question: str,
        answer: str,
        role: str = "Software Engineer",
        level: str = "fresher",
        language: str = "vi",
        question_type: str | None = None,
        reference_question: str | None = None,
        competency: str | None = None,
        expected_signals: tuple[str, ...] = (),
        previous_answers: tuple[str, ...] = (),
    ) -> RubricEvaluationData:
        from ...domain.answer_framework import answer_framework

        is_behavioral = answer_framework(question_type) == "star"
        if not self.api_key:
            raise RuntimeError("Rubric evaluator is not configured")

        system = build_rubric_evaluator_system_prompt(language=language, question_type=question_type)
        user = build_rubric_evaluator_user_prompt(
            question=question, answer=answer, role=role, level=level, question_type=question_type,
            reference_question=reference_question, competency=competency,
            expected_signals=expected_signals, previous_answers=previous_answers,
        )
        resp_text = self._chat_completion(
            messages=[{"role": "system", "content": system}, {"role": "user", "content": user}],
            response_format={"type": "json_object"},
        )
        try:
            data = json.loads(resp_text)
            if not isinstance(data, dict):
                raise ValueError("Rubric response must be an object")
            scores = [data[key] for key in ("clarity_score", "structure_score", "evidence_score")]
            if any(type(score) not in (int, float) or not math.isfinite(score) or not 0 <= score <= 100 for score in scores):
                raise ValueError("Rubric scores must be finite numbers between 0 and 100")
            if not isinstance(data.get("feedback"), str) or not data["feedback"].strip():
                raise ValueError("Rubric feedback is required")
            star = data.get("star_analysis", {}) if is_behavioral else {}
            if not isinstance(star, dict) or (is_behavioral and any(
                type(star.get(key)) is not bool for key in ("situation", "task", "action", "result")
            )):
                raise ValueError("Invalid STAR analysis")
            sample = data.get("sample_better_answer") or ""
            if not isinstance(sample, str):
                raise ValueError("Invalid answer example")
            return RubricEvaluationData(
                clarity_score=float(scores[0]),
                structure_score=float(scores[1]),
                evidence_score=float(scores[2]),
                star_analysis=star,
                feedback=data["feedback"].strip(),
                sample_better_answer=sample,
            )
        except (KeyError, TypeError, ValueError) as exc:
            raise ValueError("Invalid rubric evaluator response") from exc

    def _chat_completion(
        self, messages: list[dict[str, str]], response_format: dict | None = None,
        max_tokens: int = 1200,
    ) -> str:
        import logging

        logger = logging.getLogger(__name__)
        last_exc: Exception | None = None
        for api_key, model, base_url in self._provider_candidates():
            resolved_model = self._resolved_model(api_key, model)
            is_deepseek = "deepseek.com" in base_url
            headers = {
                "Authorization": f"Bearer {api_key}",
                "Content-Type": "application/json",
                "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36",
            }
            payload: dict = {
                "model": resolved_model,
                "messages": messages,
                "temperature": 0.1,
                "max_tokens": max_tokens,
            }
            if is_deepseek:
                payload["thinking"] = {"type": "disabled"}
            if response_format:
                payload["response_format"] = response_format

            try:
                with httpx.Client(timeout=45.0) as client:
                    resp = client.post(
                        f"{base_url}/chat/completions",
                        headers=headers,
                        json=payload,
                    )
                    if resp.status_code == 400 and "response_format" in payload:
                        del payload["response_format"]
                        resp = client.post(
                            f"{base_url}/chat/completions",
                            headers=headers,
                            json=payload,
                        )
                    resp.raise_for_status()
                    data = resp.json()
                    content = (data["choices"][0]["message"].get("content") or "").strip()
                    content = re.sub(r"<think>.*?</think>", "", content, flags=re.DOTALL).strip()
                    if not content:
                        raise ValueError(f"Empty content from LLM provider {base_url} ({resolved_model})")
                    return content
            except Exception as exc:
                logger.warning("LLM provider %s (%s) failed, trying fallback: %s", base_url, resolved_model, exc)
                last_exc = exc
                continue
        if last_exc is not None:
            raise last_exc
        raise RuntimeError("No LLM API key configured")

    async def stream_ai_tokens(
        self, messages: list[dict[str, str]],
    ) -> AsyncIterator[str]:
        if not self.api_key:
            sample_text = (
                "Cảm ơn câu trả lời của bạn. Tôi thấy bạn có kinh nghiệm với vấn đề vừa rồi. "
                "Bạn có thể giải thích thêm về cách bạn đo lường hiệu năng thực tế không? "
                "Điều đó sẽ giúp tôi đánh giá rõ hơn năng lực của bạn."
            )
            for word in sample_text.split(" "):
                yield word + " "
                await asyncio.sleep(0.01)
            return

        for api_key, model, base_url in self._provider_candidates():
            headers = {
                "Authorization": f"Bearer {api_key}",
                "Content-Type": "application/json",
            }
            payload = {
                "model": self._resolved_model(api_key, model),
                "messages": messages,
                "stream": True,
                "temperature": 0.7,
            }
            try:
                emitted = False
                async with httpx.AsyncClient(timeout=30.0) as client:
                    async with client.stream(
                        "POST",
                        f"{base_url}/chat/completions",
                        headers=headers,
                        json=payload,
                    ) as response:
                        response.raise_for_status()
                        async for line in response.aiter_lines():
                            if line.startswith("data: "):
                                data_str = line[6:].strip()
                                if data_str == "[DONE]":
                                    break
                                try:
                                    chunk = json.loads(data_str)
                                    delta = chunk["choices"][0]["delta"].get("content", "")
                                    if delta:
                                        emitted = True
                                        yield delta
                                except Exception:
                                    continue
                if emitted:
                    return
            except Exception:
                continue



    def evaluate_text_essay(
        self,
        question_text: str,
        sample_answer: str,
        answer_text: str,
        role_name: str = "Software Engineer",
        level: str = "junior",
        language: str = "vi",
        question_type: str | None = None,
    ) -> dict[str, Any]:
        """
        Pure Text Essay Evaluation (35% max) via OpenRouter DeepSeek:
        Compares candidate written answer against benchmark sample_answer using STAR framework.
        """
        from ...domain.answer_framework import answer_framework

        framework = answer_framework(question_type)
        if framework != "star":
            criteria = {
                "technical": "technical correctness, reasoning, trade-offs and verification",
                "situational": "constraints, alternatives, decision and risk management",
                "generic": "relevance, clarity and sound reasoning",
            }[framework]
            fallback = {
                "text_score": 0.0,
                "text_feedback": "Chưa thể đánh giá nội dung trả lời; vui lòng thử lại sau.",
                "text_improvements": [],
                "text_strengths": [],
                "star_breakdown": None,
                "sample_better_answer": "",
                "answer_framework": framework,
            }
            if not answer_text.strip():
                return {**fallback, "text_feedback": "Bạn chưa nhập câu trả lời."}
            if not self.api_key:
                return fallback
            prompt = (
                f"Evaluate this {framework} interview answer for {role_name} ({level}). "
                f"Question: {question_text}\nReference: {sample_answer}\nAnswer: {answer_text}\n"
                f"Criteria: {criteria}. Do not require STAR or a past experience. "
                "Return only JSON: text_score (0-35), text_feedback, text_improvements (list), "
                "text_strengths (list), sample_better_answer."
            )
            try:
                response = self._chat_completion([{"role": "user", "content": prompt}])
                result = _extract_json_data(response)
                if "text_score" in result:
                    return {**fallback, **result, "star_breakdown": None, "answer_framework": framework,
                            "text_score": max(0.0, min(35.0, float(result["text_score"])))}
            except Exception:
                pass
            return fallback

        clean_text = re.sub(
            r"•?\s*(Tình huống|Nhiệm vụ|Hành động|Kết quả|Situation|Task|Action|Result)\s*(\([^)]*\))?:?",
            "",
            answer_text,
            flags=re.IGNORECASE,
        ).strip()
        actual_words = len(re.findall(r"\w+", clean_text))

        prompt = f"""Bạn là Giám khảo Phỏng vấn AI chuyên gia cấp cao. Hãy chấm điểm PHẦN THI TỰ LUẬN THEO KHUNG STAR (Thang điểm: 0.0 - 35.0đ):

【THÔNG TIN CÂU HỎI & ĐÁP ÁN MẪU BENCHMARK】
- Vị trí: {role_name} (Level: {level})
- Câu hỏi phỏng vấn: {question_text}
- Câu trả lời mẫu chuẩn benchmark theo khung STAR:
"{sample_answer or 'Áp dụng khung STAR: Bối cảnh tình huống (S), nhiệm vụ cụ thể (T), hành động kỹ thuật (A), và kết quả số liệu định lượng (R).'}"

【BÀI VIẾT THỰC TẾ CỦA ỨNG VIÊN】
"{answer_text}"
(Số từ thực tế loại bỏ tiêu đề mẫu: {actual_words} từ)

【QUY TẮC CHẤM ĐIỂM TỰ LUẬN (0.0 - 35.0đ)】:
1. So sánh trực tiếp với câu trả lời mẫu benchmark:
   - ĐẶC BIỆT: Nếu ứng viên chưa nhập nội dung, chỉ để lại tiêu đề mẫu gợi ý (Situation, Task, Action, Result) hoặc viết quá ngắn/vô nghĩa (< 15 từ) -> Điểm Tự luận BẮT BUỘC từ 0.0 - 5.0đ!
   - Nếu bài viết có bối cảnh (S), nhiệm vụ (T), hành động kỹ thuật (A) và kết quả số liệu (R) -> 18.0 - 35.0đ.
2. Bóc tách 4 thành tố STAR (thang điểm 0 - 10đ cho mỗi thành tố).
3. Nhận xét tự luận: Nhận xét sắc sảo về logic và chuyên môn.
   - Nếu điểm < 28đ: Đưa ra 2-3 gợi ý cải thiện kỹ thuật cụ thể.
   - Nếu điểm >= 28đ: Khen ngợi cấu trúc và dẫn chứng.
   - TUYỆT ĐỐI KHÔNG nhận xét về giọng nói, phát âm hay nhịp thở ở phần này.

BẮT BUỘC TRẢ VỀ DUY NHẤT MỘT CHUỖI JSON HỢP LỆ (KHÔNG KÈM TEXT NGOÀI JSON):
{{
  "text_score": <float 0.0 - 35.0>,
  "text_feedback": "<Nhận xét súc tích, chi tiết về cấu trúc và giải pháp bài viết STAR>",
  "feedback": "<Nhận xét giống text_feedback>",
  "text_improvements": ["<Gợi ý cải thiện 1>", "<Gợi ý cải thiện 2>"],
  "improvements": ["<Gợi ý giống text_improvements>"],
  "text_strengths": ["<Khen ngợi nếu làm tốt>"],
  "strengths": ["<Khen ngợi giống text_strengths>"],
  "star_breakdown": {{
    "situation_score": <int 0-10>,
    "situation_feedback": "<Nhận xét S>",
    "task_score": <int 0-10>,
    "task_feedback": "<Nhận xét T>",
    "action_score": <int 0-10>,
    "action_feedback": "<Nhận xét A>",
    "result_score": <int 0-10>,
    "result_feedback": "<Nhận xét R>"
  }},
  "sample_better_answer": "<Gợi ý câu trả lời mẫu tối ưu>"
}}"""

        if not self.api_key:
            return {
                "text_score": 0.0 if actual_words == 0 else min(35.0, max(2.0, actual_words * 0.4)),
                "text_feedback": "Chưa nhập nội dung tự luận." if actual_words == 0 else "Bài viết có cấu trúc STAR.",
                "text_improvements": ["Cần trình bày chi tiết theo khung STAR."] if actual_words < 20 else [],
                "text_strengths": ["Đã bước đầu áp dụng khung STAR."] if actual_words >= 15 else [],
                "star_breakdown": {
                    "situation_score": 0 if actual_words == 0 else 5,
                    "situation_feedback": "Chưa có nội dung." if actual_words == 0 else "Bối cảnh cơ bản.",
                    "task_score": 0 if actual_words == 0 else 5,
                    "task_feedback": "Chưa có nội dung." if actual_words == 0 else "Nhiệm vụ cơ bản.",
                    "action_score": 0 if actual_words == 0 else 5,
                    "action_feedback": "Chưa có nội dung." if actual_words == 0 else "Hành động cơ bản.",
                    "result_score": 0 if actual_words == 0 else 5,
                    "result_feedback": "Chưa có nội dung." if actual_words == 0 else "Kết quả cơ bản.",
                },
                "sample_better_answer": "",
            }

        system_prompt = "Bạn là Giám khảo Phỏng vấn AI cấp cao. Do NOT generate long thinking or reasoning tokens. BẮT BUỘC chỉ sử dụng TIẾNG VIỆT CHUẨN MỰC 100%, ngữ pháp tự nhiên. TUYỆT ĐỐI KHÔNG sử dụng chữ Hán, từ ngoại lai hay ký tự lạ."
        try:
            resp_text = self._chat_completion([
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": prompt}
            ])
            data = _extract_json_data(resp_text)
            if data and "text_score" in data:
                return data
        except Exception as err:
            print("Text essay evaluation error:", err)

        return {
            "text_score": 0.0 if actual_words == 0 else min(35.0, max(2.0, actual_words * 0.35)),
            "text_feedback": "Chưa có nội dung tự luận đầy đủ." if actual_words < 15 else "Bài viết có phân đoạn ý.",
            "text_improvements": ["Bổ sung dẫn chứng số liệu định lượng."],
            "text_strengths": [],
            "star_breakdown": {
                "situation_score": 1, "situation_feedback": "Quá ngắn.",
                "task_score": 1, "task_feedback": "Quá ngắn.",
                "action_score": 1, "action_feedback": "Quá ngắn.",
                "result_score": 0, "result_feedback": "Thiếu số liệu.",
            },
            "sample_better_answer": "",
        }

    def evaluate_voice_delivery(
        self,
        question: str,
        transcript: str,
        delivery_metrics: dict[str, Any],
        sample_answer: str = "",
        role_name: str = "Software Engineer",
        language: str = "vi",
        question_type: str | None = None,
    ) -> dict[str, Any]:
        from ...domain.answer_framework import answer_framework

        framework = answer_framework(question_type)
        if framework != "star":
            if not transcript.strip() or not self.api_key:
                return {"voice_score": 0.0, "voice_max": 50.0,
                        "feedback": "Chưa thể đánh giá câu trả lời nói; vui lòng thử lại sau.",
                        "strengths": [], "improvements": [], "answer_framework": framework}
            criteria = {
                "technical": "correct technical explanation, trade-offs and verification",
                "situational": "constraints, options, decision and risks",
                "generic": "relevance, reasoning and clarity",
            }[framework]
            prompt = (
                f"Evaluate this spoken interview answer: question={question}; answer={transcript}; "
                f"reference={sample_answer}; criteria={criteria}. Do not require STAR or a past experience. "
                "Return JSON with voice_score (0-50), feedback, strengths (list), improvements (list)."
            )
            try:
                data = _extract_json_data(self._chat_completion([{"role": "user", "content": prompt}]))
                if "voice_score" in data:
                    return {**data, "voice_score": max(0.0, min(50.0, float(data["voice_score"]))),
                            "voice_max": 50.0, "answer_framework": framework}
            except Exception:
                pass
            return {"voice_score": 0.0, "voice_max": 50.0,
                    "feedback": "Chưa thể đánh giá câu trả lời nói; vui lòng thử lại sau.",
                    "strengths": [], "improvements": [], "answer_framework": framework}

        duration_sec = delivery_metrics.get("durationMs", 0) / 1000.0
        wpm = delivery_metrics.get("activeSpeechWpm", 0) or delivery_metrics.get("elapsedWpm", 0)
        filler_count = delivery_metrics.get("fillerCount", 0)
        fillers = [f["text"] for f in delivery_metrics.get("fillers", []) if not f.get("isPossibleFiller")]
        pauses = delivery_metrics.get("longPauseCount", 0)
        reps = delivery_metrics.get("repetitionCount", 0)
        clean_tr = (transcript or "").strip()
        words = [w for w in clean_tr.lower().split() if w]
        word_count = len(words)

        # 1. Build Verbal Descriptions for 4 Speech & Rhythm Metrics
        pace_label = f"{int(wpm)} WPM"
        if wpm >= 110 and wpm <= 165:
            wpm_desc = f"Tốc độ phát biểu {int(wpm)} WPM đạt chuẩn mực phỏng vấn (110 - 165 WPM), thể hiện sự đĩnh đạc và giúp người nghe dễ dàng theo dõi."
            pace_label += " (Chuẩn)"
        elif wpm > 165:
            wpm_desc = f"Tốc độ nói {int(wpm)} WPM là khá nhanh so với chuẩn phỏng vấn (110 - 165 WPM), dễ tạo cảm giác vội vã hoặc hồi hộp. Nên hít thở sâu, điều tiết nhịp nói chậm rãi và nhấn nhá rõ hơn vào các từ khóa kỹ thuật."
            pace_label += " (Nói nhanh)"
        elif wpm > 0:
            wpm_desc = f"Tốc độ nói {int(wpm)} WPM còn hơi chậm, bạn nên tăng dần sự lưu loát và tự tin để giữ được sự hào hứng của người nghe."
            pace_label += " (Hơi chậm)"
        else:
            wpm_desc = "Tốc độ phát biểu chưa được xác định rõ ràng."

        if pauses > 0:
            pause_desc = f"Có {pauses} lần dừng lâu trên 3 giây giữa các câu, làm gián đoạn mạch diễn đạt. Hãy phác thảo các ý chính trước khi nói để mạch diễn đạt liền mạch hơn."
        else:
            pause_desc = "Mạch nói được duy trì liên tục và liền mạch, không bị ngắt quãng bất thường."

        if filler_count >= 3:
            filler_desc = f"Xuất hiện {filler_count} từ đệm trong bài nói. Hãy tập thói quen im lặng ngắn (0.5s) thay vì dùng từ đệm ('ừm', 'thì là mà'...) khi chuyển ý."
        elif filler_count > 0:
            filler_desc = f"Xuất hiện {filler_count} từ đệm ở mức độ nhẹ, phát ngôn tương đối gọn gàng."
        else:
            filler_desc = "Khả năng làm chủ ngôn ngữ tốt, hoàn toàn không bị vấp từ đệm."

        if reps > 0:
            rep_desc = f"Có {reps} lần lặp lại từ ngữ khi diễn đạt. Hãy chú ý giữ bình tĩnh để câu từ dứt khoát ngay từ đầu."
        else:
            rep_desc = "Phát biểu gãy gọn, không bị lặp từ ngữ."

        metrics_verbal_review = (
            f"• Tốc độ nói: {wpm_desc}\n"
            f"• Quãng ngắt quãng: {pause_desc}\n"
            f"• Từ đệm: {filler_desc}\n"
            f"• Lặp từ ngữ: {rep_desc}"
        )

        # 2. Strict Check for Test Mic, Counting Numbers, or Empty Gibberish
        test_words = {
            "alo", "test", "mic", "thử", "nghe", "rõ", "không", "biết", "chịu", "chưa", "học", "chơi",
            "một", "hai", "ba", "bốn", "năm", "sáu", "bảy", "tám", "chín", "mười",
            "one", "two", "three", "four", "five", "six", "seven", "eight", "nine", "ten"
        }
        test_word_matches = sum(1 for w in words if w.isdigit() or w in test_words)
        test_ratio = (test_word_matches / word_count) if word_count > 0 else 1.0

        substantive_pattern = r"(sự cố|lỗi|production|fix|bug|bước|khắc phục|giải quyết|xử lý|sếp|team|log|rollback|incident|database|server|báo cáo|thông báo|khách hàng|hệ thống)"
        import re
        has_substantive = bool(re.search(substantive_pattern, clean_tr.lower()))

        # If transcript is counting numbers, testing mic, or pure refusal
        is_test_mic_or_refusal = (
            word_count == 0
            or (test_ratio >= 0.50 and not has_substantive)
            or (word_count < 7 and not has_substantive)
        )

        if is_test_mic_or_refusal:
            return {
                "voice_score": 0.0,
                "voice_max": 50.0,
                "pace_label": pace_label,
                "feedback": (
                    f"Nội dung phát biểu không đáp ứng yêu cầu câu hỏi phỏng vấn: Ứng viên chỉ thực hiện kiểm tra micro hoặc đếm số ('Alo', số đếm...), "
                    f"hoàn toàn không chia sẻ tình huống sự cố thực tế hay quy trình xử lý kỹ thuật nào. Do đó điểm nội dung bằng 0.\n\n"
                    f"Đánh giá chỉ số phát biểu & nhịp điệu:\n{metrics_verbal_review}\n\n"
                    f"Lưu ý: Kỹ năng phát âm không được tính điểm khi ứng viên không trả lời vào câu hỏi phỏng vấn."
                ),
                "strengths": [],
                "improvements": [
                    "Cần trả lời trực tiếp vào câu hỏi phỏng vấn, không sử dụng thời gian thi để đếm số hoặc thử mic.",
                    "Chuẩn bị tình huống thực tế và trình bày các bước giải quyết theo cấu trúc rõ ràng: Bối cảnh -> Hành động xử lý -> Kết quả."
                ],
            }

        # 3. Call Groq LLM for In-depth Technical, Structure & Speech Evaluation
        if self.api_key and word_count >= 5:
            prompt = f"""Bạn là Giám khảo Phỏng vấn Kỹ thuật AI cấp cao. Hãy chấm điểm và đưa ra nhận xét chuyên môn sắc sảo cho phần thi NÓI & TRẢ LỜI PHỎNG VẤN (Thang điểm 50đ):

【CÂU HỎI PHỎNG VẤN】:
{question}

【CÂU TRẢ LỜI MẪU THAM CHIẾU (BENCHMARK STAR)】:
"{sample_answer}"

【TRANSCRIPT ỨNG VIÊN PHÁT BIỂU THỰC TẾ】:
"{clean_tr}"

【CHỈ SỐ PHÁT BIỂU ĐO ĐƯỢC】:
- Thời lượng: {int(duration_sec)}s
- Tốc độ: {int(wpm)} WPM
- Từ đệm: {filler_count} lần
- Dừng lâu (>3s): {pauses} lần
- Lặp từ: {reps} lần

【NGUYÊN TẮC CHẤM ĐIỂM & ĐÁNH GIÁ (BẮT BUỘC TUÂN THỦ)】:
1. ĐỐI CHIẾU CÂU HỎI VÀ CÂU TRẢ LỜI MẪU:
   - Câu trả lời mẫu là chuẩn mực về độ sâu chuyên môn và cấu trúc STAR.
   - ỨNG VIÊN KHÔNG BẮT BUỘC phải gặp đúng sự cố giống câu trả lời mẫu. Nếu ứng viên chia sẻ một sự cố thực tế khác (như lỗi database, tràn ram, nghẽn mạng, lỗi thanh toán...), nhưng đúng trọng tâm câu hỏi và có hướng giải quyết hợp lý -> Hãy cho điểm tốt theo chất lượng thực tế (từ 25 đến 45/50đ).
2. ĐÁNH GIÁ FORMAT VÀ ĐỘ CHUYÊN NGHIỆP CỦA CÂU TRẢ LỜI:
   - Format tốt: Có mở đầu (bối cảnh sự cố), thân bài (các bước xử lý kỹ thuật logic, thông báo đội ngũ, rollback/hotfix), kết bài (kết quả và biện pháp phòng ngừa).
   - Format kém / nói linh tinh: Nếu nói lan man, không có quy trình kỹ thuật, nhảy cóc, câu từ ngô nghê -> Cho điểm thấp (dưới 15/50đ).
3. QUY TẮC TEST MIC / ĐẾM SỐ:
   - Nếu ứng viên chỉ đếm số hoặc thử mic mà không trả lời -> Điểm = 0đ! Tuyệt đối không cộng điểm phát âm cho bài đếm số.
4. BẮT BUỘC ĐÁNH GIÁ CHI TIẾT BẰNG LỜI VĂN CHO 4 CHỈ SỐ NHỊP ĐIỆU (Tốc độ {int(wpm)} WPM, Dừng lâu {pauses} lần, Từ đệm {filler_count} lần, Lặp từ {reps} lần).

BẮT BUỘC TRẢ VỀ DUY NHẤT 1 JSON HỢP LỆ THEO CẤU TRÚC (KHÔNG BỌC MARKDOWN):
{{
  "voice_score": 25.0,
  "voice_max": 50.0,
  "pace_label": "{pace_label}",
  "feedback": "Đoạn văn nhận xét chi tiết gồm: 1. Đánh giá nội dung và format câu trả lời (so sánh với yêu cầu câu hỏi & mẫu); 2. Đánh giá bằng lời văn cho 4 chỉ số nhịp điệu phát biểu.",
  "strengths": ["Điểm sáng chuyên môn hoặc phát âm 1", "Điểm sáng 2"],
  "improvements": ["Điểm cần cải thiện về format hoặc kỹ thuật 1", "Điểm cần cải thiện 2"]
}}"""
            system_prompt = "Bạn là Giám khảo Phỏng vấn AI cấp cao. BẮT BUỘC chỉ trả về duy nhất 1 JSON hợp lệ, sử dụng 100% tiếng Việt tự nhiên và chuẩn mực."
            try:
                resp = self._chat_completion([
                    {"role": "system", "content": system_prompt},
                    {"role": "user", "content": prompt}
                ])
                data = _extract_json_data(resp)
                if data and "voice_score" in data and "feedback" in data:
                    return data
            except Exception as e:
                pass

        # Fallback Calculation
        calc_score = 0.0
        fallback_content = (
            "Ứng viên đã phản xạ trả lời câu hỏi và nêu được những bước xử lý ban đầu. "
            "Để câu trả lời thuyết phục hơn, bạn nên xây dựng format rõ ràng theo khung STAR: "
            "nêu bối cảnh sự cố, các bước cô lập và sửa lỗi, kết quả định lượng và bài học rút ra."
        )

        return {
            "voice_score": calc_score,
            "voice_max": 50.0,
            "pace_label": pace_label,
            "feedback": f"{fallback_content}\n\nĐánh giá chỉ số phát biểu & nhịp điệu:\n{metrics_verbal_review}",
            "strengths": [
                f"Tốc độ phát biểu {int(wpm)} WPM rõ ràng.",
                "Chưa thể xác minh chất lượng câu trả lời nói."
            ],
            "improvements": [
                "Chuẩn bị format câu trả lời theo đúng khung STAR (Tình huống -> Nhiệm vụ -> Hành động -> Kết quả).",
                "Hạn chế quãng ngắt quãng và kiểm soát nhịp thở tự tin hơn."
            ],
        }

    def evaluate_multi_modal_question(
        self,
        question_text: str,
        sample_answer: str,
        text_answer: str,
        transcript: str,
        delivery_metrics: dict[str, Any],
        role_name: str = "Software Engineer",
        level: str = "junior",
        language: str = "vi",
    ) -> dict[str, Any]:
        """
        Comprehensive Multi-Modal Evaluation via Single LLM Call:
        Compares written text and spoken transcript against benchmark sample_answer,
        incorporating real speech delivery metrics (WPM, fillers, pauses, repetitions).
        """
        wpm = delivery_metrics.get("activeSpeechWpm") or delivery_metrics.get("elapsedWpm") or 0
        filler_count = delivery_metrics.get("fillerCount", 0)
        fillers = [f["text"] for f in delivery_metrics.get("fillers", []) if not f.get("isPossibleFiller")]
        fillers_str = ", ".join([f'"{f}"' for f in fillers[:5]]) if fillers else "Không có"
        pauses = delivery_metrics.get("longPauseCount", 0)
        pause_list = [f"{(p/1000.0):.1f}s" for p in delivery_metrics.get("pauseDurationsMs", []) if p >= 1200]
        pauses_str = ", ".join(pause_list[:5]) if pause_list else "Không có"
        reps = delivery_metrics.get("repetitionCount", 0)
        reps_list = delivery_metrics.get("repeatedPhrases", [])
        reps_str = ", ".join([f'"{r}"' for r in reps_list[:3]]) if reps_list else "Không có"
        duration_sec = int(delivery_metrics.get("durationMs", 0) / 1000.0)

        prompt = f"""Bạn là Giám khảo Phỏng vấn AI chuyên gia cấp cao (AI Interview Coach). Hãy chấm điểm và đưa ra nhận xét chuyên môn sắc sảo cho bài làm của ứng viên:

【THÔNG TIN CÂU HỎI & ĐÁP ÁN MẪU CHUẨN MỰC】
- Vị trí: {role_name} (Cấp độ: {level})
- Câu hỏi phỏng vấn: {question_text}
- Câu trả lời mẫu chuẩn benchmark theo khung STAR:
"{sample_answer or 'Áp dụng khung STAR: Nêu rõ bối cảnh tình huống (S), nhiệm vụ cụ thể (T), hành động kỹ thuật trực tiếp (A) và kết quả định lượng cụ thể (R).'}"

【BÀI LÀM THỰC TẾ CỦA ỨNG VIÊN】
1. Phần Tự luận STAR (Text):
"{text_answer or '(Ứng viên chưa viết câu trả lời)'}"

2. Phần Ghi âm giọng nói (Speech):
- Nội dung ứng viên đã phát biểu (STT Transcript):
"{transcript or '(Ứng viên chưa phát biểu hoặc micro không thu được tiếng)'}"
- Dữ liệu đo lường phát âm & lỗi ngập ngừng từ microphone:
  + Tốc độ nói: {wpm} WPM (Chuẩn phỏng vấn: 110 - 165 WPM)
  + Từ đệm / ậm ừ phát hiện: {filler_count} lần ({fillers_str})
  + Khoảng dừng suy nghĩ lâu (>1.2s): {pauses} lần ({pauses_str})
  + Lặp từ / nói lắp: {reps} lần ({reps_str})
  + Thời lượng phát biểu: {duration_sec} giây

【QUY TẮC CHẤM ĐIỂM NGHIÊM TÚC CỦA GIÁM KHẢO】
A. PHẦN TỰ LUẬN STAR (Thang điểm: 0.0 - 35.0đ):
   - So sánh ngữ nghĩa với câu trả lời mẫu benchmark:
     + NẾU ứng viên chưa điền nội dung, chỉ để lại tiêu đề mẫu (Situation, Task, Action, Result) hoặc viết quá ngắn/vô nghĩa (< 15 từ) -> Điểm Tự luận BẮT BUỘC từ 0.0 - 5.0đ!
     + NẾU bài viết có bối cảnh (S), nhiệm vụ (T), hành động kỹ thuật (A) và kết quả số liệu rõ ràng -> Chấm điểm tương xứng từ 15.0 - 35.0đ.
   - Bóc tách 4 thành tố STAR (thang điểm 0 - 10đ cho mỗi thành tố).
   - Nhận xét tự luận: Nhận xét ngắn gọn, chỉ ra điểm mạnh (nếu làm tốt) hoặc gợi ý cải thiện kỹ thuật (nếu điểm < 28đ). TUYỆT ĐỐI KHÔNG nhận xét về giọng nói hay nhịp thở ở phần này.

B. PHẦN GHI ÂM GIỌNG NÓI (Thang điểm: 0.0 - 50.0đ):
   - 1. Ngữ nghĩa nội dung phát biểu (0 - 25đ):
     + ĐẶC BIỆT CHÚ Ý: Nếu transcript cho thấy ứng viên nói "không biết", "không biết trả lời", "alo", "thử mic", "test", hoặc câu nói không có nội dung chuyên môn trả lời câu hỏi -> Điểm nội dung BẮT BUỘC = 0đ! Tổng điểm phần nói không được vượt quá 5.0/50.0đ!
     + Nếu ứng viên thực sự chia sẻ nội dung chuyên môn bám sát câu hỏi -> 12.0 - 25.0đ.
   - 2. Kỹ năng phát âm & Nhịp điệu (0 - 25đ):
     + Đánh giá dựa trên tốc độ WPM thực tế, mật độ từ đệm (fillers), các khoảng dừng suy nghĩ lâu và lặp từ.
   - Nhận xét giọng nói: Nhận xét trực tiếp về nội dung phát biểu và phong thái nói, chỉ rõ các lỗi ậm ừ/ngập ngừng hoặc khen ngợi sự lưu loát.

BẮT BUỘC TRẢ VỀ DUY NHẤT MỘT CHUỖI JSON HỢP LỆ (KHÔNG KÈM TEXT NGOÀI JSON):
{{
  "text_score": <float 0.0 - 35.0>,
  "text_feedback": "<Nhận xét súc tích về bài viết STAR>",
  "text_improvements": ["<Gợi ý cải thiện tự luận nếu điểm < 28đ>"],
  "text_strengths": ["<Khen ngợi tự luận nếu làm tốt>"],
  "star_breakdown": {{
    "situation_score": <int 0-10>,
    "situation_feedback": "<Nhận xét S>",
    "task_score": <int 0-10>,
    "task_feedback": "<Nhận xét T>",
    "action_score": <int 0-10>,
    "action_feedback": "<Nhận xét A>",
    "result_score": <int 0-10>,
    "result_feedback": "<Nhận xét R>"
  }},
  "voice_score": <float 0.0 - 50.0>,
  "voice_feedback": "<Nhận xét trực tiếp về nội dung phát biểu và phong thái nói, chỉ rõ lỗi ngập ngừng hoặc khen ngợi>",
  "voice_improvements": ["<Gợi ý cải thiện phát âm/nhịp điệu>"],
  "voice_strengths": ["<Khen ngợi phát âm nếu có>"],
  "sample_better_answer": "<Gợi ý câu trả lời mẫu tối ưu>"
}}"""

        if not self.api_key:
            # Fallback when no API key configured
            return {
                "text_score": 0.0 if len(text_answer.split()) < 15 else 20.0,
                "text_feedback": "Bài tự luận quá ngắn." if len(text_answer.split()) < 15 else "Bài viết có cấu trúc STAR.",
                "text_improvements": ["Cần viết chi tiết hơn."] if len(text_answer.split()) < 15 else [],
                "text_strengths": ["Đã áp dụng cấu trúc STAR."] if len(text_answer.split()) >= 15 else [],
                "star_breakdown": {
                    "situation_score": 2 if len(text_answer.split()) < 15 else 7,
                    "situation_feedback": "Nội dung ngắn.",
                    "task_score": 2 if len(text_answer.split()) < 15 else 7,
                    "task_feedback": "Nhiệm vụ cơ bản.",
                    "action_score": 2 if len(text_answer.split()) < 15 else 7,
                    "action_feedback": "Hành động cơ bản.",
                    "result_score": 1 if len(text_answer.split()) < 15 else 6,
                    "result_feedback": "Thiếu số liệu.",
                },
                "voice_score": 0.0 if not transcript.strip() else 3.0 if "không biết" in transcript.lower() else 30.0,
                "voice_feedback": "Chưa ghi âm câu trả lời." if not transcript.strip() else "Phát biểu đã được ghi nhận.",
                "voice_improvements": ["Cần tự tin trả lời."] if "không biết" in transcript.lower() else [],
                "voice_strengths": [],
                "sample_better_answer": "",
            }

        system_prompt = "Bạn là Giám khảo Phỏng vấn AI cấp cao. Do NOT generate long thinking or reasoning tokens. BẮT BUỘC chỉ sử dụng TIẾNG VIỆT CHUẨN MỰC 100%, ngữ pháp tự nhiên. TUYỆT ĐỐI KHÔNG sử dụng chữ Hán, từ ngoại lai hay ký tự lạ."
        try:
            resp_text = self._chat_completion([
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": prompt}
            ])
            data = _extract_json_data(resp_text)
            if data and "text_score" in data and "voice_score" in data:
                return data
        except Exception as err:
            print("Multi-modal evaluation LLM error:", err)

        return {
            "text_score": 0.0 if len(text_answer.split()) < 15 else 18.0,
            "text_feedback": "Bài viết chưa đủ nội dung theo khung STAR." if len(text_answer.split()) < 15 else "Bài viết có cấu trúc.",
            "text_improvements": ["Bổ sung dẫn chứng thực tế."],
            "text_strengths": [],
            "star_breakdown": {
                "situation_score": 2, "situation_feedback": "Quá ngắn.",
                "task_score": 2, "task_feedback": "Quá ngắn.",
                "action_score": 2, "action_feedback": "Quá ngắn.",
                "result_score": 1, "result_feedback": "Thiếu số liệu.",
            },
            "voice_score": 2.0 if "không biết" in transcript.lower() else (0.0 if not transcript.strip() else 25.0),
            "voice_feedback": "Ứng viên chưa trả lời câu hỏi chuyên môn." if "không biết" in transcript.lower() else "Đã ghi nhận phát biểu.",
            "voice_improvements": ["Tự tin chia sẻ kinh nghiệm."],
            "voice_strengths": [],
            "sample_better_answer": "",
        }

    def synthesize_overall_performance(
        self,
        session_title: str,
        evaluated_questions: list[dict[str, Any]],
        language: str = "vi",
    ) -> dict[str, Any]:
        scores = [float(q.get("total_score") or q.get("score") or 0.0) for q in evaluated_questions]
        avg_score = round(sum(scores) / len(scores), 1) if scores else 0.0

        if not self.api_key:
            return {
                "session_title": session_title,
                "average_score": avg_score,
                "overall_feedback": f"Bạn đã hoàn thành tốt bài luyện tập '{session_title}' với điểm trung bình {avg_score}/100đ. Phong thái trả lời tự tin, nắm chắc kiến thức chuyên môn.",
                "strengths": ["Tư duy logic theo cấu trúc STAR mạch lạc.", "Hoàn thành đầy đủ các hình thức kiểm tra."],
                "improvements": ["Bổ sung thêm số liệu định lượng về tác động dự án.", "Rèn luyện phát âm lưu loát hơn."],
                "career_readiness_verdict": "Sẵn sàng phỏng vấn (Interview Ready)" if avg_score >= 70 else "Cần rèn luyện thêm",
            }

        summary_lines = []
        for idx, q in enumerate(evaluated_questions, 1):
            summary_lines.append(
                f"Câu {idx}: {q.get('question_text', '')} | Điểm: {q.get('total_score', q.get('score', 0))}/100 "
                f"(Quiz: {q.get('quiz_score', 0)}, Text: {q.get('text_score', 0)}, Voice: {q.get('voice_score', 0)})"
            )

        prompt = f"""Bạn là Huấn luyện viên Phỏng vấn AI cao cấp (Interview Coach). Hãy tổng kết bài thi phỏng vấn:
Bài thi: {session_title}
Điểm trung bình: {avg_score}/100
Chi tiết từng câu:
{chr(10).join(summary_lines)}

Trả về DUY NHẤT một JSON hợp lệ:
{{
  "session_title": "{session_title}",
  "average_score": {avg_score},
  "overall_feedback": "Nhận xét tổng thể 2-3 câu về năng lực chuyên môn, phong thái và độ sẵn sàng nhận việc...",
  "strengths": ["Điểm mạnh nổi bật 1", "Điểm mạnh nổi bật 2"],
  "improvements": ["Điểm cần rèn luyện thêm 1", "Điểm cần rèn luyện thêm 2"],
  "career_readiness_verdict": "Sẵn sàng nhận việc (Job Ready)"
}}"""

        system_prompt = "Bạn là Giám khảo Phỏng vấn AI cấp cao. Do NOT generate long thinking or reasoning tokens. BẮT BUỘC chỉ sử dụng TIẾNG VIỆT CHUẨN MỰC 100%, ngữ pháp tự nhiên. TUYỆT ĐỐI KHÔNG sử dụng chữ Hán, từ ngoại lai hay ký tự lạ."
        try:
            resp = self._chat_completion([
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": prompt}
            ])
            data = _extract_json_data(resp)
            if data and "overall_feedback" in data:
                return data
        except Exception:
            pass

        return {
            "session_title": session_title,
            "average_score": avg_score,
            "overall_feedback": f"Bạn đã hoàn thành bài luyện tập '{session_title}' với điểm trung bình {avg_score}/100đ.",
            "strengths": ["Cấu trúc trả lời mạch lạc."],
            "improvements": ["Bổ sung số liệu định lượng vào kết quả."],
            "career_readiness_verdict": "Đạt chuẩn phỏng vấn" if avg_score >= 70 else "Cần rèn luyện thêm",
        }

    def summarize_context(self, messages: list[dict[str, str]]) -> str:
        """Compress interview conversation context using a short non-streaming completion."""
        if not self.api_key:
            return ""
        return self._chat_completion(messages, max_tokens=240)
