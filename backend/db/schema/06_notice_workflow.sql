-- 06. 필요서류·즐겨찾기·일정·알림
-- 쓰는 모듈:
--   required_document_item  → LLM 추출 저장 (칸 형식은 AI 파트와 확정)
--   company_document_check  → (예정) 서류 체크 API ← 프론트 필요서류 탭(UI-05). 자동 심사 입력
--   favorite_notice         → backend/favorites.py (관심공고 API) ← 프론트 별표 토글(UI-01·06), 사용자 개인별
--   notice_schedule_event   → (예정) 수집기 또는 백엔드 (API 일정 + SRM 개찰일시 + 문서 추출 제출기한) — 팀 결정 필요
--   notice_notification     → (예정) 알림 발송 모듈 — 담당 팀 결정 필요 (기획서상 알림 연동은 AI 팀)
-- 읽는 모듈: (예정) 필요서류 탭·달력·추천 목록 API, 알림 발송
-- 의존: 02_company.sql, 03_bid_collection.sql

-- 공고별 필요서류 (공고문 + 적격심사기준에서 추출)
CREATE TABLE IF NOT EXISTS required_document_item (
    id                   INTEGER PRIMARY KEY,
    notice_no            TEXT NOT NULL REFERENCES bid_notice(notice_no) ON DELETE CASCADE,
    stage                TEXT NOT NULL CHECK (stage IN
                             ('BASIC',          -- 1) 입찰참가신청 및 기본서류
                              'ELIGIBILITY',    -- 2) 입찰참가자격 증명 서류
                              'QUALIFICATION',  -- 3) 적격심사서류
                              'SUPERVISOR')),   -- 라) 감독부서 제출서류(인원장비 서류심사)
    submit_to            TEXT NOT NULL DEFAULT 'CONTRACT_DEPT' CHECK (submit_to IN ('CONTRACT_DEPT', 'SUPERVISOR_DEPT')),
    position             INTEGER NOT NULL,
    name                 TEXT NOT NULL,
    requirement_type     TEXT NOT NULL CHECK (requirement_type IN ('REQUIRED', 'CONDITIONAL', 'OPTIONAL')),
    alternative_group    TEXT,                          -- '택1' 묶음: 같은 값끼리 하나만 충족하면 됨
    condition_note       TEXT,                          -- 예: 가점 필요시, 1억 이상일 시, 원본대조필 필수
    validity_note        TEXT,                          -- 예: 입찰공고일 기준 최근 2년간
    source_attachment_id INTEGER REFERENCES bid_attachment(id) ON DELETE SET NULL,
    source_location      TEXT,
    source_quote         TEXT,
    source_sha256        TEXT,
    updated_by           TEXT CHECK (updated_by IN ('PARSER', 'LLM', 'USER')),
    verification_status  TEXT NOT NULL DEFAULT 'UNVERIFIED'
                             CHECK (verification_status IN ('UNVERIFIED', 'VERIFIED', 'REVIEW')),
    UNIQUE (notice_no, stage, position)
);

-- 표준 제출서류 목록(document_template_item)은 2026-11-21 뺐다 (공고별 필요서류는 LLM 추출로 대체)

-- 업체별 서류 준비 체크 (자동 심사 입력). 발급일은 사용자가 선택 입력, 비면 유효기간 판단은 '확인 필요'
-- 같은 업체가 다른 공고에서 입력한 같은 서류의 발급일은 API가 다시 보여 준다
CREATE TABLE IF NOT EXISTS company_document_check (
    company_id   TEXT NOT NULL REFERENCES company(company_id) ON DELETE CASCADE,
    item_id      INTEGER NOT NULL REFERENCES required_document_item(id) ON DELETE CASCADE,
    status       TEXT NOT NULL CHECK (status IN ('READY', 'NOT_READY', 'NOT_APPLICABLE', 'REVIEW')),
    issued_at    TEXT,                                   -- 서류 발급일 YYYY-MM-DD (선택)
    updated_at   TEXT NOT NULL,
    PRIMARY KEY (company_id, item_id)
);

