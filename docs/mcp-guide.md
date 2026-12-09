# BidMate MCP 사용 가이드

BidMate MCP를 Claude나 ChatGPT에 연결하면 평소 쓰는 AI에서 한전 입찰 비서처럼 공고를 찾고 마감, 참가 조건, 적격심사 배점과 원문 근거를 확인할 수 있습니다. 웹서비스의 공고 목록과 MCP의 대화형 조회는 입찰메이트가 수집한 같은 공고 DB를 사용합니다. 현재 조회 범위는 **한국전력공사 SRM 공사·용역 적격심사 공고**입니다.

## 연결 정보

| 설정 | 입력값 |
| --- | --- |
| 이름 | `BidMate AI` |
| 서버 주소 | `https://211-233-216-208.sslip.io/mcp` |
| 연결 방식 | Streamable HTTP over HTTPS |
| 인증 | 없음. OAuth, API 키, 입찰메이트 계정 입력 없이 연결 |

AI 서비스에 로그인한 후 아래 절차에 따라 주소의 **`/mcp`까지** 입력하세요. 캡처는 로그인 전 공개 진입 화면을 보여 줍니다. 로그인 후 설정 단계는 각 서비스의 공식 안내를 바탕으로 정리했습니다.

## Claude에서 연결하기

### 1. 커넥터 추가 메뉴 열기

Claude 웹 또는 Claude Desktop에서 **Customize → Connectors**를 엽니다. **+ Add → Custom → Web**을 선택합니다. 화면에 **Add custom connector**가 바로 표시되는 경우 해당 항목을 누릅니다. 웹에서는 공개 Directory의 **Add custom**을 눌러 로그인하고 시작할 수도 있습니다.

![Claude 공개 Directory의 Add custom 진입 버튼](assets/mcp/claude-connectors.jpg)

<sub>Claude 웹의 공개 Directory 화면. 오른쪽의 Add custom에서 로그인을 시작할 수 있습니다.</sub>

### 2. 서버 정보 입력하고 추가하기

1. 이름에 **BidMate AI**를 입력하고 원격 MCP 서버 주소에 `https://211-233-216-208.sslip.io/mcp`를 붙여넣습니다.
2. **Continue**가 보이면 누르고 인증 항목을 **No sign-in**으로 둡니다.
3. **Add**를 누릅니다. 목록에 **Connect**가 표시되면 눌러 연결합니다.

### 3. 대화에서 켜고 첫 질문 보내기

새 대화 입력창 왼쪽의 **+ → Connectors**에서 **BidMate AI**를 켭니다. “BidMate AI로 최근 3일 동안 올라온 한전 공사 적격심사 공고를 찾아줘”라고 물어보세요.

```mermaid
flowchart LR
  A["Customize → Connectors"] --> B["+ Add → Custom → Web"]
  B --> C["주소 입력 · No sign-in"]
  C --> D["대화에서 BidMate AI 켜기"]
```

