import { useAppState } from "../../state/AppState.jsx";
import { EmptyState, NoticeBox, Source, Term } from "../ui.jsx";
import Attachments from "./Attachments.jsx";
import "./DocsTab.css";

/** 백엔드 stage 4가지 (#61). 모르는 값이 오면 맨 아래 '그 밖의 서류'로 */
const STAGES = [
  { id: "BASIC", title: "입찰참가신청·기본 서류", term: "입찰참가신청" },
  { id: "ELIGIBILITY", title: "참가자격 증명 서류", term: null },
  { id: "QUALIFICATION", title: "적격심사 서류", term: "적격심사" },
  { id: "SUPERVISOR", title: "감독부서 제출 서류", term: null, desc: "인원·장비 심사용으로 감독부서에 따로 냅니다." },
];
const OTHER_STAGE = { id: "OTHER", title: "그 밖의 서류", term: null };

const REQUIREMENT = {
  REQUIRED: { label: "필수", cls: "badge-brand" },
  CONDITIONAL: { label: "해당 시", cls: "badge-outline" },
  OPTIONAL: { label: "선택", cls: "badge-outline" },
};
const SUBMIT_TO = { CONTRACT_DEPT: "계약부서", SUPERVISOR_DEPT: "감독부서" };

/** FUNC-025: 서류별 상태 4가지 */
const STATUSES = [
  { id: "ready", label: "준비", tone: "ok" },
  { id: "todo", label: "미준비", tone: "muted" },
  { id: "na", label: "해당 없음", tone: "muted" },
  { id: "check", label: "확인 필요", tone: "warn" },
];

function StatusPicker({ name, value, onChange }) {
  return (
    <div className="doc-status-pick" role="radiogroup" aria-label={`${name} 준비 상태`}>
      {STATUSES.map((s) => (
        <label key={s.id} className={`dsp dsp-${s.tone}${value === s.id ? " on" : ""}`}>
          <input type="radio" name={`st-${name}`} checked={value === s.id} onChange={() => onChange(s.id)} />
          {s.label}
        </label>
      ))}
    </div>
  );
}

/** 택1 묶음(alternative_group)은 한 단위로 센다. 묶음이 없으면 서류 하나가 한 단위 */
function toUnits(docs) {
  const units = [];
  const byGroup = new Map();
  for (const d of docs) {
    if (!d.altGroup) { units.push([d]); continue; }
    if (!byGroup.has(d.altGroup)) { byGroup.set(d.altGroup, []); units.push(byGroup.get(d.altGroup)); }
    byGroup.get(d.altGroup).push(d);
  }
  return units;
}

function EmptyDocs({ notice }) {
  if (notice.status === "CANCELLED") {
    return <EmptyState title="취소된 공고입니다">취소된 공고는 서류를 준비할 필요가 없습니다. 재공고가 올라오면 새 공고에서 확인하세요.</EmptyState>;
  }
  const noFiles = notice.documents.notice.status !== "OK" && notice.documents.criteria.status !== "OK";
  if (noFiles) {
    return <EmptyState title="원본 문서를 확보하지 못했습니다">공고문과 적격심사기준이 없어 제출서류를 뽑지 못했습니다. SRM에서 원문을 직접 확인해 주세요.</EmptyState>;
  }
  const status = notice.requiredDocsStatus;
  if (status === null || status === "PENDING") {
    return <EmptyState title="필요서류를 분석하는 중입니다">분석이 끝나면 여기에 목록이 나옵니다. 그동안은 아래 원본 문서에서 제출서류 항목을 확인해 주세요.</EmptyState>;
  }
  return <EmptyState title="제출서류를 찾지 못했습니다">원문에서 제출서류 항목을 자동으로 찾지 못했습니다. 아래 원본 문서에서 직접 확인해 주세요.</EmptyState>;
}