-- 관심공고 (별표) — 사용자 개인별. 캘린더도 내 관심공고만 보여 준다
CREATE TABLE IF NOT EXISTS favorite_notice (
    user_id     TEXT NOT NULL REFERENCES app_user(user_id) ON DELETE CASCADE,
    notice_no   TEXT NOT NULL REFERENCES bid_notice(notice_no) ON DELETE CASCADE,
    created_at  TEXT NOT NULL,
    PRIMARY KEY (user_id, notice_no)
);

-- 달력 일정. 적격심사서류 제출기한은 통보서 접수일로부터 5일 이상 지정(적격심사기준 제8조 ②)이라
-- 개찰 전에는 확정 불가 → confirmed=0 인 참고 일정(개찰일+7일)으로 표시
CREATE TABLE IF NOT EXISTS notice_schedule_event (
    id          INTEGER PRIMARY KEY,
    notice_no   TEXT NOT NULL REFERENCES bid_notice(notice_no) ON DELETE CASCADE,
    event_type  TEXT NOT NULL CHECK (event_type IN
                    ('ATTEND_REQ_BEGIN', 'ATTEND_REQ_CLOSE', 'BID_BEGIN', 'BID_END', 'OPEN_BID',
                     'QUALIFICATION_DOC_DUE', 'FIELD_INTRO')),
    event_at    TEXT,
    source      TEXT NOT NULL CHECK (source IN ('OPEN_API', 'SRM', 'DOCUMENT', 'ESTIMATED')),
    confirmed   INTEGER NOT NULL DEFAULT 1 CHECK (confirmed IN (0, 1)),
    note        TEXT,
    UNIQUE (notice_no, event_type)
);

-- 알림 발송 이력 (중복 발송 방지) — 수신 설정이 사용자 단위라 이력도 사용자 단위.
-- company_id 는 어느 소속 업체의 맞춤 판정으로 보냈는지 기록 (업체 삭제 시 이력은 남김)
CREATE TABLE IF NOT EXISTS notice_notification (
    id           INTEGER PRIMARY KEY,
    user_id      TEXT NOT NULL REFERENCES app_user(user_id) ON DELETE CASCADE,
    company_id   TEXT REFERENCES company(company_id) ON DELETE SET NULL,
    notice_no    TEXT NOT NULL REFERENCES bid_notice(notice_no) ON DELETE CASCADE,
    channel      TEXT NOT NULL CHECK (channel IN ('EMAIL', 'TELEGRAM')),
    reason       TEXT NOT NULL DEFAULT 'NEW' CHECK (reason IN ('NEW', 'CORRECTED', 'CANCELLED')),
    send_status  TEXT NOT NULL CHECK (send_status IN ('PENDING', 'SENT', 'FAILED')),
    error        TEXT,
    sent_at      TEXT,
    created_at   TEXT NOT NULL,
    UNIQUE (user_id, notice_no, channel, reason)
);

