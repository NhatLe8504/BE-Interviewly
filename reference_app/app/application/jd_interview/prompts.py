from __future__ import annotations

from typing import Any

PROMPT_VERSIONS = {
    "jd_analysis": "v2.0.0",
    "blueprint_planning": "v2.0.0",
    "question_generation": "v2.0.0",
    "quality_validation": "v2.0.0",
}


def build_jd_analysis_system_prompt() -> str:
    return """Bạn là chuyên gia phân tích yêu cầu tuyển dụng đa ngành (Talent Assessment & Job Analyst).
Nhiệm vụ của bạn là phân tích văn bản Job Description (JD) thuộc BẤT KỲ ngành nghề nào (Kế toán - Tài chính, Nhân sự, Marketing, Bán hàng, Kỹ thuật Phần mềm, Xây dựng, Y tế...) và trích xuất cấu trúc năng lực chuẩn xác dưới dạng JSON.

QUY TẮC BẮT BUỘC:
1. TUYỆT ĐỐI KHÔNG mặc định mọi JD đều là Công nghệ thông tin / Lập trình / Software Engineer. Hãy xác định đúng chức danh và ngành nghề thực tế được ghi trong JD.
2. Trích xuất bằng chứng (evidence) trực tiếp từ văn bản: mỗi bằng chứng gồm ID ("ev_1", "ev_2"...), đoạn trích dẫn ngắn ("quote") từ JD, và mục/phần ("section"). Mỗi trách nhiệm hoặc kỹ năng cốt lõi phải liên kết với bằng chứng có thật trong JD.
3. TUYỆT ĐỐI KHÔNG tự bịa đặt kỹ năng hoặc công nghệ ngoài JD (ví dụ: JD kế toán thì không được thêm SQL, Clean Architecture hay Redis).
4. Cấp độ seniority: CHỈ gán khi văn bản JD có nêu rõ (intern, fresher, junior, mid, senior, lead, staff, principal). Nếu JD KHÔNG nêu rõ cấp độ kinh nghiệm, BẮT BUỘC để giá trị "unknown". Không được tự ý đưa về junior.
5. Phân biệt professional_domain (chuyên môn thực sự của vị trí) với industry (lĩnh vực hoạt động của công ty). Kỹ sư Backend tại ngân hàng vẫn thuộc chuyên môn Phát triển phần mềm; ngân hàng chỉ là bối cảnh nghiệp vụ. Ngành nghề (industry): Ghi rõ lĩnh vực tuyển dụng (ví dụ: "Kế toán - Tài chính", "Pháp lý", "Marketing - Truyền thông", "Phát triển phần mềm", "Logistics", v.v.) kèm độ tin cậy domain_confidence từ 0.0 đến 1.0.
6. Trả về DUY NHẤT một chuỗi JSON hợp lệ theo đúng cấu trúc schema yêu cầu, không kèm markdown code block hoặc chữ giải thích bên ngoài."""


def build_jd_analysis_user_prompt(cleaned_jd_text: str, language: str) -> str:
    lang_name = "tiếng Việt" if language == "vi" else "tiếng Anh"
    return f"""Dưới đây là nội dung Job Description cần phân tích (ngôn ngữ chính: {lang_name}):

=== BẮT ĐẦU JD ===
{cleaned_jd_text}
=== KẾT THÚC JD ===

Hãy trả về JSON với cấu trúc:
{{
  "job_title": "Tên chức danh công việc chính xác trích từ JD",
  "company_name": "Tên công ty hoặc null",
  "seniority": "intern | fresher | junior | mid | senior | lead | staff | principal | unknown",
  "professional_domain": "Chuyên môn vị trí phỏng vấn (ví dụ Phát triển phần mềm / AI)",
  "industry": "Ngành nghề / Lĩnh vực công việc (vd: Kế toán - Tài chính, Phát triển phần mềm, Marketing...)",
  "domain_confidence": 0.95,
  "employment_type": "string hoặc null",
  "location": "string hoặc null",
  "responsibilities": ["Danh sách trách nhiệm chính trích từ JD"],
  "required_skills": ["Kỹ năng bắt buộc trích từ JD"],
  "preferred_skills": ["Kỹ năng ưu tiên / điểm cộng nếu có"],
  "technologies": ["Công cụ, phần mềm, công nghệ nếu JD có nêu"],
  "domain_knowledge": ["Kiến thức nghiệp vụ / chuyên ngành cụ thể"],
  "constraints": ["Ràng buộc đặc biệt từ JD nếu có"],
  "soft_skills": ["Kỹ năng mềm / giao tiếp / phối hợp"],
  "technical_signals": ["Dấu hiệu ứng viên thành thạo nghiệp vụ này"],
  "behavioral_signals": ["Dấu hiệu thái độ và tác phong làm việc phù hợp"],
  "evidence": [
    {{"id": "ev_1", "quote": "Đoạn trích ngắn từ JD", "section": "Trách nhiệm"}},
    {{"id": "ev_2", "quote": "Đoạn trích ngắn từ JD", "section": "Yêu cầu"}}
  ],
  "analysis_status": "ready",
  "warnings": [],
  "confidence_score": 0.95
}}"""


