from __future__ import annotations

import uuid
from unittest.mock import patch


def unique_email(prefix: str = "jd") -> str:
    return f"{prefix}-{uuid.uuid4().hex[:10]}@example.com"


def auth_headers(client, email: str | None = None) -> tuple[dict[str, str], int]:
    email = email or unique_email()
    client.post(
        "/api/v1/auth/register",
        json={"full_name": "JD Candidate", "email": email, "password": "password123"},
    )
    login_resp = client.post(
        "/api/v1/auth/login",
        json={"email": email, "password": "password123"},
    )
    token = login_resp.json()["access_token"]
    user_id = client.app.state.services.auth_service.tokens.parse(token)
    return {"Authorization": f"Bearer {token}"}, user_id


def test_submit_jd_text_requires_authentication(client) -> None:
    # 1. Anonymous submission -> 401
    anon_resp = client.post(
        "/api/v1/interviews/from-jd/text",
        json={"text": "Software Engineer JD description", "is_public": False},
    )
    assert anon_resp.status_code == 401

    # 2. Authenticated submission -> 202
    headers, user_id = auth_headers(client)
    with patch("app.application.jd_interview.orchestrator.JDWorkflowOrchestrator.execute_pipeline"):
        auth_resp = client.post(
            "/api/v1/interviews/from-jd/text",
            json={"text": "Software Engineer JD description with details", "is_public": False},
            headers=headers,
        )
        assert auth_resp.status_code == 202
        data = auth_resp.json()
        assert data["job_id"].startswith("jd_")


def test_private_and_public_jd_job_boundaries(client) -> None:
    headers_a, user_a_id = auth_headers(client)
    headers_b, user_b_id = auth_headers(client)

    session_factory = client.app.state.services.session_factory
    db = session_factory()
    try:
        from app.infrastructure.persistence.models.jd_interview import JDGenerationJob
        from app.domain.jd_interview import JDJobStatus

        # Private job owned by user A
        private_job = JDGenerationJob(
            job_id=f"jd_{uuid.uuid4().hex[:12]}",
            user_id=user_a_id,
            source_type="text",
            checksum="chk1",
            status=JDJobStatus.COMPLETED.value,
            stage="COMPLETED",
            progress_pct=100,
            is_public=False,
        )
        # Public job owned by user A
        public_job = JDGenerationJob(
            job_id=f"jd_{uuid.uuid4().hex[:12]}",
            user_id=user_a_id,
            source_type="text",
            checksum="chk2",
            status=JDJobStatus.COMPLETED.value,
            stage="COMPLETED",
            progress_pct=100,
            is_public=True,
        )
        db.add_all([private_job, public_job])
        db.commit()
        db.refresh(private_job)
        db.refresh(public_job)
        private_job_id = private_job.job_id
        public_job_id = public_job.job_id
    finally:
        db.close()

    # 1. Private job:
    # Anonymous -> 401
    assert client.get(f"/api/v1/interviews/from-jd/jobs/{private_job_id}/status").status_code == 401
    # Other user B -> 403
    assert client.get(f"/api/v1/interviews/from-jd/jobs/{private_job_id}/status", headers=headers_b).status_code == 403
    # Owner user A -> 200
    assert client.get(f"/api/v1/interviews/from-jd/jobs/{private_job_id}/status", headers=headers_a).status_code == 200

    # 2. Public job:
    # Anonymous -> 200
    assert client.get(f"/api/v1/interviews/from-jd/jobs/{public_job_id}/status").status_code == 200
    # Other user B -> 200
    assert client.get(f"/api/v1/interviews/from-jd/jobs/{public_job_id}/status", headers=headers_b).status_code == 200

    # 3. Community jobs endpoint (public) -> 200
    comm_resp = client.get("/api/v1/interviews/from-jd/community-jobs")
    assert comm_resp.status_code == 200

    # 4. My jobs endpoint (authenticated):
    # Anonymous -> 401
    assert client.get("/api/v1/interviews/from-jd/my-jobs").status_code == 401
    # User B does not see User A's private job
    my_b_resp = client.get("/api/v1/interviews/from-jd/my-jobs", headers=headers_b)
    assert my_b_resp.status_code == 200
    b_job_ids = [j["job_id"] for j in my_b_resp.json()]
    assert private_job_id not in b_job_ids

    # User A sees their job
    my_a_resp = client.get("/api/v1/interviews/from-jd/my-jobs", headers=headers_a)
    assert my_a_resp.status_code == 200
    a_job_ids = [j["job_id"] for j in my_a_resp.json()]
    assert private_job_id in a_job_ids