Free 플랜에서는 사용자 지정 커넥터를 1개까지 추가할 수 있습니다. Team·Enterprise에서는 조직 설정에서 추가할 권한이 필요할 수 있습니다. [Claude 원격 MCP 공식 안내](https://support.claude.com/en/articles/11175166-get-started-with-custom-connectors-using-remote-mcp)

## ChatGPT에서 연결하기

ChatGPT 웹의 Business 또는 Enterprise/Edu 워크스페이스에서 사용자 지정 MCP 서버를 연결할 수 있습니다. 생성 메뉴는 관리자·소유자 또는 권한을 부여받은 사용자에게 표시됩니다. [ChatGPT 사용자 지정 MCP 공식 안내](https://help.openai.com/en/articles/12584461-connecting-custom-mcp-servers-in-chatgpt)

### 1. 플러그인 추가 메뉴 열기

ChatGPT 웹에서 해당 워크스페이스로 전환하고 왼쪽 메뉴의 **Plugins**를 엽니다. **+ → Add custom MCP server**를 누릅니다. 이 메뉴가 없으면 해당 워크스페이스의 사용자 지정 MCP 생성 권한을 확인하세요.

![ChatGPT 공개 Plugins 페이지의 왼쪽 메뉴와 로그인 버튼](assets/mcp/chatgpt-plugins.jpg)

<sub>ChatGPT 웹의 공개 Plugins 화면. 사용자 지정 서버 추가 메뉴는 권한이 있는 워크스페이스에서 로그인 후 표시됩니다.</sub>

### 2. 서버 정보 입력하고 플러그인 만들기

1. 이름에 **BidMate AI**를 입력합니다. **Connection**에서 공개 HTTPS 주소를 입력하는 방식을 선택한 뒤 `https://211-233-216-208.sslip.io/mcp`를 붙여넣습니다.
2. 인증을 **없음**으로 선택합니다. 화면의 연결 안내와 권한을 읽고 동의할 경우 확인란을 선택합니다.
3. **Create as a plugin**을 누르고 조회된 도구 목록을 확인합니다. `recent_notices`, `get_notice`, `get_evaluation` 등이 표시되는지 확인하세요.

기존 **Settings → Apps → Create** 화면을 사용하는 워크스페이스라면 같은 서버 주소와 인증 설정을 입력한 뒤 **Scan Tools → Create**를 선택합니다. [OpenAI 연결 및 테스트 안내](https://developers.openai.com/plugins/deploy/connect-chatgpt)

### 3. 대화에서 플러그인 호출하기

생성한 플러그인을 설치한 뒤 새 대화에서 **@**를 입력하고 **BidMate AI**를 선택합니다. “참가신청 마감이 7일 이내인 한전 용역 적격심사 공고를 찾아줘”라고 물어보세요. 후속 질문에서 새 조회가 필요하면 플러그인을 다시 멘션할 수 있습니다.

```mermaid
flowchart LR
  A["Plugins 열기"] --> B["+ → Add custom MCP server"]
  B --> C["공개 HTTPS 주소 입력 · 인증 없음"]
  C --> D["생성 및 설치"]
  D --> E["새 대화에서 @BidMate AI"]
```

## 질문 예시

| 하고 싶은 일 | 질문 예시 |
| --- | --- |
| 최근 공고 보기 | 최근 3일간 올라온 진행 중 한전 공사 적격심사 공고를 공고번호와 함께 알려줘. |
| 마감 임박 공고 찾기 | 참가신청 마감이 7일 이내인 용역 공고를 마감이 빠른 순으로 보여줘. 한국 시간으로 적어줘. |
| 참가 조건 확인하기 | 공고번호 `<공고번호>`의 필수 면허와 지역 제한을 알려줘. |
| 적격심사 기준 확인하기 | 이 공고의 적격심사 항목별 배점, 입찰가격 산식, 통과점수를 정리해줘. |
| 원문 근거 찾기 | 이 공고에서 실적증명서를 제출해야 하는지 찾아줘. 문서명, 조항, 원문 문구도 보여줘. |

공고를 하나 고른 뒤 후속 질문에 공고번호를 넣으면 어떤 공고를 조회할지 명확해집니다. 답변 평가 카드가 표시되는 환경에서는 👍 또는 👎으로 의견을 전달할 수 있습니다. 카드가 보이지 않으면 웹서비스의 **의견 보내기**를 이용할 수 있습니다.

## 데이터 기준과 원문 확인

공고는 수집본을 조회하며, 응답의 `data_as_of`는 마지막 수집 실행 기준 시각입니다. 검색 결과가 비어 있거나 조건·배점에 **확인 필요**가 표시되면 해당 공고의 최신 원문을 확인하세요. 실제 참가자격과 적격심사 적용 기준은 한전 SRM 공식 공고문과 적격심사기준서를 따릅니다. [한전 SRM](https://srm.kepco.net/)

[입찰메이트 README로 돌아가기](../README.md)
