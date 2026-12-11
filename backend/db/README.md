# 입찰메이트 DB 스키마 설명서 (v1.2)

> 담당: 이정근 (개발팀 · DB 설계) · 2026-11-19  
> 기준 문서: [기능명세서 §5](../../docs/planning/기능명세서.md), [업체정보 데이터 정의서 v0.2](../../docs/planning/업체정보_데이터_정의서.md), 11-18 회의, 11-19 결정(적격심사 공고만, 매칭은 아직 범위 밖)

SQLite 하나(`bidmate.sqlite3`)에 **테이블 40개 + 뷰 1개** (`schema/*.sql` 기준, 2026-12-11). 운영 DB에는 AI 챗봇 코드가 만드는 표 8개가 더 있어 48개다 (§2 아래). 업무 영역별로 SQL 파일을 나눴고, **초기화 진입점은 `init_db.py` 하나**다. 언제 무엇이 바뀌었는지는 [SCHEMA_HISTORY.md](SCHEMA_HISTORY.md)에 시간순으로 정리했다.

## 1. 초기화 순서와 실행 명령

```bash
# 저장소 루트에서
python -m backend.db.init_db                          # ① 스키마 적용 (01 → 07 순서)
python -m backend.db.seed_reference                   # ② 기준정보 시드 (스키마도 함께 적용)
python -m pip install -r backend/collector/requirements.txt
python -m backend.collector.collect --dry-run         # ③ 수집 대상 확인 (요구: .env SRM_API_KEY)
python -m backend.collector.collect --limit 5         # ④ 공고 수집
```

- 모든 명령의 기본 DB는 저장소 루트 `bidmate.sqlite3`(`.gitignore` 제외), `--db 경로`로 변경.
- 코드에서 DB를 열 때는 `sqlite3.connect` 대신 아래를 쓴다. 외래키 검사(`PRAGMA foreign_keys = ON`)와 스키마 적용이 함께 된다.
  ```python
  from backend.db.init_db import DEFAULT_DB_PATH, init_db
  db = init_db(DEFAULT_DB_PATH)
  ```
- **다시 실행해도 안전:** 테이블은 `CREATE TABLE IF NOT EXISTS`라 기존 데이터가 유지되고, 뷰(07)만 지웠다가 다시 만든다(데이터 없음). 시드는 UPSERT라 여러 번 실행해도 같다.
- **컬럼 추가는 `init_db.py`의 `COLUMN_MIGRATIONS`에도 등록한다.** `CREATE TABLE IF NOT EXISTS`는 이미 있는 테이블에 새 컬럼을 더하지 않으므로, SQL 파일에 컬럼을 추가하면 같은 정의를 이 목록에 넣어 기존 DB에도 `ALTER TABLE ADD COLUMN`이 적용되게 한다.
- **표 삭제·재정의는 `init_db.py`의 `RETIRED_TABLES`·`REDEFINED_TABLES`.** 스키마 적용 전에 해당 표를 지우는데, **데이터가 1건이라도 있으면 지우지 않고 멈춘다.**

## 2. 파일 구조 (적용 순서 = 외래키·뷰 의존 순서)

