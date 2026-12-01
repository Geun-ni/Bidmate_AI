import { Fragment, useCallback, useEffect, useRef, useState } from "react";
import { Link } from "react-router-dom";
import {
  downloadAdminFeedbackCsv,
  fetchAdminFeedback,
  fetchAdminFeedbackItem,
  setAdminFeedbackStatus,
} from "../api/client.js";
import { CATEGORIES } from "../components/Feedback.jsx";
import Select from "../components/Select.jsx";
import { EmptyState, NoticeBox } from "../components/ui.jsx";
import { useAppState } from "../state/AppState.jsx";
import { LIKERT, LIKERT_LABELS } from "./Survey.jsx";
import "./AdminFeedback.css";

/**
 * 의견 관리 (/admin/feedback) — 관리자만.
 * 베타 의견(의견 보내기·👍👎·설문)을 보고 처리 상태(미확인/확인함/반영함)를 바꾼다.
 * API: GET /api/admin/feedback(목록) · GET/PUT /api/admin/feedback/<id> · GET /api/admin/feedback/export(CSV)
 */
const PAGE = 50;

const KINDS = [
  { value: "", label: "전체" },
  { value: "general", label: "의견 보내기" },
  { value: "reaction", label: "👍👎" },
  { value: "survey", label: "설문" },
];
const KIND_LABEL = { general: "의견 보내기", reaction: "👍👎", survey: "설문" };
const CATEGORY_SHORT = { BUG: "오류", INCONVENIENT: "불편", IDEA: "기능 제안", GOOD: "좋아요" };
const CATEGORY_TONE = { BUG: "badge-danger", INCONVENIENT: "badge-warn", IDEA: "badge-brand", GOOD: "badge-ok" };
const TARGET_LABEL = { judgment: "참가자격 판정", score: "점수 계산", qna: "AI 질문 답변" };
const VALUES = [
  { value: "", label: "전체" },
  { value: "up", label: "👍 맞아요" },
  { value: "down", label: "👎 틀려요" },
];
const STATUSES = [
  { value: "NEW", label: "미확인" },
  { value: "CHECKED", label: "확인함" },
  { value: "DONE", label: "반영함" },
];
const STATUS_LABEL = Object.fromEntries(STATUSES.map((s) => [s.value, s.label]));
const STATUS_TONE = { NEW: "badge-warn", CHECKED: "badge-brand", DONE: "badge-ok" };

const DEFAULT_FILTERS = { kind: "", category: "", target: "", value: "", status: "NEW" };

const when = (iso) => {
  if (!iso) return "-";
  const d = new Date(iso.replace(" ", "T"));
  if (Number.isNaN(d.getTime())) return iso;
  const p = (n) => String(n).padStart(2, "0");
  return `${d.getFullYear()}.${p(d.getMonth() + 1)}.${p(d.getDate())} ${p(d.getHours())}:${p(d.getMinutes())}`;
};

/** 목록 한 줄에 보일 내용 요약 */
function summaryOf(it) {
  if (it.kind === "general") return it.message ?? "";
  if (it.kind === "reaction") {
    const head = `${TARGET_LABEL[it.target] ?? it.target ?? ""}에 ${it.value === "down" ? "👎" : "👍"}`;
    return it.message ? `${head} · ${it.message}` : head;
  }
  const a = it.payload ?? {};
  return [a.nps != null ? `추천 ${a.nps}점` : null, a.role, a.pain, a.wish].filter(Boolean).join(" · ");
}
const senderOf = (it) => it.user_email || it.email || "비로그인";