def test_start_session_from_jd_job_ownership(client) -> None:
    headers_a, user_a_id = auth_headers(client)
    headers_b, user_b_id = auth_headers(client)

    session_factory = client.app.state.services.session_factory
    db = session_factory()
    try:
        from app.infrastructure.persistence.models.jd_interview import JDGenerationJob
        from app.domain.jd_interview import JDJobStatus

        private_job = JDGenerationJob(
            job_id=f"jd_{uuid.uuid4().hex[:12]}",
            user_id=user_a_id,
            source_type="text",
            checksum="chk3",
            status=JDJobStatus.COMPLETED.value,
            stage="COMPLETED",
            progress_pct=100,
            is_public=False,
        )
        db.add(private_job)
        db.commit()
        db.refresh(private_job)
        job_id = private_job.job_id
    finally:
        db.close()

    # Anonymous -> 401
    assert client.post(f"/api/v1/interviews/from-jd/jobs/{job_id}/start-session", json={"mode": "text"}).status_code == 401

    # User B -> 403 Forbidden (does not own private job)
    assert client.post(
        f"/api/v1/interviews/from-jd/jobs/{job_id}/start-session",
        json={"mode": "text"},
        headers=headers_b,
    ).status_code == 403


def test_jd_pipeline_rolls_back_incomplete_job(client) -> None:
    import asyncio
    from app.domain.jd_interview import JDJobStatus
    from app.infrastructure.persistence.models.jd_interview import JDGenerationJob
    from app.presentation.api.routers.jd_interview import _get_or_create_orchestrator

    headers, user_id = auth_headers(client)
    job_id = f"jd_{uuid.uuid4().hex[:12]}"
    session_factory = client.app.state.services.session_factory
    with session_factory() as session:
        session.add(JDGenerationJob(
            job_id=job_id, user_id=user_id, source_type="text", checksum="invalid",
            status=JDJobStatus.PENDING.value, stage="INITIALIZED", progress_pct=5,
            request_payload={"input_data": {"text": "too short"}, "options": {}},
        ))
        session.commit()

    orchestrator = _get_or_create_orchestrator(client.app.state.services)
    result = asyncio.run(orchestrator.execute_pipeline(job_id, user_id, "text", {"text": "too short"}))
    assert result == {}
    with session_factory() as session:
        record = session.get(JDGenerationJob, job_id)
        assert record is not None
        assert record.status == JDJobStatus.FAILED.value
    assert client.get(f"/api/v1/interviews/from-jd/jobs/{job_id}/status", headers=headers).status_code == 200


def test_jd_completion_notification_is_owned_and_acknowledged(client) -> None:
    from app.domain.jd_interview import JDJobStatus
    from app.infrastructure.persistence.models.jd_interview import JDGenerationJob

    owner_headers, owner_id = auth_headers(client)
    other_headers, _ = auth_headers(client)
    job_id = f"jd_{uuid.uuid4().hex[:12]}"
    with client.app.state.services.session_factory() as session:
        session.add(JDGenerationJob(
            job_id=job_id, user_id=owner_id, source_type="text", checksum="ready",
            status=JDJobStatus.COMPLETED.value, stage="COMPLETED", progress_pct=100,
            notification_pending=True,
        ))
        session.commit()

    notifications_url = "/api/v1/interviews/from-jd/notifications"
    acknowledge_url = f"/api/v1/interviews/from-jd/jobs/{job_id}/notification-read"
    assert client.get(notifications_url).status_code == 401
    assert job_id not in [item["job_id"] for item in client.get(notifications_url, headers=other_headers).json()]
    assert client.post(acknowledge_url, headers=other_headers).status_code == 404
    assert job_id in [item["job_id"] for item in client.get(notifications_url, headers=owner_headers).json()]
    assert client.post(acknowledge_url, headers=owner_headers).status_code == 204
    assert job_id not in [item["job_id"] for item in client.get(notifications_url, headers=owner_headers).json()]


