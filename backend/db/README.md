# 입찰메이트 DB 스키마 설명서 (v1.2)

> 기준 문서: [기능명세서 §5](../../docs/planning/기능명세서.md), [업체정보 데이터 정의서 v0.2](../../docs/planning/업체정보_데이터_정의서.md) · 최종 갱신 2026-12-11

SQLite 파일 하나(`bidmate.sqlite3`)에 **테이블 41개와 뷰 1개**가 있습니다 (`schema/*.sql` 기준, 2026-12-12). 운영 DB에는 `ai/rag_index.py`가 만드는 챗봇 검색용 표 7개(FTS 내부 표 포함)와 예전 표 `qna_llm_daily` 1개가 더 있어, 41 + 7 + 1 = 49개입니다 (§2 아래 참고). SQL 파일은 업무 영역별로 나뉘어 있으며, **초기화 진입점은 `init_db.py` 하나**입니다. 스키마가 언제 어떻게 바뀌었는지는 [SCHEMA_HISTORY.md](SCHEMA_HISTORY.md)에 시간순으로 정리되어 있습니다.

## 1. 초기화 순서와 실행 명령

```bash
# 저장소 루트에서
python -m backend.db.init_db                          # ① 스키마 적용 (01 → 07 순서)
python -m backend.db.seed_reference                   # ② 기준정보 시드 (스키마도 함께 적용)
python -m pip install -r backend/collector/requirements.txt
python -m backend.collector.collect --dry-run         # ③ 수집 대상 확인 (요구: .env SRM_API_KEY)
python -m backend.collector.collect --limit 5         # ④ 공고 수집
```

- 모든 명령은 같은 DB 파일을 사용합니다. 환경 변수 `BIDMATE_DB` → 루트 `.env`의 `BIDMATE_DB=` → 저장소 루트의 `bidmate.sqlite3`(`.gitignore` 제외) 순서로 정하며(`resolve_db_path()`), 명령마다 `--db 경로`로 바꿀 수 있습니다.
- 코드에서 DB를 열 때는 `sqlite3.connect` 대신 아래 방식을 사용합니다. 이렇게 하면 외래키 검사(`PRAGMA foreign_keys = ON`)와 스키마 적용이 함께 이루어집니다.
  ```python
  from backend.db.init_db import DEFAULT_DB_PATH, init_db
  db = init_db(DEFAULT_DB_PATH)
  ```
- **다시 실행해도 안전합니다.** 테이블은 `CREATE TABLE IF NOT EXISTS`로 만들기 때문에 기존 데이터가 그대로 유지되며, 뷰(07)만 지운 뒤 다시 만듭니다(뷰에는 데이터가 없습니다). 시드는 UPSERT 방식이라 여러 번 실행해도 결과가 같습니다.
- **컬럼을 추가할 때는 `init_db.py`의 `COLUMN_MIGRATIONS`에도 등록해야 합니다.** `CREATE TABLE IF NOT EXISTS`는 이미 있는 테이블에 새 컬럼을 추가하지 않습니다. 따라서 SQL 파일에 컬럼을 추가했다면 같은 정의를 이 목록에도 넣어, 기존 DB에도 `ALTER TABLE ADD COLUMN`이 적용되도록 합니다.
- **표 삭제와 재정의는 `init_db.py`의 `RETIRED_TABLES`·`REDEFINED_TABLES`에서 관리합니다.** 스키마를 적용하기 전에 해당 표를 지우지만, **데이터가 1건이라도 있으면 지우지 않고 멈춥니다.** 데이터를 두고 CHECK 조건만 바꿀 때는 표를 새로 만들어 행을 옮깁니다(`widen_feedback_targets()` `beta_feedback.target`, `widen_attachment_sources()` `bid_attachment.source`).

## 2. 파일 구조 (적용 순서 = 외래키·뷰 의존 순서)