export default function DocsTab({ notice }) {
  const { docStatuses, setDocStatus } = useAppState();
  const statuses = docStatuses(notice.id);
  const statusOf = (d) => statuses[d.name] ?? "todo";
  const docs = notice.requiredDocs;
  const criteriaMissing = notice.documents.criteria.status !== "OK";

  if (docs.length === 0) {
    return (
      <>
        <section className="card">
          <EmptyDocs notice={notice} />
        </section>
        {notice.status !== "CANCELLED" && <Attachments notice={notice} />}
      </>
    );
  }

  // 진행률은 필수 서류 기준. 택1 묶음은 하나로 세고, 그중 하나라도 준비면 준비. '해당 없음'은 분모에서 뺀다.
  const required = toUnits(docs.filter((d) => d.requirement === "REQUIRED")).filter((u) => !u.every((d) => statusOf(d) === "na"));
  const readyCount = required.filter((u) => u.some((d) => statusOf(d) === "ready")).length;
  const checkCount = docs.filter((d) => statusOf(d) === "check").length;
  const pct = required.length ? Math.round((readyCount / required.length) * 100) : 0;
  const unverified = docs.filter((d) => d.needsCheck).length;
  // 제출처는 서류마다 다를 때만 보여 준다 (모두 계약부서면 줄마다 같은 말이 반복된다)
  const showSubmitTo = new Set(docs.map((d) => d.submitTo)).size > 1;

  const known = new Set(STAGES.map((s) => s.id));
  const sections = [...STAGES, OTHER_STAGE]
    .map((stage) => ({
      stage,
      list: docs
        .filter((d) => (stage === OTHER_STAGE ? !known.has(d.stage) : d.stage === stage.id))
        .sort((a, b) => a.position - b.position),
    }))
    .filter((s) => s.list.length);

  const renderDoc = (d) => {
    const st = statusOf(d);
    const req = REQUIREMENT[d.requirement] ?? REQUIREMENT.REQUIRED;
    return (
      <li key={d.key} className={`doc-${st}`}>
        <div className="doc-row">
          <div className="doc-title">
            <span className="doc-name">{d.name}</span>
            <span className={`badge ${req.cls}`}>{req.label}</span>
            {d.needsCheck && <span className="badge badge-warn doc-verify">원문 확인 필요</span>}
          </div>
          <StatusPicker name={d.name} value={st} onChange={(v) => setDocStatus(notice.id, d.name, v)} />
        </div>
        {(d.condition || d.validity || (showSubmitTo && d.submitTo)) && (
          <dl className="doc-info">
            {d.condition && <div><dt>조건</dt><dd>{d.condition}</dd></div>}
            {d.validity && <div><dt>유효기간</dt><dd>{d.validity}</dd></div>}
            {showSubmitTo && d.submitTo && <div><dt>제출처</dt><dd>{SUBMIT_TO[d.submitTo] ?? d.submitTo}</dd></div>}
          </dl>
        )}
        <Source text={d.source} />
      </li>
    );
  };

  return (
    <>
      <section className="card card-pad docs-progress" aria-labelledby="docs-title" data-reveal>
        <div className="card-head" style={{ marginBottom: 6 }}>
          <h2 id="docs-title" className="section-title">제출서류 체크리스트</h2>
          <button type="button" className="btn btn-sm no-print" onClick={() => window.print()}>🖨 인쇄</button>
        </div>
        <p className="small docs-count" aria-live="polite">
          <span>필수 서류 <strong className="num">{readyCount}</strong> / <span className="num">{required.length}</span>개 준비 <span className="muted">({pct}%)</span></span>
          {checkCount > 0 && <span className="badge badge-warn">확인 필요 {checkCount}건</span>}
        </p>
        <div className="progress" role="progressbar" aria-valuemin={0} aria-valuemax={100} aria-valuenow={pct} aria-label="필수 서류 준비율">
          <span style={{ width: `${pct}%` }} />
        </div>
        <p className="xsmall muted" style={{ marginTop: 8 }}>
          진행률은 필수 서류만 셉니다(해당 시·선택 서류와 &lsquo;해당 없음&rsquo;은 제외, 택1 묶음은 하나로 셈). 상태는 이 브라우저에만 저장되는 개인 메모이며, SRM 제출 완료나 기관 승인을 뜻하지 않습니다.
        </p>
      </section>

      {(notice.requiredDocsStatus === "FAILED" || notice.requiredDocsStatus === "PENDING" || unverified > 0) && (
        <NoticeBox tone="warn" icon="!">
          {notice.requiredDocsStatus === "FAILED"
            ? "AI 보완 분석에 실패해 규칙으로 찾은 서류만 보입니다. "
            : notice.requiredDocsStatus === "PENDING"
              ? "규칙으로 먼저 찾은 목록입니다. AI 보완 분석이 끝나면 더 채워질 수 있습니다. "
              : ""}
          <strong>빠지거나 잘못 잡힌 서류가 있을 수 있습니다.</strong> &lsquo;원문 확인 필요&rsquo; 서류는 원문 근거를 눌러 같이 확인하세요.
        </NoticeBox>
      )}

      {criteriaMissing && (
        <NoticeBox tone="warn" icon="!">
          적격심사기준을 확보하지 못해 <strong>적격심사 서류가 빠져 있을 수 있습니다.</strong> 원문에서 꼭 확인하세요.
        </NoticeBox>
      )}

      {sections.map(({ stage, list }) => (
        <section key={stage.id} data-reveal className="card card-pad" aria-labelledby={`stage-${stage.id}`}>
          <h3 id={`stage-${stage.id}`} className="section-title">
            {stage.term ? <Term term={stage.term}>{stage.title}</Term> : stage.title}
            <span className="muted small num">{list.filter((d) => statusOf(d) === "ready").length}/{list.length} 준비</span>
          </h3>
          {stage.desc && <p className="section-desc">{stage.desc}</p>}
          <ul className="doc-list">
            {toUnits(list).map((unit) =>
              unit.length === 1 && !unit[0].altGroup ? (
                renderDoc(unit[0])
              ) : (
                <li key={`alt-${unit[0].altGroup}`} className="doc-alt">
                  <p className="doc-alt-head">이 중 하나만 내면 됩니다</p>
                  <ul className="doc-list">{unit.map(renderDoc)}</ul>
                </li>
              ),
            )}
          </ul>
        </section>
      ))}

      <Attachments notice={notice} />
    </>
  );
}
