from __future__ import annotations

import asyncio
import uuid

import pytest

from app.application.jd_interview.analyzer_service import InterviewPlannerService
from app.application.jd_interview.question_generator import ParallelQuestionGenerator
from app.domain.jd_interview import JDEvidence, JobAnalysis, ScriptItem
from app.infrastructure.queue.groq_limiter import GroqRateLimited


def test_rate_limited_batch_resumes_without_regenerating_saved_questions(monkeypatch):
    analysis = JobAnalysis(
        job_title="Backend Developer", seniority="mid", responsibilities=["Build APIs"],
        required_skills=["Python", "API"], professional_domain="Software Development",
        evidence=[JDEvidence(id="e1", quote="Build APIs")],
    )
    blueprint = InterviewPlannerService.build_blueprint(analysis, total_duration_minutes=45)
    generator = ParallelQuestionGenerator(api_key="test")
    snapshots = []
    calls = []
    fail_technical = True

    async def fake_batch(**kwargs):
        nonlocal fail_technical
        stage = kwargs["stage_key"]
        batch_index = kwargs["batch_index"]
        calls.append((stage, batch_index))
        if stage == "technical" and fail_technical:
            fail_technical = False
            raise GroqRateLimited(75)
        return [ScriptItem(
            order_index=number + 1, section_type="introduction" if stage == "warmup" else stage,
            competency_name="JD", question_text=f"{stage} {uuid.uuid5(uuid.NAMESPACE_DNS, str((stage, batch_index, number))).hex[:24]}?",
            rationale="JD", difficulty=3, expected_signals=["evidence"], red_flags=[],
            stage_key=stage, subtype="introduction" if stage == "warmup" else "domain_knowledge",
            jd_evidence_ids=["e1"],
        ) for number in range(kwargs["question_count"])]

    async def save(stage, batch_index, pools):
        snapshots.append((f"{stage}:{batch_index}", {key: list(items) for key, items in pools.items()}))

    monkeypatch.setattr(generator, "_generate_stage_pool", fake_batch)

    async def scenario():
        with pytest.raises(GroqRateLimited) as exc:
            await generator.generate_stage_pools(blueprint, analysis, on_batch=save)
        assert exc.value.wait_seconds == 75
        assert snapshots[0][0] == "warmup:0"
        assert len(snapshots[0][1]["warmup"]) == 5
        pools = await generator.generate_stage_pools(
            blueprint, analysis, on_batch=save,
            initial_pools=snapshots[-1][1],
            completed_batches={snapshot[0] for snapshot in snapshots},
        )
        assert {key: len(items) for key, items in pools.items()} == {"warmup": 5, "technical": 15, "closing": 5}
        assert calls.count(("warmup", 0)) == 1
        assert len({item.question_text for items in pools.values() for item in items}) == 25

    asyncio.run(scenario())
