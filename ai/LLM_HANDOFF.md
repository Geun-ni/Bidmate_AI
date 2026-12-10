# LLM 담당 ↔ DB 담당 연동 기준

수집기는 본문과 산식 룰 결과를 SQLite에 저장한다. 정기 수집이 끝나면 `backend.llm_drafts`가 관리자 검토용 초안을 만든다. 공고번호를 지정해 직접 보완할 때는 `process_notice_extraction(db, notice_no)`를 사용할 수 있다. 이 함수는 산식 LLM 보완 → 제출서류 룰 추출 → 제출서류 LLM 보완 순서로 실행하며 결과를 같은 DB에 저장한다.

## 호출 및 상태

| 담당 | 연결 기준 |
| --- | --- |
| 수집·백엔드 | 수집 DB 연결과 공고번호를 전달한다. 산식 룰 추출 결과와 실패 상태는 수집기가 먼저 저장한다. DB 초기화는 기존 SQLite에도 제출서류 근거·출처 열을 추가한다. |
| LLM | 실패 산식과 부족한 서류를 별도 API 요청으로 처리한다. 산식 오류가 나도 서류는 계속 처리한다. 함수 반환값과 수집 로그에 단계별 상태·저장 건수·오류를 남긴다. |
| 서비스 화면 | `evaluation_rule`과 `required_document_item`에서 결과를 조회할 때 `REVIEW`와 원문 근거를 확인할 수 있도록 연결한다. |

제출서류 처리 상태는 `notice_analysis_cache`에 기록한다. `DONE`은 해당 본문 버전의 처리가 끝났다는 뜻이다. 서류 개별 행의 검수 상태는 `verification_status`로 확인한다. 호출·검증에 실패하면 룰 저장분을 유지하고, 공고번호로 재처리할 수 있다.

### 관리자 검토용 AI 초안 호출

`backend.llm_drafts`는 관리자가 아직 처리하지 않은 공고에 `draft_evaluation`과 `draft_documents`를 호출한다. 두 함수에 수집 실행당 호출 횟수 제한은 없다. 처리 대상마다 API를 한 번 시도한다. 호출에 실패하면 수집기는 실패를 기록하고 다음 공고를 처리한다. 반환한 초안은 관리자 검토에 임시 저장한다.

기존 `process_notice_extraction` 경로에서 호출자가 예약 콜백을 명시적으로 전달하면 해당 요청의 실행 여부를 지정할 수 있다. 운영의 관리자 검토용 초안은 위의 두 함수를 사용한다.

#### 백엔드가 선정한 공고의 전체 초안

백엔드에서 공고를 선정한 뒤 `draft_documents(db, notice_no, full_draft=True)`와
`draft_evaluation(db, notice_no, full_draft=True)`를 각각 호출한다. 기존 `PARSER` 행은 모델이
원문에 대조할 후보로 전달한다. 두 함수는 DB에 쓰지 않으며 기존 관리자 호출과 직접 추출 경로도 사용할 수 있다.

| 반환값 | 백엔드 사용 방법 |
| --- | --- |
| `original_result` | 검증 전 모델의 구조화 응답을 실행 이력에 보존한다. 구조화 응답을 읽지 못했으면 `null`이다. |
| `items` 또는 `rows` | 검증을 통과한 서류 또는 전체 산식 목록이다. `ready`와 `needs_review`는 관리자용 초안으로 저장한다. |
| `issues`, `validation_errors`, `reason` | 모델이 표시한 미확정 사항, 검증에서 제외한 이유, 처리 실패 사유를 관리자에게 전달한다. |
| `notice_no`, `response_id`, `model`, `prompt_version`, `document_version`, `attachment_ids` | 최초 결과와 관리자 편집·최종 반영본을 연결하는 실행 이력의 근거로 저장한다. 산식에는 적용한 `presumed_price_krw`도 포함된다. |

`source_unavailable`과 `preflight_failed`는 API 호출 전 종료다. `api_failed`, `invalid_response`,
`validation_failed`, `empty`는 서로 다른 실행 결과이며 이력에 기록한다. 서류에서는 문제가 있는 항목을
제외하고 검증을 통과한 항목을 검토에 보낸다. 산식은 행 계층과 배점 합계가 함께 검증된 전체 목록을 보낸다.
초안과 원래 응답은 관리자 조회에 쓰고, 공개 데이터에는 관리자 반영본을 사용한다.

## 입력

| 값 | 의미 |
| --- | --- |
| `notice_no` | 공고번호 |
| `attachment_id`, `filename`, `doc_kind` | 공고문 또는 적격심사기준 첨부 식별 |
| `content`, `read_status`, `sha256` | 전처리 본문·읽기 상태·원본 버전 |
| `rule_extracted`, `evaluation_rule` | 산식 규칙 파서 결과와 `REVIEW` 행 |

원문이 읽히지 않으면 LLM 호출 전에 재파싱·OCR이 필요하다. 첨부 버전이 바뀐 결과는 저장하지 않는다.

## 산식·배점 결과

`rule_extracted=0`인 공고에서 평가 행이 없으면 전체 항목을 요청하고, 룰이 만든 `REVIEW` 행이 있으면 해당 행만 보완한다. 단독 실행으로 초안을 볼 때는 `python -m ai.llm_evaluation --notice 공고번호 --execute`의 `review_file` JSON을 확인한다.