| 파일 | 영역 | 테이블 | 참조하는 파일 |
|---|---|---|---|
| `schema/01_reference.sql` | A. 기준정보 (5) | `license_master`, `restricted_qualification_master`, `restricted_qualification_equivalence`, `srm_region_group_master`, `srm_region_district_master` | — |
| `schema/02_company.sql` | B. 업체·사용자 (9) | `company`, `company_license`, `company_restricted_qualification`, `app_user`, `signup_daily`, `company_user`, `email_code`, `notification`, `notification_job` | 01 |
| `schema/03_bid_collection.sql` | C. 공고·첨부·수집 이력 (7) | `bid_notice`, `bid_restriction_snapshot`, `bid_restriction_category`, `bid_restriction_item`, `bid_attachment`, `bid_document_content`, `collect_run` | — |
| `schema/04_document_analysis.sql` | D. 문서 분석 상태 (1) | `notice_analysis_cache` | 03 |
| `schema/05_evaluation.sql` | E. 자격 판정·배점·점수 (4) | `company_bid_eligibility`, `evaluation_rule`, `company_uploaded_criteria`, `company_evaluation_draft` | 02, 03 |
| `schema/06_notice_workflow.sql` | F. 제출서류·관심·일정·의견·LLM·관리자 검토·브리핑 (15) | `required_document_item`, `company_document_check`, `favorite_notice`, `notice_schedule_event`, `notice_notification`, `beta_feedback`, `llm_usage_event`, `llm_failure_case`, `admin_review`, `llm_draft_run`, `admin_review_publish`, `admin_review_restore`, `llm_draft_policy`, `notice_briefing`, `briefing_llm_daily` | 02, 03 |
| `schema/07_views.sql` | 화면 조회 뷰 | `v_recommendation` (뷰) | 03, 05, 06 |
| `init_db.py` | 초기화 진입점 | `schema/[0-9][0-9]_*.sql`을 파일명 순서로 적용 + 칸 추가·표 정리 | — |
| `seed_reference.py` | 기준정보 시드 | 01의 테이블 (참고 엑셀 + 정의서) | — |

알림 수신 설정은 사용자 단위이므로 `app_user.email_prefs` 칸에 저장합니다. 관심공고와 알림은 사용자 단위로, 판정·점수 계산·서류 체크는 업체 단위로 관리합니다.

**스키마 파일 밖에서 만드는 표:** `ai/rag_index.py`가 챗봇 검색용 `rag_document`, `rag_chunk`, `rag_chunk_fts`와 FTS 내부 표 4개(`rag_chunk_fts_config`, `_data`, `_docsize`, `_idx`), 모두 7개를 직접 만듭니다. `qna_llm_daily`는 예전에 챗봇 하루 한도를 기록하던 표로, 지금은 사용하지 않으며 운영 DB에만 남아 있습니다.

**지금 쓰는 코드가 없는 표:** `company_bid_eligibility`, `company_document_check`, `notice_notification`(→ 알림은 `notification`), `briefing_llm_daily`(하루 한도 해제 뒤 보존용).

**지금 쓰는 코드가 없는 칸:** `bid_notice.work_type` — 공사 종류는 `backend/document_sets.py`의 `classify()`가 공고마다 계산하며, 이 칸에는 저장하지 않습니다. `company.nts_verified_at` — 국세청 사업자 확인을 뺀 뒤로 쓰지 않습니다.

## 3. 테이블별 쓰는 모듈 / 데이터 출처 / 읽는 모듈 (코드 확인 결과, 2026-12-11)

모듈 이름은 `backend/`를 기준으로 적었습니다 (`collector/collect` = `backend/collector/collect.py`). 읽는 모듈은 주요한 것만 표시했습니다.

**A. 기준정보 · B. 업체·사용자**

