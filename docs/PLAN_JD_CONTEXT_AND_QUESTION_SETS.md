# Kế hoạch chi tiết: tạo và nạp context JD cho phỏng vấn ba chặng

**Trạng thái:** Đề xuất, chưa triển khai. **Nguồn làm việc:** `D:/DOANNHATLE_COPY/Interview_Coach_SRC_CODE/FE` và `D:/DOANNHATLE_COPY/Interview_Coach_SRC_CODE/BE`. Không sửa trong `D:/DOANNHATLE` hoặc trên VPS.

## 0. Mục tiêu và ranh giới bất biến

- File người dùng tải lên là **Job Description (JD)**, không phải CV. Câu hỏi phải dựa trên trách nhiệm và năng lực tuyển dụng có trong JD; không thêm CV vào phạm vi này.
- Một phiên có đúng ba chặng `warmup` (mở đầu), `technical` (chuyên môn, bao gồm nghiệp vụ/tình huống/hành vi phù hợp), `closing` (chào kết). Tạo nhiều câu cho từng chặng và có thể nhiều biến thể bộ đề từ một JD. Một phiên chọn **một biến thể đã kiểm định**, không trộn ngẫu nhiên.
- **Giữ nguyên** VoiceInterviewOrchestrator, Jev turn judge, WebSocket event, ASR/TTS, follow-up theo câu trả lời, skip/re-roll, timer, xác nhận chuyển chặng và chấm điểm. Không viết lại engine hội thoại hoặc giao diện phòng phỏng vấn.
- Chỉ thay pipeline phân tích JD, tạo/kiểm định bộ đề, adapter nạp context cho phiên JD và giao diện review/setup. Phiên `pre-made`/ngân hàng câu hỏi phải giữ hành vi cũ; job cũ vẫn đọc được.
- `BE/docs/PLAN_ADAPTIVE_JD_INTERVIEW_FLOW.md` là kế hoạch khác về điều phối Jev/chuyển chặng. Không triển khai thay đổi điều phối trong tài liệu đó như một phần của kế hoạch này.

## 1. Bản đồ hệ thống hiện tại và lỗi đã xác nhận từ mã nguồn

| Điểm nối | File tương ứng (đường dẫn tính từ FE hoặc BE) | Hiện trạng cần sửa |
| --- | --- | --- |
| Nhận JD | FE `src/components/user-component/practice/JDInterviewWorkspace.tsx`; BE `app/presentation/api/routers/jd_interview.py` | Nhận text/URL/file đúng mục đích, nhưng FE mặc định `isPublic=true`; file JD có thể không được phép công bố. |
| Trích xuất | BE `app/application/jd_interview/ingestion_service.py` | PDF đọc text layer, DOCX đọc XML, text/URL được chuẩn hóa; chưa nhận biết tài liệu thực sự có đủ dữ liệu JD hay không. |
| Phân tích | BE `app/application/jd_interview/analyzer_service.py`, `schemas.py`, `prompts.py` | LLM lỗi thì fallback thành Software Engineer/junior/kiến thức phần mềm; validator seniority không hiểu cũng đưa về junior. Fallback gắn confidence 0.85 dù không đáng tin. |
| Blueprint | BE `app/application/jd_interview/analyzer_service.py:InterviewPlannerService` | Năm section cố định 1/3/2/2/1; objective/rubric thiên về lập trình và kiến trúc hệ thống. |
| Sinh câu | BE `app/application/jd_interview/question_generator.py`, `prompts.py` | Prompt không nhận đoạn bằng chứng JD/trách nhiệm; nhận role, level, competency, skill. LLM lỗi/trả thiếu thì lấp bằng template code, DB, Redis; mỗi section có 2048 output tokens. |
| Kiểm định | BE `app/application/jd_interview/question_generator.py:QualityGateValidator`, `orchestrator.py` | `passed` không chặn xuất bản; có warning vẫn `COMPLETED`. GET status từ DB trả `warnings: []` thay vì warning thật. |
| Tạo phiên | BE `app/presentation/api/routers/jd_interview.py:start_interview_from_jd_job` | Tạo session `domain_id=None`, `role_id=None`, `language=vi`; schema nhận `selected_stages/stage_configs` nhưng route không persist các lựa chọn. Một job hiện gắn một `session_id`. |
| Persona | BE `app/presentation/api/routers/voice_ws.py`, `app/infrastructure/llm/prompt_templates.py` | Thiếu role_id thì mặc định Software Engineer; prompt chung mặc định Senior Tech Lead và ví dụ IT. Không được dùng trực tiếp role do client gửi làm nguồn tin cậy. |
| Ánh xạ câu | BE `app/application/voice/adaptive_flow.py:create_snapshot`, `app/application/voice/orchestrator.py:_resolve_next_intent` | Năm section quy về ba stage không nhất quán: warmup thay câu JD bằng hai câu cố định; resolver khác so `section_type` với stage. Có nhánh fallback sang câu khác hoặc ngân hàng không lọc domain. |
| Setup | FE `src/app/(user)/practice/setup/[interviewId]/setupPlan.ts` | Tối đa 5 lượt cho cả phiên, không khớp 9 câu preview. Một câu có thể cần nhiều lượt hỏi sâu: `turn` không đồng nghĩa `question`. |

