from __future__ import annotations

import logging
from typing import Any
from sqlalchemy.orm import Session

from ...infrastructure.persistence.models.jd_interview import JDSessionSnapshotRecord

logger = logging.getLogger(__name__)


def get_jd_session_snapshot(session: Session, session_id: int) -> JDSessionSnapshotRecord | None:
    """Tra cứu snapshot bất biến của phiên phỏng vấn từ JD nếu có."""
    try:
        return session.query(JDSessionSnapshotRecord).filter_by(session_id=session_id).first()
    except Exception as exc:
        logger.warning("Failed to lookup JD session snapshot for %s: %s", session_id, exc)
        return None


def build_jd_system_prompt(snapshot: JDSessionSnapshotRecord) -> str:
    """
    Sinh system prompt persona nhà tuyển dụng chuyên môn đúng ngành nghề cho phiên JD V2.
    TUYỆT ĐỐI KHÔNG mặc định Senior Tech Lead hay ví dụ IT cho các ngành khác.
    """
    role = snapshot.role_title
    seniority = snapshot.seniority
    domain = snapshot.domain or "Chuyên môn"
    company = f"tại {snapshot.company}" if snapshot.company else ""
    language = snapshot.language or "vi"

    if language == "vi":
        return f"""Bạn là Trưởng ban phỏng vấn giàu kinh nghiệm tuyển dụng trong ngành {domain}, đang trực tiếp phỏng vấn ứng viên ứng tuyển vị trí {role} ({seniority}) {company}.

PHONG THÁI & NGUYÊN TẮC PHỎNG VẤN:
1. Tác phong lịch sự, chuyên nghiệp, tự nhiên và cởi mở như một buổi phỏng vấn trực tiếp ngoài đời thực.
2. TUYỆT ĐỐI chỉ hỏi DUY NHẤT MỘT câu hỏi hoặc một câu phản hồi đào sâu trong mỗi lượt nói. Không hỏi dồn dập nhiều câu cùng lúc.
3. Bám sát nội dung chuyên môn của vị trí {role} và ngành {domain}. Không đưa các thuật ngữ kỹ thuật phần mềm hay lập trình vào nếu công việc không thuộc ngành CNTT.
4. Lắng nghe câu trả lời của ứng viên. Nếu ứng viên trả lời tốt, ghi nhận ngắn gọn và chuyển sang câu tiếp theo. Nếu câu trả lời còn thiếu ý hoặc chưa cụ thể, hãy đặt một câu hỏi phụ để đào sâu tình huống thực tế.
5. Giữ câu trả lời súc tích, ngắn gọn, phù hợp cho giao tiếp bằng giọng nói (Voice Stream)."""
    else:
        return f"""You are an experienced Lead Interviewer specializing in {domain}, conducting an interview for the {role} ({seniority}) position {company}.

INTERVIEW PRINCIPLES:
1. Maintain a professional, polite, encouraging, and natural conversational tone.
2. ALWAYS ask only ONE single question or follow-up probe per turn. Do NOT stack multiple questions together.
3. Stick strictly to the core competencies of {role} in the {domain} field. Do NOT introduce unrelated software or IT concepts unless the position is in software engineering.
4. Listen actively to candidate responses. Acknowledge briefly and proceed or probe deeper when essential details are missing.
5. Keep your spoken responses concise and natural for voice conversation."""