export default function AdminFeedback() {
  const { user } = useAppState();
  const [filters, setFilters] = useState(DEFAULT_FILTERS);
  const [data, setData] = useState({ items: [], count: 0, summary: {} });
  const [state, setState] = useState({ loading: true, loaded: false, more: false, error: "" });
  const [openId, setOpenId] = useState(null);
  const reqId = useRef(0);
  // 배포 서버에 처리 상태 기능(PUT·status 필터)이 아직 없으면 true → 안내하고 상태 관련 조작을 막는다
  const [statusMissing, setStatusMissing] = useState(false);

  const load = useCallback(async (f, offset = 0) => {
    const my = ++reqId.current;
    setState((s) => ({ ...s, loading: offset === 0, more: offset > 0, error: "" }));
    try {
      const r = await fetchAdminFeedback({ ...f, limit: PAGE, offset });
      if (my !== reqId.current) return; // 필터를 그새 바꿨으면 버린다
      // 상태 필터를 보냈는데 다른 상태가 섞여 오면 서버가 status 조건을 모르는 것
      if (f.status && r.items.some((x) => x.status && x.status !== f.status)) {
        setStatusMissing(true);
        setFilters((ff) => ({ ...ff, status: "" }));
        return;
      }
      setData((d) => ({
        items: offset === 0 ? r.items : [...d.items, ...r.items.filter((x) => !d.items.some((y) => y.id === x.id))],
        count: r.count,
        summary: r.summary ?? {},
      }));
      setState({ loading: false, loaded: true, more: false, error: "" });
    } catch (e) {
      if (my !== reqId.current) return;
      setState({ loading: false, loaded: true, more: false, error: e.status === 403 ? "관리자만 볼 수 있습니다." : e.message });
    }
  }, []);

  useEffect(() => {
    if (user?.is_admin) load(filters);
  }, [user, filters, load]);

  // 서버에 처리 상태·엑셀 기능(백엔드 PR #49)이 있는지 한 번 확인한다.
  // 없는 번호(0)에 상태 변경을 보내 본다: 기능이 있으면 "찾을 수 없습니다"(404), 없으면 "없는 경로입니다"(404). 데이터는 바뀌지 않는다
  useEffect(() => {
    if (!user?.is_admin) return;
    setAdminFeedbackStatus(0, "NEW").catch((e) => {
      if (e.status === 404 && /경로/.test(e.message)) {
        setStatusMissing(true);
        setFilters((ff) => ({ ...ff, status: "" }));
      }
    });
  }, [user]);

  const setFilter = (patch) => {
    setOpenId(null);
    setFilters((f) => {
      const next = { ...f, ...patch };
      // 유형(의견 보내기에만 있음)과 👍👎·대상(👍👎에만 있음)은 함께 걸면 항상 0건이라 하나만 남긴다
      if (patch.category) { next.value = ""; next.target = ""; }
      if (patch.value || patch.target) next.category = "";
      // 종류를 바꾸면 그 종류에 없는 조건은 지운다
      if ("kind" in patch) {
        if (next.kind && next.kind !== "general") next.category = "";
        if (next.kind && next.kind !== "reaction") { next.value = ""; next.target = ""; }
      }
      // 다른 종류를 보던 중에 유형·👍👎를 고르면 종류는 전체로 (예: 설문을 보다가 '오류'를 누르면)
      if (patch.category && next.kind && next.kind !== "general") next.kind = "";
      if ((patch.value || patch.target) && next.kind && next.kind !== "reaction") next.kind = "";
      return next;
    });
  };

  const [leaving, setLeaving] = useState(() => new Set());
  const filtersRef = useRef(filters);
  filtersRef.current = filters;
  const [exporting, setExporting] = useState(false);
  const exportCsv = async () => {
    setExporting(true);
    try {
      await downloadAdminFeedbackCsv(filters);
    } catch (e) {
      // 옛 서버는 export 를 의견 번호로 읽으려다 400(invalid literal for int)을 낸다
      if (e.status === 400 && /int\(\)|invalid literal/i.test(e.message)) {
        setStatusMissing(true);
        return;
      }
      setState((s) => ({ ...s, error: `엑셀 파일을 받지 못했습니다: ${e.message}` }));
    } finally {
      setExporting(false);
    }
  };

  const changeStatus = async (id, status) => {
    const prev = data.items.find((x) => x.id === id)?.status;
    const patch = (s) => setData((d) => ({ ...d, items: d.items.map((x) => (x.id === id ? { ...x, status: s } : x)) }));
    patch(status); // 먼저 바꿔 보이고, 실패하면 되돌린다
    try {
      const r = await setAdminFeedbackStatus(id, status);
      setData((d) => ({ ...d, items: d.items.map((x) => (x.id === id ? { ...x, status: r.status, status_updated_at: r.status_updated_at } : x)) }));
      // 처리 상태 필터(예: 미확인)에 더는 맞지 않으면 잠깐 흐려졌다가 목록에서 뺀다
      if (filtersRef.current.status && r.status !== filtersRef.current.status) {
        setLeaving((s) => new Set(s).add(id));
        setTimeout(() => {
          setLeaving((s) => { const n = new Set(s); n.delete(id); return n; });
          setData((d) => {
            const it = d.items.find((x) => x.id === id);
            // 그새 다시 원래 상태로 돌려놨으면 남긴다
            if (!it || it.status === filtersRef.current.status || !filtersRef.current.status) return d;
            return { ...d, items: d.items.filter((x) => x.id !== id), count: Math.max(0, d.count - 1) };
          });
          setOpenId((o) => (o === id ? null : o));
        }, 450);
      }
      return r;
    } catch (e) {
      patch(prev);
      if (e.status === 404 && /경로/.test(e.message)) {
        setStatusMissing(true);
        setFilters((ff) => ({ ...ff, status: "" })); // 서버가 상태를 모르니 상태 필터도 풀어 둔다
        return null;
      }
      setState((s) => ({ ...s, error: `처리 상태를 바꾸지 못했습니다: ${e.message}` }));
      return null;
    }
  };

  if (user === undefined) return <p className="muted">불러오는 중…</p>;
  if (!user || !user.is_admin) {
    return (
      <EmptyState
        title="관리자만 볼 수 있는 화면입니다"
        action={user ? <Link to="/" className="btn">추천 공고로</Link> : <Link to="/login" className="btn btn-primary">로그인</Link>}
      >
        {user ? "관리자 계정으로 로그인하면 베타 의견을 확인할 수 있습니다." : "관리자 계정으로 로그인해 주세요."}
      </EmptyState>
    );
  }

  const total = Object.values(data.summary).reduce((a, b) => a + b, 0);

  return (
    <div className="afb">
      <div className="afb-head">
        <div>
          <h1 className="page-title">의견 관리</h1>
          <p className="page-sub">베타 사용자가 보낸 의견입니다. 확인한 의견은 처리 상태를 바꿔 두세요.</p>
        </div>
        <button type="button" className="btn" disabled={exporting || statusMissing} onClick={exportCsv} title={statusMissing ? "서버에 엑셀 받기 기능이 아직 없습니다" : undefined}>
          <svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true"><path d="M12 3v12M7 10l5 5 5-5M5 21h14" /></svg>
          {exporting ? "받는 중…" : "엑셀로 받기"}
        </button>
      </div>

      {/* 종류별 개수 (보기 전용. 필터와 상관없이 전체 의견 기준) */}
      <dl className="afb-summary" aria-label="종류별 의견 수">
        {KINDS.map((k) => (
          <div key={k.value || "all"} className="afb-stat">
            <dt className="afb-stat-label">{k.value ? k.label : "전체 의견"}</dt>
            <dd className="afb-stat-num num">{(k.value ? data.summary[k.value] ?? 0 : total).toLocaleString()}</dd>
          </div>
        ))}
      </dl>

      {statusMissing && (
        <NoticeBox tone="warn" icon="!">
          배포 서버에 처리 상태와 엑셀 받기 기능이 아직 올라가지 않아서 처리 상태 바꾸기, 상태 필터, 엑셀로 받기를 쓸 수 없습니다.
          지금은 모든 의견을 보여 드립니다. 백엔드에서 서버를 다시 올리면 바로 동작합니다.
        </NoticeBox>
      )}

      <section className="card card-pad afb-filters" aria-label="필터">
        <FilterRow label="처리 상태">
          {[...STATUSES, { value: "", label: "전체" }].map((s) => (
            <Chip key={s.value || "all"} on={filters.status === s.value} disabled={statusMissing} onClick={() => setFilter({ status: s.value })}>{s.label}</Chip>
          ))}
        </FilterRow>
        <FilterRow label="종류">
          {KINDS.map((k) => (
            <Chip key={k.value || "all"} on={filters.kind === k.value} onClick={() => setFilter({ kind: k.value })}>{k.label}</Chip>
          ))}
        </FilterRow>
        {(filters.kind === "" || filters.kind === "general") && (
          <FilterRow label="유형">
            <Chip on={!filters.category} onClick={() => setFilter({ category: "" })}>전체</Chip>
            {CATEGORIES.map((c) => (
              <Chip key={c.value} on={filters.category === c.value} onClick={() => setFilter({ category: c.value })}>{CATEGORY_SHORT[c.value]}</Chip>
            ))}
          </FilterRow>
        )}
        {(filters.kind === "" || filters.kind === "reaction") && (
          <FilterRow label="👍👎">
            {VALUES.map((v) => (
              <Chip key={v.value || "all"} on={filters.value === v.value} onClick={() => setFilter({ value: v.value })}>{v.label}</Chip>
            ))}
            <span className="afb-sep" aria-hidden="true" />
            <Chip on={!filters.target} onClick={() => setFilter({ target: "" })}>모든 대상</Chip>
            {Object.entries(TARGET_LABEL).map(([k, label]) => (
              <Chip key={k} on={filters.target === k} onClick={() => setFilter({ target: k })}>{label}</Chip>
            ))}
          </FilterRow>
        )}
      </section>

      {state.error && <NoticeBox tone="danger" icon="!">{state.error}</NoticeBox>}

      <div className="afb-count small muted">
        {/* 필터를 바꿔 다시 받는 동안에는 이전 숫자를 그대로 둔다 (글자가 깜빡이지 않게) */}
        {state.loading && !state.loaded ? "불러오는 중…" : `${data.count.toLocaleString()}건 중 ${data.items.length.toLocaleString()}건 표시 · 최신순`}
        {JSON.stringify(filters) !== JSON.stringify(DEFAULT_FILTERS) && (
          <button type="button" className="btn btn-ghost btn-sm" onClick={() => setFilter(DEFAULT_FILTERS)}>필터 초기화</button>
        )}
      </div>

      {data.items.length === 0 ? (
        state.loading && !state.loaded ? (
          <p className="small muted afb-loading">불러오는 중…</p>
        ) : (
        <div className={`afb-empty${state.loading ? " is-loading" : ""}`} aria-busy={state.loading}>
        <EmptyState title={filters.status === "NEW" ? "확인할 새 의견이 없습니다" : "조건에 맞는 의견이 없습니다"}>
          {filters.status === "NEW" ? "처리 상태를 전체로 바꾸면 지난 의견도 볼 수 있습니다." : "필터를 바꿔 보세요."}
        </EmptyState>
        </div>
        )
      ) : (
        <div className={`card afb-table-wrap${state.loading ? " is-loading" : ""}`} aria-busy={state.loading}>
          <table className="afb-table">
            <thead>
              <tr>
                <th scope="col">시각</th>
                <th scope="col">종류</th>
                <th scope="col">유형</th>
                <th scope="col" className="afb-col-msg">내용</th>
                <th scope="col">보낸 사람</th>
                <th scope="col">공고번호</th>
                <th scope="col">첨부</th>
                <th scope="col">처리 상태</th>
              </tr>
            </thead>
            <tbody>
              {data.items.map((it) => {
                const open = openId === it.id;
                return (
                  <Fragment key={it.id}>
                    <tr className={`afb-row${open ? " open" : ""}${it.status === "NEW" ? " is-new" : ""}${leaving.has(it.id) ? " leaving" : ""}`}>
                      <td data-label="시각" className="num afb-when">{when(it.created_at)}</td>
                      <td data-label="종류">{KIND_LABEL[it.kind] ?? it.kind}</td>
                      <td data-label="유형"><TypeBadge it={it} /></td>
                      <td data-label="내용" className="afb-col-msg">
                        <button type="button" className="afb-msg-btn" aria-expanded={open} onClick={() => setOpenId(open ? null : it.id)}>
                          <span className="afb-caret" aria-hidden="true">{open ? "▾" : "▸"}</span>
                          <span className="afb-msg">{summaryOf(it) || <span className="muted">(내용 없음)</span>}</span>
                        </button>
                      </td>
                      <td data-label="보낸 사람" className="afb-sender" title={senderOf(it)}>{senderOf(it)}</td>
                      <td data-label="공고번호" className="num">
                        {it.notice_no ? <Link to={`/notices/${encodeURIComponent(it.notice_no)}`}>{it.notice_no}</Link> : <span className="muted">-</span>}
                      </td>
                      <td data-label="첨부">{it.has_attachment ? "🖼 있음" : <span className="muted">-</span>}</td>
                      <td data-label="처리 상태" className="afb-status">
                        <Select size="sm" disabled={statusMissing} value={it.status} onChange={(v) => changeStatus(it.id, v)} options={STATUSES} ariaLabel={`${it.id}번 의견 처리 상태`} className={`afb-sel afb-sel-${it.status}`} />
                      </td>
                    </tr>
                    {open && (
                      <tr className={`afb-detail-row${leaving.has(it.id) ? " leaving" : ""}`}>
                        <td colSpan={8}>
                          <Detail id={it.id} statusMissing={statusMissing} onStatus={(s) => changeStatus(it.id, s)} />
                        </td>
                      </tr>
                    )}
                  </Fragment>
                );
              })}
            </tbody>
          </table>
        </div>
      )}

      {data.items.length < data.count && !state.loading && (
        <div className="afb-more">
          <button type="button" className="btn" disabled={state.more} onClick={() => load(filters, data.items.length)}>
            {state.more ? "불러오는 중…" : `더보기 (${(data.count - data.items.length).toLocaleString()}건 남음)`}
          </button>
        </div>
      )}
    </div>
  );
}

