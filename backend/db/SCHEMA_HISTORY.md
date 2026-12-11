# 입찰메이트 DB 스키마 변경 이력

스키마가 언제, 왜 바뀌었는지 시간순으로 정리한 문서입니다. 지금 스키마 설명은 [README.md](README.md)를 보세요.

- 기준: main 에서 `backend/db/schema/`·`schema.sql`·`init_db.py` 를 바꾼 커밋 (2026-12-11 까지)
- 표기: ➕ 테이블 추가 · ➖ 테이블 삭제 · ✏️ 칸 추가·변경 · `#번호` 는 PR

## 한눈에 보기

| 날짜 | 테이블 수 | 무엇이 바뀌었나 | PR |
|---|:-:|---|---|
| 11-11 | 16 | 첫 설계 (차수별 공고·인용 구조) | #1 |
| **11-19** | **28** | **전체 재설계** — 한전 SRM 수집 구조로 바꿈, SQL 파일 7개로 분리 | #17 |
| 11-19 ~ 20 | 28 | 정정 공고 재수집, 경비, 수집 실행 결과 칸 | #17 #21 |
| **11-21** | **26** | **범위 정리** — 4개 빼고 로그인용 2개 추가, 배점표 재설계 | #21 |
| 11-22 ~ 23 | 27 | 규칙 추출 표시, 업체 기준서 업로드 | #23 |
| 11-25 | 27 | 제출서류 원문 근거 칸 · (AI 챗봇 RAG 표는 AI 코드가 따로 만듦) | #26 #42 |
| 11-26 | 28 | 베타 의견 | #43 #49 |
| 12-02 ~ 03 | 30 | LLM 사용량·실패 사례 | #60 #64 |
| **12-06** | **34** | 이메일 인증번호, 관리자 검토, 업체 진위확인, AI 브리핑 | #76 #80 #81 #82 #93 |
| 12-07 | 36 | 알림 (화면·메일) | #103 |
| 12-10 | 39 | AI 초안 실행 이력·반영 기록 | #145 |
| 12-11 | 40 | AI 초안 불러오기 기록 | #157 |

