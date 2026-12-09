import { useCallback, useEffect, useRef, useState } from "react";
import { Link, useLocation } from "react-router-dom";
import { createBriefing, downloadAttachment, fetchBriefing } from "../../api/client.js";
import { useAppState } from "../../state/AppState.jsx";
import { shortDateTime } from "../../lib/format.js";
import "./Briefing.css";

/**
 * 우리 업체 입찰 브리핑 (#91). 공고 상세 첫 탭 맨 위.
 * - 우리 업체 판정은 상세 맨 위 배지와 아래 판정표에 있으므로 여기서는 다시 보여 주지 않는다
 * - AI 요약(확인할 점·먼저 볼 서류)은 서버에 저장된 것만 불러온다. 상세를 여는 것만으로는 만들지 않고,
 *   요약이 없을 때 로그인한 사용자가 버튼을 눌러야 만든다 (POST, 하루 한도 있음)
 * - 서버에 브리핑 API가 없거나(404) 로그인 전이라 막히면(401) 카드를 숨긴다
 */
const REQUIREMENT = { REQUIRED: "필수", CONDITIONAL: "해당 시", OPTIONAL: "선택" };
const POLL_MS = 3000;
const POLL_MAX = 20; // 만드는 중이면 3초마다 최대 1분

export default function Briefing({ notice }) {
  const { user, company } = useAppState();
  const [state, setState] = useState({ phase: "loading", status: null, briefing: null, updatedAt: null, error: "" });
  const current = useRef(notice.id); // 공고를 빠르게 바꿔도 이전 공고 응답이 섞이지 않게
  // 생성 중 다시 확인한 횟수. state 라서 확인할 때마다 다음 확인이 다시 예약된다 (#97)
  const [checks, setChecks] = useState(0);

  const load = useCallback(async (no) => {
    try {
      const r = await fetchBriefing(no);
      if (current.current !== no) return null;
      setState({ phase: "done", status: r.status, briefing: r.briefing, updatedAt: r.updated_at ?? null, error: "" });
      return r.status;
    } catch (e) {
      if (current.current !== no) return null;
      setState({ phase: e.status === 404 || e.status === 401 ? "hidden" : "error", status: null, briefing: null, updatedAt: null, error: e.message });
      return null;
    }
  }, []);

  useEffect(() => {
    if (!user) return; // 로그인 전에는 부르지 않고 로그인 안내만
    current.current = notice.id;
    setChecks(0);
    setState({ phase: "loading", status: null, briefing: null, updatedAt: null, error: "" });
    load(notice.id);
  }, [notice.id, load, user]);

  // 다른 요청이 만드는 중이면 잠시 뒤 저장된 결과를 다시 본다
  useEffect(() => {
    if (state.status !== "generating" || checks >= POLL_MAX) return undefined;
    const no = notice.id;
    const t = setTimeout(async () => {
      await load(no);
      if (current.current === no) setChecks((c) => c + 1);
    }, POLL_MS);
    return () => clearTimeout(t);
  }, [state.status, checks, notice.id, load]);

  const generate = async () => {
    const no = notice.id;
    setState((s) => ({ ...s, phase: "creating", error: "" }));
    try {
      const r = await createBriefing(no);
      if (current.current !== no) return;
      setChecks(0);
      setState({ phase: "done", status: r.status, briefing: r.briefing, updatedAt: r.updated_at ?? null, error: "" });
    } catch (e) {
      if (current.current !== no) return;
      setState((s) => ({ ...s, phase: "done", error: e.status === 0 ? "서버에 연결하지 못했습니다. 잠시 뒤 다시 시도하세요." : e.message }));
    }
  };

  if (user === null) return <BriefingLogin />;
  if (state.phase === "hidden") return null;

  return (
    <section className="card card-pad briefing" aria-labelledby="brief-title" data-reveal>
      <h2 id="brief-title" className="section-title">
        {company ? "우리 업체 입찰 브리핑" : "공고 입찰 브리핑"} <span className="badge badge-outline brief-ai">AI 요약</span>
      </h2>

      {state.phase === "loading" ? (
        <div className="skeleton" style={{ height: 72, marginTop: 12 }} />
      ) : state.phase === "error" ? (
        <p className="small brief-msg">AI 요약을 불러오지 못했습니다. 아래 판정표와 필요서류 탭은 그대로 볼 수 있습니다.</p>
      ) : state.status === "ready" && state.briefing ? (
        <BriefingBody notice={notice} briefing={state.briefing} updatedAt={state.updatedAt} />
      ) : (
        <Pending status={state.status} creating={state.phase === "creating"} user={user} onGenerate={generate} timedOut={checks >= POLL_MAX} />
      )}

      {state.error && <p className="small brief-error" role="alert">{state.error}</p>}

      {notice.requiredDocsUnderReview && (
        <p className="small brief-msg">
          제출서류는 관리자가 검토 중이라 브리핑의 준비 서류에서 빠집니다. <Link to="?tab=docs">필요서류 탭에서 진행 상황 보기 →</Link>
        </p>
      )}
    </section>
  );
}

