# 입찰메이트 DB 스키마 변경 이력

DB 스키마가 언제, 왜 바뀌었는지 시간순으로 정리한 문서입니다. 현재 스키마에 대한 설명은 [README.md](README.md)를 참고하세요.

- 기준: main에서 `backend/db/schema/`·`schema.sql`·`init_db.py`를 변경한 커밋 (2026-12-12까지)
- 표기: ➕ 테이블 추가 · ➖ 테이블 삭제 · ✏️ 칸 추가·변경 · `#번호`는 PR 번호
- 설계 당시의 제안·검증 결과와 데이터 정정 스크립트도 해당 날짜에 함께 기록했습니다.

## 한눈에 보기

| 날짜 | 테이블 수 | 무엇이 바뀌었나 | PR |
|---|:-:|---|---|
| 11-11 | 16 | 첫 설계 (차수별 공고·인용 구조) | #1 |
| **11-19** | **28** | **전체 재설계** — 한전 SRM 수집 구조로 전환, SQL 파일 7개로 분리 | #17 |
| 11-19 ~ 20 | 28 | 정정 공고 재수집, 경비, 수집 실행 결과 칸 | #17 #21 |
| **11-21** | **26** | **범위 정리** — 4개 삭제, 로그인용 2개 추가, 배점표 재설계 | #21 |
| 11-22 ~ 23 | 27 | 배점 묶음 행(`GROUP`), 규칙 추출 표시, 업체 기준서 업로드 | #22 #23 |
| 11-25 | 27 | 제출서류 원문 근거 칸 · (AI 챗봇 RAG 표는 AI 코드가 별도로 생성) | #26 #42 |
| 11-26 | 28 | 베타 의견 | #43 #49 |
| 12-02 ~ 03 | 30 | LLM 사용량·실패 사례 | #60 #64 |
| 12-05 | 30 | 의견 대상에 제출서류·배점 추가 | #72 |
| **12-06** | **34** | 이메일 인증번호, 관리자 검토, 업체 진위확인, AI 브리핑 | #76 #80 #81 #82 #93 |
| 12-07 | 36 | 알림 (화면·메일) | #103 |
| 12-10 | 39 | AI 초안 실행 이력·반영 기록 | #145 |
| 12-11 | 40 | AI 초안 불러오기 기록 | #157 |
| 12-12 | 41 | 회원 탈퇴 보관 기간·가입 수, 첨부 출처에 관리자 업로드 추가 | #178 #189 |