| 파일 | 영역 | 테이블 | 참조하는 파일 |
|---|---|---|---|
| `schema/01_reference.sql` | A. 기준정보 (5) | `license_master`, `restricted_qualification_master`, `restricted_qualification_equivalence`, `srm_region_group_master`, `srm_region_district_master` | — |
| `schema/02_company.sql` | B. 업체·사용자 (8) | `company`, `company_license`, `company_restricted_qualification`, `app_user`, `company_user`, `email_code`, `notification`, `notification_job` | 01 |
| `schema/03_bid_collection.sql` | C. 공고·첨부·수집 이력 (7) | `bid_notice`, `bid_restriction_snapshot`, `bid_restriction_category`, `bid_restriction_item`, `bid_attachment`, `bid_document_content`, `collect_run` | — |
| `schema/04_document_analysis.sql` | D. 문서 분석 상태 (1) | `notice_analysis_cache` | 03 |
| `schema/05_evaluation.sql` | E. 자격 판정·배점·점수 (4) | `company_bid_eligibility`, `evaluation_rule`, `company_uploaded_criteria`, `company_evaluation_draft` | 02, 03 |
| `schema/06_notice_workflow.sql` | F. 제출서류·관심·일정·의견·LLM·관리자 검토·브리핑 (15) | `required_document_item`, `company_document_check`, `favorite_notice`, `notice_schedule_event`, `notice_notification`, `beta_feedback`, `llm_usage_event`, `llm_failure_case`, `admin_review`, `llm_draft_run`, `admin_review_publish`, `admin_review_restore`, `llm_draft_policy`, `notice_briefing`, `briefing_llm_daily` | 02, 03 |
| `schema/07_views.sql` | 화면 조회 뷰 | `v_recommendation` (뷰) | 03, 05, 06 |
| `init_db.py` | 초기화 진입점 | `schema/[0-9][0-9]_*.sql`을 파일명 순서로 적용 + 칸 추가·표 정리 | — |
| `seed_reference.py` | 기준정보 시드 | 01의 테이블 (참고 엑셀 + 정의서) | — |

알림 수신 설정은 사용자 단위라 `app_user.email_prefs` 칸으로 둔다. 관심공고·알림은 사용자 단위, 판정·점수 계산·서류 체크는 업체 단위다.

**스키마 파일 밖에서 만드는 표:** `ai/rag_index.py`가 챗봇 검색용 `rag_document`, `rag_chunk`, `rag_chunk_fts`(+ SQLite 내부 표 5개)를 만든다. `qna_llm_daily`는 예전 챗봇 하루 한도 표로, 지금은 안 쓰고 운영 DB에만 남아 있다.

**지금 쓰는 코드가 없는 표:** `company_bid_eligibility`, `company_document_check`, `notice_notification`(→ 알림은 `notification`), `briefing_llm_daily`(하루 한도 해제 뒤 보존용).

## 3. 테이블별 쓰는 모듈 / 데이터 출처 / 읽는 모듈 (코드 확인 결과, 2026-12-11)

모듈 이름은 `backend/` 기준 (`collector/collect` = `backend/collector/collect.py`). 읽는 모듈은 주요한 것만 적었다.

**A. 기준정보 · B. 업체·사용자**

| 테이블 | 쓰는 모듈 | 데이터 출처 | 읽는 모듈 |
|---|---|---|---|
| `license_master`, `restricted_qualification_master`, `restricted_qualification_equivalence`, `srm_region_group_master`, `srm_region_district_master` | `db/seed_reference` | 참고 엑셀 3종, 업체정보 정의서 §5.3·§6.2 | `companies_api` (선택 목록·검증) |
| `company`, `company_license`, `company_restricted_qualification` | `companies_api` | 사용자 입력 (사업자번호 중복만 막음) | `companies_api`, `notifications` |
| `app_user`, `company_user` | `auth`, `companies_api`(합류·소유자), `email_code`(비밀번호 재설정), `notifications`(메일 설정) | 회원가입·업체 합류 | 모든 로그인 API |
| `email_code` | `email_code` | 회원가입·비밀번호 찾기 인증번호 | `email_code` |
| `notification`, `notification_job` | `notifications` | 관심공고 일정·새 공고 → 화면 알림·메일 | `notifications` |

**C. 공고·첨부·수집**

| 테이블 | 쓰는 모듈 | 데이터 출처 | 읽는 모듈 |
|---|---|---|---|
| `bid_notice` | `collector/collect`, `db/fill_place_name`, `db/fix_overhead_cost` | Open API + SRM `findBidBasicInfo` | `notices_api`, `favorites`, `schedule`, `briefing`, `scoring`, `admin_review`, `llm_drafts`, `notifications`, `ai/*` |
| `bid_restriction_snapshot`, `bid_restriction_category`, `bid_restriction_item` | `collector/collect`, `db/fix_license_main` | SRM `/router` 투찰제한 | `notices_api`, `document_sets`, `db/extract_evaluation_rules` |
| `bid_attachment` | `collector/collect` | Open API `filenlink` / SRM 첨부 | `notices_api`, `admin_review`, `llm_drafts`, 문서 분석, `ai/*` |
| `bid_document_content` | `collector/collect`, `db/reparse_documents`, `db/extract_evaluation_rules`(추출 여부) | 다운로드한 HWP/HWPX/PDF 전처리 본문 | 문서 분석, `admin_review`, `llm_drafts`, `ai/*` |
| `collect_run` | `collector/collect` | 수집 실행 결과 | `notices_api`(마지막 갱신 시각), `notifications` |