function FilterRow({ label, children }) {
  return (
    <div className="afb-frow">
      <span className="afb-flabel">{label}</span>
      <div className="fp-items">{children}</div>
    </div>
  );
}
function Chip({ on, onClick, disabled, children }) {
  return (
    <button type="button" className={`fp-preset${on ? " on" : ""}`} aria-pressed={on} disabled={disabled} onClick={onClick}>{children}</button>
  );
}
function TypeBadge({ it }) {
  if (it.kind === "general") return <span className={`badge ${CATEGORY_TONE[it.category] ?? "badge-muted"}`}>{CATEGORY_SHORT[it.category] ?? it.category}</span>;
  if (it.kind === "reaction") return <span className={`badge ${it.value === "down" ? "badge-danger" : "badge-ok"}`}>{it.value === "down" ? "👎" : "👍"} {TARGET_LABEL[it.target] ?? it.target}</span>;
  return <span className="badge badge-outline">설문</span>;
}

/* ───────── 1건 상세 ───────── */
function Detail({ id, statusMissing, onStatus }) {
  const [item, setItem] = useState(null);
  const [error, setError] = useState("");
  useEffect(() => {
    let alive = true;
    fetchAdminFeedbackItem(id).then((r) => alive && setItem(r)).catch((e) => alive && setError(e.message));
    return () => { alive = false; };
  }, [id]);

  if (error) return <NoticeBox tone="danger" icon="!">의견을 불러오지 못했습니다: {error}</NoticeBox>;
  if (!item) return <p className="small muted afb-detail">불러오는 중…</p>;
  const ctx = item.context ?? {};

  return (
    <div className="afb-detail">
      <div className="afb-detail-main">
        {item.kind === "general" && (
          <DetailBlock title="내용">
            <p className="afb-full">{item.message}</p>
            {item.email && <p className="small muted">답변 받을 이메일: <a href={`mailto:${item.email}`}>{item.email}</a></p>}
          </DetailBlock>
        )}
        {item.kind === "reaction" && (
          <DetailBlock title={`${TARGET_LABEL[item.target] ?? item.target}에 대한 평가`}>
            <p className="afb-full">{item.value === "down" ? "👎 틀려요" : "👍 맞아요"}{item.message ? ` · 이유: ${item.message}` : ""}</p>
            {item.ref_id && <p className="small muted">대상: {item.ref_id}</p>}
            {item.payload && <KeyValues obj={item.payload} />}
          </DetailBlock>
        )}
        {item.kind === "survey" && <SurveyAnswers a={item.payload ?? {}} />}
        {item.attachment && (
          <DetailBlock title={`스크린샷${item.attachment_name ? ` · ${item.attachment_name}` : ""}`}>
            <a href={item.attachment} target="_blank" rel="noreferrer" title="새 창에서 크게 보기">
              <img className="afb-shot" src={item.attachment} alt="사용자가 첨부한 스크린샷" />
            </a>
          </DetailBlock>
        )}
      </div>
      <aside className="afb-detail-side">
        <DetailBlock title="처리 상태">
          <div className="seg" role="group" aria-label="처리 상태">
            {STATUSES.map((s) => (
              <button key={s.value} type="button" disabled={statusMissing} aria-pressed={item.status === s.value} onClick={async () => { const r = await onStatus(s.value); if (r) setItem((x) => ({ ...x, ...r, attachment: x.attachment })); }}>{s.label}</button>
            ))}
          </div>
          {item.status_updated_at && <p className="xsmall muted">마지막 변경 {when(item.status_updated_at)}</p>}
        </DetailBlock>
        <DetailBlock title="보던 화면">
          <dl className="afb-kv">
            <dt>보낸 시각</dt><dd className="num">{when(item.created_at)}</dd>
            <dt>보낸 사람</dt><dd>{senderOf(item)}</dd>
            {ctx.page && (<><dt>화면</dt><dd><Link to={ctx.page}>{ctx.page}</Link></dd></>)}
            {item.notice_no && (<><dt>공고번호</dt><dd><Link to={`/notices/${encodeURIComponent(item.notice_no)}`}>{item.notice_no}</Link></dd></>)}
            {ctx.company_id && (<><dt>업체 ID</dt><dd className="num">{ctx.company_id}</dd></>)}
            {ctx.test_mode && (<><dt>테스트 모드</dt><dd>예</dd></>)}
            {ctx.viewport && (<><dt>화면 크기</dt><dd className="num">{ctx.viewport}</dd></>)}
            {ctx.user_agent && (<><dt>브라우저</dt><dd className="afb-ua">{ctx.user_agent}</dd></>)}
          </dl>
        </DetailBlock>
      </aside>
    </div>
  );
}