각 행에는 `category`, `item_name`, `rule_type`, `max_score`, `formula`, `parameters`(JSON 문자열), `attachment_id`, `source_location`, `source_quote`가 있다. `REVIEW` 모드의 `row_id`는 수정할 기존 행 ID이고, `FULL` 모드의 `parent_position`은 상위 항목 순서다. 함수가 원문 인용, 대상 행, 첨부 버전을 검사하고 `evaluation_rule`에 `updated_by=LLM`, `verification_status=REVIEW`로 저장한다. 배점 합계와 산식 결과의 정합성은 후속 평가에서 확인한다.

## 제출서류 결과

함수가 적격심사 서류의 룰 결과를 먼저 저장하고, 후보가 없거나 미해결 제출 근거를 발견한 공고에서 LLM 보완을 요청한다. 각 서류에는 `stage`, `submit_to`, `name`, `requirement_type`, `alternative_group`, `condition_note`, `validity_note`, `source_attachment_id`, `source_location`, `source_quote`가 있다. `position`은 새 항목을 저장할 때 단계별 표시 순서로 생성한다.

함수가 원문 인용과 첨부 버전을 확인한 뒤 `required_document_item`에 `verification_status=REVIEW`로 저장한다. 대응하는 자동 추출 항목은 기존 행을 갱신하고 새 항목은 추가한다. 사람이 입력했거나 검수한 항목은 보호한다. 정정본에서 빠진 기존 서류 행의 정리 정책은 팀 합의가 필요하다.

기존 `required_document_item`에 아래 세 열을 추가했다. 이전에 저장된 행은 세 값이 `NULL`로 유지된다.

| 추가 열 | 저장하는 값 |
| --- | --- |
| `source_quote` | 제출 요구가 나온 원문 문장 |
| `source_sha256` | 근거에 사용한 첨부 파일의 SHA-256 해시 |
| `updated_by` | 작성 주체. `PARSER`는 룰, `LLM`은 모델, `USER`는 사람 |

## 전환할 때 합의할 사항

1. 운영 DB가 SQLite인지 다른 DB인지, 실제 스키마와 접근 방식.
2. 공고·첨부 식별자 매핑과 정정 공고의 버전 무효화 방식.
3. `REVIEW` 결과를 화면에 표시할지, 추가 검토 후에만 표시할지.
4. API 호출 대상 선정, 비용 한도, 실패 재시도와 로그 보관 주체.

실행·재처리 방법은 [파이프라인 문서](PIPELINE.md)를 참고한다.

## 운영 로그와 품질 검증

산식은 `evaluation_rules`, 제출서류는 `required_documents`, 채팅은 `notice_qna`로 기록한다.
실제 HTTP 요청 및 재시도마다 `llm_api_attempt`를 한 줄 기록한다. 응답은 `llm_api_response`, HTTP·연결 오류는
`llm_api_error`로 구분한다. 모델이 반환한 입력·출력·전체 토큰은 응답 이벤트에만 있으므로 합산 시 중복되지 않는다.
토큰값이 없는 응답이나 오류는 사용량 미확인으로 집계한다.
응답 검증 실패, DB 저장 실패·성공, 챗봇 답변 완료는 각각 `llm_validation_failed`, `llm_save_failed`,
`llm_saved`, `llm_answered`다. 결과 이벤트에는 가능한 경우 공고번호와 응답 ID를 남긴다.
로그에는 질문, 첨부 본문, API 키를 기록하지 않는다.

산식 검증은 원문 인용과 함께 명시적 총배점·그룹 한도, 추정가격 구간의 경계, 인용 가능한 반올림 근거를 확인한다.
서류 검증은 면제 조건을 필수 제출로 저장하거나 근거 없이 택일 그룹을 만드는 응답을 거른다.
챗봇은 해당 서류의 조건이 같은 근거에 있는지 확인한 뒤 호출한다. 공통 면제 조항은 적용 조건을 확인할 때 사용한다.
이 검증을 통과한 결과도 원문 전체와 대조하는 품질 평가 전까지 `REVIEW`로 본다.

### 백엔드·프런트엔드 전달 항목

| 담당 | 작업과 확인 기준 |
| --- | --- |
| 수집기 | 관리자 검토용 초안 함수를 대상별로 호출하고, 한 공고의 실패 이후에도 다음 대상이 처리되는지 확인한다. |
| 백엔드 운영 | 수집기와 웹 서버의 표준 오류 로그를 모아 함수별 시도·오류·검증 실패·저장 성공·토큰을 집계한다. 토큰은 `llm_api_response`의 값만 합산한다. |
| 백엔드 점수 계산 | 추출값의 `rounding_mode`와 `rounding_digits`가 예상 점수 계산에 정확히 적용되는지 확인한다. 현재 공통 반올림 함수에는 모드별 분기가 없다. ROUND·FLOOR·CEIL 각각 경계값 확인이 필요하다. |
| 프런트엔드 | 챗봇 응답 형식은 기존 `answer`와 `sources`를 쓴다. 근거 부족 안내와 원문 펼치기가 함께 표시되는지 확인한다. 화면에서 API 실패 및 한도 소진을 별도 배지로 구분하려면 서버·AI와 상태 필드를 합의한다. |