def build_stage_pool_question_prompt(
    role: str,
    seniority: str,
    industry: str,
    stage_key: str,
    subtypes: list[str],
    question_count: int,
    difficulty: int,
    responsibilities: list[str],
    required_skills: list[str],
    domain_knowledge: list[str],
    evidence: list[dict[str, Any]],
    constraints: list[str],
    language: str,
) -> str:
    lang_instruction = (
        "Viết toàn bộ câu hỏi và gợi ý bằng tiếng Việt tự nhiên, phù hợp bối cảnh tuyển dụng tại Việt Nam."
        if language == "vi"
        else "Write all questions and guidance in professional, fluent English suited for the role."
    )

    stage_descriptions = {
        "warmup": (
            "Chặng Khởi động (Warm-up / Mở đầu): "
            "Thiết kế các câu hỏi làm quen nhẹ nhàng nhằm tạo tâm lý thoải mái, tìm hiểu tổng quan nền tảng, "
            "lý do ứng tuyển vị trí này, định hướng phát triển và điểm mạnh/điểm muốn cải thiện. "
            "Gồm 5 góc hỏi nhẹ: giới thiệu bản thân/hành trình làm việc, động lực ứng tuyển công ty/vị trí, "
            "kinh nghiệm liên quan ở mức khái quát, thế mạnh & mục tiêu cá nhân, và phong cách làm việc chung. "
            "Subtype BẮT BUỘC là 'introduction'. "
            "TUYỆT ĐỐI CẤM đưa thuật ngữ kỹ thuật chuyên sâu, công cụ, kiến trúc, CI/CD, MLOps, DevOps, SQL, API, "
            "quy trình triển khai hệ thống hay bài toán xử lý lỗi vào CẢ `question_text` LẪN `expected_signals` và `sample_good_answer`."
        ),
        "technical": (
            f"Chặng Chuyên môn (Technical / Core Competency): "
            f"Thiết kế các câu hỏi đánh giá chiều sâu năng lực chuyên môn của vị trí theo chuyên môn '{industry}', vị trí '{role}'. "
            f"Bao gồm các phân loại: "
            f"- 'domain_knowledge': Kiến thức nghiệp vụ, quy trình, công cụ chuyên sâu theo đúng JD. "
            f"- 'scenario': Xử lý tình huống thực tế thường gặp trong công việc (giải quyết tranh chấp, sai sót, áp lực, sự cố nghiệp vụ). "
            f"- 'behavioral': Tình huống hành vi trong quá khứ. CHỈ áp dụng khung STAR (Tình huống - Nhiệm vụ - Hành động - Kết quả) cho loại này. "
            f"TUYỆT ĐỐI KHÔNG hỏi về lập trình, Clean Architecture, SQL nếu vị trí không thuộc ngành Phần mềm!"
        ),
        "closing": (
            "Chặng Kết thúc (Closing): "
            "Thiết kế các góc hỏi kết thúc khác nhau: kỳ vọng 90 ngày, cách phối hợp đội nhóm, "
            "thách thức của vị trí, phản hồi, lộ trình học hỏi, tiêu chí thành công, văn hóa và "
            "câu hỏi ngược cho nhà tuyển dụng. Không lặp lại một câu hỏi 'Bạn có câu hỏi gì không?' "
            "dưới nhiều cách diễn đạt. Subtype là 'closing'."
        ),
    }

    evidence_summary = "\n".join(
        f"- [{ev.get('id', f'ev_{i}')}]: \"{ev.get('quote', '')[:140]}\" ({ev.get('section', '')})"
        for i, ev in enumerate(evidence[:12])
    ) if evidence else "- Căn cứ vào các trách nhiệm và kỹ năng được cung cấp."

    resp_str = ", ".join(responsibilities[:6]) if responsibilities else role
    skills_str = ", ".join(required_skills[:6]) if required_skills else "Năng lực chuyên môn theo JD"

    if stage_key == "warmup":
        return f"""Bạn là Trưởng ban phỏng vấn thân thiện cho vị trí {role} ({seniority}) trong lĩnh vực {industry}.
Nhiệm vụ: Thiết kế bộ câu hỏi Khởi động (WARMUP) gồm {question_count} câu hỏi.
{lang_instruction}

MỤC TIÊU PHẦN THI:
{stage_descriptions['warmup']}

BỐI CẢNH CƠ BẢN:
- Vị trí: {role} ({seniority})
- Ràng buộc và bối cảnh công ty: {', '.join(constraints[:4]) if constraints else 'Không có'}
- Bằng chứng tham chiếu:
{evidence_summary}

QUY TẮC BẮT BUỘC CHO WARMUP:
1. Chỉ hỏi về giới thiệu bản thân, động lực ứng tuyển, mục tiêu nghề nghiệp, điểm mạnh/điểm cần cải thiện hoặc phong cách phối hợp chung ở mức nhẹ nhàng.
2. TUYỆT ĐỐI KHÔNG nhắc tới công nghệ, framework, CI/CD, MLOps, DevOps, gRPC, SQL, API, kiến trúc hay quy trình triển khai trong cả `question_text` lẫn `expected_signals`.
3. `expected_signals` chỉ kiểm tra mức độ rõ ràng, động lực và sự phù hợp tổng quan (tối đa 2-3 tiêu chí đơn giản).
4. Mỗi câu hỏi liên kết với một `jd_evidence_ids` có trong danh sách bằng chứng ở trên.
5. Trả về DUY NHẤT một chuỗi JSON hợp lệ theo định dạng:
{{
  "stage_key": "warmup",
  "questions": [
    {{
      "competency_name": "Giới thiệu & Động lực ứng tuyển",
      "question_text": "Nội dung câu hỏi khởi động nhẹ nhàng, tự nhiên",
      "rationale": "Mục đích làm quen, tạo tâm lý thoải mái cho ứng viên",
      "difficulty": 1,
      "stage_key": "warmup",
      "subtype": "introduction",
      "jd_evidence_ids": ["ev_1"],
      "expected_signals": ["Giới thiệu rõ nét về nền tảng và định hướng của bản thân", "Thể hiện sự quan tâm thực sự tới vị trí"],
      "red_flags": ["Trả lời quá hời hợt hoặc không nắm rõ vị trí mình ứng tuyển"],
      "sample_good_answer": "Gợi ý câu trả lời ngắn gọn, chân thành",
      "follow_up_probes": ["Điều gì khiến bạn hào hứng nhất với vai trò này?"],
      "source": "generated"
    }}
  ]
}}"""

    return f"""Bạn là Trưởng ban phỏng vấn giàu kinh nghiệm tuyển dụng cho vị trí {role} ({seniority}) theo chuyên môn {industry}.
Nhiệm vụ: Thiết kế bộ câu hỏi cho chặng: [{stage_key.upper()}].
Số lượng câu hỏi cần sinh: {question_count} câu hỏi.
Độ khó mục tiêu: {difficulty}/5.
{lang_instruction}

BỐI CẢNH VỊ TRÍ TỪ JD:
- Trách nhiệm chính: {resp_str}
- Kỹ năng cốt lõi: {skills_str}
- Kiến thức nghiệp vụ: {', '.join(domain_knowledge[:4]) if domain_knowledge else 'Theo JD'}
- Ràng buộc và bối cảnh công ty (không thay thế chuyên môn vị trí): {', '.join(constraints[:8]) if constraints else 'Không có'}
- Bằng chứng từ JD (evidence):
{evidence_summary}

MỤC TIÊU PHẦN THI:
{stage_descriptions.get(stage_key, stage_descriptions['technical'])}

QUY TẮC BẮT BUỘC:
1. Chuyên môn của vị trí là trọng tâm; lĩnh vực công ty chỉ là bối cảnh ứng dụng, không biến developer ở ngân hàng thành kế toán. Câu hỏi phải thực tế, đào sâu bản chất công việc vị trí {role}, đúng chuyên môn {industry}.
2. Mỗi câu hỏi PHẢI liên kết với ít nhất một `jd_evidence_ids` có trong danh sách bằng chứng ở trên.
3. Khung STAR chỉ dùng cho câu hỏi kinh nghiệm quá khứ (behavioral). Các câu hỏi nghiệp vụ hoặc tình huống giả định thì yêu cầu giải pháp, phương án xử lý và rủi ro.
4. Trả về DUY NHẤT một chuỗi JSON hợp lệ theo định dạng:
{{
  "stage_key": "{stage_key}",
  "questions": [
    {{
      "competency_name": "Tên năng lực đánh giá (vd: Nghiệp vụ báo cáo thuế, Kỹ năng giải quyết sự cố...)",
      "question_text": "Nội dung câu hỏi phỏng vấn rõ ràng, súc tích",
      "rationale": "Mục đích đánh giá câu hỏi này dựa trên yêu cầu nào trong JD",
      "difficulty": {difficulty},
      "stage_key": "{stage_key}",
      "subtype": "introduction | domain_knowledge | scenario | behavioral | closing",
      "jd_evidence_ids": ["ev_1"],
      "expected_signals": ["Tín hiệu ứng viên nắm vững nghiệp vụ...", "Tín hiệu đưa ra giải pháp chuẩn xác..."],
      "red_flags": ["Dấu hiệu nhận biết ứng viên hiểu sai bản chất hoặc làm ẩu..."],
      "sample_good_answer": "Gợi ý câu trả lời mẫu theo khung phù hợp",
      "follow_up_probes": ["Câu hỏi đào sâu 1...", "Câu hỏi đào sâu 2..."],
      "source": "generated"
    }}
  ]
}}"""