Chưa có `job_id`, JD mẫu và log của phiên kế toán thực tế, nên không khẳng định riêng phiên đó rơi vào nhánh fallback nào. Các đường gây lệch ở trên là điều kiện có thật trong code.

## 2. Hợp đồng dữ liệu v2: chốt trước khi lập trình

### 2.1 `JDContextV2` (nguồn chuẩn ở backend)

Theo `job_id`, lưu `schema_version=2`, `source_checksum`, `language`, `industry/domain` (nhãn + confidence), `role_title`, `seniority` (cho phép `unknown`), `company`, `responsibilities[]`, `required_skills[]`, `domain_knowledge[]`, `constraints[]`, `evidence[]`, `analysis_status` (`ready|needs_review|failed`), `warnings[]`, `generation_source` (`llm|verified_fallback`). Mỗi `evidence` có ID, đoạn trích ngắn và vị trí/section trong JD. Phân biệt dữ liệu có trong JD và suy luận của AI; không tạo evidence giả.

- Role/domain/seniority không rõ -> `needs_review`, cho ứng viên xác nhận/sửa trước khi sinh đề; không tự chọn Software Engineer hay junior. Context chỉ được coi là `ready` nếu xác định được vai trò và ít nhất một nhóm trách nhiệm/kỹ năng có bằng chứng.
- Lỗi API, timeout, JSON/schema lỗi: retry giới hạn, sau đó `needs_review` hoặc `failed` với mã lỗi. Không công bố bộ đề từ fallback IT. Tránh log raw JD/PII/API key; JD gốc đã ở `normalized_jds`, không nhân bản vô cớ.

### 2.2 `JDQuestionV2` và `JDScriptVariantV2`

`JDQuestionV2`: `id`, `stage_key` (`warmup|technical|closing`), `subtype` (`introduction|domain_knowledge|scenario|behavioral|closing`), `question_text`, `competency`, `jd_evidence_ids[]`, `rationale`, `difficulty`, `expected_signals[]`, `red_flags[]`, `follow_up_probes[]`, `source` (`generated|reviewed_fallback`), `order_index`.

`JDScriptVariantV2`: `variant_id`, `job_id`, `schema_version`, `context_version`, `status` (`draft|validated|selected`), `stage_pools` chứa ba danh sách câu, `warnings`, `quality_score`, `created_at`. Trường legacy `result.questions[]` là bản phẳng của variant đã chọn để không làm hỏng client cũ. `technical` là tên stage engine hiện có, **không có nghĩa chỉ hỏi lập trình**.

- Mốc đề xuất cho 45 phút/mỗi variant: 2-3 câu mở đầu, 5-8 câu chuyên môn, 1-2 câu chào kết. Số câu thực hỏi là subset theo setup và diễn biến hội thoại, không bắt đọc hết. Mỗi câu chuyên môn phải có evidence JD hoặc nhãn `reviewed_fallback` minh bạch.
- Mục tiêu hai variant nếu JD đủ chi tiết; JD ngắn chỉ một variant tốt, không ép hai bản trùng nhau. `total_questions` là số câu trong variant, `planned_questions` là subset của phiên, `asked_questions` là số câu đã hỏi; không lấy lượt trả lời làm số câu.