def test_review_context_and_select_variant(client) -> None:
    owner_headers, owner_id = auth_headers(client)
    other_headers, _ = auth_headers(client)
    job_id = f"jd_{uuid.uuid4().hex[:12]}"

    from app.domain.jd_interview import JDJobStatus
    from app.infrastructure.persistence.models.jd_interview import (
        JDGenerationJob,
        JobAnalysisRecord,
        InterviewBlueprintRecord,
        JDScriptVariantRecord,
        InterviewScriptRecord,
        JDSessionSnapshotRecord,
    )

    with client.app.state.services.session_factory() as session:
        job = JDGenerationJob(
            job_id=job_id,
            user_id=owner_id,
            source_type="text",
            checksum="chk_review",
            status="needs_review",
            stage="Cần xác nhận",
            progress_pct=100,
            schema_version=2,
            is_public=False,
        )
        session.add(job)
        analysis = JobAnalysisRecord(
            job_id=job_id,
            job_title="Nhân viên",
            seniority="unknown",
            responsibilities=["Nhiệm vụ 1"],
            required_skills=["Kỹ năng 1"],
            industry="Chung",
            domain_confidence=0.5,
            confidence_score=0.5,
            analysis_status="needs_review",
            warnings=["Chưa rõ cấp độ"],
        )
        session.add(analysis)
        bp = InterviewBlueprintRecord(
            job_id=job_id,
            target_role="Nhân viên",
            seniority="unknown",
            total_duration_minutes=45,
            target_difficulty=3,
            objectives=["Đánh giá"],
            competencies=["Chuyên môn"],
            sections=[{"section_type": "technical", "allocated_minutes": 35, "target_competencies": ["Chuyên môn"], "question_count": 5, "objective": "Chuyên môn"}],
        )
        session.add(bp)
        var1 = JDScriptVariantRecord(
            job_id=job_id,
            variant_id=f"var_test_1_{uuid.uuid4().hex[:8]}",
            schema_version=2,
            context_version=1,
            status="validated",
            stage_pools={
                "warmup": [{"order_index": 1, "question_text": "Giới thiệu bản thân?", "expected_signals": ["exp"]}],
                "technical": [
                    {"order_index": 2, "question_text": "Câu hỏi chuyên môn 1?", "expected_signals": ["s1"]},
                    {"order_index": 3, "question_text": "Câu hỏi chuyên môn 2?", "expected_signals": ["s2"]},
                    {"order_index": 4, "question_text": "Câu hỏi chuyên môn 3?", "expected_signals": ["s3"]},
                ],
                "closing": [{"order_index": 5, "question_text": "Bạn có câu hỏi gì không?", "expected_signals": ["q"]}],
            },
            quality_score=0.9,
        )
        session.add(var1)
        session.commit()

    # 1. Other user cannot review context -> 403
    other_resp = client.post(
        f"/api/v1/interviews/from-jd/jobs/{job_id}/review-context",
        headers=other_headers,
        json={"role_title": "Kế toán viên", "seniority": "junior", "industry": "Kế toán - Tài chính"},
    )
    assert other_resp.status_code == 403

    # Confirming role updates metadata without enqueueing or replacing questions.
    from unittest.mock import AsyncMock

    review_url = f"/api/v1/interviews/from-jd/jobs/{job_id}/review-context"
    with patch("app.presentation.api.routers.jd_interview.schedule_jd_job", new=AsyncMock()) as enqueue:
        owner_resp = client.post(
            review_url, headers=owner_headers,
            json={"role_title": "Chuyên viên Kế toán", "seniority": "mid", "industry": "Kế toán - Tài chính"},
        )
        assert owner_resp.status_code == 200
        assert owner_resp.json()["status"] == "COMPLETED"
        assert client.post(review_url, headers=owner_headers, json={"role_title": "Chuyên viên Kế toán"}).status_code == 200
        enqueue.assert_not_awaited()
    data = client.get(f"/api/v1/interviews/from-jd/jobs/{job_id}/status", headers=owner_headers).json()
    assert data["result"]["role"] == "Chuyên viên Kế toán"
    assert data["result"]["seniority"] == "mid"
    assert data["result"]["industry"] == "Kế toán - Tài chính"
    assert data["result"]["variants"][0]["variant_id"] == var1.variant_id
    assert data["result"]["questions"][0]["question_text"] == "Giới thiệu bản thân?"
    stream = client.get(f"/api/v1/interviews/from-jd/jobs/{job_id}/status/stream", headers=owner_headers)
    assert stream.status_code == 200
    assert '"status": "COMPLETED"' in stream.text
    assert client.get(f"/api/v1/interviews/from-jd/jobs/{job_id}/status/stream").status_code == 401

    # 3. Select variant
    sel_resp = client.post(
        f"/api/v1/interviews/from-jd/jobs/{job_id}/select-variant",
        headers=owner_headers,
        json={"variant_id": data["result"]["variants"][0]["variant_id"]},
    )
    assert sel_resp.status_code == 200
    assert sel_resp.json()["status"] == "ok"

    # 4. Start session persists snapshot
    start_resp = client.post(
        f"/api/v1/interviews/from-jd/jobs/{job_id}/start-session",
        headers=owner_headers,
        json={"mode": "text", "selected_stages": ["warmup", "technical", "closing"]},
    )
    assert start_resp.status_code == 200
    session_id = start_resp.json()["session_id"]
    assert session_id > 0

    with client.app.state.services.session_factory() as session:
        snapshot = session.query(JDSessionSnapshotRecord).filter_by(session_id=session_id).first()
        assert snapshot is not None
        assert snapshot.job_id == job_id
        assert snapshot.role_title == "Chuyên viên Kế toán"
        assert snapshot.domain == "Kế toán - Tài chính"
        assert len(snapshot.stage_items) > 0

    with patch("app.presentation.api.routers.jd_interview.schedule_jd_job", new=AsyncMock()) as enqueue:
        retry = client.post(review_url, headers=owner_headers, json={"role_title": "Vai trò mới"})
        assert retry.status_code == 200
        enqueue.assert_not_awaited()
    with client.app.state.services.session_factory() as session:
        old_job = session.get(JDGenerationJob, job_id)
        assert old_job.analysis.job_title == "Vai trò mới"
        assert old_job.selected_variant_id == data["result"]["variants"][0]["variant_id"]
        assert len(old_job.variants) == 1