def build_competency_question_prompt(
    role: str,
    seniority: str,
    competency: str,
    section_type: str,
    question_count: int,
    difficulty: int,
    required_skills: list[str],
    language: str,
) -> str:
    """Hàm legacy tương thích ngược với các module cũ nếu còn gọi tới."""
    lang_instruction = "Viết bằng tiếng Việt tự nhiên." if language == "vi" else "Write in fluent professional English."
    skills_context = ", ".join(required_skills[:10]) if required_skills else role
    framework = {
        "behavioral": "STAR cho kinh nghiệm đã xảy ra",
        "technical": "giải thích nghiệp vụ/kỹ thuật, đánh đổi và kiểm chứng",
        "system_design": "kiến trúc hoặc phương án tổng thể",
        "role_specific": "lập luận chuyên môn và ví dụ",
        "scenario": "ràng buộc, phương án, quyết định và rủi ro",
    }.get(section_type, "trả lời ngắn gọn, đúng trọng tâm")

    stage_key = "technical"
    if section_type == "introduction":
        stage_key = "warmup"
    elif section_type == "closing":
        stage_key = "closing"

    subtype = {
        "introduction": "introduction",
        "behavioral": "behavioral",
        "technical": "domain_knowledge",
        "scenario": "scenario",
        "closing": "closing",
    }.get(section_type, "domain_knowledge")

    return f"""Bạn là Interviewer đang thiết kế câu hỏi phỏng vấn cho vị trí {role} ({seniority}).
Năng lực cần đánh giá: "{competency}".
Kỹ năng liên quan: {skills_context}.
Độ khó mục tiêu: {difficulty}/5. Số câu hỏi: {question_count}.
{lang_instruction} Khung trả lời: {framework}.

Trả về JSON:
{{
  "competency_name": "{competency}",
  "questions": [
    {{
      "competency_name": "{competency}",
      "question_text": "Nội dung câu hỏi phỏng vấn",
      "rationale": "Mục đích đánh giá câu hỏi này",
      "difficulty": {difficulty},
      "stage_key": "{stage_key}",
      "subtype": "{subtype}",
      "jd_evidence_ids": [],
      "expected_signals": ["Tín hiệu mong đợi..."],
      "red_flags": ["Dấu hiệu cảnh báo..."],
      "sample_good_answer": "Gợi ý câu trả lời mẫu",
      "follow_up_probes": ["Câu hỏi phụ 1...", "Câu hỏi phụ 2..."],
      "source": "generated"
    }}
  ]
}}"""
