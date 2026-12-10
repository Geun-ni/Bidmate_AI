import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { Link, useSearchParams } from "react-router-dom";
import { downloadAttachment, fetchAdminReview, fetchAdminReviews, fetchEvaluation, publishAdminReview, saveAdminReview } from "../api/client.js";
import { EmptyState, NoticeBox } from "../components/ui.jsx";
import { fullDateTime, shortDateTime } from "../lib/format.js";
import { useAppState } from "../state/AppState.jsx";
import "./AdminReview.css";

/**
 * 관리자 검토 (/admin/reviews) — 관리자만 (#83 4번).
 * 규칙으로 못 만든 제출서류(documents)·배점(rules)을 관리자가 확인해 임시 저장하고, 서버 반영하면 사용자 화면에 나간다.
 * API: GET /api/admin/reviews?kind= · GET/PUT /api/admin/reviews/<kind>/<공고번호> · POST …/publish
 */
const KINDS = [
  { id: "documents", label: "제출서류" },
  { id: "rules", label: "배점" },
];
const STATUS = {
  TODO: { label: "검토 전", cls: "badge-warn" },
  DRAFT: { label: "임시 저장", cls: "badge-outline" },
  PUBLISHED: { label: "반영됨", cls: "badge-ok" },
};

/* AI 초안 실행 상태 (#141, 백엔드 #140 의 llm 칸). 위 검토 상태(공개 여부)와 따로 본다.
   생성 완료 = 검토할 초안이 준비됐다는 뜻이고, 사용자 화면 공개는 '반영됨'과 반영 수로 본다 */
const LLM = {
  QUEUED: { label: "AI 초안 대기", cls: "badge-outline" },
  RUNNING: { label: "AI 생성 중", cls: "badge-brand" },
  DONE: { label: "AI 초안 완료", cls: "badge-ok" },
  FAILED: { label: "AI 초안 실패", cls: "badge-danger" },
};
// 실패 종류 (ai_status). 모르는 값은 그대로 보여 준다
const AI_STATUS = {
  source_unavailable: "원문 없음",
  error: "AI 호출 오류",
  waiting: "오늘 호출 한도",
  empty: "결과 0개",
  save_failed: "저장 검사 실패",
};
const llmWhy = (llm) => (llm?.state === "FAILED" ? [AI_STATUS[llm.ai_status] ?? llm.ai_status, llm.reason].filter(Boolean).join(" · ") : "");
const llmPending = (llm) => llm?.state === "QUEUED" || llm?.state === "RUNNING";
const POLL_MS = 15000; // 대기·생성 중이면 이 간격으로 다시 조회

function LlmBadge({ llm }) {
  if (!llm) return null;
  const s = LLM[llm.state] ?? { label: llm.state, cls: "badge-outline" };
  return <span className={`badge ${s.cls}`}>{s.label}</span>;
}

/** 상세: AI 초안 상태와 사유·검사 결과 */
function LlmPanel({ llm }) {
  if (!llm) return <p className="xsmall muted">이 공고는 AI 초안을 만든 기록이 없습니다.</p>;
  const s = LLM[llm.state] ?? { label: llm.state };
  const failed = llm.state === "FAILED";
  const notes = [...(llm.validation_errors ?? []), ...(llm.issues ?? [])].map((x) => (typeof x === "string" ? x : x.message ?? x.reason ?? JSON.stringify(x)));
  return (
    <NoticeBox tone={failed ? "danger" : llmPending(llm) ? "info" : "ok"} icon={failed ? "!" : "i"}>
      <strong>{s.label}</strong>
      {failed && <> — {llmWhy(llm) || "사유를 받지 못했습니다"}</>}
      {llmPending(llm) && " — 끝나면 자동으로 바뀝니다."}
      {llm.state === "DONE" && " — 검토할 초안이 준비됐습니다. 서버에 반영하기 전까지 사용자 화면은 그대로입니다."}
      {llm.updated_at && <span className="xsmall muted"> ({fullDateTime(llm.updated_at)})</span>}
      {notes.length > 0 && (
        <details className="arv-llm-notes">
          <summary className="xsmall">AI 검사 결과 {notes.length}건</summary>
          <ul className="xsmall">{notes.map((t, i) => <li key={i}>{t}</li>)}</ul>
        </details>
      )}
    </NoticeBox>
  );
}
const STAGES = { BASIC: "입찰참가신청·기본", ELIGIBILITY: "참가자격 증명", QUALIFICATION: "적격심사", SUPERVISOR: "감독부서 제출" };
const REQUIREMENTS = { REQUIRED: "필수", CONDITIONAL: "해당 시", OPTIONAL: "선택" };
const SUBMIT_TO = { CONTRACT_DEPT: "계약부서", SUPERVISOR_DEPT: "감독부서" };
const CATEGORIES = {
  PRICE: "입찰가격",
  PERFORMANCE: "수행능력",
  MANAGEMENT: "경영상태",
  OFFICE: "사업소 숙지도",
  BONUS: "가점",
  PENALTY: "감점",
  PASS_SCORE: "낙찰자 결정 기준 점수",
};
const RULE_TYPES = { GROUP: "묶음", FORMULA: "산식", TABLE: "표", FIXED: "고정 점수", THRESHOLD: "기준 충족" };

function Choice({ value, options, onChange, label }) {
  return (
    <select className="input input-sm" value={value ?? ""} onChange={(e) => onChange(e.target.value)} aria-label={label}>
      {Object.entries(options).map(([v, l]) => <option key={v} value={v}>{l}</option>)}
    </select>
  );
}

export default function AdminReview() {
  const { user } = useAppState();
  const [params, setParams] = useSearchParams();
  const kind = KINDS.some((k) => k.id === params.get("kind")) ? params.get("kind") : "documents";
  const no = params.get("no");

  if (user === undefined) return <p className="muted">불러오는 중…</p>;
  if (!user || !user.is_admin) {
    return (
      <EmptyState
        title="관리자만 볼 수 있는 화면입니다"
        action={user ? <Link to="/" className="btn">추천 공고로</Link> : <Link to="/login" className="btn btn-primary">로그인</Link>}
      >
        {user ? "관리자 계정으로 로그인하면 제출서류·배점을 검토할 수 있습니다." : "관리자 계정으로 로그인해 주세요."}
      </EmptyState>
    );
  }

  return (
    <div className="arv">
      <div>
        <h1 className="page-title">관리자 검토</h1>
        <p className="page-sub">규칙으로 자동으로 만들지 못한 제출서류·배점입니다. 원본 파일을 보고 고친 뒤 저장하고, 서버 반영하면 사용자 화면에 바로 나갑니다.</p>
      </div>
      <div className="seg-light" role="group" aria-label="검토 종류">
        {KINDS.map((k) => (
          <button key={k.id} type="button" aria-pressed={kind === k.id} onClick={() => setParams({ kind: k.id })}>{k.label}</button>
        ))}
      </div>
      {no ? (
        <ReviewDetail key={`${kind}-${no}`} kind={kind} no={no} onBack={() => setParams({ kind })} />
      ) : (
        <ReviewList kind={kind} onOpen={(n) => setParams({ kind, no: n })} />
      )}
    </div>
  );
}

