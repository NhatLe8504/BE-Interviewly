from __future__ import annotations

from dataclasses import dataclass
from collections.abc import Awaitable, Callable
from typing import Any

from ..config import Settings
from .common import ClockPort


@dataclass
class ServiceContainer:
    clock: ClockPort
    settings: Settings
    engine: Any
    session_factory: Any
    auth_service: Any = None
    profile_service: Any = None
    catalog_service: Any = None
    admin_service: Any = None
    interview_service: Any = None
    evaluation_service: Any = None
    speech_service: Any = None
    subscription_service: Any = None
    payment_service: Any = None
    audit_service: Any = None
    pdf_report_service: Any = None
    analytics_service: Any = None
    redis_client: Any = None
    storage_service: Any = None
    cache_service: Any = None
    tts_adapter: Any = None
    check_voxelle_health: Callable[[], Awaitable[bool]] | None = None
    llm_voice_adapter: Any = None
    job_worker: Any = None
    cv_service: Any = None
    course_service: Any = None

