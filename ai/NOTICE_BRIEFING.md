# 공고 상세 AI 브리핑 연동

`자격·심사기준 요약` 탭 상단에 입찰 전 확인할 조건과 먼저 준비할 서류를 보여준다. 공고 요약은 공고 단위로 재사용하고, 우리 업체와의 비교 결과는 기존 `notice.judgment`에서 표시한다.

## AI 함수

`ai.notice_briefing.generate_briefing(notice_no, evidence, documents_under_review=False)`를 호출한다. `evidence`에는 해당 공고의 공개 자료에서 고른 근거만 전달한다.

| 필드 | 전달할 값 |
| --- | --- |
| `id` | 응답에서 인용할 고유 문자열 |
| `kind` | `participation`(공고문 참가 조건), `restriction`(SRM 제한), `evaluation`(심사기준), `document`(공개된 필요서류) |
| `label`, `text` | 근거 이름과 원문 발췌 또는 저장된 SRM·DB 값 |
| `attachment_id`, `location` | 해당 공고의 공개 첨부 ID와 위치. 근거가 구조화된 DB 값이면 각각 생략 가능 |
| `requirement_type`, `condition_note` | 서류의 필수·조건부·선택 구분과 적용 조건. `document`에서만 사용 |
| `alternative_group` | 기존 필요서류의 택1 묶음 식별자. 같은 묶음은 같은 값을 쓰고, 묶음이 없으면 `null`을 사용 |

`documents_under_review=True`이면 서류 근거는 요약 대상에서 빠진다. 공고에 붙인 파일과 공개된 서류만 사용하고, 업체 정보나 업체가 업로드한 파일은 이 함수에 전달하지 않는다. 입력은 최대 12,000자이며, 요청당 출력 한도 2,000토큰에는 모델의 추론 토큰도 포함된다. OpenAI 요청은 한 번 시도하고 `notice_briefing`으로 사용량을 기록한다.

JSON 스키마는 확인할 점을 최대 3개, 항목별 근거 ID를 1~3개, 먼저 볼 서류 ID를 최대 4개로 제한한다. AI 함수는 확인할 점이 항목당 180자 이내인지와 인용 ID가 실제 근거에 있는지도 검증한다.

### 응답 예시

아래 값은 연동을 설명하기 위한 가상 예시다. `checks[].evidence_ids`의 근거는 `sources`에서 찾고, `document_ids`는 표시 순서대로 서류의 원래 이름과 조건으로 연결한다.

```json
{
  "checks": [
    {
      "text": "투찰 전에 전기공사업 등록 여부를 확인하세요.",
      "evidence_ids": ["S1"]
    }
  ],
  "document_ids": ["D1"],
  "sources": [
    {
      "id": "S1",
      "kind": "participation",
      "label": "입찰참가자격",
      "text": "전기공사업 등록을 필한 업체",
      "attachment_id": 10,
      "location": "3. 입찰참가자격"
    },
    {
      "id": "D1",
      "kind": "document",
      "label": "특허등록증 사본",
      "text": "가점 신청 시 특허등록증 사본 또는 특허등록원부를 제출한다.",
      "attachment_id": 12,
      "location": "별표 2",
      "requirement_type": "CONDITIONAL",
      "condition_note": "가점 신청 시",
      "alternative_group": "patent-evidence"
    }
  ]
}
```

근거가 없거나 모델이 표시할 항목을 찾지 못하면 `None`을 반환한다. API 오류와 잘못된 인용은 예외로 전달한다.

## 서비스 연결

- `GET /api/notices/{공고번호}/briefing`은 저장된 요약만 조회한다. 응답은 `{"status":"ready","briefing":{...}}` 또는 `{"status":"missing","briefing":null}`이다.
- 로그인 사용자의 `POST`는 같은 주소에서 생성을 요청한다. 입력 버전이 같은 저장 결과가 있으면 재사용한다. 동시에 생성 중이면 `202`와 `status: "generating"`을 반환한다. 한도 초과는 `429`, 사용 가능한 요약이 없으면 `status: "unavailable"`을 반환한다.
- 공고와 공개 자료의 버전을 확인한 뒤 결과를 저장한다. 입력에 쓰인 근거, 서류 검토 상태, 모델, `PROMPT_VERSION`으로 버전을 만들면 정정된 공고나 검수 반영 결과가 이전 요약과 섞이는 일을 방지할 수 있다. 수집·챗봇과 별도로 요약 생성 한도를 집계한다.
- 화면에서 `sources`의 이름·위치·문장을 펼쳐 보여주고, 공개 첨부 ID가 있으면 첨부 링크를 연결한다. 서류의 조건부 여부와 택1 묶음은 저장된 값으로 표시한다. 같은 `alternative_group`의 대체 서류와 전체 서류 건수는 기존 공고 상세의 `required_documents.items`를 사용하고, 전체 보기 버튼은 필요서류 탭으로 연결한다.