function ReviewList({ kind, onOpen }) {
  const [data, setData] = useState({ loading: true, error: "", reviews: [] });
  const [tick, setTick] = useState(0);
  useEffect(() => {
    let alive = true;
    if (tick === 0) setData((d) => ({ ...d, loading: true, error: "" }));
    fetchAdminReviews(kind)
      .then((r) => alive && setData({ loading: false, error: "", reviews: r.reviews }))
      .catch((e) => alive && setData((d) => (tick === 0 ? { loading: false, error: e.message, reviews: [] } : d))); // 다시 조회가 실패하면 보던 목록 유지
    return () => {
      alive = false;
    };
  }, [kind, tick]);
  useEffect(() => setTick(0), [kind]);
  // AI 초안 대기·생성 중인 공고가 있으면 주기적으로 다시 조회해 완료·실패로 바뀌는 것을 보여 준다
  const pending = data.reviews.some((r) => llmPending(r.llm));
  useEffect(() => {
    if (!pending) return undefined;
    const t = setTimeout(() => setTick((n) => n + 1), POLL_MS);
    return () => clearTimeout(t);
  }, [pending, data.reviews]);

  if (data.error) return <NoticeBox tone="danger" icon="!">{data.error}</NoticeBox>;
  if (data.loading) return <div className="card card-pad"><div className="skeleton" style={{ height: 120 }} /></div>;
  if (!data.reviews.length) return <div className="card"><EmptyState title="검토할 공고가 없습니다">규칙으로 만들지 못했거나 AI 초안 대상이 된 공고가 생기면 여기에 나옵니다.</EmptyState></div>;

  const count = (s) => data.reviews.filter((r) => r.status === s).length;
  const llmCount = (s) => data.reviews.filter((r) => r.llm?.state === s).length;
  return (
    <section className="card arv-list" aria-label="검토 대상 공고">
      <p className="small arv-count">
        모두 <strong className="num">{data.reviews.length}</strong>건 · 검토 전 <span className="num">{count("TODO")}</span> · 임시 저장 <span className="num">{count("DRAFT")}</span> · 반영됨 <span className="num">{count("PUBLISHED")}</span>
        {data.reviews.some((r) => r.llm) && (
          <span className="arv-count-llm">
            AI 초안: 대기 <span className="num">{llmCount("QUEUED")}</span> · 생성 중 <span className="num">{llmCount("RUNNING")}</span> · 완료 <span className="num">{llmCount("DONE")}</span> · 실패 <span className="num">{llmCount("FAILED")}</span>
          </span>
        )}
      </p>
      <ul>
        {data.reviews.map((r) => (
          <li key={r.notice_no}>
            <button type="button" className="arv-row" onClick={() => onOpen(r.notice_no)}>
              <span className="arv-badges">
                <span className={`badge ${STATUS[r.status]?.cls ?? "badge-outline"}`}>{STATUS[r.status]?.label ?? r.status}</span>
                <LlmBadge llm={r.llm} />
              </span>
              <span className="arv-title">
                <strong>{r.title}</strong>
                <span className="xsmall muted num">{r.notice_no} · 참가신청 마감 {r.attend_req_close_at ? shortDateTime(r.attend_req_close_at) : "-"}</span>
              </span>
              <span className="xsmall muted arv-meta">
                초안 <span className="num">{r.draft_count}</span> · 반영 <span className="num">{r.live_count}</span>
                {r.updated_at && <><br />수정 {shortDateTime(r.updated_at)}</>}
                {r.llm?.state === "FAILED" && <><br /><span className="arv-llm-why">AI 실패: {llmWhy(r.llm) || "사유 없음"}</span></>}
              </span>
            </button>
          </li>
        ))}
      </ul>
    </section>
  );
}