function DetailBlock({ title, children }) {
  return (
    <section className="afb-block">
      <h3 className="afb-block-title">{title}</h3>
      {children}
    </section>
  );
}

function SurveyAnswers({ a }) {
  const likert = a.likert ?? {};
  return (
    <DetailBlock title="설문 답변">
      <dl className="afb-kv">
        <dt>업체 유형</dt><dd>{a.role || <span className="muted">응답 없음</span>}</dd>
        {LIKERT.map((l) => (
          <Fragment key={l.key}>
            <dt>{l.q}</dt>
            <dd>{likert[l.key] ? `${likert[l.key]}점 · ${LIKERT_LABELS[likert[l.key] - 1]}` : <span className="muted">응답 없음</span>}</dd>
          </Fragment>
        ))}
        <dt>유용한 기능</dt><dd>{a.best_features?.length ? a.best_features.join(", ") : <span className="muted">선택 없음</span>}</dd>
        <dt>불편했던 점</dt><dd className="afb-full">{a.pain || <span className="muted">-</span>}</dd>
        <dt>바라는 기능</dt><dd className="afb-full">{a.wish || <span className="muted">-</span>}</dd>
        <dt>추천 의향</dt><dd className="num">{a.nps != null ? `${a.nps}점 / 10점` : "-"}</dd>
      </dl>
    </DetailBlock>
  );
}

/** 👍👎 추가 정보(extra) 같은 작은 객체를 그대로 보여 준다 */
function KeyValues({ obj }) {
  const entries = Object.entries(obj).filter(([, v]) => v !== null && v !== undefined && v !== "");
  if (!entries.length) return null;
  return (
    <dl className="afb-kv afb-kv-small">
      {entries.map(([k, v]) => (
        <Fragment key={k}>
          <dt>{k}</dt>
          <dd className="afb-full">{typeof v === "object" ? JSON.stringify(v) : String(v)}</dd>
        </Fragment>
      ))}
    </dl>
  );
}