| 테이블 | 쓰는 모듈 | 데이터 출처 | 읽는 모듈 |
|---|---|---|---|
| `license_master`, `restricted_qualification_master`, `restricted_qualification_equivalence`, `srm_region_group_master`, `srm_region_district_master` | `db/seed_reference` | 참고 엑셀 3종, 업체정보 정의서 §5.3·§6.2 | `companies_api` (선택 목록·검증). `restricted_qualification_equivalence`는 읽는 코드 없음 |
| `company`, `company_license`, `company_restricted_qualification` | `companies_api`, `retention`(탈퇴할 때 혼자인 업체 삭제) | 사용자 입력 (사업자번호 중복만 막음) | `companies_api`, `notifications` |
| `app_user`, `company_user` | `auth`, `companies_api`(합류·소유자), `email_code`(비밀번호 재설정), `notifications`(메일 설정), `admin_members`(관리자 회원관리: 이메일·잠김 풀기), `retention`(탈퇴 표시·720시간 뒤 삭제) | 회원가입·업체 합류 | 모든 로그인 API |
| `signup_daily` | `auth`(가입할 때 +1), `db/init_db`(처음 한 번 기존 회원으로 채움) | 회원가입 | `admin_members`(가입 추이. 회원이 지워져도 안 줄어듦) |
| `email_code` | `email_code`, `retention`(만료된 번호 삭제) | 회원가입·비밀번호 찾기 인증번호 | `email_code` |
| `notification`, `notification_job` | `notifications` | 관심공고 일정·새 공고 → 화면 알림·메일 | `notifications` |

**C. 공고·첨부·수집**

| 테이블 | 쓰는 모듈 | 데이터 출처 | 읽는 모듈 |
|---|---|---|---|
| `bid_notice` | `collector/collect`, `db/fill_place_name`, `db/fix_overhead_cost`, `db/init_db`(빈 칸 채우기) | Open API + SRM `findBidBasicInfo` | `notices_api`, `favorites`, `schedule`, `briefing`, `scoring`, `admin_review`, `llm_drafts`, `notifications`, `ai/*` |
| `bid_restriction_snapshot`, `bid_restriction_category`, `bid_restriction_item` | `collector/collect`, `db/fix_license_main` | SRM `/router` 투찰제한 | `notices_api`, `document_sets`, `db/extract_evaluation_rules` |
| `bid_attachment` | `collector/collect`, `admin_upload`(관리자 업로드) | Open API `filenlink` / SRM 첨부 / 관리자가 올린 파일 | `notices_api`, `admin_review`, `llm_drafts`, 문서 분석, `ai/*` |
| `bid_document_content` | `collector/collect`, `db/reparse_documents`, `db/extract_evaluation_rules`(추출 여부) | 다운로드한 HWP/HWPX/PDF 전처리 본문 | 문서 분석, `admin_review`, `llm_drafts`, `ai/*` |
| `collect_run` | `collector/collect` | 수집 실행 결과 | `notices_api`(마지막 갱신 시각), `notifications` |

**D·E. 분석·배점·점수**

| 테이블 | 쓰는 모듈 | 데이터 출처 | 읽는 모듈 |
|---|---|---|---|
| `notice_analysis_cache` | `collector/analyze_documents`, `collector/collect`, `admin_review`, `ai/*` | 제출서류·배점 분석 상태 | `notices_api`, `briefing` |
| `evaluation_rule` | `db/extract_evaluation_rules`(규칙), `admin_review`(관리자 반영), `collector/collect`(정정 공고의 LLM·관리자 행 삭제), `ai/llm_evaluation`(LLM, 직접 실행할 때만) | 적격심사기준 본문·수식·그림 | `notices_api`, `scoring`, `uploaded_criteria`, `ai/qna` |
| `company_uploaded_criteria` | `uploaded_criteria` | 업체가 올린 기준서 | `scoring`, `db/extract_evaluation_rules` |
| `company_evaluation_draft` | `companies_api` | 점수 계산 입력값 + 결과 (업체·공고당 1건) | `companies_api` |
| `company_bid_eligibility` | — (자격 판정은 화면·AI 쪽에서 계산, 저장 안 함) | — | 07 뷰 |

**F. 제출서류·관심·일정·의견·LLM·관리자 검토·브리핑**