> 테이블 수는 `schema/*.sql`을 기준으로 셌습니다. 운영 DB에는 AI 챗봇 코드(`ai/rag_index.py`)가 만드는 표 7개(FTS 내부 표 포함)와 예전 표 `qna_llm_daily` 1개가 더 있어, 41 + 7 + 1 = **49개와 뷰 1개**입니다 ([맨 아래](#스키마-파일-밖에서-만드는-표) 참고).

---

## 11월

### 11-11 · 첫 설계 (#1)

`schema.sql` 한 파일에 테이블 16개와 뷰 1개로 시작했습니다. 공고를 "원본 공고 → 차수"로 나누고, 요약 항목마다 원문 인용을 붙이는 구조였습니다.

- ➕ 공고: `procurement_sources`, `notices`, `notice_revisions`, `notice_documents`, `notice_citations`
- ➕ 기준정보: `licenses`, `regions`, `document_types`
- ➕ 업체: `company_profiles`, `company_licenses`, `company_held_documents`
- ➕ 추천·요약·서류: `notice_required_licenses`, `notice_allowed_regions`, `notice_summary_items`, `notice_required_documents`, `company_checklist_items`
- ➕ 뷰: `current_notice_revisions`

> 같은 날 폴더가 실수로 삭제되었다가 곧바로 복구되었습니다 (#6). 스키마 자체는 바뀌지 않았습니다.

### 11-19 · 전체 재설계 (#17)

한전 SRM에서 실제로 받는 데이터(공고번호, 투찰제한, 첨부)에 맞춰 **처음부터 다시 설계**했습니다. 이 과정에서 11-11의 테이블 16개는 모두 삭제되었습니다.

- 공고 키를 SRM **공고번호(`notice_no`)** 로 바꿨습니다 (차수 테이블 대신 `bid_notice` 한 행으로 관리).
- `schema.sql` 한 파일을 **업무 영역별 7개 파일**(`01_reference` ~ `07_views`)로 나누고, 진입점을 `init_db.py`로 정했습니다.

| 파일 | 추가된 테이블 |
|---|---|
| 01 기준정보 | `license_master`, `restricted_qualification_master`, `restricted_qualification_equivalence`, `srm_region_group_master`, `srm_region_district_master`, `license_equivalence` |
| 02 업체 | `company`, `company_license`, `company_restricted_qualification`, `company_notification_setting` |
| 03 공고·수집 | `bid_notice`, `bid_restriction_snapshot`, `bid_restriction_category`, `bid_restriction_item`, `bid_attachment`, `bid_document_content`, `collect_run` |
| 04 문서 분석 | `notice_analysis_cache`, `document_extraction` |
| 05 판정·점수 | `company_bid_eligibility`, `evaluation_rule`, `company_evaluation_draft` |
| 06 서류·관심·일정·알림 | `required_document_item`, `company_document_check`, `document_template_item`, `favorite_notice`, `notice_schedule_event`, `notice_notification` |
| 07 뷰 | `v_recommendation` (기존 `current_notice_revisions` 대체) |

같은 PR에서 **정정 공고 재수집**에 필요한 칸도 추가되었습니다.

- ✏️ `bid_notice`: `api_created_at`, `srm_revision`, `needs_recollect`, `recollect_reason`, `last_collected_at`

#### 이름 변경 제안 (적용하지 않음)

| 기존명 | 제안명 | 이유 | 영향받는 코드 |
|---|---|---|---|
| `bid_notice.company_id_src` | `orderer_company_code` | `company_id`는 우리 업체(`company`)의 FK 이름인데, 이 컬럼은 발주사 구분(API `companyId=COM01`)이어서 혼동될 수 있음 | `03_bid_collection.sql`, `07_views.sql`, `collect.py`(`upsert_notice`) |
| `bid_document_content.attachment_id` | `bid_attachment_id` | 외래키 이름에 참조 테이블을 드러냄 | `03_bid_collection.sql`, `collect.py`(`save_content`) |
| `required_document_item.source_attachment_id` | `source_bid_attachment_id` | 위와 같음 | `06_notice_workflow.sql` (코드 없음) |
| `company_document_check.item_id` | `required_document_item_id` | `item_id`만으로는 어떤 항목인지 알 수 없음 | `06_notice_workflow.sql` (코드 없음) |
| `notice_analysis_cache`, `notice_schedule_event`, `notice_notification`, `favorite_notice` | `bid_notice_analysis`, `bid_notice_schedule_event`, `bid_notice_notification`, `company_favorite_notice` | 공고 테이블 접두어(`bid_notice`)를 통일하고, 즐겨찾기가 업체 소유임을 드러냄. 기능명세서 §5의 이름과 달라지므로 기획 문서도 함께 수정해야 함 | 04·06·07 SQL, 기능명세서 §5 (코드 없음) |
| `collect_run` | `collection_run` | 동사형 → 명사형 | `03_bid_collection.sql`, `collect.py` |

당시에는 운영 DB가 없어 변경 비용이 SQL과 코드 수정뿐이었습니다. 운영 DB가 생긴 지금 이름을 바꾸려면 `ALTER TABLE ... RENAME` 마이그레이션이 필요합니다.

#### 쓰기 책임 정리 제안

- **AI 추출 결과(`required_document_item`):** AI 파트가 JSON을 반환하면, 백엔드가 [`validate_extraction.py`](../../docs/planning/poc/validate_extraction.py)와 같은 규칙 검증(사정액=API, 근거 문장의 원문 존재 여부 등)을 거쳐 저장하는 방식을 제안합니다. 검증에 실패한 항목은 `verification_status='REVIEW'`로 저장합니다.
- **`notice_schedule_event`:** API·SRM 일정은 수집기가 저장하고, 문서에서 추출한 제출기한은 AI 결과를 저장할 때 함께 넣는 방식을 제안합니다.
- **`notice_notification`:** 발송(알림 문구 생성)은 AI 파트가, 대상 선정과 이력 저장은 백엔드가 맡는 방식을 제안합니다.

실제로는 다음과 같이 정해졌습니다.

- `required_document_item`: 규칙(`collector/analyze_documents`)이 먼저 저장하고, AI 초안은 관리자가 검토한 뒤 반영(`admin_review`)할 때 저장됩니다 (12-06 #82, 12-10 #145).
- `notice_schedule_event`: `schedule`이 공고 일정을 저장하며, AI는 이 표에 쓰지 않습니다.
- `notice_notification`: 사용하지 않습니다. 알림은 12-07에 추가된 `notification`·`notification_job`에 `notifications`가 저장합니다 (#103).

#### 아직 정하지 않았던 것

설계 당시 README에는 다음 두 가지가 미정으로 남아 있었습니다.

- `work_type`(공고유형) 분류 규칙 → 공사 종류는 `backend/document_sets.py`의 `classify()`가 공고마다 계산하도록 정해졌고, `bid_notice.work_type` 칸은 사용하지 않습니다.
- 운영 DB를 PostgreSQL로 옮길지 여부 (기획서 5장) → 서버 1대에서 SQLite로 운영하기로 정했습니다.

#### 설계 검증 (임시 DB)

| 확인 | 결과 |
|---|---|
| 분리 전후 구조 비교 | 기존 `schema.sql`과 분리 파일로 만든 DB의 테이블·컬럼·외래키·인덱스가 동일 (뷰에만 적격심사 조건 추가) |
| ① 초기화 | 01~07 순서로 적용, 테이블 28·뷰 1, `integrity_check=ok` |
| ② 시드 | 면허 3,629 / 자격 20 / 상하위 21 / 지역그룹 18 / 시군구 253, 6자리 복원 확인(`F_011013` 춘천시) |
| ③ 수집 범위 | 30일 API 1,724건 중 적격심사 공사용역 957건만 저장, 처리 대상은 신청 마감 전 공고로 한정. 정정 중복(E012607113)은 최신 행을 저장 |
| ④ 수집 저장 | E012608220: 면허 A06·지역 C, 사정액 271,946,271, A금액 10,171,627, 경비 131,079,269(당시 `net_construction_cost`에 잘못 저장 → 2026-11-20 정정), 개찰 11-26, 첨부 2종·원문 저장 |
| ⑤ 추천 뷰 | 가상 업체 + 판정 2건 중 신청 마감 전 공고만 조회되고 별표도 반영 |
| 재초기화 | 새 DB(업체가 면허를 참조 중)에 `init_db`+`seed_reference`를 재실행하고, 구 `schema.sql`로 만든 DB에 `init_db`를 실행 → 두 DB 모두 행 수 변화 없음, 외래키 위반 0, 뷰 갱신 |
| 컬럼 마이그레이션 | 정정 감지 컬럼이 없던 DB(957건)에 `init_db` 실행 → 컬럼 5개 추가, `api_created_at` 957건·`last_collected_at` 1건 채움, 행 수 변화 없음, 재실행해도 동일 |
| 정정 재수집 | 등록일시가 더 늦은 API 행은 재수집 대상으로 표시하고, 이른 행과 같은 행은 무시. 재수집할 때 정정으로 빠진 첨부는 삭제하고, 남은 첨부는 행 id를 유지하며, 내용이 바뀐 경우에만 `notice_analysis_cache`를 무효화. 실제 SRM 재수집(E012608220)에서 차수 `1` 저장과 표시 해제 확인 |
| 제약 | 없는 시군구, 광역과 맞지 않는 시군구, 사업자번호 형식 오류, 없는 면허, 면허 중복, 판정 상태 오타 → 저장 차단 |

참고: 시드 방식을 `INSERT OR REPLACE`에서 UPSERT로 바꿨습니다. 현재 외래키는 `NO ACTION`이어서 REPLACE도 실패하지는 않습니다. 하지만 나중에 `ON DELETE CASCADE`가 붙으면 REPLACE가 참조 행(업체 면허 등)을 알리지 않고 지워 버릴 수 있습니다.

### 11-20 · 경비·수집 결과 (#21)

- ✏️ `bid_notice`: `overhead_cost_amount` (경비를 별도 칸에 저장)
- ✏️ `collect_run`: 신규·완료·보류·실패·갱신·정정 건수, 수집 모드, 조회 기간 등 칸 10개 (자동 수집 결과 기록)

#### 데이터 정정: 경비 오저장

예전 수집기는 SRM `overHeadCostAmount`(=경비)를 `net_construction_cost`(순공사원가)에 저장했습니다. 지금 수집기는 이 값을 `overhead_cost_amount`에 쓰고 `net_construction_cost`에는 쓰지 않으므로, `net_construction_cost IS NOT NULL`인 행이 정정 대상입니다.

```bash
python -m backend.db.fix_overhead_cost            # 미리보기: 대상·바뀔 값·공고문 원문 근거 (DB 변경 없음)
python -m backend.db.fix_overhead_cost --apply    # 백업(bidmate.sqlite3.bak-시각) 후 한 트랜잭션으로 반영
```

반영 시 `overhead_cost_amount`가 비어 있으면 저장된 값을 옮기고, `net_construction_cost`는 NULL(미확인)로 바꿉니다. 여러 번 실행해도 결과는 같습니다.

#### 데이터 정정: 주력분야 코드·이름 채우기

예전 수집기는 SRM 주력분야 응답 키(`licenseMainCode`/`licenseMainCodeName`)를 잘못 읽어, `bid_restriction_item`의 `LICENSE_MAIN` 행에 `code`·`name`을 NULL로 저장했습니다. 이 스크립트는 저장해 둔 원본(`bid_restriction_snapshot.raw_response`)을 다시 읽어 값을 채우며, SRM에 다시 요청하지 않습니다. 공고별 DB 행 수와 원본 항목 수가 같을 때만 값을 채웁니다.

```bash
python -m backend.db.fix_license_main             # 미리보기 (DB 변경 없음)
python -m backend.db.fix_license_main --apply     # 백업 후 한 트랜잭션으로 반영
```

### 11-21 · 범위 정리 (#21)

사용하지 않을 표를 정리하고, 로그인 기능에 맞춰 사용자 표를 추가했습니다. 테이블은 **28개에서 26개**로 줄었습니다.

- ➖ `document_extraction` — 근거는 결과 표마다 직접 보관 (원문 인용·파일 해시)
- ➖ `license_equivalence` — 면허는 같은 코드만 인정
- ➖ `company_notification_setting` — 알림 설정은 사용자 단위로 관리 (`app_user`)
- ➖ `document_template_item` — 공고별 제출서류는 문서에서 추출
- ➕ `app_user`, `company_user` — 로그인 사용자, 업체 소속
- ✏️ `evaluation_rule` **재설계** — 배점표를 트리(`parent_id`, `position`)로 구성하고, 산식 출처(`formula_source`, 그림 `image_path`), 반올림 규칙, 원문 근거(`attachment_id`, `source_sha256`, `source_quote`), 검증 상태(`verification_status`)를 추가
  - 삭제된 칸: `rounding_rule` → `rounding_digits`·`rounding_mode`, `verified` → `verification_status`
- ✏️ `favorite_notice`: `company_id` → `user_id` (관심공고를 사용자별로 관리)
- ✏️ `notice_notification`: `user_id`
- ✏️ `bid_document_content`: `parser_version` (본문 전처리 버전 — 이때 파서 v2 도입, 12-06 #82에서 3으로 올림)
- ✏️ `company_document_check`: `issued_at` / `company_evaluation_draft`: `updated_by`
- ✏️ `srm_region_district_master`: `si_name`, `gun_name`, `gu_name` (시·군·구 칸 분리)

### 11-22 ~ 23 · 규칙 추출, 업체 기준서 (#22, #23)

- ✏️ `evaluation_rule`: `rule_type`에 묶음 행 `GROUP` 추가 (#22). CHECK 조건이 바뀌어 `REDEFINED_TABLES`로 표를 다시 만들었습니다(비어 있을 때만).
- ✏️ `bid_document_content`: `rule_extracted` (규칙으로 배점을 추출했는지 여부)
- ✏️ `collect_run`: `rule_checked_count`, `rule_extracted_count` (규칙 추출 성공률)
- ➕ `company_uploaded_criteria` — 공고에 기준서가 없을 때 업체가 직접 올린 파일

### 11-25 · 제출서류 원문 근거 (#26)

- ✏️ `required_document_item`: `source_quote`, `source_sha256`, `updated_by` (규칙과 LLM 중 어느 쪽이 저장했는지)

### 11-26 · 베타 의견 (#43, #49)

- ➕ `beta_feedback` — 사용자 의견
- ✏️ `beta_feedback`: `status`, `status_updated_at`, `status_updated_by` (관리자 처리 상태)

#### 데이터 정정: 발주부서 채우기

`--srm-list`로 받은 공고는 공식 API 목록을 거치지 않기 때문에 `bid_notice.place_name`이 비어 있었습니다. SRM 상세 기본정보(`operatingUnitName` + `placeName`)를 이용해 공식 API와 같은 형식(예: `경기본부 기획관리실`)을 만들고, 비어 있는 공고만 채웁니다. 공고 1건당 SRM 요청이 1~2번 발생합니다. 이후 수집부터는 SRM 상세를 수집할 때 함께 채워집니다.

```bash
python -m backend.db.fill_place_name             # 미리보기 (DB 변경 없음)
python -m backend.db.fill_place_name --apply     # 백업 후 반영
```

---

## 12월

### 12-02 ~ 03 · LLM 사용량 (#60, #64)

- ➕ `llm_usage_event` — LLM 호출 1건마다 토큰과 비용을 기록 (+ 12-03 실패 이유 `reason` 추가)
- ➕ `llm_failure_case` — 실패한 응답 본문 (관리자 확인용)

### 12-05 · 의견 대상 확대 (#72)

- ✏️ `beta_feedback.target`: `documents`(제출서류)·`rules`(배점) 추가 (#66). SQLite는 CHECK 조건을 바꿀 수 없어서 `init_db.py`의 `widen_feedback_targets()`가 표를 새로 만들고 행을 옮깁니다.

### 12-06 · 인증번호·관리자 검토·브리핑 (#76, #80, #81, #82, #93)

하루 동안 가장 많은 변경이 있었던 날입니다. 테이블은 **30개에서 34개**로 늘었습니다.

| 기능 | 변경 |
|---|---|
| 회원가입·비밀번호 찾기 | ➕ `email_code` (이메일 인증번호) |
| 로그인 잠금 | ✏️ `app_user`: `failed_logins`, `locked_at` (7회 실패 시 잠금) |
| 업체 진위확인 | ✏️ `company`: `representative_name`, `opening_date`, `nts_verified_at` |
| 제출서류 규칙 | ✏️ `notice_analysis_cache`: `document_band`, `document_note` |
| 관리자 검토 | ➕ `admin_review` (제출서류·배점 초안 저장 → 반영) |
| AI 브리핑 | ➕ `notice_briefing` (공고별 AI 요약), `briefing_llm_daily` (하루 호출 횟수) |

> `briefing_llm_daily`는 12-09에 하루 한도를 없앤 뒤(#117)로는 사용하지 않습니다. 예전 기록을 보존하기 위해 남겨 두었습니다.

### 12-07 · 알림 (#103)

- ➕ `notification` — 화면 알림
- ➕ `notification_job` — 알림 메일 발송 작업
- ✏️ `app_user`: `email_prefs` (수신할 메일 종류)

### 12-10 · AI 초안 이력 (#145)

AI 초안은 관리자가 반영하기 전까지 사용자 화면에 보이지 않도록 하고, 실행과 반영 기록을 남기도록 했습니다.

- ➕ `llm_draft_run` — AI 초안 실행 1건 (대기·실행 중·완료·실패 상태, 최초 응답 원본)
- ➕ `admin_review_publish` — 관리자가 반영할 때마다 남기는 반영본 기록
- ➕ `llm_draft_policy` — 전체 초안 저장을 시작한 시각 (1행)
- ✏️ `admin_review`: `llm_run_id` (초안이 어느 AI 실행에서 왔는지)

### 12-11 · AI 초안 불러오기 (#157)

- ✏️ `llm_draft_run`: `source_sha` (초안을 만들 때 읽은 첨부의 해시 — 정정공고로 첨부가 바뀌었는지 확인하는 데 사용)
- ➕ `admin_review_restore` — 예전 AI 초안을 다시 불러온 기록

### 12-12 · 회원 탈퇴와 보관 기간 (#173)

탈퇴하면 바로 지우지 않고 720시간(30일) 보관한 뒤 매일 정리 작업(`backend/retention.py`)이 지우도록 했습니다.

- ✏️ `app_user`: `withdrawn_at` (탈퇴 시각. 로그인·알림을 막고 720시간 뒤 삭제)
- ➕ `signup_daily` — 날짜별 가입 수 (관리자 가입 추이. 회원이 지워져도 숫자가 줄지 않음). 처음 만들 때 기존 회원으로 채움
- ✏️ `beta_feedback`: `author_withdrawn` (보낸 회원이 탈퇴함)

### 12-12 · 관리자 원문 업로드 (#189, 이슈 #181)

- ✏️ `bid_attachment.source`: `ADMIN_UPLOAD` 추가 — SRM에서 받기에 실패한 공고문·적격심사기준을 관리자가 직접 올린 파일. 다시 수집해도 지우지 않습니다.
  기존 DB는 `widen_attachment_sources()`가 표를 새로 만들어 행을 옮깁니다 (원문·추출 결과가 참조하는 표라 외래키 검사를 잠시 끄고 옮김).

---

## 스키마 파일 밖에서 만드는 표

`rag_` 표 7개는 AI 챗봇 코드인 `ai/rag_index.py`가 직접 만듭니다 (11-25, #42). `qna_llm_daily`는 예전 운영 DB에 남아 있는 표입니다. `schema/*.sql`에는 정의되어 있지 않습니다.

| 표 | 용도 |
|---|---|
| `rag_document`, `rag_chunk` | 챗봇 검색용 원문 조각 |
| `rag_chunk_fts` (+ FTS 내부 표 4개: `_config`, `_data`, `_docsize`, `_idx`) | 전문 검색 색인 |
| `qna_llm_daily` | 챗봇 하루 호출 횟수. 11-25에 챗봇 코드가 만들었고, 12-09에 한도를 없애면서(#118) 코드에서 빠짐 |

## 스키마를 바꿀 때 지켜야 할 것

- 칸을 추가할 때는 SQL 파일과 `init_db.py`의 `COLUMN_MIGRATIONS`에 모두 반영해야 합니다. 그래야 기존 DB에도 적용됩니다.
- 표를 삭제하거나 다시 정의할 때는 `RETIRED_TABLES`·`REDEFINED_TABLES`를 사용합니다. 데이터가 있으면 작업이 멈춥니다.
- 데이터가 있는 표의 CHECK 조건을 바꿀 때는 표를 새로 만들어 행을 옮깁니다 (`widen_feedback_targets()`, 다른 표가 참조하는 표는 `widen_attachment_sources()` 참고).
- 스키마를 바꾼 뒤에는 이 문서에 날짜와 PR을 한 줄 추가합니다.