/** 요약이 아직 없을 때: 만들기 버튼 / 만드는 중 / 만들 수 없음 */
function Pending({ status, creating, user, onGenerate, timedOut }) {
  if (status === "generating" || creating) {
    return <p className="small brief-msg" aria-live="polite">{timedOut ? "요약을 만드는 데 시간이 걸리고 있습니다. 잠시 뒤 새로고침해 주세요." : "AI가 공고 원문을 읽고 요약하는 중입니다…"}</p>;
  }
  if (status === "unavailable") {
    return <p className="small brief-msg">요약할 공고 원문 근거가 부족해 브리핑을 만들 수 없습니다. 아래 판정표와 필요서류 탭을 확인하세요.</p>;
  }
  return (
    <div className="brief-empty">
      <p className="small">아직 이 공고의 AI 요약이 없습니다. 입찰 전에 확인할 조건과 먼저 볼 서류를 원문 근거와 함께 정리해 드립니다.</p>
      {user ? (
        <button type="button" className="btn btn-sm btn-primary" onClick={onGenerate}>AI 요약 생성</button>
      ) : (
        <Link to="/login" className="btn btn-sm">로그인하고 요약 만들기</Link>
      )}
    </div>
  );
}

/** 확인할 점(근거 펼치기) + 먼저 볼 서류 */
function BriefingBody({ notice, briefing, updatedAt }) {
  const byId = new Map((briefing.sources ?? []).map((s) => [s.id, s]));
  const docs = (briefing.document_ids ?? []).map((id) => byId.get(id)).filter(Boolean);
  return (
    <>
      {briefing.checks?.length > 0 && (
        <div className="brief-block">
          <h3 className="brief-sub">입찰 전 확인할 점</h3>
          <ol className="brief-checks">
            {briefing.checks.map((c, i) => (
              <li key={i}>
                <p>{c.text}</p>
                <Evidence sources={(c.evidence_ids ?? []).map((id) => byId.get(id)).filter(Boolean)} />
              </li>
            ))}
          </ol>
        </div>
      )}

      {docs.length > 0 && (
        <div className="brief-block">
          <h3 className="brief-sub">먼저 볼 서류</h3>
          <ul className="brief-docs">
            {docs.map((d) => (
              <li key={d.id}>
                <span className="brief-doc-name">{d.label}</span>
                {d.requirement_type && <span className={`badge ${d.requirement_type === "REQUIRED" ? "badge-brand" : "badge-outline"}`}>{REQUIREMENT[d.requirement_type] ?? d.requirement_type}</span>}
                {d.condition_note && <span className="xsmall muted">{d.condition_note}</span>}
                <Alternatives notice={notice} doc={d} />
              </li>
            ))}
          </ul>
        </div>
      )}
      {notice.requiredDocs.length > 0 && (
        <Link to="?tab=docs" className="small brief-more">필요서류 전체 {notice.requiredDocs.length}개 보기 →</Link>
      )}

      <p className="xsmall muted brief-foot">
        AI가 공고 원문으로 만든 요약입니다. 틀릴 수 있으니 근거를 펼쳐 원문과 같이 확인하세요.
        {updatedAt && ` · 요약 ${shortDateTime(updatedAt)}`}
      </p>
    </>
  );
}

/** 택1 묶음: 같은 묶음의 다른 서류 이름 (전체 목록은 공고 상세의 필요서류에서) */
function Alternatives({ notice, doc }) {
  if (!doc.alternative_group) return null;
  const others = notice.requiredDocs.filter((r) => r.altGroup === doc.alternative_group && r.name !== doc.label).map((r) => r.name);
  return <span className="xsmall brief-alt">택1{others.length ? ` · 또는 ${others.join(", ")}` : ""}</span>;
}

/** 근거 펼치기: 이름·위치·원문 문장, 첨부가 있으면 원문 받기 */
function Evidence({ sources }) {
  const [open, setOpen] = useState(false);
  const [error, setError] = useState("");
  if (!sources.length) return null;
  return (
    <div className="brief-ev">
      <button type="button" className="brief-ev-toggle xsmall" aria-expanded={open} onClick={() => setOpen((o) => !o)}>
        근거 {sources.length}개 {open ? "접기" : "보기"}
      </button>
      {open && (
        <ul>
          {sources.map((s) => (
            <li key={s.id}>
              <p className="xsmall"><strong>{s.label}</strong>{s.location && <span className="muted"> · {s.location}</span>}</p>
              <blockquote className="xsmall">{s.text}</blockquote>
              {s.attachment_id && (
                <button type="button" className="btn btn-ghost btn-sm" onClick={() => downloadAttachment(s.attachment_id).catch((e) => setError(e.message))}>원문 파일 받기</button>
              )}
            </li>
          ))}
        </ul>
      )}
      {error && <p className="xsmall brief-error">{error}</p>}
    </div>
  );
}

/** 로그인 전: AI 브리핑은 로그인 후 이용 */
function BriefingLogin() {
  const location = useLocation();
  return (
    <section className="card card-pad briefing" aria-labelledby="brief-title" data-reveal>
      <h2 id="brief-title" className="section-title">
        공고 입찰 브리핑 <span className="badge badge-outline brief-ai">AI 요약</span>
      </h2>
      <div className="brief-empty">
        <p className="small">입찰 전에 확인할 조건과 먼저 볼 서류를 AI가 원문 근거와 함께 정리해 드려요. AI 기능은 로그인 후 이용할 수 있어요.</p>
        <Link to="/login" state={{ from: location.pathname + location.search }} className="btn btn-sm btn-primary">로그인 / 회원가입</Link>
      </div>
    </section>
  );
}