def test_start_session_quality_gate_and_stage_configs(client) -> None:
    owner_headers, owner_id = auth_headers(client)
    job_id = f"jd_{uuid.uuid4().hex[:12]}"

    from app.domain.jd_interview import JDJobStatus
    from app.infrastructure.persistence.models.jd_interview import (
        JDGenerationJob,
        JobAnalysisRecord,
        InterviewBlueprintRecord,
        JDScriptVariantRecord,
        JDSessionSnapshotRecord,
    )
    from app.infrastructure.persistence.models.session_plan import InterviewSessionConfig

    with client.app.state.services.session_factory() as session:
        job = JDGenerationJob(
            job_id=job_id,
            user_id=owner_id,
            source_type="text",
            checksum="chk_gate",
            status=JDJobStatus.COMPLETED.value,
            stage="COMPLETED",
            progress_pct=100,
            schema_version=2,
            is_public=False,
        )
        session.add(job)
        analysis = JobAnalysisRecord(
            job_id=job_id,
            job_title="Data Analyst",
            seniority="junior",
            responsibilities=["Phân tích dữ liệu"],
            required_skills=["SQL", "Python"],
            industry="Data Analytics",
            domain_confidence=0.9,
            confidence_score=0.9,
            analysis_status="validated",
            warnings=[],
        )
        session.add(analysis)

        var_draft_id = f"var_draft_{uuid.uuid4().hex[:8]}"
        var_valid_id = f"var_valid_{uuid.uuid4().hex[:8]}"
        # Add 1 draft variant and 1 validated variant
        draft_var = JDScriptVariantRecord(
            job_id=job_id,
            variant_id=var_draft_id,
            schema_version=2,
            context_version=1,
            status="draft",
            stage_pools={
                "technical": [{"id": "d1", "question_text": "Draft Q1", "expected_signals": ["s1"]}],
            },
        )
        session.add(draft_var)

        valid_var = JDScriptVariantRecord(
            job_id=job_id,
            variant_id=var_valid_id,
            schema_version=2,
            context_version=1,
            status="validated",
            stage_pools={
                "warmup": [
                    {"id": "w1", "question_text": "Giới thiệu bản thân?", "expected_signals": ["intro"]},
                    {"id": "w2", "question_text": "Mục tiêu nghề nghiệp?", "expected_signals": ["goal"]},
                ],
                "technical": [
                    {"id": "t1", "question_text": "SQL JOIN khác gì Subquery?", "expected_signals": ["sql"]},
                    {"id": "t2", "question_text": "Giải thích Pandas DataFrame?", "expected_signals": ["pandas"]},
                    {"id": "t3", "question_text": "Cách xử lý missing data?", "expected_signals": ["clean"]},
                ],
                "closing": [
                    {"id": "c1", "question_text": "Bạn có câu hỏi gì không?", "expected_signals": ["qa"]},
                ],
            },
        )
        session.add(valid_var)
        session.commit()

    # 1. Gate check: selecting draft variant via select-variant fails with 400
    sel_draft_resp = client.post(
        f"/api/v1/interviews/from-jd/jobs/{job_id}/select-variant",
        headers=owner_headers,
        json={"variant_id": var_draft_id},
    )
    assert sel_draft_resp.status_code == 400

    # 2. Gate check: start-session with non-existent variant_id fails with 400
    bad_id_resp = client.post(
        f"/api/v1/interviews/from-jd/jobs/{job_id}/start-session",
        headers=owner_headers,
        json={"mode": "text", "variant_id": "non_existent_variant_123"},
    )
    assert bad_id_resp.status_code == 400
    assert "không tồn tại" in bad_id_resp.json()["detail"]

    # 3. Gate check: start-session with draft variant_id fails with 400
    draft_start_resp = client.post(
        f"/api/v1/interviews/from-jd/jobs/{job_id}/start-session",
        headers=owner_headers,
        json={"mode": "text", "variant_id": var_draft_id},
    )
    assert draft_start_resp.status_code == 400
    assert "chưa đạt kiểm định" in draft_start_resp.json()["detail"]

    # 4. Applying stage_configs: max_turns=1 for technical, selecting specific question 't2'
    configured_start_resp = client.post(
        f"/api/v1/interviews/from-jd/jobs/{job_id}/start-session",
        headers=owner_headers,
        json={
            "mode": "voice",
            "variant_id": var_valid_id,
            "selected_stages": ["warmup", "technical"],
            "stage_configs": [
                {
                    "stage_key": "warmup",
                    "source_mode": "auto_random",
                    "min_turns": 1,
                    "max_turns": 1,
                    "selected_question_ids": ["w1"],
                },
                {
                    "stage_key": "technical",
                    "source_mode": "manual",
                    "min_turns": 1,
                    "max_turns": 1,
                    "selected_question_ids": ["t2"],
                },
            ],
        },
    )
    assert configured_start_resp.status_code == 200
    res_data = configured_start_resp.json()
    new_sess_id = res_data["session_id"]
    assert res_data["total_questions"] == 2  # 1 warmup + 1 technical (limited by stage_configs!)

    # Verify snapshot in DB matches stage_configs exactly
    with client.app.state.services.session_factory() as session:
        snap = session.query(JDSessionSnapshotRecord).filter_by(session_id=new_sess_id).first()
        assert snap is not None
        assert snap.selected_stages == ["warmup", "technical"]
        assert len(snap.stage_items) == 2
        # Technical question in snapshot must be 't2', not 't1' or 't3'
        tech_items = [it for it in snap.stage_items if it["stage"] == "technical"]
        assert len(tech_items) == 1
        assert tech_items[0]["id"] == "t2"
        assert tech_items[0]["question"] == "Giải thích Pandas DataFrame?"

        # Verify InterviewSessionConfig records were persisted
        cfgs = session.query(InterviewSessionConfig).filter_by(session_id=new_sess_id).all()
        assert len(cfgs) == 2
        tech_cfg = next(c for c in cfgs if c.stage_key == "technical")
        assert tech_cfg.max_turns == 1