| 테이블 | 쓰는 모듈 | 데이터 출처 | 읽는 모듈 |
|---|---|---|---|
| `required_document_item` | `collector/analyze_documents`(규칙), `admin_review`(관리자 반영), `ai/*`(LLM, 직접 실행할 때만) | 적격심사기준 원문 | `notices_api`, `document_sets`, `briefing`, `ai/qna` |
| `favorite_notice` | `favorites` | 사용자 별표 | `schedule` |
| `notice_schedule_event` | `schedule` | 공고 일정 | `schedule`, `collector/collect` |
| `beta_feedback` | `feedback`, `retention`(탈퇴 표시, 1년 지난 의견의 회원정보 삭제) | 사용자 의견 | `feedback`(관리자 목록·CSV), `ai/feedback_report` |
| `llm_usage_event`, `llm_failure_case` | `llm_usage_store` | LLM 호출 기록·실패 응답 | `llm_usage_store`(관리자 조회). `llm_usage_report`는 표가 아니라 서버 로그를 읽음 |
| `admin_review` | `admin_review` | 관리자 초안 (사용자에게 안 보임) | `notices_api`(반영 여부), `briefing`, `llm_drafts` |
| `llm_draft_run` | `llm_drafts` | AI 초안 실행 1건 (최초 응답 원본·읽은 첨부 해시) | `admin_review`(비교·불러오기) |
| `admin_review_publish`, `admin_review_restore` | `admin_review` | 반영·불러오기 기록 | `admin_review` |
| `llm_draft_policy` | `db/init_db` (처음 한 번) | 전체 초안 저장 시작 시각 | `llm_drafts` |
| `notice_briefing` | `briefing` | 공고별 AI 요약 | `briefing` |
| `v_recommendation` (뷰) | — | 03·05·06 조인 | 지금 쓰는 코드 없음 |

## 4. 이름 규칙

- 테이블·컬럼 이름은 소문자 `snake_case`를 사용하고, 테이블명은 단수형으로 데이터의 의미가 드러나게 짓습니다 (`company_license`, `bid_attachment`).
- 기준정보 테이블은 업체정보 정의서의 이름(`*_master`, `*_equivalence`)을 따릅니다.
- **키:** 기존 방식을 우선합니다.
  - 공고는 외부 고유 코드인 `notice_no`(공고번호)를 PK·FK로 사용합니다 (코드 키 유지).
  - 업체 계열 PK는 정의서 이름(`company_id`, `company_license_id` 등, UUID 문자열)을 그대로 유지합니다.
  - 새로 만든 단일 내부 PK는 `id`(INTEGER)입니다 — `bid_attachment.id`, `bid_restriction_item.id` 등.
  - 새 외래키에는 참조 대상이 드러나는 이름을 붙입니다([SCHEMA_HISTORY.md](SCHEMA_HISTORY.md)의 11-19 이름 변경 제안 참고).
- **코드값은 모두 TEXT로 저장합니다:** 면허 `0041`, 자격 `1`, 시군구 `011013`. 참고 엑셀 `지역제한 목록.xlsx`에는 시군구 162건이 숫자로 저장되어 앞자리 0이 빠져 있으므로(`11013`), `seed_reference.py`가 6자리로 복원합니다.
- 상태값은 대문자 열거형과 CHECK 제약(`MATCH/MISMATCH/REVIEW/NOT_APPLICABLE` 등)으로 관리합니다. 금액은 원 단위 INTEGER로, 일시는 문자열(KST)로 저장합니다.
- 운영 DB는 SQLite입니다. 표준 SQL 위주로 작성했으며, SQLite 전용 문법은 `GENERATED` 컬럼(`bid_notice.is_open`)과 `datetime('now', 'localtime')`(07 뷰)뿐입니다.

## 5. 팀 결정 → 컬럼 대응