function ReviewDetail({ kind, no, onBack }) {
  const [rv, setRv] = useState(null);
  const [items, setItems] = useState([]);
  const [dirty, setDirty] = useState(false);
  const [state, setState] = useState({ busy: "", error: "", done: "" });

  const load = useCallback(() => {
    setState({ busy: "", error: "", done: "" });
    fetchAdminReview(kind, no)
      .then((r) => {
        setRv(r);
        setItems(r.draft ?? []);
        setDirty(false);
      })
      .catch((e) => setState({ busy: "", error: e.message, done: "" }));
  }, [kind, no]);
  useEffect(() => load(), [load]);
  // AI 초안 대기·생성 중이면 상태만 다시 받아 바꾼다 (편집 중인 초안은 건드리지 않는다)
  const pendingLlm = llmPending(rv?.llm);
  useEffect(() => {
    if (!pendingLlm) return undefined;
    const t = setInterval(() => {
      fetchAdminReview(kind, no).then((r) => setRv((cur) => (cur ? { ...cur, llm: r.llm } : cur))).catch(() => {});
    }, POLL_MS);
    return () => clearInterval(t);
  }, [pendingLlm, kind, no]);

  const edit = (next) => {
    setItems(next);
    setDirty(true);
    setState((s) => ({ ...s, done: "" }));
  };
  const save = async () => {
    // 기준점수가 빈 행은 서버 점수 계산을 멈추게 하므로 저장하지 않는다 (#129)
    const noPass = kind === "rules" ? items.findIndex((it) => it.category === "PASS_SCORE" && it.parameters?.pass_score == null) : -1;
    if (noPass >= 0) {
      setState({ busy: "", error: `${noPass + 1}행 '${items[noPass].item_name || "기준점수"}'의 기준점수를 입력하세요. 비어 있으면 사용자 점수 계산이 멈춥니다.`, done: "" });
      return;
    }
    setState({ busy: "save", error: "", done: "" });
    try {
      const r = await saveAdminReview(kind, no, items);
      setRv(r);
      setItems(r.draft ?? []);
      setDirty(false);
      setState({ busy: "", error: "", done: "임시 저장했습니다. 아직 사용자 화면에는 나가지 않습니다." });
    } catch (e) {
      setState({ busy: "", error: e.message, done: "" });
    }
  };
  const publish = async () => {
    if (!window.confirm("이 내용을 서버에 반영할까요? 사용자 화면에 바로 나갑니다.")) return;
    setState({ busy: "publish", error: "", done: "" });
    try {
      const r = await publishAdminReview(kind, no);
      setRv(r);
      setItems(r.draft ?? []);
      setState({ busy: "", error: "", done: "서버에 반영했습니다. 사용자 화면에 바로 나갑니다." });
    } catch (e) {
      setState({ busy: "", error: e.message, done: "" });
    }
  };

  if (!rv) {
    return state.error ? (
      <>
        <NoticeBox tone="danger" icon="!">{state.error}</NoticeBox>
        <div><button type="button" className="btn btn-sm" onClick={onBack}>← 목록으로</button></div>
      </>
    ) : (
      <div className="card card-pad"><div className="skeleton" style={{ height: 200 }} /></div>
    );
  }

  const st = STATUS[rv.status] ?? STATUS.TODO;
  return (
    <div className="arv-detail">
      <div className="arv-detail-head">
        <button type="button" className="btn btn-sm" onClick={onBack}>← 목록으로</button>
        <div className="arv-detail-title">
          <span className="arv-badges arv-badges-row">
            <span className={`badge ${st.cls}`}>{st.label}</span>
            <LlmBadge llm={rv.llm} />
          </span>
          <h2>{rv.title}</h2>
          <p className="xsmall muted num">
            {rv.notice_no} · 참가신청 마감 {rv.attend_req_close_at ? shortDateTime(rv.attend_req_close_at) : "-"}
            {rv.draft_source && ` · 초안 출처 ${rv.draft_source === "LLM" ? "LLM 초안" : "관리자 저장"}`}
            {rv.updated_at && ` · 저장 ${fullDateTime(rv.updated_at)}`}
            {rv.published_at && ` · 반영 ${fullDateTime(rv.published_at)}`}
          </p>
        </div>
        <Link to={`/notices/${rv.notice_no}`} className="btn btn-sm" target="_blank" rel="noreferrer">공고 상세 ↗</Link>
      </div>

      <LlmPanel llm={rv.llm} />

      {rv.status === "DRAFT" && rv.published_at && (
        <NoticeBox tone="warn" icon="!">반영한 뒤 다시 고쳐 저장한 상태입니다. 다시 반영할 때까지 사용자 화면에는 이전에 반영한 내용이 보입니다.</NoticeBox>
      )}

      <div className="arv-cols">
        <aside className="card card-pad arv-files" aria-labelledby="arv-files-title">
          <h3 id="arv-files-title" className="card-title">원본 파일</h3>
          {rv.attachments?.length ? (
            <ul>
              {rv.attachments.map((a) => (
                <li key={a.id}>
                  <button type="button" className="arv-file" onClick={() => downloadAttachment(a.id, a.filename).catch((e) => setState((s) => ({ ...s, error: e.message })))}>
                    <span className="xsmall muted">{a.doc_kind} · #{a.id}</span>
                    <span>{a.filename}</span>
                  </button>
                </li>
              ))}
            </ul>
          ) : (
            <p className="small muted">받아 둔 첨부파일이 없습니다.</p>
          )}
          <p className="xsmall muted">지금 사용자에게 보이는 {kind === "documents" ? "서류" : "배점 행"}: <span className="num">{rv.live?.length ?? 0}</span>개</p>
        </aside>

        <section className="card card-pad arv-editor" aria-label="편집">
          {kind === "documents" ? <DocEditor items={items} onChange={edit} noticeNo={rv.notice_no} title={rv.title} /> : <RuleEditor items={items} onChange={edit} />}
        </section>
      </div>

      {state.error && <NoticeBox tone="danger" icon="!">{state.error}</NoticeBox>}
      {state.done && <NoticeBox tone="info">{state.done}</NoticeBox>}

      <div className="form-actions arv-actions">
        {dirty && <span className="small muted">저장하지 않은 변경이 있습니다.</span>}
        <span className="spacer" />
        <button type="button" className="btn" onClick={load} disabled={Boolean(state.busy)}>되돌리기</button>
        <button type="button" className="btn" onClick={save} disabled={Boolean(state.busy) || !dirty}>{state.busy === "save" ? "저장 중…" : "저장"}</button>
        <button
          type="button"
          className="btn btn-primary"
          onClick={publish}
          disabled={Boolean(state.busy) || dirty || rv.status === "TODO"}
          title={dirty ? "먼저 저장하세요" : rv.status === "TODO" ? "저장한 초안이 없습니다" : undefined}
        >
          {state.busy === "publish" ? "반영 중…" : "서버 반영"}
        </button>
      </div>
    </div>
  );
}

/** 화면용 서류(notice.requiredDocs) → 관리자 검토 저장 형식 */
const toDraftDoc = (d) => ({
  stage: d.stage,
  submit_to: d.submitTo ?? "CONTRACT_DEPT",
  name: d.name,
  requirement_type: d.requirement ?? "REQUIRED",
  alternative_group: d.altGroup ?? null,
  condition_note: d.condition ?? null,
  validity_note: d.validity ?? null,
});

/** 제목에서 낱말 (비슷한 공고 찾기용) */
const words = (t) => new Set((t ?? "").split(/[\s()[\]·,/-]+/).filter((w) => w.length >= 2));

/**
 * 이미 받아 둔 공고들의 서류로 만든 사전.
 * names: 서류 이름 → 가장 많이 쓰인 단계·필수 여부·제출처 (이름을 고르면 자동으로 채운다)
 * sources: 서류 목록이 있는 공고 (비슷한 공고에서 불러오기)
 */
function useDocDictionary(currentNo) {
  const { notices } = useAppState();
  return useMemo(() => {
    const tally = new Map();
    const sources = [];
    for (const n of notices) {
      if (!n.requiredDocs?.length || n.id === currentNo) continue;
      sources.push(n);
      for (const d of n.requiredDocs) {
        const t = tally.get(d.name) ?? { count: 0, votes: {} };
        t.count++;
        const key = `${d.stage}|${d.requirement}|${d.submitTo ?? "CONTRACT_DEPT"}`;
        t.votes[key] = (t.votes[key] ?? 0) + 1;
        tally.set(d.name, t);
      }
    }
    const names = new Map(
      [...tally].sort((a, b) => b[1].count - a[1].count).map(([name, t]) => {
        const [stage, requirement, submitTo] = Object.entries(t.votes).sort((a, b) => b[1] - a[1])[0][0].split("|");
        return [name, { stage, requirement_type: requirement, submit_to: submitTo, count: t.count }];
      }),
    );
    return { names, sources };
  }, [notices, currentNo]);
}