### 2.3 `JDSessionSnapshotV2`

Khi `start-session`, server lưu snapshot bất biến gồm `session_id`, `job_id`, `variant_id`, `context_version`, role/domain/seniority/language, `selected_stages`, `planned_question_ids_by_stage`, danh sách `stage_items[]` (text, signals, evidence). Reconnect đọc lại snapshot, không tự tái sinh. Phải check owner; phiên pre-made không có snapshot thì giữ code path cũ.

## 3. Ticket nhỏ, thực hiện tuần tự

Mỗi ticket có owner file rõ ràng; các ticket cùng file **không chạy song song**. Task nào thay contract phải có unit/acceptance test tương ứng, chỉ chạy khi người dùng cho phép theo AGENTS.md.

### P0 - Tạo context và bộ đề đúng JD

**T01 - Phân tích JD, loại bỏ fallback IT.** BE owner: `app/application/jd_interview/analyzer_service.py`, `schemas.py`, `prompts.py`; test mới `tests/unit/test_jd_analysis_context.py`.
- Trích role, domain, seniority và evidence; `unknown` nếu JD không nêu cấp độ. Không dùng confidence giả cho fallback. Retry LLM có giới hạn; lỗi thì `needs_review/failed`, không dùng Software Engineer/junior làm giá trị mặc định.
- Unit: JD kế toán VN, JD SWE EN, JD không có cấp bậc, JD quá ngắn, LLM timeout/JSON sai. Kết quả kế toán không chứa Clean Architecture, SQL, junior nếu JD không có.

**T02 - Blueprint và prompt trung tính theo ngành.** BE owner: `app/application/jd_interview/analyzer_service.py:InterviewPlannerService`, `prompts.py`, `domain/jd_interview.py`; test `tests/unit/test_jd_blueprint.py`. Làm **sau T01**.
- Mục tiêu và phân bố câu theo ba stage; subtype kiến thức nghiệp vụ/tình huống/hành vi khi JD phù hợp. Prompt nhận trách nhiệm, kỹ năng, evidence và ràng buộc không tự thêm kỹ năng ngoài JD; STAR chỉ cho câu hành vi đã xảy ra.
- Không hardcode bộ kế toán cho mọi JD; nếu JD yêu cầu công nợ/thuế thì hỏi về chính yêu cầu đó. Số câu thích ứng thời lượng thay vì cố định 1/3/2/2/1.

**T03 - Sinh stage pools, kiểm định fail-closed.** BE owner: `app/application/jd_interview/question_generator.py`, `orchestrator.py`, `schemas.py`; test `tests/unit/test_jd_question_quality.py`. Làm **sau T02**.
- Sinh theo từng stage với evidence; schema, count và độ dài output đủ; retry riêng stage lỗi, loại trùng. Không fallback template code/Redis cho JD khác ngành. Thiếu dữ liệu -> lỗi rõ hoặc chờ review.
- Gate kiểm tra role/domain, level, language, coverage evidence, trùng và đủ ba stage. Nếu không đạt: không `COMPLETED`, không cho start session. Lưu warning và trả lại trên GET status cả sau restart Redis.

**T04 - Persistence/migration cho context và variants.** BE owner: `app/infrastructure/persistence/models/jd_interview.py`, migration theo quy ước repo, `bootstrap.py` khi thật cần; integration test migration. Làm **sau khi chốt contract T01-T03, trước deploy**.
- Context version và variant có nơi lưu rõ ràng. Quan hệ `job.script` hiện 1-1: giữ script này làm bản phẳng legacy/selected; variant mới dùng bảng/quan hệ riêng, không đổi `uselist=False` ngầm. Thêm liên kết session-snapshot riêng để hỗ trợ nhiều phiên/variant mà không lệ thuộc `job.session_id` duy nhất.
- Viết migration PostgreSQL và SQLite test; không trông chờ `Base.metadata.create_all()` thêm cột cho DB cũ. Job cũ đánh dấu `legacy`, không tự sửa/chuyển câu hỏi cũ; API cũ vẫn đọc được.

