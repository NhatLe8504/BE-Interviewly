from __future__ import annotations

import asyncio
import uuid

from app.application.jd_interview.analyzer_service import InterviewPlannerService
from app.application.jd_interview.question_generator import ParallelQuestionGenerator, QuestionStreamParser
from app.domain.jd_interview import JDEvidence, JobAnalysis, ScriptItem


def test_parser_emits_only_complete_question_objects():
    parser = QuestionStreamParser()
    assert parser.feed('{"questions":[{"question_text":"Hello') == []
    assert parser.feed('?"}, {"question_text":"Second') == [{"question_text": "Hello?"}]
    assert parser.feed('?"}]}') == [{"question_text": "Second?"}]
    assert parser.feed('') == []


def test_questions_are_saved_individually_without_duplicates(monkeypatch):
    analysis = JobAnalysis(job_title="Developer", seniority="mid", responsibilities=["Build APIs"],
        required_skills=["Python"], evidence=[JDEvidence(id="ev1", quote="Build APIs")])
    generator = ParallelQuestionGenerator(api_key="test")
    snapshots = []

    async def fake_batch(**kwargs):
        stage, batch = kwargs["stage_key"], kwargs["batch_index"]
        items = []
        for number in range(kwargs["question_count"]):
            item = ScriptItem(order_index=number + 1, section_type="introduction" if stage == "warmup" else stage,
                competency_name="JD", question_text=f"{stage} {uuid.uuid5(uuid.NAMESPACE_DNS, str((stage, batch, number))).hex}?", rationale="JD",
                difficulty=3, expected_signals=["signal"], red_flags=[], stage_key=stage,
                subtype="introduction" if stage == "warmup" else "domain_knowledge", jd_evidence_ids=["ev1"])
            await kwargs["on_question"](item)
            items.append(item)
        return items

    async def save(stage, batch, pools):
        snapshots.append({key: list(items) for key, items in pools.items()})

    monkeypatch.setattr(generator, "_generate_stage_pool", fake_batch)
    pools = asyncio.run(generator.generate_stage_pools(InterviewPlannerService.build_blueprint(analysis), analysis, on_batch=save))
    assert len(snapshots) >= 25
    assert len(snapshots[0]["warmup"]) == 1
    assert sum(map(len, pools.values())) == 25
    assert len({item.question_text for items in pools.values() for item in items}) == 25