/** 제출서류 편집: 단계별 칸, 서류 이름 골라 넣기(자동 채움), 비슷한 공고에서 불러오기. 원문 근거 칸은 그대로 보낸다 */
function DocEditor({ items, onChange, noticeNo, title }) {
  const { names, sources } = useDocDictionary(noticeNo);
  const [importOpen, setImportOpen] = useState(false);
  const set = (i, patch) => onChange(items.map((it, j) => (j === i ? { ...it, ...patch } : it)));
  // 같은 단계 안에서 위·아래 서류와 자리를 바꾼다
  const move = (i, d) => {
    const same = items.map((it, j) => [j, it]).filter(([, it]) => it.stage === items[i].stage).map(([j]) => j);
    const k = same[same.indexOf(i) + d];
    if (k === undefined) return;
    const next = [...items];
    [next[i], next[k]] = [next[k], next[i]];
    onChange(next);
  };
  const add = (stage, name) => {
    const known = names.get(name.trim());
    onChange([...items, { stage, submit_to: known?.submit_to ?? "CONTRACT_DEPT", name: name.trim(), requirement_type: known?.requirement_type ?? "REQUIRED" }]);
  };
  const load = (n) => {
    const docs = n.requiredDocs.map(toDraftDoc);
    if (items.length && !window.confirm(`지금 목록(${items.length}개)을 '${n.title}'의 서류 ${docs.length}개로 바꿀까요?`)) return;
    onChange(docs);
    setImportOpen(false);
  };
  const stageIds = Object.keys(STAGES);
  return (
    <>
      <div className="arv-editor-head">
        <h3 className="card-title">제출서류 <span className="muted small num">{items.length}개</span></h3>
        <button type="button" className={`btn btn-sm${importOpen ? " btn-primary" : ""}`} onClick={() => setImportOpen((o) => !o)}>비슷한 공고에서 불러오기</button>
      </div>
      {importOpen && <ImportPanel sources={sources} title={title} onPick={load} onClose={() => setImportOpen(false)} />}
      <datalist id="arv-doc-names">
        {[...names.keys()].map((n) => <option key={n} value={n} />)}
      </datalist>
      {stageIds.map((stage) => {
        const rows = items.map((it, i) => [i, it]).filter(([, it]) => it.stage === stage);
        return (
          <section key={stage} className="arv-stage" aria-label={STAGES[stage]}>
            <h4 className="arv-stage-title">{STAGES[stage]} <span className="muted xsmall num">{rows.length}개</span></h4>
            <ol className="arv-items">
              {rows.map(([i, it], k) => (
                <DocRow
                  key={i}
                  it={it}
                  first={k === 0}
                  last={k === rows.length - 1}
                  onSet={(patch) => set(i, patch)}
                  onPick={(name) => {
                    const known = names.get(name);
                    // 목록의 다른 서류로 바뀌면 이전 서류의 원문 근거·택1 묶음을 지운다 (#97). 오타만 고친 경우는 그대로
                    set(i, known
                      ? { name, requirement_type: known.requirement_type, submit_to: known.submit_to, source_quote: null, source_location: null, source_attachment_id: null, alternative_group: null }
                      : { name });
                  }}
                  onMove={(d) => move(i, d)}
                  onRemove={() => onChange(items.filter((_, j) => j !== i))}
                />
              ))}
            </ol>
            <AddDoc stage={stage} names={names} onAdd={(name) => add(stage, name)} />
          </section>
        );
      })}
    </>
  );
}

/** 서류 한 줄: 이름(사전에서 고르면 필수 여부·제출처 자동), 필수 여부, 제출처, 단계 옮기기, 조건·유효기간·택1(필요할 때만 펼침) */
function DocRow({ it, first, last, onSet, onPick, onMove, onRemove }) {
  const hasMore = Boolean(it.condition_note || it.validity_note || it.alternative_group);
  const [more, setMore] = useState(hasMore);
  // 이름 칸에 들어갈 때의 이름. 나올 때 이름이 실제로 바뀐 경우에만 필수 여부·제출처를 자동으로 채운다
  // (이름은 그대로인데 칸만 눌렀다 나오면, 직접 고친 드롭다운 값을 덮어쓰지 않게)
  const nameAtFocus = useRef(it.name ?? "");
  return (
    <li className="arv-item">
      <div className="arv-item-main">
        <input
          className="input input-sm arv-name"
          list="arv-doc-names"
          value={it.name ?? ""}
          placeholder="서류 이름"
          aria-label="서류 이름"
          onFocus={(e) => { nameAtFocus.current = e.target.value.trim(); }}
          onChange={(e) => onSet({ name: e.target.value })}
          onBlur={(e) => {
            const name = e.target.value.trim();
            if (name !== nameAtFocus.current) onPick(name);
          }}
        />
        <Choice label="필수 여부" value={it.requirement_type} options={REQUIREMENTS} onChange={(v) => onSet({ requirement_type: v })} />
        <Choice label="제출처" value={it.submit_to ?? "CONTRACT_DEPT"} options={SUBMIT_TO} onChange={(v) => onSet({ submit_to: v })} />
        <Choice label="단계 옮기기" value={it.stage} options={STAGES} onChange={(v) => onSet({ stage: v })} />
        <span className="arv-tools">
          <button type="button" className={`btn btn-ghost btn-sm${more ? " on" : ""}`} onClick={() => setMore((m) => !m)} aria-expanded={more}>조건</button>
          <button type="button" className="btn btn-ghost btn-sm" disabled={first} onClick={() => onMove(-1)} aria-label="위로">↑</button>
          <button type="button" className="btn btn-ghost btn-sm" disabled={last} onClick={() => onMove(1)} aria-label="아래로">↓</button>
          <button type="button" className="btn btn-ghost btn-sm" onClick={onRemove} aria-label={`${it.name || "서류"} 삭제`}>삭제</button>
        </span>
      </div>
      {more && (
        <div className="arv-item-sub">
          <input className="input input-sm" value={it.condition_note ?? ""} placeholder="조건 (해당 시 서류)" onChange={(e) => onSet({ condition_note: e.target.value })} aria-label="조건" />
          <input className="input input-sm" value={it.validity_note ?? ""} placeholder="유효기간" onChange={(e) => onSet({ validity_note: e.target.value })} aria-label="유효기간" />
          <input className="input input-sm" value={it.alternative_group ?? ""} placeholder="택1 묶음 이름 (같은 이름끼리 하나만 내면 됨)" onChange={(e) => onSet({ alternative_group: e.target.value })} aria-label="택1 묶음" />
        </div>
      )}
      {it.source_quote && <p className="xsmall muted arv-quote">원문: {it.source_quote}</p>}
    </li>
  );
}