**D·E. 분석·배점·점수**

| 테이블 | 쓰는 모듈 | 데이터 출처 | 읽는 모듈 |
|---|---|---|---|
| `notice_analysis_cache` | `collector/analyze_documents`, `collector/collect`, `admin_review`, `ai/*` | 제출서류·배점 분석 상태 | `notices_api`, `briefing` |
| `evaluation_rule` | `db/extract_evaluation_rules`(규칙), `ai/llm_evaluation`(LLM), `admin_review`(관리자 반영) | 적격심사기준 본문·수식·그림 | `notices_api`, `scoring`, `uploaded_criteria`, `ai/qna` |
| `company_uploaded_criteria` | `uploaded_criteria` | 업체가 올린 기준서 | `scoring`, `db/extract_evaluation_rules` |
| `company_evaluation_draft` | `companies_api` | 점수 계산 입력값 + 결과 (업체·공고당 1건) | `companies_api` |
| `company_bid_eligibility` | — (자격 판정은 화면·AI 쪽에서 계산, 저장 안 함) | — | 07 뷰 |

**F. 제출서류·관심·일정·의견·LLM·관리자 검토·브리핑**

| 테이블 | 쓰는 모듈 | 데이터 출처 | 읽는 모듈 |
|---|---|---|---|
| `required_document_item` | `collector/analyze_documents`(규칙), `ai/*`(LLM), `admin_review`(관리자 반영) | 적격심사기준 원문 | `notices_api`, `document_sets`, `briefing`, `ai/qna` |
| `favorite_notice` | `favorites` | 사용자 별표 | `schedule` |
| `notice_schedule_event` | `schedule` | 공고 일정 | `schedule`, `collector/collect` |
| `beta_feedback` | `feedback` | 사용자 의견 | `feedback`(관리자 목록·CSV) |
| `llm_usage_event`, `llm_failure_case` | `llm_usage_store` | LLM 호출 기록·실패 응답 | `llm_usage_store`(관리자 조회), `llm_usage_report` |
| `admin_review` | `admin_review` | 관리자 초안 (사용자에게 안 보임) | `notices_api`(반영 여부), `briefing`, `llm_drafts` |
| `llm_draft_run` | `llm_drafts` | AI 초안 실행 1건 (최초 응답 원본·읽은 첨부 해시) | `admin_review`(비교·불러오기) |
| `admin_review_publish`, `admin_review_restore` | `admin_review` | 반영·불러오기 기록 | `admin_review` |
| `llm_draft_policy` | `db/init_db` (처음 한 번) | 전체 초안 저장 시작 시각 | `llm_drafts` |
| `notice_briefing` | `briefing` | 공고별 AI 요약 | `briefing`, `llm_usage_report` |
| `v_recommendation` (뷰) | — | 03·05·06 조인 | 지금 쓰는 코드 없음 |


## 4. 이름 규칙

- 테이블·컬럼: 소문자 `snake_case`, 테이블명은 단수형, 데이터 의미가 드러나게 (`company_license`, `bid_attachment`).
- 기준정보 테이블은 업체정보 정의서 이름(`*_master`, `*_equivalence`)을 따른다.
- **키:** 기존 방식 우선.
  - 공고는 외부 고유 코드 `notice_no`(공고번호)를 PK·FK로 쓴다 (코드 키 유지).
  - 업체 계열 PK는 정의서 이름(`company_id`, `company_license_id` 등, UUID 문자열)을 유지한다.
  - 새로 만든 단일 내부 PK는 `id`(INTEGER) — `bid_attachment.id`, `bid_restriction_item.id` 등.
  - 새 외래키는 참조 대상을 드러내는 이름을 쓴다(아래 변경 제안 참고).
