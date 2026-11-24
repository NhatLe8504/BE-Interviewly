from __future__ import annotations

from datetime import datetime
from typing import TYPE_CHECKING, Any

from sqlalchemy import (
    BigInteger,
    Boolean,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    Float,
    UniqueConstraint,
    String,
    Text,
    func,
)
from sqlalchemy.types import JSON
from sqlalchemy.orm import Mapped, mapped_column, relationship

from ...orm import Base

if TYPE_CHECKING:
    from .session import InterviewSession
    from .catalog import QuestionBank


class InterviewSessionConfig(Base):
    __tablename__ = "interview_session_configs"
    __table_args__ = (
        Index("idx_session_config_session_stage", "session_id", "stage_key"),
    )

    config_id: Mapped[int] = mapped_column(BigInteger().with_variant(Integer, "sqlite"), primary_key=True, autoincrement=True)
    session_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("interview_sessions.session_id", ondelete="CASCADE"), nullable=False,
    )
    stage_key: Mapped[str] = mapped_column(String(50), nullable=False)
    stage_order: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    source_mode: Mapped[str] = mapped_column(String(50), nullable=False, default="auto_random")
    min_turns: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    max_turns: Mapped[int] = mapped_column(Integer, nullable=False, default=2)
    selected_question_ids: Mapped[list[int] | None] = mapped_column(JSON)
    difficulty_filter: Mapped[int | None] = mapped_column(Integer)
    type_filter: Mapped[list[str] | None] = mapped_column(JSON)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now(),
    )


class InterviewFlowState(Base):
    __tablename__ = "interview_flow_states"

    session_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("interview_sessions.session_id", ondelete="CASCADE"), primary_key=True,
    )
    snapshot: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now(),
    )


class SessionQuestionSelection(Base):
    __tablename__ = "session_question_selections"
    __table_args__ = (
        Index("idx_question_selection_session", "session_id", "stage_key"),
    )

    selection_id: Mapped[int] = mapped_column(BigInteger().with_variant(Integer, "sqlite"), primary_key=True, autoincrement=True)
    session_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("interview_sessions.session_id", ondelete="CASCADE"), nullable=False,
    )
    stage_key: Mapped[str] = mapped_column(String(50), nullable=False)
    question_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("question_bank.question_id", ondelete="CASCADE"), nullable=False,
    )
    selection_order: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    used_at_turn: Mapped[int | None] = mapped_column(Integer)
    was_rerolled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now(),
    )


class InterviewQuestionGroupScore(Base):
    __tablename__ = "interview_question_group_scores"
    __table_args__ = (UniqueConstraint("session_id", "question_key", name="uq_session_question_group"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    session_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("interview_sessions.session_id", ondelete="CASCADE"), nullable=False, index=True)
    question_key: Mapped[str] = mapped_column(String(128), nullable=False)
    score: Mapped[float] = mapped_column(Float, nullable=False)
    clarity: Mapped[float] = mapped_column(Float, nullable=False)
    structure: Mapped[float] = mapped_column(Float, nullable=False)
    evidence: Mapped[float] = mapped_column(Float, nullable=False)
    feedback: Mapped[str] = mapped_column(Text, nullable=False, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())
