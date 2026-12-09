import { useState } from "react";
import { Link } from "react-router-dom";
import { fullDateTime } from "../lib/format.js";
import { useAppState } from "../state/AppState.jsx";
import "./Connect.css";

/** 원격 MCP 주소 (deploy/nginx-bidmate.conf 의 /mcp). 도메인이 바뀌면 여기만 고친다 */
export const MCP_URL = "https://211-233-216-208.sslip.io/mcp";

const EXAMPLES = [
  "오늘 새로 올라온 공고 알려줘",
  "E012608650 공고 요약해 줘",
  "추정가격 3억 이하이고 7일 안에 마감하는 공고 찾아줘",
  "E012608650 공고에서 실적증명서 제출 조건 원문 찾아줘",
];

// 메뉴 이름은 각 앱 업데이트에 따라 조금씩 달라질 수 있다.
// open: "복사하고 열기" 버튼이 새 탭으로 여는 주소 (앱이 바뀌어 안 열리면 여기만 고친다)
// 단계 캡처: public/connect/<앱>-<단계번호>.png 를 넣으면 그 단계 아래에 보인다 (없으면 숨김)
const APPS = {
  claude: {
    label: "Claude",
    open: "https://claude.ai/settings/connectors",
    steps: [
      <>Claude 왼쪽 사이드바에서 <b>맞춤 설정 → 플러그인</b>으로 들어갑니다.</>,
      <><b>커스텀 커넥터 추가</b>를 누릅니다.</>,
      <>이름은 마음대로(예: <b>입찰메이트</b>), 주소 칸에 위 주소를 붙여넣고 추가합니다.</>,
      <>새 대화의 도구 메뉴에서 <b>입찰메이트</b>를 켜고 질문합니다.</>,
    ],
  },
  chatgpt: {
    label: "ChatGPT",
    open: "https://chatgpt.com/",
    steps: [
      <>ChatGPT 왼쪽 사이드바에서 <b>맞춤 설정 → 플러그인</b>으로 들어갑니다.</>,
      <><b>추가 → 사용자 지정 MCP 서버 추가</b>를 누릅니다.</>,
      <>이름은 마음대로(예: <b>입찰메이트</b>), 연결에 위 주소를 붙여넣고 인증은 <b>인증 없음</b>으로 두고 만듭니다.</>,
      <>대화창에서 <b>@입찰메이트</b>를 붙여 질문합니다. 예: “@입찰메이트 오늘 새로 올라온 공고 알려줘”</>,
    ],
  },
};

/**
 * AI 앱 연결 안내 (/connect). 내 Claude·ChatGPT 에 입찰메이트 MCP 를 등록하는 방법.
 * MCP 는 공개 공고 데이터만 다루므로 로그인 없이도 보여 준다.
 */