- **코드값은 전부 TEXT:** 면허 `0041`, 자격 `1`, 시군구 `011013`. 참고 엑셀 `지역제한 목록.xlsx`는 시군구 162건이 숫자로 저장돼 0이 빠져 있어(`11013`) `seed_reference.py`가 6자리로 복원한다.
- 상태값은 대문자 열거형 + CHECK 제약(`MATCH/MISMATCH/REVIEW/NOT_APPLICABLE` 등). 금액은 원 단위 INTEGER, 일시는 문자열(KST).

### 이름 변경 제안 (적용하지 않음 — 팀 확인 후 진행)

| 기존명 | 제안명 | 이유 | 영향받는 코드 |
|---|---|---|---|
| `bid_notice.company_id_src` | `orderer_company_code` | `company_id`는 우리 업체(`company`) FK 이름인데, 이 컬럼은 발주사 구분(API `companyId=COM01`)이라 혼동 | `03_bid_collection.sql`, `07_views.sql`, `collect.py`(`upsert_notice`) |
| `bid_document_content.attachment_id` | `bid_attachment_id` | 외래키 이름에 참조 테이블을 드러냄 | `03_bid_collection.sql`, `collect.py`(`save_content`) |
| `required_document_item.source_attachment_id` | `source_bid_attachment_id` | 위와 같음 | `06_notice_workflow.sql` (코드 없음) |
| `company_document_check.item_id` | `required_document_item_id` | `item_id`만으로는 어떤 항목인지 알 수 없음 | `06_notice_workflow.sql` (코드 없음) |
| `notice_analysis_cache`, `notice_schedule_event`, `notice_notification`, `favorite_notice` | `bid_notice_analysis`, `bid_notice_schedule_event`, `bid_notice_notification`, `company_favorite_notice` | 공고 테이블 접두어(`bid_notice`) 통일, 즐겨찾기는 업체 소유임을 드러냄. 기능명세서 §5 이름과 달라지므로 기획 문서도 함께 수정 필요 | 04·06·07 SQL, 기능명세서 §5 (코드 없음) |
| `collect_run` | `collection_run` | 동사형 → 명사형 | `03_bid_collection.sql`, `collect.py` |

현재 운영 DB는 없으므로 변경 비용은 SQL·코드 수정뿐이다. 운영 DB가 생긴 뒤 바꾸면 `ALTER TABLE ... RENAME` 마이그레이션이 필요하다.

### 쓰기 책임 정리 제안 (팀 결정 필요)

- **AI 추출 결과(`required_document_item`):** AI 파트는 JSON을 반환하고, 백엔드가 [`validate_extraction.py`](../../docs/planning/poc/validate_extraction.py) 같은 규칙 검증(사정액=API, 근거 문장 원문 존재 등)을 거쳐 저장하는 방식을 제안한다. 검증 실패는 `verification_status='REVIEW'`.
- **`notice_schedule_event`:** API·SRM 일정은 수집기가, 문서에서 뽑은 제출기한은 AI 결과 저장 시 함께 넣는 방식을 제안한다.
- **`notice_notification`:** 발송은 AI 파트(알림 문구 생성), 대상 선정과 이력 저장은 백엔드가 맡는 방식을 제안한다.

## 5. 팀 결정 → 컬럼 대응