def test_public_job_cannot_be_mutated_by_non_owner(client) -> None:
    owner_headers, owner_id = auth_headers(client)
    other_headers, other_id = auth_headers(client)
    job_id = f"jd_{uuid.uuid4().hex[:12]}"

    from app.domain.jd_interview import JDJobStatus
    from app.infrastructure.persistence.models.jd_interview import (
        JDGenerationJob,
        JobAnalysisRecord,
        JDScriptVariantRecord,
    )

    with client.app.state.services.session_factory() as session:
        job = JDGenerationJob(
            job_id=job_id,
            user_id=owner_id,
            source_type="text",
            checksum="chk_pub_mut",
            status=JDJobStatus.COMPLETED.value,
            stage="COMPLETED",
            progress_pct=100,
            schema_version=2,
            is_public=True,
        )
        session.add(job)
        analysis = JobAnalysisRecord(
            job_id=job_id,
            job_title="DevOps Engineer",
            seniority="mid",
            responsibilities=["CI/CD"],
            required_skills=["Kubernetes"],
            industry="IT",
            domain_confidence=0.9,
            confidence_score=0.9,
            analysis_status="validated",
            warnings=[],
        )
        session.add(analysis)
        pub_var_id = f"var_pub_{uuid.uuid4().hex[:8]}"
        var = JDScriptVariantRecord(
            job_id=job_id,
            variant_id=pub_var_id,
            schema_version=2,
            context_version=1,
            status="validated",
            stage_pools={"technical": [{"id": "t1", "question_text": "Q1", "expected_signals": ["s1"]}]},
        )
        session.add(var)
        session.commit()

    # 1. Non-owner cannot review-context on public job -> 403
    rev_resp = client.post(
        f"/api/v1/interviews/from-jd/jobs/{job_id}/review-context",
        headers=other_headers,
        json={"role_title": "Hacked Title"},
    )
    assert rev_resp.status_code == 403

    # 2. Non-owner cannot select-variant on public job -> 403
    sel_resp = client.post(
        f"/api/v1/interviews/from-jd/jobs/{job_id}/select-variant",
        headers=other_headers,
        json={"variant_id": pub_var_id},
    )
    assert sel_resp.status_code == 403