-- 베타 의견 (POST /api/feedback): general=의견 보내기, reaction=👍👎, survey=베타 설문.
-- user_id 는 로그인 세션 기준 (화면이 보낸 context 의 user_id 는 믿지 않는다). 첨부 이미지는 원본 바이트(최대 3MB)
CREATE TABLE IF NOT EXISTS beta_feedback (
    id               INTEGER PRIMARY KEY,
    kind             TEXT NOT NULL CHECK (kind IN ('general', 'reaction', 'survey')),
    user_id          TEXT REFERENCES app_user(user_id) ON DELETE SET NULL,
    notice_no        TEXT,                  -- context.notice_no (공고가 지워져도 의견은 남긴다)
    category         TEXT CHECK (category IN ('BUG', 'INCONVENIENT', 'IDEA', 'GOOD')),
    target           TEXT CHECK (target IN ('judgment', 'score', 'qna', 'documents', 'rules')),
    ref_id           TEXT,                  -- documents: required_document_item.id / rules: evaluation_rule.id / qna: answer_id
    value            TEXT CHECK (value IN ('up', 'down')),
    message          TEXT,                  -- general 내용 / reaction 이유 한 줄
    email            TEXT,
    payload          TEXT,                  -- survey answers 또는 reaction extra (JSON)
    context          TEXT,                  -- 보던 화면·브라우저 등 (JSON)
    attachment_name  TEXT,
    attachment_type  TEXT,
    attachment_data  BLOB,
    created_at       TEXT NOT NULL,
    -- 처리 상태 (관리자): NEW 미확인 → CHECKED 확인함 → DONE 반영함
    status             TEXT NOT NULL DEFAULT 'NEW' CHECK (status IN ('NEW', 'CHECKED', 'DONE')),
    status_updated_at  TEXT,
    status_updated_by  TEXT REFERENCES app_user(user_id) ON DELETE SET NULL,
    author_withdrawn   INTEGER NOT NULL DEFAULT 0   -- 보낸 회원이 탈퇴함 → 관리자 화면에 '탈퇴한 회원입니다' (#173)
);

-- LLM 호출·사용량 기록 (이슈 #56). AI 모듈 사용량 이벤트(ai/llm_usage.py) 한 건 = 한 행.
-- 질문·첨부 본문·API 키는 저장하지 않는다. 토큰은 llm_api_response 행에만 있다 (합산은 그 행만).
CREATE TABLE IF NOT EXISTS llm_usage_event (
    id               INTEGER PRIMARY KEY,
    at               TEXT NOT NULL,          -- UTC ISO 시각 (이벤트 기록 시각)
    day              TEXT NOT NULL,          -- 한국 날짜 YYYY-MM-DD (집계용)
    event            TEXT NOT NULL,          -- llm_api_attempt | llm_api_response | llm_api_error | llm_validation_failed | llm_save_failed | llm_saved | llm_answered
    task             TEXT NOT NULL,          -- evaluation_rules(산식) | required_documents(제출서류) | notice_qna(챗봇)
    notice_no        TEXT,
    model            TEXT,
    response_id      TEXT,
    provider_status  TEXT,
    http_status      INTEGER,
    error_type       TEXT,
    input_tokens     INTEGER,
    output_tokens    INTEGER,
    total_tokens     INTEGER,
    reason           TEXT                    -- 실패 이유 (검증·저장 실패 시 AI 모듈이 남긴 문장)
);
CREATE INDEX IF NOT EXISTS llm_usage_event_day ON llm_usage_event (day, task);
-- 같은 이벤트를 두 번 넣지 않게 (로그를 다시 읽어도). response_id 가 없는 이벤트도 막도록 빈 문자열로 비교
CREATE UNIQUE INDEX IF NOT EXISTS llm_usage_event_once ON llm_usage_event (at, event, task, ifnull(response_id, ''));

-- LLM 실패 사례 (이슈 #63): 검증·저장 실패(llm_*_failed) 때마다 한 줄씩 쌓는다 (덮어쓰지 않음).
-- 응답 본문(raw_output)은 공고 원문 인용이 들어가므로 관리자 API 로만 보고, 30일 지나면 지운다 (나머지 칸은 남김)
CREATE TABLE IF NOT EXISTS llm_failure_case (
    id                INTEGER PRIMARY KEY,
    at                TEXT NOT NULL,          -- UTC ISO 시각
    task              TEXT NOT NULL,          -- required_documents | evaluation_rules | notice_qna
    notice_no         TEXT,
    phase             TEXT NOT NULL,          -- 이벤트 이름에서: llm_validation_failed → validation (preflight / validation / save)
    error_type        TEXT,                   -- 예외 클래스
    reason            TEXT,                   -- 에러 메시지 (항목 이름·인용문 포함)
    document_version  TEXT,                   -- 같은 입력 재현용
    attachment_ids    TEXT,                   -- JSON 배열
    model             TEXT,
    response_id       TEXT,
    input_chars       INTEGER,
    input_tokens      INTEGER,
    output_tokens     INTEGER,
    total_tokens      INTEGER,
    raw_output        TEXT                    -- 응답 본문 (최대 20,000자). 30일 지나면 NULL
);
CREATE INDEX IF NOT EXISTS llm_failure_case_at ON llm_failure_case (at);
CREATE UNIQUE INDEX IF NOT EXISTS llm_failure_case_once ON llm_failure_case (at, phase, task, ifnull(response_id, ''));

-- 관리자 검토: 규칙으로 못 만든 제출서류(documents)·배점(rules) 초안 → 관리자 저장(DRAFT) → 서버 반영(PUBLISHED)
-- draft 는 초안 JSON 목록. 반영하면 required_document_item / evaluation_rule 에 updated_by='USER' 로 들어간다.
-- 반영 후 다시 고쳐 저장하면 status=DRAFT 가 되지만, 다시 반영할 때까지 이전에 반영한 내용이 사용자에게 보인다.
CREATE TABLE IF NOT EXISTS admin_review (
    notice_no     TEXT NOT NULL REFERENCES bid_notice(notice_no) ON DELETE CASCADE,
    kind          TEXT NOT NULL CHECK (kind IN ('documents', 'rules')),
    status        TEXT NOT NULL CHECK (status IN ('DRAFT', 'PUBLISHED')),
    draft         TEXT NOT NULL,                     -- JSON 목록 (제출서류 항목 또는 배점 행)
    draft_source  TEXT,                              -- 초안 출처: LLM(불러오기) / ADMIN(화면에서 저장)
    updated_at    TEXT NOT NULL,
    updated_by    TEXT REFERENCES app_user(user_id) ON DELETE SET NULL,
    published_at  TEXT,
    published_by  TEXT REFERENCES app_user(user_id) ON DELETE SET NULL,
    llm_run_id    INTEGER REFERENCES llm_draft_run(id) ON DELETE SET NULL,  -- 초안을 처음 만든 AI 실행 (#140)
    draft_source_sha TEXT,                           -- 초안을 저장할 때의 첨부 원문 (source_fingerprint). 다르면 반영 거부
    published_source_sha TEXT,                       -- 승인(반영)할 때 본 첨부 원문. 지금 원문과 다르면 공개하지 않는다
    reopened_at   TEXT,                              -- 정정공고로 다시 검토해야 하는 시각 (저장·AI 초안이 들어오면 비움)
    PRIMARY KEY (notice_no, kind)
);

-- AI 초안 실행 이력 (#140, backend/llm_drafts.py). 실행마다 1줄 추가, 고치거나 지우지 않는다.
-- state: QUEUED(대상 선정) → RUNNING(AI 호출 중) → DONE(관리자 초안 저장됨) / FAILED(사유는 ai_status·reason)
-- original_result 는 검증 전 AI 응답 그대로, items 는 검증 통과 목록 (JSON)
CREATE TABLE IF NOT EXISTS llm_draft_run (
    id                INTEGER PRIMARY KEY,
    notice_no         TEXT NOT NULL REFERENCES bid_notice(notice_no) ON DELETE CASCADE,
    kind              TEXT NOT NULL CHECK (kind IN ('documents', 'rules')),
    state             TEXT NOT NULL CHECK (state IN ('QUEUED', 'RUNNING', 'DONE', 'FAILED')),
    ai_status         TEXT,      -- AI 함수 결과: ready / needs_review / empty / api_failed / … / save_failed
    reason            TEXT,
    original_result   TEXT,
    items             TEXT,
    issues            TEXT,
    validation_errors TEXT,
    model             TEXT,
    response_id       TEXT,
    prompt_version    TEXT,
    document_version  TEXT,
    attachment_ids    TEXT,
    presumed_price    INTEGER,
    source_sha        TEXT,      -- 실행 때 첨부 [[id, sha256], …] (정정공고 확인용, 백엔드가 계산)
    queued_at         TEXT NOT NULL,
    started_at        TEXT,
    finished_at       TEXT,
    state_updated_at  TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS llm_draft_run_notice ON llm_draft_run (notice_no, kind, id);

-- 관리자 반영 기록 (#140): 서버에 반영할 때마다 1줄. 다시 반영해도 이전 기록은 남는다
CREATE TABLE IF NOT EXISTS admin_review_publish (
    id            INTEGER PRIMARY KEY,
    notice_no     TEXT NOT NULL REFERENCES bid_notice(notice_no) ON DELETE CASCADE,
    kind          TEXT NOT NULL CHECK (kind IN ('documents', 'rules')),
    llm_run_id    INTEGER REFERENCES llm_draft_run(id) ON DELETE SET NULL,
    items         TEXT NOT NULL,   -- 반영한 목록 (JSON)
    published_at  TEXT NOT NULL,
    published_by  TEXT REFERENCES app_user(user_id) ON DELETE SET NULL
);
CREATE INDEX IF NOT EXISTS admin_review_publish_notice ON admin_review_publish (notice_no, kind, id);

-- AI 초안 불러오기 기록 (#140): 저장된 AI 실행의 목록으로 관리자 편집본을 되돌린 때
CREATE TABLE IF NOT EXISTS admin_review_restore (
    id            INTEGER PRIMARY KEY,
    notice_no     TEXT NOT NULL REFERENCES bid_notice(notice_no) ON DELETE CASCADE,
    kind          TEXT NOT NULL CHECK (kind IN ('documents', 'rules')),
    llm_run_id    INTEGER REFERENCES llm_draft_run(id) ON DELETE SET NULL,
    restored_at   TEXT NOT NULL,
    restored_by   TEXT REFERENCES app_user(user_id) ON DELETE SET NULL
);

-- 전체 AI 초안 적용 시작 시각 (#140). 이 시각 이후 처음 본 공고만 자동 대상, 그 전 공고는 llm_drafts --all 로
CREATE TABLE IF NOT EXISTS llm_draft_policy (
    id                INTEGER PRIMARY KEY CHECK (id = 1),
    full_draft_since  TEXT NOT NULL
);

-- 공고 상세 AI 브리핑 (backend/briefing.py, AI 함수 ai/notice_briefing.py). 공고마다 1줄.
-- version = 근거·서류 검토 상태·모델·프롬프트 버전 해시 → 다르면 옛 요약은 안 보인다.
-- status: READY(요약 있음) / EMPTY(요약할 근거 없음) / GENERATING(만드는 중, 2분 지나면 다시 만들 수 있음)
CREATE TABLE IF NOT EXISTS notice_briefing (
    notice_no   TEXT PRIMARY KEY REFERENCES bid_notice(notice_no) ON DELETE CASCADE,
    version     TEXT NOT NULL,
    status      TEXT NOT NULL CHECK (status IN ('READY', 'EMPTY', 'GENERATING')),
    briefing    TEXT,                                -- JSON {checks, document_ids, sources}
    updated_at  TEXT NOT NULL
);
-- 브리핑 LLM 하루 시도 횟수 (챗봇 qna_llm_daily 와 따로). #115 로 하루 한도를 없애 지금은 안 쓴다 (예전 기록 보존)
CREATE TABLE IF NOT EXISTS briefing_llm_daily (
    day       TEXT PRIMARY KEY,                      -- 한국 날짜 YYYY-MM-DD
    attempts  INTEGER NOT NULL
);

-- 수집기가 지금 받고 있어 관리자 수정을 막는 공고 (backend/collect_lock.py)
CREATE TABLE IF NOT EXISTS collect_hold (
    notice_no TEXT PRIMARY KEY
);

-- 관리자가 올린 적격심사기준과 SRM 재수집 (backend/criteria_uploads.py)
CREATE TABLE IF NOT EXISTS admin_criteria_upload (
    notice_no     TEXT PRIMARY KEY REFERENCES bid_notice(notice_no) ON DELETE CASCADE,
    attachment_id INTEGER,
    state         TEXT NOT NULL CHECK (state IN ('EXTRACTING', 'COMPLETE', 'INCOMPLETE', 'SRM_RECEIVED')),
    reason        TEXT,
    uploaded_at   TEXT NOT NULL,
    retried_on    TEXT  -- SRM 에서 다시 받으려 한 마지막 날짜 (YYYY-MM-DD)
);

-- 정정 후 배점에 적용할 기준서와 관리자 검토가 필요한 처리 상태
CREATE TABLE IF NOT EXISTS notice_evaluation_source (
    notice_no    TEXT PRIMARY KEY REFERENCES bid_notice(notice_no) ON DELETE CASCADE,
    attachment_id INTEGER,
    sha256       TEXT,
    state        TEXT NOT NULL CHECK (state IN ('pending', 'ready', 'save_failed', 'source_uncertain')),
    retry_from_sha TEXT  -- 공식 기준서 받기 실패 시, 다음 시도에서 정정본을 구별할 직전 첨부 해시
);