/** 단계 칸 맨 아래 추가 줄: 이름을 입력하거나 목록에서 고르고 Enter */
function AddDoc({ stage, names, onAdd }) {
  const [name, setName] = useState("");
  const known = names.get(name.trim());
  const submit = () => {
    if (!name.trim()) return;
    onAdd(name);
    setName("");
  };
  return (
    <div className="arv-add">
      <input
        className="input input-sm arv-name"
        list="arv-doc-names"
        value={name}
        placeholder="+ 서류 이름 입력 또는 목록에서 고르기"
        aria-label={`${STAGES[stage]}에 서류 추가`}
        onChange={(e) => setName(e.target.value)}
        onKeyDown={(e) => {
          if (e.key === "Enter") {
            e.preventDefault();
            submit();
          }
        }}
      />
      <button type="button" className="btn btn-sm" onClick={submit} disabled={!name.trim()}>추가</button>
      {known && <span className="xsmall muted">다른 공고 {known.count}곳에서 {REQUIREMENTS[known.requirement_type]}</span>}
    </div>
  );
}

/** 비슷한 공고 고르기: 공고명 낱말이 많이 겹치는 순. 검색어로 좁힐 수 있다 */
function ImportPanel({ sources, title, onPick, onClose }) {
  const [q, setQ] = useState("");
  const mine = words(title);
  const list = useMemo(() => {
    const key = q.trim();
    return sources
      .filter((n) => !key || n.title.includes(key) || n.id.includes(key))
      .map((n) => ({ n, score: [...words(n.title)].filter((w) => mine.has(w)).length }))
      .sort((a, b) => b.score - a.score || b.n.requiredDocs.length - a.n.requiredDocs.length)
      .slice(0, 8);
  }, [sources, q, title]); // eslint-disable-line react-hooks/exhaustive-deps
  return (
    <div className="arv-import">
      <div className="arv-import-head">
        <input className="input input-sm" value={q} onChange={(e) => setQ(e.target.value)} placeholder="공고명·공고번호로 찾기 (비우면 비슷한 공고 순)" aria-label="불러올 공고 찾기" />
        <button type="button" className="btn btn-ghost btn-sm" onClick={onClose}>닫기</button>
      </div>
      {list.length ? (
        <ul>
          {list.map(({ n }) => (
            <li key={n.id}>
              <span className="arv-import-title">
                <strong>{n.title}</strong>
                <span className="xsmall muted num">{n.id} · {n.type === "SERVICE" ? "용역" : "공사"} · 서류 {n.requiredDocs.length}개{n.requiredDocsBand ? ` · ${n.requiredDocsBand}` : ""}</span>
              </span>
              <button type="button" className="btn btn-sm" onClick={() => onPick(n)}>불러오기</button>
            </li>
          ))}
        </ul>
      ) : (
        <p className="small muted">서류 목록이 있는 공고가 없습니다.</p>
      )}
    </div>
  );
}

/** 배점 편집: 항목 이름·배점만 고치고 나머지(산식·parameters 등)는 그대로 보낸다. 상위(GROUP) 아래는 들여 보여 준다 */
/* ───────── 배점 편집 ─────────
   점수 계산은 산식 글자(formula)가 아니라 설정값(parameters)으로 한다 (backend/scoring.py).
   그래서 종류별로 설정값을 숫자 칸으로 고치게 하고, 산식 글자는 원문 표기로만 보여 준다.
   불러온 값은 손대지 않는다: 고친 칸만 바꾸고 화면에 없는 칸(구간의 이상·미만, 단위, 조건 문구 등)은 그대로 저장한다 */

const fmt = (n) => (n == null ? "-" : String(Math.round(n * 10000) / 10000));
const isScored = (r) => r.max_score != null && r.max_score > 0 && !["BONUS", "PENALTY", "PASS_SCORE"].includes(r.category);

/** 숫자 칸: 입력 중인 글자("91.", "-")는 그대로 두고, 숫자로 읽힐 때만 값으로 넘긴다. 비우면 null */
function NumInput({ value, onChange, label, placeholder, className = "" }) {
  const [text, setText] = useState(value == null ? "" : String(value));
  useEffect(() => {
    setText((t) => {
      const s = t.trim();
      if (s === "" ? value == null : Number(s) === value) return t; // 같은 값이면 입력 중인 글자 유지
      return value == null ? "" : String(value);
    });
  }, [value]);
  return (
    <input
      className={`input input-sm num ${className}`}
      inputMode="decimal"
      value={text}
      placeholder={placeholder}
      aria-label={label}
      onChange={(e) => {
        const t = e.target.value;
        setText(t);
        const v = t.trim();
        if (v === "") onChange(null);
        else if (!Number.isNaN(Number(v))) onChange(Number(v));
      }}
    />
  );
}

/** 묶음 배점 확인: 하위 배점 합(또는 '하나만 평가'면 각 배점)이 묶음 배점과 맞는지. 확인할 게 없으면 null */
function groupCheck(items, i) {
  const it = items[i];
  if (it.rule_type !== "GROUP" || it.max_score == null || !isScored(it)) return null;
  const kids = items.filter((k) => k.parent_position === i + 1 && isScored(k));
  if (!kids.length) return null;
  const p = it.parameters ?? {};
  if (p.choose_one) {
    const bad = kids.filter((k) => k.max_score !== it.max_score);
    return { ok: !bad.length, text: `하나만 평가 · ${kids.map((k) => fmt(k.max_score)).join(" / ")}` };
  }
  let sum = kids.reduce((a, k) => a + k.max_score, 0);
  const sc = p.scale;
  if (sc?.numerator && sc?.denominator) sum = (sum * sc.numerator) / sc.denominator;
  return {
    ok: Math.abs(sum - it.max_score) < 1e-6,
    text: `${kids.map((k) => fmt(k.max_score)).join("+")}${sc ? ` ×${sc.numerator}/${sc.denominator}` : ""} = ${fmt(sum)}`,
  };
}

