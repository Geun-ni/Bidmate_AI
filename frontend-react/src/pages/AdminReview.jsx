import { useCallback, useEffect, useState } from "react";
import { Link, useSearchParams } from "react-router-dom";
import { downloadAttachment, fetchAdminReview, fetchAdminReviews, publishAdminReview, saveAdminReview } from "../api/client.js";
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
  useEffect(() => {
    let alive = true;
    setData((d) => ({ ...d, loading: true, error: "" }));
    fetchAdminReviews(kind)
      .then((r) => alive && setData({ loading: false, error: "", reviews: r.reviews }))
      .catch((e) => alive && setData({ loading: false, error: e.message, reviews: [] }));
    return () => {
      alive = false;
    };
  }, [kind]);

  if (data.error) return <NoticeBox tone="danger" icon="!">{data.error}</NoticeBox>;
  if (data.loading) return <div className="card card-pad"><div className="skeleton" style={{ height: 120 }} /></div>;
  if (!data.reviews.length) return <div className="card"><EmptyState title="검토할 공고가 없습니다">규칙으로 만들지 못한 공고가 생기면 여기에 나옵니다.</EmptyState></div>;

  const count = (s) => data.reviews.filter((r) => r.status === s).length;
  return (
    <section className="card arv-list" aria-label="검토 대상 공고">
      <p className="small arv-count">
        모두 <strong className="num">{data.reviews.length}</strong>건 · 검토 전 <span className="num">{count("TODO")}</span> · 임시 저장 <span className="num">{count("DRAFT")}</span> · 반영됨 <span className="num">{count("PUBLISHED")}</span>
      </p>
      <ul>
        {data.reviews.map((r) => (
          <li key={r.notice_no}>
            <button type="button" className="arv-row" onClick={() => onOpen(r.notice_no)}>
              <span className={`badge ${STATUS[r.status]?.cls ?? "badge-outline"}`}>{STATUS[r.status]?.label ?? r.status}</span>
              <span className="arv-title">
                <strong>{r.title}</strong>
                <span className="xsmall muted num">{r.notice_no} · 참가신청 마감 {r.attend_req_close_at ? shortDateTime(r.attend_req_close_at) : "-"}</span>
              </span>
              <span className="xsmall muted arv-meta">
                초안 <span className="num">{r.draft_count}</span> · 반영 <span className="num">{r.live_count}</span>
                {r.updated_at && <><br />수정 {shortDateTime(r.updated_at)}</>}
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

  const edit = (next) => {
    setItems(next);
    setDirty(true);
    setState((s) => ({ ...s, done: "" }));
  };
  const save = async () => {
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
          <span className={`badge ${st.cls}`}>{st.label}</span>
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
          {kind === "documents" ? <DocEditor items={items} onChange={edit} /> : <RuleEditor items={items} onChange={edit} />}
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

/** 제출서류 편집: 단계·이름·필수 여부·제출처·조건·유효기간·택1 묶음. 원문 근거 칸은 그대로 보낸다 */
function DocEditor({ items, onChange }) {
  const set = (i, patch) => onChange(items.map((it, j) => (j === i ? { ...it, ...patch } : it)));
  const move = (i, d) => {
    const next = [...items];
    [next[i], next[i + d]] = [next[i + d], next[i]];
    onChange(next);
  };
  const add = () => onChange([...items, { stage: "QUALIFICATION", submit_to: "CONTRACT_DEPT", name: "", requirement_type: "REQUIRED" }]);
  return (
    <>
      <div className="arv-editor-head">
        <h3 className="card-title">제출서류 <span className="muted small num">{items.length}개</span></h3>
        <button type="button" className="btn btn-sm" onClick={add}>+ 서류 추가</button>
      </div>
      {!items.length && <p className="small muted">서류가 없습니다. 원본 파일을 보고 추가하세요.</p>}
      <ol className="arv-items">
        {items.map((it, i) => (
          <li key={i} className="arv-item">
            <div className="arv-item-main">
              <span className="num xsmall muted arv-no">{i + 1}</span>
              <input className="input input-sm arv-name" value={it.name ?? ""} placeholder="서류 이름" aria-label={`${i + 1}번 서류 이름`} onChange={(e) => set(i, { name: e.target.value })} />
              <Choice label="단계" value={it.stage} options={STAGES} onChange={(v) => set(i, { stage: v })} />
              <Choice label="필수 여부" value={it.requirement_type} options={REQUIREMENTS} onChange={(v) => set(i, { requirement_type: v })} />
              <Choice label="제출처" value={it.submit_to ?? "CONTRACT_DEPT"} options={SUBMIT_TO} onChange={(v) => set(i, { submit_to: v })} />
              <span className="arv-tools">
                <button type="button" className="btn btn-ghost btn-sm" disabled={i === 0} onClick={() => move(i, -1)} aria-label="위로">↑</button>
                <button type="button" className="btn btn-ghost btn-sm" disabled={i === items.length - 1} onClick={() => move(i, 1)} aria-label="아래로">↓</button>
                <button type="button" className="btn btn-ghost btn-sm" onClick={() => onChange(items.filter((_, j) => j !== i))} aria-label={`${i + 1}번 서류 삭제`}>삭제</button>
              </span>
            </div>
            <div className="arv-item-sub">
              <input className="input input-sm" value={it.condition_note ?? ""} placeholder="조건 (해당 시 서류)" onChange={(e) => set(i, { condition_note: e.target.value })} aria-label="조건" />
              <input className="input input-sm" value={it.validity_note ?? ""} placeholder="유효기간" onChange={(e) => set(i, { validity_note: e.target.value })} aria-label="유효기간" />
              <input className="input input-sm" value={it.alternative_group ?? ""} placeholder="택1 묶음 이름" onChange={(e) => set(i, { alternative_group: e.target.value })} aria-label="택1 묶음" />
            </div>
            {it.source_quote && <p className="xsmall muted arv-quote">원문: {it.source_quote}</p>}
          </li>
        ))}
      </ol>
    </>
  );
}

/** 배점 편집: 항목 이름·배점만 고치고 나머지(산식·parameters 등)는 그대로 보낸다. 상위(GROUP) 아래는 들여 보여 준다 */
function RuleEditor({ items, onChange }) {
  const set = (i, patch) => onChange(items.map((it, j) => (j === i ? { ...it, ...patch } : it)));
  const depth = (i) => {
    let d = 0;
    for (let p = items[i].parent_position; p && d < 5; p = items[p - 1]?.parent_position) d++;
    return d;
  };
  const hasChildren = (i) => items.some((it) => it.parent_position === i + 1);
  const remove = (i) => {
    // 뒤 행의 상위 번호를 한 칸씩 당긴다
    onChange(items.filter((_, j) => j !== i).map((it) => (it.parent_position > i + 1 ? { ...it, parent_position: it.parent_position - 1 } : it)));
  };
  const groups = items.map((it, i) => [i + 1, it]).filter(([, it]) => it.rule_type === "GROUP");
  const add = () => onChange([...items, { parent_position: null, category: "PERFORMANCE", item_name: "", rule_type: "FIXED", max_score: null }]);
  return (
    <>
      <div className="arv-editor-head">
        <h3 className="card-title">배점 <span className="muted small num">{items.length}행</span></h3>
        <button type="button" className="btn btn-sm" onClick={add}>+ 행 추가</button>
      </div>
      <p className="xsmall muted">항목 이름과 배점을 확인해 고치세요. 산식·계산 설정은 그대로 저장됩니다. 하위 행이 있는 묶음은 지울 수 없습니다.</p>
      {!items.length && <p className="small muted">배점 행이 없습니다. 원본 기준서를 보고 추가하세요.</p>}
      <ol className="arv-items">
        {items.map((it, i) => (
          <li key={i} className="arv-item" style={{ "--depth": depth(i) }}>
            <div className="arv-item-main">
              <span className="num xsmall muted arv-no">{i + 1}</span>
              <input className="input input-sm arv-name" value={it.item_name ?? ""} placeholder="항목 이름" aria-label={`${i + 1}행 항목 이름`} onChange={(e) => set(i, { item_name: e.target.value })} />
              <input
                className="input input-sm num arv-score"
                inputMode="decimal"
                value={it.max_score ?? ""}
                placeholder="배점"
                aria-label={`${i + 1}행 배점`}
                onChange={(e) => {
                  const t = e.target.value.trim();
                  set(i, { max_score: t === "" ? null : Number.isNaN(Number(t)) ? it.max_score : Number(t) });
                }}
              />
              <Choice label="분류" value={it.category} options={CATEGORIES} onChange={(v) => set(i, { category: v })} />
              <Choice label="종류" value={it.rule_type} options={RULE_TYPES} onChange={(v) => set(i, { rule_type: v })} />
              <select className="input input-sm" value={it.parent_position ?? ""} aria-label="상위 묶음" onChange={(e) => set(i, { parent_position: e.target.value ? Number(e.target.value) : null })}>
                <option value="">상위 없음</option>
                {groups.filter(([p]) => p < i + 1).map(([p, g]) => <option key={p} value={p}>{p}. {g.item_name}</option>)}
              </select>
              <span className="arv-tools">
                <button type="button" className="btn btn-ghost btn-sm" disabled={hasChildren(i)} onClick={() => remove(i)} aria-label={`${i + 1}행 삭제`}>삭제</button>
              </span>
            </div>
            {(it.formula || it.source_quote) && <p className="xsmall muted arv-quote">{it.formula ? `산식: ${it.formula}` : `원문: ${it.source_quote}`}</p>}
          </li>
        ))}
      </ol>
    </>
  );
}