| 팀 결정 | 저장 위치 |
|---|---|
| 한전(`COM01`) 공사용역(`ConstructionService`) 중 **적격심사(`QualifiedEval`)** 공고만 | 수집기 `in_scope()` — 범위 밖 공고는 `bid_notice`에 저장하지 않으며, 뷰에도 같은 조건을 적용 |
| 진행 중 공고만 | `progress_state` + `attend_req_close_at` (API 상태만으로는 마감된 공고가 섞임) |
| 예비가격 기초금액 / 추정가격 / 사정액 | `estimated_price_basic_amount` / `presumed_price` / `approximate_amount` |
| A금액(`totalAAmt`) / 경비(`overHeadCostAmount`) | `a_amount` / `overhead_cost_amount` — SRM 상세 조회에 포함되어 있어 추가 요청이 필요 없음 |
| 순공사원가(재료비+노무비+경비) | `net_construction_cost` — SRM에 값이 없어 수집기는 채우지 않음(NULL=미확인). 공고문 금액표 추출 방식은 팀에서 결정 |
| 자동심사 조건: 면허자격명 / 적격자격명 / 지역 / 주력분야 | `bid_restriction_item.category` = `LICENSE` / `QUALIFIED` / `REGION` / `LICENSE_MAIN` |
| 적격심사기준: 배점표, 입찰가격 산식, 해당/인접 사업소, 업종별 경영상태 평균비율 | `evaluation_rule.category` = `PERFORMANCE`·`PASS_SCORE` / `PRICE` / `OFFICE` / `MANAGEMENT` (세부는 `parameters` JSON) |
| 제출서류: 계약부서/감독부서, "2가지 중 1가지" | `required_document_item.submit_to`, `alternative_group` |
| 제출기한: 통보서 접수일로부터 5일 이상 (제8조 ②), 개찰 후 약 1주 | `notice_schedule_event` `QUALIFICATION_DOC_DUE`, 개찰 전에는 `confirmed=0` |
| 감리 상위 면허 자동 통과 | 2026-11-21 범위에서 제외 → 같은 코드만 인정하고 나머지는 `REVIEW` |

## 6. 문서 처리·배점 추출 동작

### 첨부 본문 재파싱

`doc_reader.py`는 전처리 파서(`PARSER_VERSION` 3)로 첨부 본문을 읽습니다. 표는 `칸1 | 칸2` 형식의 행으로, 수식과 그림은 원래 위치에 `[수식: …]`·`[이미지 BIN0001.bmp]`로 표시합니다. 글자로 입력된 분수는 `(분자/분모)`로 합치고, HWP 전용 가로선·막대 문자는 지우며, 기호 글꼴 글머리는 일반 기호로 바꿉니다. 띄어쓰기는 지우지 않고, 겹친 빈칸만 한 칸으로 줄입니다. 이미 받은 원본을 다시 읽기 때문에 SRM 요청은 발생하지 않습니다.

파서 버전이 올라가면 아래 명령으로 이미 받은 본문을 다시 읽습니다.

```bash
python -m backend.db.reparse_documents             # 미리보기 (DB 변경 없음)
python -m backend.db.reparse_documents --apply     # 백업 후 스키마 적용 + 한 트랜잭션으로 반영
```

원본 파일 지문(sha256)이 DB와 같고 수식 개수도 그대로일 때만 본문을 바꿉니다. 재파싱하면 본문 줄 번호가 바뀌므로, 근거 위치는 줄 번호 대신 문서 구조(`별표1 > 제3조 > 표 2행`)와 해당 문구로 기록합니다.

### 적격심사 배점 추출 1단계

적격심사기준 본문에서 공고 추정가격(`presumed_price`)에 맞는 금액 구간의 [별표 1] 배점표를 골라 `evaluation_rule`에 저장합니다(규칙 파서를 사용하며 LLM은 쓰지 않습니다). 1단계에서는 통과점수(`THRESHOLD`), 입찰가격 산식(`FORMULA`: 기준율·계수·A값 차감·반올림·최저평점·상한 구간), 수행능력 묶음과 분야별 배점(`GROUP`), 가감점 범위, 결격 감점(`FIXED`)까지 추출합니다. 경영상태 구간표·신용등급표·신인도 표는 2·3단계에서 `GROUP` 아래에 붙입니다.

```bash
python -m backend.db.extract_evaluation_rules                     # 미리보기 → dist/evaluation_rule_preview.json (DB 변경 없음)
python -m backend.db.extract_evaluation_rules --notice E012608220 # 1건 결과 출력
python -m backend.db.extract_evaluation_rules --apply             # 백업 후 스키마 적용 + 파서가 쓴 행만 지우고 다시 넣음
```

