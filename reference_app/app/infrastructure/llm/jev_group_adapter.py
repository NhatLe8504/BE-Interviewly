from __future__ import annotations

from dataclasses import dataclass
import math

from .jev_adapter import JevSystemOneAdapter


@dataclass(frozen=True)
class GroupJudgment:
    score: float
    clarity: float
    structure: float
    evidence: float
    feedback: str


_CRITERIA = [
    "0: No meaningful response or evidence.",
    "1: Minimal relevant content.",
    "2: Partial understanding with major gaps.",
    "3: Basic understanding with weak explanation.",
    "4: Some relevant reasoning, limited support.",
    "5: Reasonable answer with partial evidence.",
    "6: Sound reasoning and useful evidence.",
    "7: Clear, relevant, well-supported answer.",
    "8: Strong answer with concrete evidence and trade-offs.",
    "9: Excellent, verified reasoning and outcomes.",
    "10: Exceptional depth and independently justified evidence.",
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
            confidence = answer.get("confidence")
            if (isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value)
                    or not 0 <= value <= 10 or isinstance(confidence, bool)
                    or not isinstance(confidence, (int, float)) or not math.isfinite(confidence)
                    or confidence < 0.6):
                raise ValueError(f"Unreliable JEV {key} score")
            return float(value)

        quality, clarity, structure, evidence = (score(key) for key in ("quality", "clarity", "structure", "evidence"))
        kind = answers.get("response_kind")
        if (not isinstance(kind, dict) or kind.get("type") != "choice"
                or kind.get("choice") not in ("substantive", "polite_decline", "empty_or_rude")
                or not isinstance(kind.get("confidence"), (int, float))
                or kind["confidence"] < 0.6):
            raise ValueError("Unreliable JEV response classification")
        if kind["choice"] == "polite_decline":
            quality = min(quality, 2.0)
            clarity, structure, evidence = 0.0, 0.0, 0.0
        elif kind["choice"] == "empty_or_rude":
            quality = clarity = structure = evidence = 0.0
        return GroupJudgment(quality, clarity, structure, evidence, kind["choice"])