export default function Connect() {
  const { lastRun } = useAppState();
  const [app, setApp] = useState("claude");
  const [copied, setCopied] = useState(""); // "" | "done" | "manual"

  const copy = async () => {
    try {
      await navigator.clipboard.writeText(MCP_URL);
      setCopied("done");
      setTimeout(() => setCopied(""), 2000);
      return true;
    } catch {
      // 복사가 막힌 브라우저: 주소를 선택해 두고 직접 복사하게 안내한다
      const el = document.getElementById("mcp-url");
      if (el) window.getSelection()?.selectAllChildren(el);
      setCopied("manual");
      return false;
    }
  };
  // 주소를 먼저 복사하고(새 탭이 열리면 이 화면이 포커스를 잃어 복사가 막힌다) 앱을 새 탭으로 연다
  const copyAndOpen = async () => {
    await copy();
    window.open(APPS[app].open, "_blank", "noopener");
  };

  return (
    <div className="page connect">
      <h1 className="page-title">AI 앱에 입찰메이트 연결하기</h1>
      <p className="page-sub">
        내가 쓰는 Claude·ChatGPT에 입찰메이트를 연결하면, 그 AI가 입찰메이트의 공고 데이터를 직접 찾아보고 답합니다.
      </p>

      <section className="card card-pad connect-card">
        <h2 className="connect-h">이렇게 물어볼 수 있어요</h2>
        <ul className="connect-examples">
          {EXAMPLES.map((e) => (
            <li key={e}>“{e}”</li>
          ))}
        </ul>
        <p className="small muted">공고 요약·비교·정리는 연결한 AI가 직접 해 줍니다.</p>
      </section>

      <section className="card card-pad connect-card">
        <h2 className="connect-h">연결 주소</h2>
        <div className="connect-url">
          {/* 입력칸 대신 글자 상자: 글자를 키우거나 화면이 좁아도 주소가 잘리지 않고 줄바꿈된다 */}
          <code id="mcp-url" className="connect-url-text num" aria-label="MCP 연결 주소">{MCP_URL}</code>
          <button type="button" className="btn" onClick={copy}>{copied === "done" ? "복사했어요" : "주소 복사"}</button>
        </div>
        {copied === "manual" && <p className="xsmall muted">주소를 선택해 두었어요. Ctrl+C(휴대폰은 길게 눌러 복사)로 복사하세요.</p>}

        <div className="seg-light connect-tabs" role="tablist" aria-label="AI 앱 고르기">
          {Object.entries(APPS).map(([key, a]) => (
            <button key={key} type="button" role="tab" aria-selected={app === key} aria-pressed={app === key} onClick={() => setApp(key)}>{a.label}</button>
          ))}
        </div>
        <button type="button" className="btn btn-primary connect-open" onClick={copyAndOpen}>
          주소 복사하고 {APPS[app].label} 열기 ↗
        </button>
        <p className="xsmall muted connect-open-hint">새 탭에서 아래 순서대로 들어가 주소 칸에 붙여넣기(Ctrl+V)만 하면 됩니다.</p>
        <ol className="connect-steps">
          {APPS[app].steps.map((s, i) => (
            <li key={`${app}-${i}`}>
              {s}
              <StepShot src={`/connect/${app}-${i + 1}.png`} alt={`${APPS[app].label} ${i + 1}단계 화면`} />
            </li>
          ))}
        </ol>
        <p className="xsmall muted">메뉴 이름은 앱 업데이트에 따라 조금 다를 수 있어요.</p>
      </section>

      <section className="card card-pad connect-card">
        <h2 className="connect-h">새 공고를 정해진 시간에 받아보기</h2>
        <p>
          입찰메이트는 <b>매일 낮 12시</b>에 한전 SRM 공고를 모읍니다.
          {lastRun?.finished_at && <span className="muted"> (마지막 수집 {fullDateTime(lastRun.finished_at)})</span>}
        </p>
        <p className="small">AI 앱의 예약(일정) 기능에 수집이 끝난 뒤 시간으로 이렇게 걸어 두면 됩니다.</p>
        <p className="connect-quote">“평일 매일 12시 30분에 입찰메이트에서 오늘 새 공고를 확인해서, 추정가격 3억 이하 공고만 요약해서 알려줘”</p>
      </section>

      <section className="card card-pad connect-card">
        <h2 className="connect-h">알아 두세요</h2>
        <ul className="connect-notes small">
          <li>공개된 공고 정보(공고·배점·원문)만 연결됩니다. 회원·업체 정보는 넘어가지 않아요.</li>
          <li>우리 업체 면허·지역에 맞춘 참가 가능 판정과 점수 계산은 <Link to="/">입찰메이트 사이트</Link>에서 볼 수 있어요.</li>
          <li>AI의 답은 참고용입니다. 최종 확인은 공고 원문과 발주처 기준에 따르세요.</li>
        </ul>
      </section>
    </div>
  );
}

/** 단계 캡처. 파일이 아직 없으면(불러오기 실패) 아무것도 안 보인다 */
function StepShot({ src, alt }) {
  const [ok, setOk] = useState(true);
  if (!ok) return null;
  return <img className="connect-shot" src={src} alt={alt} loading="lazy" onError={() => setOk(false)} />;
}