### P1 - Nạp context đúng vào phiên, không thay engine

**T05 - API review, chọn variant, tạo snapshot.** BE owner: `app/presentation/api/routers/jd_interview.py`, `app/presentation/api/schemas/jd_interview.py`; test `tests/acceptance/test_jd_interview_api.py`. Sau T04.
- Luồng: upload -> `needs_review` nếu thiếu dữ liệu -> xác nhận/sửa role/domain/level -> tái sinh variant theo context đã chốt -> preview -> chọn `variant_id` -> start. Check owner ở mọi endpoint, retry idempotent, không cho chọn variant của người khác.
- Start-session chỉ nhận variant `validated`, lưu snapshot bất biến; thực sự dùng `selected_stages/stage_configs` và số câu đã chọn. `first_question/all_questions` lấy từ subset; language/role/level từ context server. Pre-made và endpoint `/api/v1/interviews` không đổi.

**T06 - Adapter persona cho JD.** BE owner: `app/presentation/api/routers/voice_ws.py` và helper mới `app/application/jd_interview/session_context.py`; test `tests/acceptance/test_voice_e2e_stages.py`. Sau T05.
- Sau auth/owner check, lookup snapshot theo `session_id` **trước** khi tạo VoiceInterviewOrchestrator. Nạp role, level, language, company, domain từ server snapshot. JD kế toán không còn rơi vào Software Engineer/Senior Tech Lead.
- Với **JD v2 duy nhất**, truyền `system_prompt` JD-specific qua tham số đã có: persona nhà tuyển dụng đúng ngành, vẫn giữ một câu/lượt, phong cách hội thoại, follow-up, chuyển chặng tự nhiên. Không sửa prompt mặc định cho pre-made. Không tin role do `client_ready` gửi để ghi đè server.
- Reconnect lấy cùng snapshot; không đưa raw JD toàn văn vào mỗi lượt prompt.

**T07 - Adapter câu hỏi vào ba stage.** BE owner: adapter JD trong `app/application/voice/adaptive_flow.py:create_snapshot`, `app/application/voice/orchestrator.py:_resolve_next_intent`; test `tests/unit/test_adaptive_interview_flow.py`, `tests/unit/test_voice_orchestrator.py`. Sau T06.
- Chỉ JD v2 đọc `stage_key` trực tiếp từ snapshot, dùng question ID ổn định. Warmup lấy câu mở đầu đã preview (nếu thiếu dùng câu mở chung đúng role); technical lấy các subtype nghiệp vụ/tình huống/hành vi theo kế hoạch; closing lấy câu kết. Không dùng `turns_in_current_stage // 2` để chọn trực tiếp từ script phẳng.
- Không fallback sang `items[0]` của stage khác hoặc ngân hàng chung `domain_id=None`; re-roll trong pool cùng stage. Hết pool thì dùng cơ chế đề xuất chuyển chặng/kết thúc đang có. Script là agenda, AI vẫn có quyền hỏi sâu câu hiện tại theo transcript.
- **Dừng ticket và báo lại** nếu thấy cần thay `_run_llm_and_tts_pipeline`, Jev judge, TTS/STT, giao thức WebSocket chung hay luật chuyển chặng. Đó là ngoài ranh giới kế hoạch.

### P2 - Giao diện preview/setup phản ánh đúng phiên thực tế

**T08 - Review context và các variant.** FE owner: `src/components/user-component/practice/JDInterviewWorkspace.tsx`, `src/services/jdInterviewApi.ts`; test FE nếu repo có mẫu test tương ứng. Sau T05.
- Hiển thị role/domain/seniority và đoạn JD liên quan; cho sửa khi `needs_review`; preview ba tab/chặng, số câu và variant. Nêu rõ câu do JD hay fallback được review. Với job cũ hiện nhãn `legacy`.
- `isPublic=false` mặc định ở UI và service; chỉ chia sẻ cộng đồng khi người dùng chủ động bật. Lỗi parse/gate có nguyên nhân và thao tác thử lại, không hiện `COMPLETED` giả.