- 괄호 안의 별도 구간(`전기·정보통신·소방공사 등은 …`)은 면허가 전기·정보통신·소방인 공사에 적용합니다. 고시금액은 문서에 금액이 있으면 그 값을, 없으면 공고일에 맞는 공식 고시금액(`OFFICIAL_NOTICE_AMOUNTS`, 2025~2026년 2.3억)을 사용합니다. 기간을 벗어난 공고는 2억~2.6억 사이를 판정 보류로 둡니다 — 2027년 고시가 나오면 값을 추가해야 합니다.
- 배점 합계가 100이 아니거나, 산식·통과점수를 찾지 못했거나, 구간을 판정할 수 없는 경우에는 그 공고의 행을 `verification_status='REVIEW'`로 저장합니다. `updated_by='LLM'`·`'USER'`로 수정된 행이 있는 공고는 다시 실행해도 건드리지 않습니다. 단, 정정 공고로 첨부가 바뀌면 수집기가 이 행들을 지우고 새 기준서로 다시 추출합니다(`invalidate_edited_rules`).
- 수집기는 공고를 처리할 때마다 해당 공고만 자동으로 다시 추출합니다(`refresh_notice`). 전체를 다시 추출할 때만 `--apply`를 직접 실행합니다.
- 파서가 확인할 수 없는 공고(PDF 기준서, 기준서 금액 구간이 공고 추정가격과 맞지 않는 경우 등)는 행을 만들지 않습니다(수집기 확인 불가). 이런 공고는 수집이 끝날 때마다 도는 AI 초안 대상(`backend/llm_drafts.py`)이 되며, AI 초안은 관리자가 검토해 반영(`admin_review`)할 때 `updated_by='USER'`로 저장됩니다. 상한 구간 등은 원문 값을 그대로 사용합니다(E012608225 `88.25% 이상 85점`).
- `rule_type`에 묶음 행 `GROUP`을 추가했습니다(표가 비어 있으면 `init_db`가 새 정의로 다시 만듭니다).

### 적격심사 배점 추출 2단계

같은 명령(`extract_evaluation_rules`)이 1단계 행 아래(`parent_id`)에 세부 표를 붙입니다. 세부 표를 읽지 못한 항목은 그 행만 `REVIEW`로 두고, 1단계 결과는 그대로 유지합니다.