def test_start_session_validates_turn_budget_and_question_ids(client) -> None:
    owner_headers, owner_id = auth_headers(client)
    job_id = f"jd_{uuid.uuid4().hex[:12]}"

    from app.domain.jd_interview import JDJobStatus
    from app.infrastructure.persistence.models.jd_interview import (
        JDGenerationJob,
        JobAnalysisRecord,
        JDScriptVariantRecord,
    )

    with client.app.state.services.session_factory() as session:
        job = JDGenerationJob(
            job_id=job_id,
            user_id=owner_id,
            source_type="text",
            checksum="chk_budget_val",
            status=JDJobStatus.COMPLETED.value,
            stage="COMPLETED",
            progress_pct=100,
            schema_version=2,
            is_public=False,
        )
        session.add(job)
        analysis = JobAnalysisRecord(
            job_id=job_id,
            job_title="QA Engineer",
            seniority="junior",
            responsibilities=["Testing"],
            required_skills=["Selenium"],
            industry="IT",
            domain_confidence=0.9,
            confidence_score=0.9,
            analysis_status="validated",
            warnings=[],
        )
        session.add(analysis)
        qa_var_id = f"var_qa_{uuid.uuid4().hex[:8]}"
        var = JDScriptVariantRecord(
            job_id=job_id,
            variant_id=qa_var_id,
            schema_version=2,
            context_version=1,
            status="validated",
            stage_pools={
                "technical": [
                    {"id": "qa_1", "order_index": 1, "question_text": "Test Plan là gì?", "expected_signals": ["plan"]},
                    {"id": "qa_2", "order_index": 2, "question_text": "Phân biệt Regression và Sanity?", "expected_signals": ["diff"]},
                ],
            },
        )
        session.add(var)
        session.commit()

    # 1. Exceeding max_turns budget -> 400
    over_budget_resp = client.post(
        f"/api/v1/interviews/from-jd/jobs/{job_id}/start-session",
        headers=owner_headers,
        json={
            "mode": "text",
            "variant_id": qa_var_id,
            "selected_stages": ["technical"],
            "stage_configs": [
                {
                    "stage_key": "technical",
                    "source_mode": "manual",
                    "min_turns": 1,
                    "max_turns": 1,
                    "selected_question_ids": ["qa_1", "qa_2"],
                }
            ],
        },
    )
    assert over_budget_resp.status_code == 400
    assert "vượt quá ngân sách" in over_budget_resp.json()["detail"]

    # 2. Unknown question ID in manual selection -> 400 (no silent fallback!)
    bad_q_resp = client.post(
        f"/api/v1/interviews/from-jd/jobs/{job_id}/start-session",
        headers=owner_headers,
        json={
            "mode": "text",
            "variant_id": qa_var_id,
            "selected_stages": ["technical"],
            "stage_configs": [
                {
                    "stage_key": "technical",
                    "source_mode": "manual",
                    "min_turns": 1,
                    "max_turns": 2,
                    "selected_question_ids": [99999],
                }
            ],
        },
    )
    assert bad_q_resp.status_code == 400
    assert "không tồn tại" in bad_q_resp.json()["detail"]
    mixed_resp = client.post(
        f"/api/v1/interviews/from-jd/jobs/{job_id}/start-session",
        headers=owner_headers,
        json={
            "mode": "text",
            "variant_id": qa_var_id,
            "selected_stages": ["technical"],
            "stage_configs": [{
                "stage_key": "technical",
                "source_mode": "mixed",
                "min_turns": 1,
                "max_turns": 2,
                "selected_question_ids": ["qa_2"],
            }],
        },
    )
    assert mixed_resp.status_code == 200
    assert mixed_resp.json()["all_questions"] == [
        "Phân biệt Regression và Sanity?", "Test Plan là gì?"
    ]

    auto_config = {
        "mode": "text", "variant_id": qa_var_id, "selected_stages": ["technical"],
        "stage_configs": [{"stage_key": "technical", "source_mode": "auto_random",
                           "min_turns": 1, "max_turns": 1, "selected_question_ids": []}],
    }
    with patch("secrets.randbits", return_value=0):
        first = client.post(f"/api/v1/interviews/from-jd/jobs/{job_id}/start-session",
                            headers=owner_headers, json=auto_config)
    with patch("secrets.randbits", return_value=1):
        second = client.post(f"/api/v1/interviews/from-jd/jobs/{job_id}/start-session",
                             headers=owner_headers, json=auto_config)
    assert first.status_code == second.status_code == 200
    assert first.json()["all_questions"] != second.json()["all_questions"]