| 팀 결정 | 저장 위치 |
|---|---|
| 한전(`COM01`) 공사용역(`ConstructionService`) 중 **적격심사(`QualifiedEval`)** 공고만 | 수집기 `in_scope()` — 범위 밖 공고는 `bid_notice`에 저장하지 않음, 뷰에도 같은 조건 |
| 진행 중 공고만 | `progress_state` + `attend_req_close_at` (API 상태만으로는 마감 공고가 섞임) |
| 예비가격 기초금액 / 추정가격 / 사정액 | `estimated_price_basic_amount` / `presumed_price` / `approximate_amount` |
| A금액(`totalAAmt`) / 경비(`overHeadCostAmount`) | `a_amount` / `overhead_cost_amount` — SRM 상세 조회에 포함, 추가 요청 없음 |
| 순공사원가(재료비+노무비+경비) | `net_construction_cost` — SRM에 값이 없어 수집기는 채우지 않음(NULL=미확인). 공고문 금액표 추출 방식은 팀 결정 |
| 자동심사 조건: 면허자격명 / 적격자격명 / 지역 / 주력분야 | `bid_restriction_item.category` = `LICENSE` / `QUALIFIED` / `REGION` / `LICENSE_MAIN` |
| 적격심사기준: 배점표, 입찰가격 산식, 해당/인접 사업소, 업종별 경영상태 평균비율 | `evaluation_rule.category` = `PERFORMANCE`·`PASS_SCORE` / `PRICE` / `OFFICE` / `MANAGEMENT` (세부는 `parameters` JSON) |
| 제출서류: 계약부서/감독부서, "2가지 중 1가지" | `required_document_item.submit_to`, `alternative_group` |
| 제출기한: 통보서 접수일로부터 5일 이상 (제8조 ②), 개찰 후 약 1주 | `notice_schedule_event` `QUALIFICATION_DOC_DUE`, 개찰 전 `confirmed=0` |
| 감리 상위 면허 자동 통과 | 2026-11-21 범위에서 뺌 → 같은 코드만 인정, 나머지 `REVIEW` |

## 6. 검증 (2026-11-19, 임시 DB)

| 확인 | 결과 |
|---|---|
| 분리 전후 구조 비교 | 기존 `schema.sql`과 분리 파일로 만든 DB의 테이블·컬럼·외래키·인덱스 동일 (뷰만 적격심사 조건 추가) |
| ① 초기화 | 01~07 순서 적용, 테이블 28·뷰 1, `integrity_check=ok` |
| ② 시드 | 면허 3,629 / 자격 20 / 상하위 21 / 지역그룹 18 / 시군구 253, 6자리 복원 확인(`F_011013` 춘천시) |
| ③ 수집 범위 | 30일 API 1,724건 → 적격심사 공사용역 957건만 저장, 처리 대상은 신청 마감 전 공고만. 정정 중복(E012607113)은 최신 행 저장 |
| ④ 수집 저장 | E012608220: 면허 A06·지역 C, 사정액 271,946,271, A금액 10,171,627, 경비 131,079,269(당시 `net_construction_cost`에 잘못 저장 → 2026-11-20 정정), 개찰 11-26, 첨부 2종·원문 저장 |
| ⑤ 추천 뷰 | 가상 업체 + 판정 2건 중 신청 마감 전 공고만 조회, 별표 반영 |
| 재초기화 | 새 DB(업체가 면허 참조 중)에 `init_db`+`seed_reference` 재실행, 구 `schema.sql`로 만든 DB에 `init_db` 실행 → 두 DB 모두 행 수 변화 없음, 외래키 위반 0, 뷰 갱신 |
| 컬럼 마이그레이션 | 정정 감지 컬럼이 없던 DB(957건)에 `init_db` → 5개 컬럼 추가, `api_created_at` 957건·`last_collected_at` 1건 채움, 행 수 변화 없음, 재실행해도 동일 |
| 정정 재수집 | 등록일시가 더 늦은 API 행 → 재수집 표시, 이른 행·같은 행은 무시. 재수집 시 정정으로 빠진 첨부 삭제·남은 첨부 행 id 유지·내용 바뀐 경우만 `notice_analysis_cache` 무효화. 실제 SRM 재수집(E012608220)에서 차수 `1` 저장·표시 해제 |
| 제약 | 없는 시군구, 광역과 맞지 않는 시군구, 사업자번호 형식, 없는 면허, 면허 중복, 판정 상태 오타 → 저장 차단 |

참고: 시드를 `INSERT OR REPLACE`에서 UPSERT로 바꿨다. 현재 외래키는 `NO ACTION`이라 REPLACE도 실패하지는 않지만, 나중에 `ON DELETE CASCADE`가 붙으면 REPLACE가 참조 행(업체 면허 등)을 조용히 지운다.

### 경비 오저장 정정 (2026-11-20)

