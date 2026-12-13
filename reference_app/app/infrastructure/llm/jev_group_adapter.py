from __future__ import annotations

from dataclasses import dataclass
import json
import logging
import math
import re
from typing import Any

from .jev_adapter import JevSystemOneAdapter

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class GroupJudgment:
    score: float
    clarity: float
    structure: float
    evidence: float
    feedback: str


# JEV API limits score criteria to at most 10 items (0..9), scaled to 0..10 internally.
_MAX_RAW_SCORE = 9.0
_CRITERIA = [
    "0: No meaningful response or evidence.",
    "1: Minimal relevant content with major gaps.",
    "2: Partial understanding with significant gaps.",
    "3: Basic understanding with weak explanation.",
    "4: Some relevant reasoning, limited support.",
    "5: Reasonable answer with partial evidence.",
    "6: Sound reasoning and useful concrete evidence.",
    "7: Clear, relevant, well-supported answer.",
    "8: Strong answer with concrete evidence and trade-offs.",
    "9: Exceptional depth and independently justified evidence.",
]


class JevGroupJudge:
    def __init__(self, api_key: str, api_url: str, model: str) -> None:
        self.client = JevSystemOneAdapter(api_key=api_key, api_url=api_url, model=model, timeout=20.0)

    def judge(self, item: dict, dialogue: list[dict[str, str]], language: str = "vi") -> GroupJudgment:
        if not self.client.is_available():
            raise RuntimeError("JEV is unavailable")
        questions = {
            name: {"type": "score", "criteria": _CRITERIA,
                   "instructions": instruction}
            for name, instruction in {
                "quality": "Rate the entire answer group, not individual acknowledgments. Judge correctness, relevance, demonstrated ability and justified alternatives. The sample answer is illustrative, never a required brand/tool; an equivalent justified solution earns full credit. Do not reward unsubstantiated claims.",
                "clarity": "Rate clarity across the entire group.",
                "structure": "Rate coherent reasoning across the entire group; do not require STAR for non-behavioral questions.",
                "evidence": "Rate concrete relevant evidence across the entire group.",
            }.items()
        }
        questions["response_kind"] = {
            "type": "choice",
            "instructions": "Classify the candidate's answer to the root question across the whole group. A short acknowledgment such as 'ok' without an answer is empty.",
            "criteria": {
                "substantive": "Relevant attempt to answer the root question.",
                "polite_decline": "No substantive answer, but explicitly declines respectfully.",
                "empty_or_rude": "No substantive answer, a bare acknowledgment, or a rude refusal.",
            },
        }
        body = self.client._post({
            "model": self.client.model,
            "state": {"script_question": item["question"], "purpose": item.get("rationale", ""),
                      "expected_signals": item.get("signals", []),
                      "illustrative_answer_not_required": item.get("sample_good_answer", ""),
                      "suggested_probes": item.get("follow_up_probes", []), "actual_dialogue": dialogue,
                      "language": language},
            "questions": questions,
        })
        answers = body.get("answers") if isinstance(body, dict) else None
        if not isinstance(answers, dict):
            raise ValueError("JEV returned no group scores")

        def score(key: str) -> float:
            answer = answers.get(key)
            if not isinstance(answer, dict) or answer.get("type") != "score":
                raise ValueError(f"Invalid JEV {key} score")
            value = answer.get("score")
            if (isinstance(value, bool) or not isinstance(value, (int, float))
                    or not math.isfinite(value) or not 0 <= value <= _MAX_RAW_SCORE):
                raise ValueError(f"Invalid JEV {key} score value: {value}")
            return round(min(max(float(value), 0.0), _MAX_RAW_SCORE) * 10.0 / _MAX_RAW_SCORE, 2)

        quality, clarity, structure, evidence = (score(key) for key in ("quality", "clarity", "structure", "evidence"))
        kind = answers.get("response_kind")
        choice = "substantive"
        if (isinstance(kind, dict) and kind.get("type") == "choice"
                and kind.get("choice") in ("substantive", "polite_decline", "empty_or_rude")):
            conf = kind.get("confidence")
            if isinstance(conf, (int, float)) and not isinstance(conf, bool) and conf >= 0.4:
                choice = kind["choice"]
        if choice == "polite_decline":
            quality = min(quality, 2.0)
            clarity, structure, evidence = 0.0, 0.0, 0.0
        elif choice == "empty_or_rude":
            quality = clarity = structure = evidence = 0.0
        return GroupJudgment(quality, clarity, structure, evidence, choice)


class LLMGroupJudgeFallback:
    """Fallback group scorer using OpenAILLMAdapter (DeepSeek primary -> Groq fallback) when JEV fails."""

    def __init__(self, llm: Any) -> None:
        self.llm = llm

    def judge(self, item: dict, dialogue: list[dict[str, str]], language: str = "vi") -> GroupJudgment:
        if self.llm is None or not hasattr(self.llm, "_chat_completion"):
            raise RuntimeError("Fallback LLM is unavailable")
        system_prompt = (
            "You are an objective technical interview evaluator. "
            "Evaluate the candidate's full answer group for the root question and return ONLY a JSON object with keys: "
            "score (0-10 float), clarity (0-10 float), structure (0-10 float), evidence (0-10 float), "
            "response_kind ('substantive' | 'polite_decline' | 'empty_or_rude'). "
            "Be fair and accurate. Give 0 for empty/non-answers."
        )
        user_prompt = json.dumps({
            "root_question": item.get("question", ""),
            "expected_signals": item.get("signals", []),
            "dialogue": dialogue,
            "language": language,
        }, ensure_ascii=False)
        raw = self.llm._chat_completion(
            [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_prompt},
            ],
            response_format={"type": "json_object"},
            max_tokens=400,
        )
        clean = re.sub(r"<think>.*?</think>", "", raw or "", flags=re.DOTALL).strip()
        m = re.search(r"(\{.*\})", clean, re.DOTALL)
        parsed = json.loads(m.group(1) if m else clean)
        if not isinstance(parsed, dict):
            raise ValueError("Invalid JSON from fallback LLM judge")

        def _clamp(val: Any) -> float:
            num = float(val)
            if not math.isfinite(num):
                raise ValueError("Non-finite score from fallback LLM")
            return round(min(max(num, 0.0), 10.0), 2)

        quality = _clamp(parsed.get("score", 0.0))
        clarity = _clamp(parsed.get("clarity", quality))
        structure = _clamp(parsed.get("structure", quality))
        evidence = _clamp(parsed.get("evidence", quality))
        choice = parsed.get("response_kind", "substantive")
        if choice not in ("substantive", "polite_decline", "empty_or_rude"):
            choice = "substantive"
        if choice == "polite_decline":
            quality = min(quality, 2.0)
            clarity = structure = evidence = 0.0
        elif choice == "empty_or_rude":
            quality = clarity = structure = evidence = 0.0
        return GroupJudgment(quality, clarity, structure, evidence, choice)
