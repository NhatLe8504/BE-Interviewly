from __future__ import annotations

from typing import Any

MAX_SUMMARY_CHARS = 500


def ensure_context_memory(flow: dict[str, Any]) -> dict[str, Any]:
    """Ensure flow['context_memory'] exists with normalized structure."""
    mem = flow.get("context_memory")
    if not isinstance(mem, dict):
        mem = {}
        flow["context_memory"] = mem
    if not isinstance(mem.get("stage_summaries"), dict):
        mem["stage_summaries"] = {}
    if not isinstance(mem.get("rolling_by_stage"), dict):
        mem["rolling_by_stage"] = {}
    if not isinstance(mem.get("last_compressed_turn_by_stage"), dict):
        mem["last_compressed_turn_by_stage"] = {}
    return mem


def recent_qa_pair(scoped_history: list[dict[str, str]]) -> list[dict[str, str]]:
    """Return at most the single most recent Q&A pair (latest assistant + latest user)."""
    if not scoped_history:
        return []
    last = scoped_history[-1]
    if last.get("role") == "user":
        prev_assistant = next(
            (turn for turn in reversed(scoped_history[:-1]) if turn.get("role") == "assistant"),
            None,
        )
        return [prev_assistant, last] if prev_assistant else [last]
    return [last]


def _compact_text(text: str, limit: int = 110) -> str:
    clean = " ".join((text or "").split())
    if len(clean) <= limit:
        return clean
    return clean[: limit - 3].rstrip() + "..."


def build_structured_stage_summary(
    flow: dict[str, Any] | None,
    stage_id: str,
    role_name: str,
    level: str,
    language: str = "vi",
) -> str:
    """Deterministic compact summary of a completed stage from flow items."""
    is_vi = language == "vi"
    if not flow:
        return (
            f"Ứng viên đã hoàn thành chặng {stage_id} cho vị trí {role_name} ({level})."
            if is_vi
            else f"Candidate completed stage {stage_id} for {role_name} ({level})."
        )

    stage_items = [item for item in flow.get("items", []) if item.get("stage") == stage_id]
    parts: list[str] = []
    for item in stage_items:
        answers = item.get("answers") or []
        if not answers and item.get("status") == "not_asked":
            continue
        q_text = _compact_text(item.get("last_asked_question") or item.get("question") or "", 85)
        ans_text = _compact_text(" | ".join(a.get("text", "") for a in answers[-2:]), 120)
        status = item.get("status", "")
        if ans_text:
            parts.append(f"- {q_text} -> {ans_text} [{status}]")
        elif status == "skipped_with_reason":
            parts.append(f"- {q_text} [đã bỏ qua]")

    if not parts:
        return (
            f"Ứng viên đã qua chặng {stage_id} cho vị trí {role_name} ({level})."
            if is_vi
            else f"Candidate finished stage {stage_id} for {role_name} ({level})."
        )
    header = (
        f"Tóm tắt chặng {stage_id} ({role_name} - {level}):\n"
        if is_vi
        else f"Summary of stage {stage_id} ({role_name} - {level}):\n"
    )
    return (header + "\n".join(parts))[:MAX_SUMMARY_CHARS]


def build_structured_rolling_summary(
    flow: dict[str, Any] | None,
    stage_id: str,
    scoped_history: list[dict[str, str]],
    language: str = "vi",
) -> str:
    """Deterministic rolling summary of earlier turns/items in the current stage."""
    if not flow:
        return ""
    stage_items = [item for item in flow.get("items", []) if item.get("stage") == stage_id]
    current_id = flow.get("current_item")

    completed_lines: list[str] = []
    for item in stage_items:
        if item.get("id") == current_id:
            continue
        answers = item.get("answers") or []
        if not answers and item.get("status") == "not_asked":
            continue
        q_text = _compact_text(item.get("last_asked_question") or item.get("question") or "", 80)
        ans_text = _compact_text(" | ".join(a.get("text", "") for a in answers[-2:]), 110)
        if ans_text:
            completed_lines.append(f"- Đã hỏi: {q_text} | Đã trả lời: {ans_text}")
        elif item.get("status") in ("completed_covered", "completed_unresolved", "skipped_with_reason"):
            completed_lines.append(f"- Đã qua: {q_text}")

    # Also capture earlier turns of the current item if it has > 1 answer
    active_item = next((item for item in stage_items if item.get("id") == current_id), None)
    if active_item and len(active_item.get("answers") or []) > 1:
        earlier_ans = _compact_text(
            " | ".join(a.get("text", "") for a in active_item["answers"][:-1]), 110,
        )
        if earlier_ans:
            completed_lines.append(f"- Ý đã nói trước đó trong câu hiện tại: {earlier_ans}")

    if not completed_lines and len(scoped_history) > 2:
        earlier_user = [t.get("content", "") for t in scoped_history[:-2] if t.get("role") == "user"]
        if earlier_user:
            completed_lines.append("- Lượt trước ứng viên đã chia sẻ: " + _compact_text(" | ".join(earlier_user), 160))

    if not completed_lines:
        return ""
    header = (
        "Các nội dung đã trao đổi trước đó trong chặng này (KHÔNG hỏi lặp lại):\n"
        if language == "vi"
        else "Earlier topics covered in this stage (DO NOT repeat):\n"
    )
    return (header + "\n".join(completed_lines))[:MAX_SUMMARY_CHARS]


def build_compression_messages(
    previous_summary: str,
    stage_id: str,
    role_name: str,
    language: str,
    structured_snapshot: str,
    recent_turns: list[dict[str, str]],
) -> list[dict[str, str]]:
    """Build compact prompt messages for background LLM context compression."""
    turns_text = "\n".join(
        f"{'AI' if t.get('role') == 'assistant' else 'Ứng viên'}: {_compact_text(t.get('content', ''), 180)}"
        for t in recent_turns
    )
    if language == "vi":
        return [
            {
                "role": "system",
                "content": (
                    "Bạn là bộ nén ngữ cảnh hội thoại phỏng vấn. Hãy gộp bản tóm tắt cũ và các lượt mới "
                    "thành một bản nén NGẮN GỌN tối đa 100 từ bằng tiếng Việt văn bản thuần (KHÔNG markdown). "
                    "Bắt buộc giữ rõ: (1) chủ đề/câu hỏi đã hỏi để không lặp lại, (2) ý chính/công cụ ứng viên đã nêu, "
                    "(3) điểm còn thiếu hoặc đã bỏ qua."
                ),
            },
            {
                "role": "user",
                "content": (
                    f"Vị trí: {role_name} | Chặng: {stage_id}\n"
                    f"Bản nén trước đó:\n{previous_summary or 'Chưa có'}\n\n"
                    f"Dữ liệu cấu trúc:\n{structured_snapshot or 'Không có'}\n\n"
                    f"Hội thoại cần nén:\n{turns_text or 'Không có'}"
                ),
            },
        ]
    return [
        {
            "role": "system",
            "content": (
                "You compress interview conversation context. Merge the prior summary and new turns "
                "into <= 100 words of plain text (NO markdown). Preserve: (1) topics already asked so they are not repeated, "
                "(2) key claims/tools mentioned by the candidate, (3) gaps or skipped items."
            ),
        },
        {
            "role": "user",
            "content": (
                f"Role: {role_name} | Stage: {stage_id}\n"
                f"Previous summary:\n{previous_summary or 'None'}\n\n"
                f"Structured facts:\n{structured_snapshot or 'None'}\n\n"
                f"Recent dialogue to compress:\n{turns_text or 'None'}"
            ),
        },
    ]