예전 수집기는 SRM `overHeadCostAmount`(=경비)를 `net_construction_cost`(순공사원가)에 저장했다. 지금 수집기는 이 값을 `overhead_cost_amount`에 쓰고 `net_construction_cost`는 쓰지 않으므로, `net_construction_cost IS NOT NULL`인 행이 정정 대상이다.

```bash
python -m backend.db.fix_overhead_cost            # 미리보기: 대상·바뀔 값·공고문 원문 근거 (DB 변경 없음)
python -m backend.db.fix_overhead_cost --apply    # 백업(bidmate.sqlite3.bak-시각) 후 한 트랜잭션으로 반영
```

반영 내용: `overhead_cost_amount`가 비어 있으면 저장값을 옮기고, `net_construction_cost`는 NULL(미확인)로 바꾼다. 여러 번 실행해도 결과가 같다.

### 주력분야 코드·이름 채우기 (2026-11-20)

예전 수집기는 SRM 주력분야 응답 키(`licenseMainCode`/`licenseMainCodeName`)를 잘못 읽어 `bid_restriction_item`의 `LICENSE_MAIN` 행에 `code`·`name`을 NULL로 저장했다. 저장해 둔 원본(`bid_restriction_snapshot.raw_response`)에서 다시 읽어 채운다(SRM 재요청 없음). 공고별 DB 행 수와 원본 항목 수가 같을 때만 채운다.

```bash
python -m backend.db.fix_license_main             # 미리보기 (DB 변경 없음)
python -m backend.db.fix_license_main --apply     # 백업 후 한 트랜잭션으로 반영
```

### 발주부서 채우기 (2026-11-26)

`--srm-list`로 받은 공고는 공식 API 목록을 거치지 않아 `bid_notice.place_name`이 비어 있었다. SRM 상세 기본정보(`operatingUnitName` + `placeName`)로 공식 API와 같은 모양(예: `경기본부 기획관리실`)을 만들어 빈 공고만 채운다. 공고 1건당 SRM 요청 1~2번. 이후 수집부터는 SRM 상세 수집 때 같이 채운다.

```bash
python -m backend.db.fill_place_name             # 미리보기 (DB 변경 없음)
python -m backend.db.fill_place_name --apply     # 백업 후 반영
```

### 첨부 본문 재파싱 (2026-11-21)

`doc_reader.py`를 전처리 파서(v2)로 바꿨다. 표는 `칸1 | 칸2` 행으로, 수식·그림은 나온 자리에 `[수식: …]`·`[이미지 BIN0001.bmp]`로, 글자로 친 분수는 `(분자/분모)`로 합치고, HWP 전용 가로선·막대 문자는 지우고 기호 글꼴 글머리는 일반 기호로 바꾼다. 띄어쓰기는 지우지 않는다(겹친 빈칸만 한 칸으로). 이미 받은 원본을 다시 읽으므로 SRM 요청은 없다.

```bash
python -m backend.db.reparse_documents             # 미리보기 (DB 변경 없음)
python -m backend.db.reparse_documents --apply     # 백업 후 스키마 적용 + 한 트랜잭션으로 반영
```

원본 파일 지문(sha256)이 DB와 같을 때만, 수식 개수가 그대로일 때만 바꾼다. 재파싱하면 본문 줄 번호가 바뀌므로 근거 위치는 줄 번호가 아니라 문서 구조(`별표1 > 제3조 > 표 2행`)와 해당 문구로 남긴다.

### 적격심사 배점 추출 1단계 (2026-11-22)

적격심사기준 본문에서 공고 추정가격(`presumed_price`)에 맞는 금액 구간의 [별표 1] 배점표를 골라 `evaluation_rule`에 넣는다(규칙 파서, LLM 안 씀). 1단계는 통과점수(`THRESHOLD`), 입찰가격 산식(`FORMULA`: 기준율·계수·A값 차감·반올림·최저평점·상한 구간), 수행능력 묶음과 분야별 배점(`GROUP`), 가감점 범위, 결격 감점(`FIXED`)까지다. 경영상태 구간표·신용등급표·신인도 표는 2·3단계에서 `GROUP` 아래에 붙인다.