> 테이블 수는 `schema/*.sql` 기준입니다. 운영 DB에는 AI 챗봇 코드(`ai/rag_index.py`)가 만드는 표 8개가 더 있어 **48개 + 뷰 1개**입니다 ([맨 아래](#스키마-파일-밖에서-만드는-표) 참고).

---

## 11월

### 11-11 · 첫 설계 (#1)

`schema.sql` 한 파일, 테이블 16개 + 뷰 1개. 공고를 "원본 공고 → 차수" 로 나누고, 요약 항목마다 원문 인용을 붙이는 구조였습니다.

- ➕ 공고: `procurement_sources`, `notices`, `notice_revisions`, `notice_documents`, `notice_citations`
- ➕ 기준정보: `licenses`, `regions`, `document_types`
- ➕ 업체: `company_profiles`, `company_licenses`, `company_held_documents`
- ➕ 추천·요약·서류: `notice_required_licenses`, `notice_allowed_regions`, `notice_summary_items`, `notice_required_documents`, `company_checklist_items`
- ➕ 뷰: `current_notice_revisions`

> 같은 날 폴더가 실수로 지워졌다가 바로 되돌려졌습니다 (#6). 스키마 변화는 없습니다.

### 11-19 · 전체 재설계 (#17)

한전 SRM 에서 실제로 받는 데이터(공고번호, 투찰제한, 첨부)에 맞춰 **처음부터 다시 설계**했습니다. 11-11 테이블 16개는 전부 없어졌습니다.

- 공고 키를 SRM **공고번호(`notice_no`)** 로 바꿈 (차수 테이블 대신 `bid_notice` 한 줄)
- `schema.sql` 한 파일 → **업무 영역별 7개 파일**로 분리 (`01_reference` ~ `07_views`), 진입점은 `init_db.py`

| 파일 | 추가된 테이블 |
|---|---|
| 01 기준정보 | `license_master`, `restricted_qualification_master`, `restricted_qualification_equivalence`, `srm_region_group_master`, `srm_region_district_master`, `license_equivalence` |
| 02 업체 | `company`, `company_license`, `company_restricted_qualification`, `company_notification_setting` |
| 03 공고·수집 | `bid_notice`, `bid_restriction_snapshot`, `bid_restriction_category`, `bid_restriction_item`, `bid_attachment`, `bid_document_content`, `collect_run` |
| 04 문서 분석 | `notice_analysis_cache`, `document_extraction` |
| 05 판정·점수 | `company_bid_eligibility`, `evaluation_rule`, `company_evaluation_draft` |
| 06 서류·관심·일정·알림 | `required_document_item`, `company_document_check`, `document_template_item`, `favorite_notice`, `notice_schedule_event`, `notice_notification` |
| 07 뷰 | `v_recommendation` (기존 `current_notice_revisions` 대체) |

같은 PR 에서 **정정 공고 재수집**용 칸도 붙었습니다.

- ✏️ `bid_notice`: `api_created_at`, `srm_revision`, `needs_recollect`, `recollect_reason`, `last_collected_at`

### 11-20 · 경비·수집 결과 (#21)

- ✏️ `bid_notice`: `overhead_cost_amount` (경비를 따로 저장)
- ✏️ `collect_run`: 신규·완료·보류·실패·갱신·정정 건수, 수집 모드, 조회 기간 등 10개 칸 (자동 수집 결과 기록)

### 11-21 · 범위 정리 (#21)

쓰지 않을 표를 빼고, 로그인 기능에 맞춰 사용자 표를 넣었습니다. **28 → 26개**.

- ➖ `document_extraction` — 근거는 결과 표마다 직접 둠 (원문 인용·파일 해시)
- ➖ `license_equivalence` — 면허는 같은 코드만 인정
- ➖ `company_notification_setting` — 알림 설정은 사용자 단위로 (`app_user`)
- ➖ `document_template_item` — 공고별 제출서류는 문서에서 추출
- ➕ `app_user`, `company_user` — 로그인 사용자, 업체 소속
- ✏️ `evaluation_rule` **재설계** — 배점표를 트리(`parent_id`, `position`)로, 산식 출처(`formula_source`, 그림 `image_path`), 반올림 규칙, 원문 근거(`attachment_id`, `source_sha256`, `source_quote`), 검증 상태(`verification_status`)
  - 빠진 칸: `rounding_rule` → `rounding_digits`·`rounding_mode`, `verified` → `verification_status`
- ✏️ `favorite_notice`: `company_id` → `user_id` (관심공고는 사용자별)
- ✏️ `notice_notification`: `user_id`
- ✏️ `bid_document_content`: `parser_version` (본문 전처리 버전)
- ✏️ `company_document_check`: `issued_at` / `company_evaluation_draft`: `updated_by`
- ✏️ `srm_region_district_master`: `si_name`, `gun_name`, `gu_name` (시·군·구 칸 분리)

### 11-22 ~ 23 · 규칙 추출, 업체 기준서 (#23)

- ✏️ `bid_document_content`: `rule_extracted` (규칙으로 배점을 뽑았는지)
- ✏️ `collect_run`: `rule_checked_count`, `rule_extracted_count` (규칙 추출 성공률)
- ➕ `company_uploaded_criteria` — 공고에 기준서가 없을 때 업체가 직접 올린 파일

### 11-25 · 제출서류 원문 근거 (#26)

- ✏️ `required_document_item`: `source_quote`, `source_sha256`, `updated_by` (규칙·LLM 어느 쪽이 썼는지)

### 11-26 · 베타 의견 (#43, #49)

- ➕ `beta_feedback` — 사용자 의견
- ✏️ `beta_feedback`: `status`, `status_updated_at`, `status_updated_by` (관리자 처리 상태)

---

## 12월

### 12-02 ~ 03 · LLM 사용량 (#60, #64)

- ➕ `llm_usage_event` — LLM 호출 1건마다 토큰·비용 기록 (+ 12-03 `reason` 실패 이유)
- ➕ `llm_failure_case` — 실패한 응답 본문 (관리자 확인용)

### 12-06 · 인증번호·관리자 검토·브리핑 (#76, #80, #81, #82, #93)

하루에 가장 많이 바뀐 날입니다. **30 → 34개**.

| 기능 | 변경 |
|---|---|
| 회원가입·비밀번호 찾기 | ➕ `email_code` (이메일 인증번호) |
| 로그인 잠금 | ✏️ `app_user`: `failed_logins`, `locked_at` (7회 실패 잠금) |
| 업체 진위확인 | ✏️ `company`: `representative_name`, `opening_date`, `nts_verified_at` |
| 제출서류 규칙 | ✏️ `notice_analysis_cache`: `document_band`, `document_note` |
| 관리자 검토 | ➕ `admin_review` (제출서류·배점 초안 저장 → 반영) |
| AI 브리핑 | ➕ `notice_briefing` (공고별 AI 요약), `briefing_llm_daily` (하루 호출 횟수) |

> `briefing_llm_daily` 는 12-09 하루 한도를 없앤 뒤(#117) 쓰지 않습니다. 예전 기록 보존용으로 남겨 둡니다.

### 12-07 · 알림 (#103)

- ➕ `notification` — 화면 알림
- ➕ `notification_job` — 알림 메일 발송 작업
- ✏️ `app_user`: `email_prefs` (받을 메일 종류)

### 12-10 · AI 초안 이력 (#145)

AI 초안을 관리자가 반영하기 전까지 사용자 화면에 보이지 않게 하고, 실행·반영 기록을 남깁니다.

- ➕ `llm_draft_run` — AI 초안 실행 1건 (대기·실행 중·완료·실패, 최초 응답 원본)
- ➕ `admin_review_publish` — 관리자가 반영할 때마다 반영본 기록
- ➕ `llm_draft_policy` — 전체 초안을 언제부터 저장했는지 (1행)
- ✏️ `admin_review`: `llm_run_id` (어느 AI 실행에서 온 초안인지)

### 12-11 · AI 초안 불러오기 (#157)

- ✏️ `llm_draft_run`: `source_sha` (초안을 만들 때 읽은 첨부 해시 — 정정공고로 첨부가 바뀌었는지 확인)
- ➕ `admin_review_restore` — 예전 AI 초안을 다시 불러온 기록

---

## 스키마 파일 밖에서 만드는 표

AI 챗봇 코드 `ai/rag_index.py` 가 직접 만듭니다 (11-25, #42). `schema/*.sql` 에는 없습니다.

| 표 | 용도 |
|---|---|
| `rag_document`, `rag_chunk` | 챗봇 검색용 원문 조각 |
| `rag_chunk_fts` (+ SQLite 내부 표 5개) | 전문 검색 색인 |
| `qna_llm_daily` | 챗봇 하루 호출 횟수. 12-09 한도를 없앤 뒤(#118) 쓰지 않음 |

## 바꿀 때 지킬 것

- 칸 추가: SQL 파일 + `init_db.py` 의 `COLUMN_MIGRATIONS` 둘 다 (기존 DB 에도 적용되게)
- 표 삭제·재정의: `RETIRED_TABLES`·`REDEFINED_TABLES` (데이터가 있으면 멈춤)
- 바꾼 뒤 이 문서에 날짜·PR 한 줄 추가