/** 표에 한 줄로 보여 줄 설정 요약 */
function paramSummary(it) {
  const p = it.parameters ?? {};
  if (it.rule_type === "THRESHOLD" && p.pass_score != null) return `기준점수 ${fmt(p.pass_score)}점`;
  if (it.input_key === "bid_price" && p.vars) {
    return [`계수 ${fmt(p.vars.계수)}`, `기준율 ${fmt(p.vars.기준율)}%`, p.cap && `${fmt(p.cap.ratio)}% 이상 ${fmt(p.cap.score)}점`, p.min_score != null && `최저 ${fmt(p.min_score)}점`].filter(Boolean).join(" · ");
  }
  if (p.choose_one) return "하나만 평가";
  if (Array.isArray(p.rows)) return `구간·등급 ${p.rows.length}개`;
  if (it.input_key === "performance_amount" && p.cap != null) return `상한 ${fmt(p.cap)}점`;
  if (it.rule_type === "FIXED" && p.score != null) return `${fmt(p.score)}점`;
  return "";
}

/** 이 행이 사용자 점수 계산 탭에서 계산되는지 (backend/scoring.py 기준). 안 되면 이유, 되면 "" */
function calcIssue(it) {
  const p = it.parameters ?? {};
  if (it.category === "PASS_SCORE") return p.pass_score == null ? "기준점수가 비어 있음 (저장할 수 없음)" : "";
  if (it.category === "PRICE") return p.vars?.계수 == null || p.vars?.기준율 == null || !it.formula ? "입찰가격 설정값이 없어 계산되지 않음" : "";
  if (it.rule_type === "GROUP" || it.rule_type === "FIXED") return "";
  if (it.rule_type === "FORMULA" && "per_unit" in p) return "";
  if ((it.rule_type === "FORMULA" || it.rule_type === "TABLE") && !it.input_key) return "입력 방식이 없어 점수 계산 탭에서 계산되지 않음";
  return "";
}

/** 공개 배점(트리) → 관리자 초안 행(평평한 목록, parent_position 은 1부터). 다른 공고의 첨부 ID 는 이 공고에 쓸 수 없어 비운다 */
function toDraftRows(rules) {
  const rows = [];
  const walk = (nodes, parent) => nodes.forEach((n) => {
    rows.push({
      parent_position: parent, category: n.category, item_name: n.name, rule_type: n.rule_type, max_score: n.max_score,
      formula: n.formula ?? null, parameters: n.parameters ?? null, input_key: n.input_key ?? null,
      rounding_digits: n.rounding?.digits ?? null, rounding_mode: n.rounding?.mode ?? null,
      attachment_id: null, source_location: null, source_quote: null,
    });
    walk(n.children ?? [], rows.length);
  });
  walk(rules, null);
  return rows;
}

/** 다른 공고의 배점 가져오기 (#129). 원본 공고는 읽기만 하고, 가져온 배점은 이 공고 초안에만 들어간다 (저장 전까지 서버에 안 나감) */
function RulesImport({ hasItems, onApply, onClose }) {
  const [no, setNo] = useState("");
  const [st, setSt] = useState({ loading: false, error: "", found: null });
  const find = async () => {
    const q = no.trim().toUpperCase();
    if (!q) return;
    setSt({ loading: true, error: "", found: null });
    try {
      const ev = await fetchEvaluation(q);
      if (!ev.rules?.length) {
        setSt({ loading: false, error: ev.pq ? "PQ 공고라 배점이 없습니다." : "이 공고에는 가져올 배점이 없습니다.", found: null });
        return;
      }
      const rows = toDraftRows(ev.rules);
      const files = [...new Set(rows.length ? ev.rules.map((r) => r.source_file).filter(Boolean) : [])];
      setSt({ loading: false, error: "", found: { no: q, rows, files } });
    } catch (e) {
      setSt({ loading: false, error: e.status === 404 ? "공고를 찾지 못했습니다." : e.message, found: null });
    }
  };
  const f = st.found;
  return (
    <div className="arr-import card card-pad">
      <p className="small"><strong>다른 공고에서 배점 가져오기</strong> — 같은 적격심사기준을 쓰는 공고의 배점·산식·설정값을 그대로 가져옵니다. 원본 공고는 바뀌지 않습니다.</p>
      <div className="arr-import-row">
        <input className="input input-sm" value={no} placeholder="공고번호 (예: E012608284)" aria-label="가져올 공고번호" onChange={(e) => setNo(e.target.value)} onKeyDown={(e) => e.key === "Enter" && (e.preventDefault(), find())} />
        <button type="button" className="btn btn-sm" onClick={find} disabled={st.loading || !no.trim()}>{st.loading ? "찾는 중…" : "찾기"}</button>
        <button type="button" className="btn btn-ghost btn-sm" onClick={onClose}>닫기</button>
      </div>
      {st.error && <p className="small arr-import-error">{st.error}</p>}
      {f && (
        <div className="arr-import-found">
          <p className="small">
            <span className="num">{f.no}</span> · 배점 <span className="num">{f.rows.length}</span>행
            {f.files.length > 0 && <span className="xsmall muted"> · 기준서: {f.files.join(", ")}</span>}
          </p>
          <p className="xsmall muted">가져온 뒤 이 공고의 원본 기준서와 다른 부분(사정액·기준율 등)을 고치고 저장하세요. 근거 위치·원문 인용은 이 공고 것이 아니라 비웁니다.</p>
          <button
            type="button"
            className="btn btn-primary btn-sm"
            onClick={() => {
              if (hasItems && !window.confirm(`지금 편집 중인 배점을 ${f.no}의 배점 ${f.rows.length}행으로 바꿀까요? 저장하기 전까지 서버에는 반영되지 않습니다.`)) return;
              onApply(f.rows);
            }}
          >
            이 배점으로 채우기
          </button>
        </div>
      )}
    </div>
  );
}

/** 입찰가격 미리 계산 (backend/scoring.py _price 와 같은 식, 투찰률 기준) */
function pricePreview(it) {
  const p = it.parameters ?? {};
  const v = p.vars ?? {};
  if (it.max_score == null || v.계수 == null || v.기준율 == null) return null;
  const ratios = [...new Set([v.기준율 - 4, v.기준율 - 2, v.기준율, v.기준율 + 1, p.cap?.ratio, 100].filter((r) => r != null && r > 0))].sort((a, b) => a - b);
  return ratios.map((r) => {
    let score = it.max_score - v.계수 * Math.abs(v.기준율 / 100 - r / 100) * 100;
    let note = "";
    if (p.cap?.ratio != null && p.cap.score != null && r >= p.cap.ratio - 1e-9) [score, note] = [p.cap.score, "상한"];
    if (p.min_score != null && score < p.min_score) [score, note] = [p.min_score, "최저"];
    return { r, score: Math.round(score * 10000) / 10000, note };
  });
}