```bash
python -m backend.db.extract_evaluation_rules                     # 미리보기 → dist/evaluation_rule_preview.json (DB 변경 없음)
python -m backend.db.extract_evaluation_rules --notice E012608220 # 1건 결과 출력
python -m backend.db.extract_evaluation_rules --apply             # 백업 후 스키마 적용 + 파서가 쓴 행만 지우고 다시 넣음
```

- 괄호 안 별도 구간(`전기·정보통신·소방공사 등은 …`)은 면허가 전기·정보통신·소방인 공사에 쓴다. 고시금액은 문서에 금액이 있으면 그 값, 없으면 공고일에 맞는 공식 고시금액(`OFFICIAL_NOTICE_AMOUNTS`, 2025~2026년 2.3억)을 쓴다. 기간 밖 공고는 2억~2.6억 사이를 판정 보류로 둔다 — 2027년 고시가 나오면 값을 추가해야 한다.
- 배점 합계 ≠ 100, 산식·통과점수 못 찾음, 구간 판정 불가 등은 그 공고의 행을 `verification_status='REVIEW'`로 넣는다. `updated_by='LLM'`·`'USER'`로 고친 행이 있는 공고는 다시 돌려도 건드리지 않는다.
- 매일 수집기가 공고를 처리할 때마다 그 공고만 자동으로 다시 뽑는다(`refresh_notice`). 전체를 다시 뽑을 때만 `--apply`를 직접 돌린다.
- 파서가 확인할 수 없는 공고(PDF 기준서, 기준서 금액 구간이 공고 추정가격과 안 맞음 등)는 행을 만들지 않는다(수집기 확인 불가). AI 파트가 `fetch_attachments.llm_targets()`로 찾아 원본을 LLM으로 읽고 `updated_by='LLM'`으로 넣는다. 상한 구간 등은 원문 값을 그대로 쓴다(E012608225 `88.25% 이상 85점`).
- `rule_type`에 묶음 행 `GROUP`을 추가했다(표가 비어 있으면 `init_db`가 새 정의로 다시 만든다).

### 적격심사 배점 추출 2단계 (2026-11-22)

같은 명령(`extract_evaluation_rules`)이 1단계 행 아래(`parent_id`)에 세부 표를 붙인다. 세부 표를 못 읽은 항목은 그 행만 `REVIEW`로 두고 1단계 결과는 그대로 둔다.