**T09 - Setup theo subset thay vì giới hạn lượt sai.** FE owner: `src/app/(user)/practice/setup/[interviewId]/PracticeSetupClient.tsx`, `setupPlan.ts`, `src/types/interview.ts` nếu cần; test setup plan. Sau T05 và T08.
- Hiển thị available/selected/planned theo ba chặng; chọn variant và số câu phù hợp thời lượng. `MAX_SESSION_TURNS=5` không được âm thầm cắt bộ 9 câu preview; tách quota câu hỏi và số lượt hỏi sâu. Luồng pre-made tiếp tục theo giới hạn cũ nếu chưa được thay riêng.
- Gửi variant/stages/question IDs vào start-session; server là nguồn chuẩn khi refresh/reconnect, không phụ thuộc sessionStorage. Hạn chế thay đổi `practice/[sessionId]` ở mức metadata/progress cần thiết; không thiết kế lại phòng.

## 4. Thứ tự phát hành và cơ chế rollback

1. BE T01-T04 sau khi có migration, flag `JD_CONTEXT_V2=false` mặc định; có thể chạy shadow validation trên staging nhưng không publish đề v2 lỗi. T05-T07 chỉ dùng path mới với `session_type=jd` + context v2 đã validated. Không xóa DB, job cũ hoặc phiên đang diễn ra.
2. FE T08-T09 sau API v2; field mới optional trong giai đoạn FE/BE deploy lệch giờ. Giữ `result.questions[]`, contract job status và đường legacy. Bật flag có kiểm soát, theo dõi role mismatch, gate failure, fallback usage, context lookup failure. Rollback bằng flag và phiên cũ, không hotfix trên VPS.
3. Telemetry an toàn: `job_id`, `session_id`, context version, domain, stage, question ID, nguồn câu, quality score/reason. **Không log** raw JD, transcript, PII hoặc API key. Ghi rõ lỗi do ingest, analyzer, generator, gate hay adapter.

## 5. Nghiệm thu bắt buộc

- JD kế toán tiếng Việt có yêu cầu công nợ/chứng từ/thuế: role và seniority theo JD; câu chuyên môn có bằng chứng tương ứng; **0 câu code/architecture/Redis/SQL** nếu JD không yêu cầu. Persona không tự nhận là Tech Lead; câu thực hỏi khớp preview/variant.
- JD SWE tiếng Anh có SQL: vẫn tạo câu SWE/SQL đúng nội dung. JD không ghi cấp độ -> `unknown/needs_review`, không junior ngầm. Scan PDF không có text, LLM timeout hoặc JSON hỏng -> lỗi rõ, không `COMPLETED` bằng template IT.
- Gate từ chối sai ngành, không có evidence, trùng lặp hoặc thiếu stage; warning vẫn còn sau restart. Hai variant chỉ xuất hiện nếu thực sự khác nhau. User A không thể chọn/đọc variant private của user B.
- Session JD: warmup/technical/closing đúng câu đã chọn, re-roll cùng pool, reconnect giữ role và snapshot, không bank random. Regression: phiên pre-made, voice streaming, barge-in, TTS fallback, text mode, Jev, chuyển chặng, score/report và job JD legacy.

## 6. Hướng dẫn cho AI agent nhỏ

- Mỗi agent chỉ nhận **một Txx**, đọc AGENTS.md tương ứng; khi task cùng file (T01/T02/T03, T06/T07) phải làm **tuần tự**, không giao song song. Báo cáo diff, contract thay đổi, trường hợp tương thích ngược, test cần chạy và rủi ro.
- Không tự build/test/mở headless UI nếu chưa được người dùng yêu cầu theo AGENTS.md. Không tự commit/push/merge nếu chưa được yêu cầu rõ trong chat; khi được yêu cầu, dùng đúng nhánh/identity và commit nguyên tử theo AGENTS.md. Không tạo worktree/clone và không sửa code trên VPS.