/** 종류별 설정값 칸. 지원하지 않는 모양은 보기만 */
function ParamFields({ it, setParams }) {
  const p = it.parameters ?? {};
  const field = (label, value, onSet, unit = "") => (
    <label className="arr-field">
      <span className="xsmall muted">{label}</span>
      <span className="arr-field-input"><NumInput value={value} onChange={onSet} label={label} />{unit && <span className="xsmall muted">{unit}</span>}</span>
    </label>
  );

  if ((it.rule_type === "THRESHOLD" && "pass_score" in p) || it.category === "PASS_SCORE") {
    return <div className="arr-fields">{field("낙찰자 결정 기준점수", p.pass_score, (v) => setParams({ pass_score: v }), "점")}</div>;
  }
  if (it.input_key === "bid_price" && p.vars) {
    const pv = pricePreview(it);
    return (
      <>
        <div className="arr-fields">
          {field("계수", p.vars.계수, (v) => setParams({ vars: { ...p.vars, 계수: v } }))}
          {field("기준율", p.vars.기준율, (v) => setParams({ vars: { ...p.vars, 기준율: v } }), "%")}
          {p.cap && field("상한 적용 투찰률", p.cap.ratio, (v) => setParams({ cap: { ...p.cap, ratio: v } }), "% 이상")}
          {p.cap && field("상한 점수", p.cap.score, (v) => setParams({ cap: { ...p.cap, score: v } }), "점")}
          {"min_score" in p && field("최저 점수", p.min_score, (v) => setParams({ min_score: v }), "점")}
          <label className="arr-check">
            <input type="checkbox" checked={Boolean(p.subtract_a)} onChange={(e) => setParams({ subtract_a: e.target.checked })} />
            <span className="small">A값 차감</span>
          </label>
        </div>
        {pv && (
          <p className="xsmall arr-preview">
            <strong>미리 계산</strong>{" "}
            {pv.map((x) => <span key={x.r} className="num">투찰률 {fmt(x.r)}% → {fmt(x.score)}점{x.note && ` (${x.note})`}</span>)}
          </p>
        )}
      </>
    );
  }
  if (it.input_key === "performance_amount" && ("cap" in p || "multiplier" in p)) {
    return (
      <div className="arr-fields">
        {"multiplier" in p && field("사정액 배수", p.multiplier, (v) => setParams({ multiplier: v }), "배")}
        {"points" in p && field("만점", p.points, (v) => setParams({ points: v }), "점")}
        {"cap" in p && field("상한", p.cap, (v) => setParams({ cap: v }), "점")}
        {"base_amount" in p && field("사정액", p.base_amount, (v) => setParams({ base_amount: v }), "원")}
      </div>
    );
  }
  if (it.rule_type === "FIXED" && "score" in p) {
    return <div className="arr-fields">{field("점수", p.score, (v) => setParams({ score: v }), "점")}</div>;
  }
  if (Array.isArray(p.rows) && p.rows.length) {
    const setRow = (j, patch) => setParams({ rows: p.rows.map((r, k) => (k === j ? { ...r, ...patch } : r)) });
    const banded = p.rows.some((r) => "min" in r || "max" in r);
    const label = (r) => r.grade ?? r.level ?? r.회사채 ?? r.name ?? "";
    const unit = p.value_unit ?? "";
    return (
      <div className="arr-rows-wrap">
        <table className="arr-rows">
          <thead>
            <tr>
              {p.rows.some((r) => label(r)) && <th scope="col">등급·구분</th>}
              {banded && <th scope="col">구간{unit && ` (${unit})`}</th>}
              <th scope="col">점수</th>
            </tr>
          </thead>
          <tbody>
            {p.rows.map((r, j) => (
              <tr key={j}>
                {p.rows.some((x) => label(x)) && <td className="small">{label(r)}</td>}
                {banded && (
                  <td>
                    <span className="arr-band">
                      <NumInput value={r.min} onChange={(v) => setRow(j, { min: v })} label={`${j + 1}번째 구간 시작`} placeholder="없음" />
                      <span className="xsmall muted">{r.min == null ? "" : r.min_inc === false ? "초과" : "이상"} ~</span>
                      <NumInput value={r.max} onChange={(v) => setRow(j, { max: v })} label={`${j + 1}번째 구간 끝`} placeholder="없음" />
                      <span className="xsmall muted">{r.max == null ? "" : r.max_inc === false ? "미만" : "이하"}</span>
                    </span>
                  </td>
                )}
                <td><NumInput value={r.score} onChange={(v) => setRow(j, { score: v })} label={`${j + 1}번째 점수`} /></td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    );
  }
  if (!it.parameters) return null;
  return (
    <details className="arr-raw">
      <summary className="xsmall">이 종류는 설정값 편집을 아직 지원하지 않습니다 (보기만)</summary>
      <pre className="xsmall">{JSON.stringify(it.parameters, null, 2)}</pre>
    </details>
  );
}

function RuleEditor({ items, onChange }) {
  const [open, setOpen] = useState(null); // 펼쳐 고치는 행 번호(0부터)
  const [importing, setImporting] = useState(false);
  const set = (i, patch) => onChange(items.map((it, j) => (j === i ? { ...it, ...patch } : it)));
  const setParams = (i, patch) => set(i, { parameters: { ...(items[i].parameters ?? {}), ...patch } });
  const depth = (i) => {
    let d = 0;
    for (let p = items[i].parent_position; p && d < 5; p = items[p - 1]?.parent_position) d++;
    return d;
  };
  const isUnder = (j, i) => {
    for (let p = items[j].parent_position, d = 0; p && d < 10; p = items[p - 1]?.parent_position, d++) if (p === i + 1) return true;
    return false;
  };
  const hasChildren = (i) => items.some((it) => it.parent_position === i + 1);
  const remove = (i) => {
    // 뒤 행의 상위 번호를 한 칸씩 당긴다
    onChange(items.filter((_, j) => j !== i).map((it) => (it.parent_position > i + 1 ? { ...it, parent_position: it.parent_position - 1 } : it)));
    setOpen(null);
  };
  // at 자리에 행을 끼우고, 그 뒤 행을 가리키던 상위 번호를 한 칸씩 민다
  const insertAt = (at, row) => {
    const shifted = items.map((it) => (it.parent_position != null && it.parent_position > at ? { ...it, parent_position: it.parent_position + 1 } : it));
    onChange([...shifted.slice(0, at), row, ...shifted.slice(at)]);
    setOpen(at);
  };
  const addChild = (i) => {
    let end = i;
    items.forEach((_, j) => { if (j > i && isUnder(j, i)) end = j; });
    insertAt(end + 1, { parent_position: i + 1, category: items[i].category, item_name: "", rule_type: "FIXED", max_score: null });
  };
  const add = () => {
    onChange([...items, { parent_position: null, category: "PERFORMANCE", item_name: "", rule_type: "FIXED", max_score: null }]);
    setOpen(items.length);
  };
  const groups = items.map((it, i) => [i + 1, it]).filter(([, it]) => it.rule_type === "GROUP");
  const top = items.filter((it) => it.parent_position == null && isScored(it));
  const total = top.reduce((a, it) => a + it.max_score, 0);

  return (
    <>
      <div className="arv-editor-head">
        <h3 className="card-title">배점 <span className="muted small num">{items.length}행</span></h3>
        <span className="arr-head-tools">
          <button type="button" className="btn btn-sm" onClick={() => setImporting((v) => !v)} aria-expanded={importing}>다른 공고에서 가져오기</button>
          <button type="button" className="btn btn-sm" onClick={add}>+ 맨 아래에 항목 추가</button>
        </span>
      </div>
      {importing && (
        <RulesImport
          hasItems={items.length > 0}
          onClose={() => setImporting(false)}
          onApply={(rows) => {
            onChange(rows);
            setOpen(null);
            setImporting(false);
          }}
        />
      )}
      <p className="xsmall muted">행을 누르면 이름·배점과 계산 설정값을 고칠 수 있습니다. 점수는 산식 글자가 아니라 설정값으로 계산합니다. 하위 행이 있는 묶음은 지울 수 없습니다.</p>
      {top.length > 0 && (
        <p className={`small arr-total${Math.abs(total - 100) < 1e-6 ? "" : " warn"}`}>
          기본 배점 합계 <span className="num">{top.map((it) => fmt(it.max_score)).join(" + ")} = {fmt(total)}</span>
          {Math.abs(total - 100) < 1e-6 ? " ✓" : " — 보통 100점입니다. 원문과 확인하세요"}
          <span className="xsmall muted"> (가점·감점·기준점수 제외)</span>
        </p>
      )}
      {!items.length && <p className="small muted">배점 행이 없습니다. 원본 기준서를 보고 추가하세요.</p>}
      <ol className="arr-list">
        {items.map((it, i) => {
          const chk = groupCheck(items, i);
          const summary = paramSummary(it);
          const issue = calcIssue(it);
          const isOpen = open === i;
          return (
            <li key={i} className={`arr-row${isOpen ? " open" : ""}`} style={{ "--depth": depth(i) }}>
              <button type="button" className="arr-head" aria-expanded={isOpen} onClick={() => setOpen(isOpen ? null : i)}>
                <span className="num xsmall muted arr-no">{i + 1}</span>
                <span className="arr-name">
                  <span>
                    {it.rule_type === "GROUP" && <span aria-hidden="true" className="muted">▾ </span>}
                    {it.item_name || <span className="muted">(이름 없음)</span>}
                  </span>
                  {summary && <span className="xsmall muted arr-sum">{summary}</span>}
                  {issue && <span className="xsmall arr-issue">⚠ {issue}</span>}
                </span>
                <span className="num arr-score">{it.max_score == null ? <span className="muted">-</span> : fmt(it.max_score)}</span>
                <span className="xsmall muted arr-type">{RULE_TYPES[it.rule_type] ?? it.rule_type}</span>
                <span className={`xsmall arr-check-cell${chk ? (chk.ok ? " ok" : " bad") : ""}`}>{chk ? `${chk.text} ${chk.ok ? "✓" : "✗"}` : ""}</span>
              </button>
              {isOpen && (
                <div className="arr-edit">
                  <div className="arr-fields">
                    <label className="arr-field arr-field-wide">
                      <span className="xsmall muted">항목 이름</span>
                      <input className="input input-sm" value={it.item_name ?? ""} aria-label={`${i + 1}행 항목 이름`} onChange={(e) => set(i, { item_name: e.target.value })} />
                    </label>
                    <label className="arr-field">
                      <span className="xsmall muted">배점</span>
                      <NumInput value={it.max_score} onChange={(v) => set(i, { max_score: v })} label={`${i + 1}행 배점`} placeholder="없음" />
                    </label>
                    <label className="arr-field">
                      <span className="xsmall muted">분류</span>
                      <Choice label="분류" value={it.category} options={CATEGORIES} onChange={(v) => set(i, { category: v })} />
                    </label>
                    <label className="arr-field">
                      <span className="xsmall muted">종류</span>
                      <Choice label="종류" value={it.rule_type} options={RULE_TYPES} onChange={(v) => set(i, { rule_type: v })} />
                    </label>
                    <label className="arr-field">
                      <span className="xsmall muted">상위 묶음</span>
                      <select className="input input-sm" value={it.parent_position ?? ""} aria-label="상위 묶음" onChange={(e) => set(i, { parent_position: e.target.value ? Number(e.target.value) : null })}>
                        <option value="">상위 없음</option>
                        {groups.filter(([p]) => p < i + 1).map(([p, g]) => <option key={p} value={p}>{p}. {g.item_name}</option>)}
                      </select>
                    </label>
                  </div>
                  <ParamFields it={it} setParams={(patch) => setParams(i, patch)} />
                  {(it.formula || it.source_quote) && (
                    <p className="xsmall muted arr-quote">{it.formula ? `원문 산식 표기 (계산에는 안 씀): ${it.formula}` : `원문: ${it.source_quote}`}</p>
                  )}
                  <div className="arr-actions">
                    {it.rule_type === "GROUP" && <button type="button" className="btn btn-sm" onClick={() => addChild(i)}>+ 하위 항목 추가</button>}
                    <button type="button" className="btn btn-ghost btn-sm" disabled={hasChildren(i)} onClick={() => remove(i)} aria-label={`${i + 1}행 삭제`} title={hasChildren(i) ? "하위 행이 있는 묶음은 지울 수 없습니다" : undefined}>삭제</button>
                    <button type="button" className="btn btn-ghost btn-sm" onClick={() => setOpen(null)}>접기</button>
                  </div>
                </div>
              )}
            </li>
          );
        })}
      </ol>
    </>
  );
}