| 항목 | 넣는 행 | 근거 |
|---|---|---|
| 경영상태 | `재무비율`(GROUP) 아래 부채·유동·자기자본비율·영업기간 `TABLE`(`rows`: 기준치 배수 구간별 점수, `basis`: 기준치 %), `신용평가등급` `TABLE`. 둘 중 택1이면 경영상태에 `choose_one` | [별표 2] 구간표·기준치 표·신용등급표. 금액 구간별 표·A/B공사 칸은 추정가격으로 고름, `× 15/45` 환산은 `scale` |
| 시공경험 | 실적 비율 `FORMULA`(`min(실적누계액 / (사정액 × 배수) × 배점, 상한)`, 사정액은 기준서 값 → 없으면 SRM), 인원당 점수(따로 세는 인원 예외 `parameters.special`, 예: OF전기원 1인 3.0점)·필수장비·배치기술자(단기 재직 감액 `parameters.short_tenure`), 변전 전기원 양성·보유 실적 `FORMULA`(`workforce_grade`: 양성 인원 `<key>`, 보유 인원 `<key>_held_<i>` → 평점합계 구간 점수). 산식이 금액 구간별로 여러 개면 추정가격에 맞는 것만 | [별표 2] 또는 배점표 주석의 시공경험 평가방법 |
| 사업소 숙지도 | `OFFICE` `TABLE`(해당/인접/비인접 점수, 해당·인접 사업소 이름) 또는 `FIXED`(광역시·도 안이면 배점) | 시공경험 절 |
| 신인도·가감점 | 1단계 가감점 묶음 아래 등급별 `TABLE`(`rows`: 원문 등급·점수 + 숫자 범위 `min`·`max`·`unit`, 배점 칸은 비움), 감리 가점·감점은 `건당 점수 × 건수, 최대점` `FORMULA`(`bonus_count`, 'N월마다 X점씩'이면 `period`로 기간 입력·대상별 행 분리), 교육훈련 `(이수인원 / 평가대상인원) × 점수` 합 `FORMULA`(`bonus_ratio`), 개발실적 건당 점수 × 경과기간 비율 `FORMULA`(`tech_dev`, 입력은 건별 목록), 자격증별 점수·용역금액 구간별 부실벌점 표는 등급 `TABLE`. 같은 항목이 표 2개에 나오면 REVIEW | [별표 2] 신인도 표, 변전은 [별표 1] 배점표 행 |
| 감리 PQ (참여감리원·유사용역수행실적·신용도·업무중첩도) | 경력 년수·중복 개소 구간 `TABLE`(`input_key` `pq_grade`, `input_type` count), 비상주 등급 `TABLE`(select), 유사용역 실적 ÷ 사정금액 `TABLE`(`similar_amount`, 사정금액은 기준서 값 → 칸이 비었으면 SRM 사정액, `basis_source`), 자본·유동비율 ÷ 업종 평균 `TABLE`, 상주감리원 중복배치 없음 `FIXED`. 점수는 추정가격이 들어가는 용역금액 구간(4천만원 미만 / 4천만원~1억원 / 1억원~고시금액) 값 | [별표 12] 감리업자의 사업수행능력 세부평가기준 |
| 기술용역 사업수행능력 | `FORMULA` `평가점수/100 × 배점`(`input_key` `pq_score`, 소수점 셋째자리 반올림). 100점 만점 평가점수의 세부 기준은 별도 '사업수행능력 세부평가기준' 문서(수집 안 됨)라 업체가 평가점수를 입력한다 | [별표 1] 배점표 심사항목 문구 |

**출처 표시 (2026-11-23):** 배점 API(`/evaluation`)는 항목마다 출처 기준서 파일명(`source_file`)만 준다. 근거 문장(`source_quote`)은 DB에만 두고 내보내지 않는다.

**규칙 추출 여부 (`bid_document_content.rule_extracted`, 2026-11-22):** 적격심사기준 본문마다 1 = 규칙 파서로 다 뽑음, 0 = 못 뽑은 게 있음(LLM 대상). 0 중 항목 하나만 못 읽은 공고(계산 방법이 문장뿐인 가감점·양성실적, 기준비율 값 없음)는 배점 행을 남기고 그 행만 `REVIEW`, 배점표 자체를 못 믿는 공고(PDF·zip, 금액 구간 불일치, 합계 안 맞음, 표 못 찾음)는 배점 행을 비운다. LLM 대상 = `rule_extracted=0` 이면서 배점 행이 없거나 파서가 넣은 `REVIEW` 행이 남은 공고 (`python -m backend.collector.fetch_attachments --llm-targets`). LLM이 고친 행은 `updated_by='LLM'`이라 대상에서 빠지고, 파서가 다시 돌아도 덮어쓰지 않는다.

신인도 등급표의 `parameters.input_type`은 화면 입력 방식이다: `count`(모든 등급에 숫자 범위 → 횟수·인원·벌점을 숫자로 입력, `unit` 참고), `check`(숫자 없는 등급 1개 → 해당/비해당), `select`(숫자 없는 등급 여러 개 → 하나 고르기, 해당 없음 포함). 숫자가 없는 첫 등급('과징금 처분을 받은 사실이 있는 자') 다음이 '2회' 또는 '2회 이상'이면 첫 등급을 1회로 넣고 `inferred: true`를 단다(팀 결정 2026-11-22).

## 7. 아직 정하지 않은 것

- 위 **이름 변경 제안**과 **쓰기 책임 제안** 확정
- `work_type`(공고유형) 분류 규칙
- 운영 DB를 PostgreSQL로 옮길지 (기획서 5장) — 표준 SQL 위주로 작성, `GENERATED` 컬럼·`datetime('now')`만 SQLite 전용