def test_sixty_minute_jd_setup_samples_from_pool_in_three_modes(client) -> None:
    owner_headers, owner_id = auth_headers(client)
    job_id = f"jd_{uuid.uuid4().hex[:12]}"
    variant_id = f"var_{uuid.uuid4().hex[:10]}"
    from app.infrastructure.persistence.models.jd_interview import (
        JDGenerationJob, JobAnalysisRecord, JDScriptVariantRecord, JDSessionSnapshotRecord,
    )
    from app.infrastructure.persistence.models.session_plan import InterviewSessionConfig

    pools = {
        stage: [
            {"order_index": index, "question_text": f"{stage} JD question {index}?", "expected_signals": [stage]}
            for index in range(1, size + 1)
        ]
        for stage, size in (("warmup", 5), ("technical", 15), ("closing", 5))
    }
    with client.app.state.services.session_factory() as session:
        session.add(JDGenerationJob(
            job_id=job_id, user_id=owner_id, source_type="text", checksum="sixty_minute_setup",
            status="COMPLETED", stage="COMPLETED", progress_pct=100, schema_version=2, is_public=False,
        ))
        session.add(JobAnalysisRecord(
            job_id=job_id, job_title="Backend Engineer", seniority="junior",
            responsibilities=["Build APIs"], required_skills=["Python"], industry="Banking",
            domain_confidence=0.9, confidence_score=0.9, analysis_status="validated", warnings=[],
        ))
        session.add(JDScriptVariantRecord(
            job_id=job_id, variant_id=variant_id, schema_version=2, context_version=1,
            status="validated", stage_pools=pools, quality_score=0.9,
        ))
        session.commit()

    response = client.post(
        f"/api/v1/interviews/from-jd/jobs/{job_id}/start-session",
        headers=owner_headers,
        json={
            "duration_minutes": 60, "variant_id": variant_id,
            "selected_stages": ["warmup", "technical", "closing"],
            "stage_configs": [
                {"stage_key": "warmup", "source_mode": "manual", "max_turns": 3, "selected_question_ids": [1, 3, 5]},
                {"stage_key": "technical", "source_mode": "mixed", "max_turns": 12, "selected_question_ids": [2, 7]},
                {"stage_key": "closing", "source_mode": "auto_random", "max_turns": 3},
            ],
        },
    )
    assert response.status_code == 200, response.text
    assert response.json()["total_questions"] == 18
    assert response.json()["estimated_minutes"] == 60
    with client.app.state.services.session_factory() as session:
        session_id = response.json()["session_id"]
        snapshot = session.query(JDSessionSnapshotRecord).filter_by(session_id=session_id).one()
        by_stage = {stage: [item for item in snapshot.stage_items if item["stage"] == stage]
                    for stage in pools}
        assert {stage: len(items) for stage, items in by_stage.items()} == {
            "warmup": 3, "technical": 12, "closing": 3,
        }
        assert [item["question"] for item in by_stage["warmup"]] == [
            pools["warmup"][index - 1]["question_text"] for index in (1, 3, 5)
        ]
        assert {"jd-technical-2", "jd-technical-7"}.issubset(
            {item["id"] for item in by_stage["technical"]}
        )
        for stage, items in by_stage.items():
            assert {item["question"] for item in items}.issubset(
                {question["question_text"] for question in pools[stage]}
            )
        configs = session.query(InterviewSessionConfig).filter_by(session_id=session_id).all()
        assert {config.stage_key: config.max_turns for config in configs} == {
            "warmup": 3, "technical": 12, "closing": 3,
        }