| 항목 | 넣는 행 | 근거 |
|---|---|---|
| 경영상태 | `재무비율`(GROUP) 아래 부채·유동·자기자본비율·영업기간 `TABLE`(`rows`: 기준치 배수 구간별 점수, `basis`: 기준치 %), `신용평가등급` `TABLE`. 둘 중 택1이면 경영상태에 `choose_one` | [별표 2] 구간표·기준치 표·신용등급표. 금액 구간별 표와 A/B공사 칸은 추정가격으로 고르고, `× 15/45` 환산은 `scale`로 표시 |
| 시공경험 | 실적 비율 `FORMULA`(`min(실적누계액 / (사정액 × 배수) × 배점, 상한)`, 사정액은 기준서 값 → 없으면 SRM), 인원당 점수(따로 세는 인원 예외는 `parameters.special`, 예: OF전기원 1인 3.0점)·필수장비·배치기술자(단기 재직 감액은 `parameters.short_tenure`), 변전 전기원 양성·보유 실적 `FORMULA`(`workforce_grade`: 양성 인원 `<key>`, 보유 인원 `<key>_held_<i>` → 평점합계 구간 점수). 산식이 금액 구간별로 여러 개면 추정가격에 맞는 것만 사용 | [별표 2] 또는 배점표 주석의 시공경험 평가방법 |
| 사업소 숙지도 | `OFFICE` `TABLE`(해당/인접/비인접 점수, 해당·인접 사업소 이름) 또는 `FIXED`(광역시·도 안이면 배점) | 시공경험 절 |
| 신인도·가감점 | 1단계 가감점 묶음 아래 등급별 `TABLE`(`rows`: 원문 등급·점수 + 숫자 범위 `min`·`max`·`unit`, 배점 칸은 비움). 감리 가점·감점은 `건당 점수 × 건수, 최대점` `FORMULA`(`bonus_count`, 'N월마다 X점씩'이면 `period`로 기간을 입력받고 대상별로 행 분리), 교육훈련은 `(이수인원 / 평가대상인원) × 점수` 합 `FORMULA`(`bonus_ratio`), 개발실적은 건당 점수 × 경과기간 비율 `FORMULA`(`tech_dev`, 입력은 건별 목록), 자격증별 점수와 용역금액 구간별 부실벌점 표는 등급 `TABLE`. 같은 항목이 표 2개에 나오면 REVIEW | [별표 2] 신인도 표, 변전은 [별표 1] 배점표 행 |
| 감리 PQ (참여감리원·유사용역수행실적·신용도·업무중첩도) | 경력 년수·중복 개소 구간 `TABLE`(`input_key` `pq_grade`, `input_type` count), 비상주 등급 `TABLE`(select), 유사용역 실적 ÷ 사정금액 `TABLE`(`similar_amount`, 사정금액은 기준서 값 → 칸이 비어 있으면 SRM 사정액, `basis_source`), 자본·유동비율 ÷ 업종 평균 `TABLE`, 상주감리원 중복배치 없음 `FIXED`. 점수는 추정가격이 속하는 용역금액 구간(4천만원 미만 / 4천만원~1억원 / 1억원~고시금액)의 값을 사용 | [별표 12] 감리업자의 사업수행능력 세부평가기준 |
| 기술용역 사업수행능력 | `FORMULA` `평가점수/100 × 배점`(`input_key` `pq_score`, 소수점 셋째 자리 반올림). 100점 만점 평가점수의 세부 기준은 별도 문서인 '사업수행능력 세부평가기준'(수집되지 않음)에 있으므로 업체가 평가점수를 직접 입력 | [별표 1] 배점표 심사항목 문구 |

**출처 표시:** 배점 API(`/evaluation`)는 항목마다 출처 기준서의 파일명(`source_file`)만 제공합니다. 근거 문장(`source_quote`)은 DB에만 저장하고 외부로 내보내지 않습니다.

**규칙 추출 여부 (`bid_document_content.rule_extracted`):** 적격심사기준 본문마다 1은 규칙 파서로 모두 추출했다는 뜻이고, 0은 추출하지 못한 항목이 있다는 뜻입니다(LLM 대상). 0인 공고 가운데 항목 하나만 읽지 못한 경우(계산 방법이 문장으로만 된 가감점·양성실적, 기준비율 값 없음)에는 배점 행을 남기고 그 행만 `REVIEW`로 표시합니다. 반면 배점표 자체를 신뢰할 수 없는 경우(PDF·zip, 금액 구간 불일치, 합계 불일치, 표를 찾지 못함)에는 배점 행을 비웁니다. `python -m backend.collector.fetch_attachments --llm-targets`는 `rule_extracted=0`이면서 배점 행이 없거나, 파서가 넣은 `REVIEW` 행이 남아 있는 공고를 보여 줍니다. 자동 AI 초안 대상은 `backend/llm_drafts.py`가 따로 정합니다(배점 행이 없는 공고 + 전체 초안 적용 시각 `llm_draft_policy` 이후 처음 본 공고). LLM이나 관리자가 저장한 행(`updated_by='LLM'`·`'USER'`)은 파서를 다시 실행해도 덮어쓰지 않습니다.

신인도 등급표의 `parameters.input_type`은 화면의 입력 방식을 나타냅니다. `count`는 모든 등급에 숫자 범위가 있어 횟수·인원·벌점을 숫자로 입력하는 방식입니다(`unit` 참고). `check`는 숫자 없는 등급이 1개여서 해당/비해당을 고르는 방식이고, `select`는 숫자 없는 등급이 여러 개여서 그중 하나를 고르는 방식입니다(해당 없음 포함). 숫자가 없는 첫 등급('과징금 처분을 받은 사실이 있는 자') 다음 등급이 '2회' 또는 '2회 이상'이면, 첫 등급을 1회로 보고 `inferred: true`를 붙입니다(팀 결정 2026-11-22).
