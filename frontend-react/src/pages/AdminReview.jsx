import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { Link, useSearchParams } from "react-router-dom";
import { downloadAttachment, fetchAdminReview, fetchAdminReviewHistory, fetchAdminReviewRun, fetchAdminReviews, fetchEvaluation, publishAdminReview, restoreAdminReview, saveAdminReview, uploadAdminAttachment } from "../api/client.js";
import { EmptyState, NoticeBox, useEscape } from "../components/ui.jsx";
import { fullDateTime, shortDateTime } from "../lib/format.js";
import { useLeaveGuard } from "../lib/leaveGuard.js";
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
  preflight_failed: "AI 호출 전 확인 실패",
  api_failed: "AI 호출 오류",
  error: "AI 호출 오류",
  invalid_response: "AI 응답 형식 오류",
  validation_failed: "AI 결과 검증 실패",
  waiting: "오늘 호출 한도",
  empty: "결과 0개",
  save_failed: "저장 검사 실패",
  already_reviewed: "이미 관리자가 검토함",
  failed: "실패",
};
/* AI 실패 사유(백엔드 ai/llm_evaluation.py·llm_documents.py 의 영어 문구) → 한국어 설명. 원문은 옆에 그대로 둔다 */
const REASON_KO = [
  // 배점 구조·점수
  ["FULL parent row must be a GROUP", "하위 항목이 묶음(GROUP)이 아닌 행 아래에 달려 있음"],
  ["Invalid FULL row hierarchy", "배점 행의 상위·하위 연결이 잘못됨"],
  ["An evaluation item exceeds its parent score cap", "하위 항목 점수가 상위 항목 배점을 넘음"],
  ["Extracted scores do not match the stated total", "항목 점수 합이 문서에 적힌 총점과 다름"],
  ["Full extraction incomplete; draft cannot be saved", "배점표를 끝까지 뽑지 못해 초안을 저장하지 않음"],
  ["FORMULA row needs a formula", "산식 행에 산식이 없음"],
  ["Pass score requires a numeric threshold", "기준점수 행에 숫자 기준점수가 없음"],
  ["Invalid max_score", "배점 값이 잘못됨"],
  ["Unknown evaluation type", "알 수 없는 배점 종류"],
  ["parameters must be a JSON object string", "설정값 형식이 잘못됨"],
  ["Rounding mode and precision must be specified together", "반올림 방식과 자릿수가 함께 있어야 함"],
  ["Rounding rule must be supported by the quoted text", "반올림 규칙이 근거 문장에 없음"],
  ["Rounding precision does not match the quoted digit", "반올림 자릿수가 근거 문장과 다름"],
  // 금액 구간
  ["An explicitly quoted price band must be supplied", "원문에 있는 금액 구간을 넣지 않음"],
  ["Evaluation rule is outside the notice's estimated price range", "배점 기준이 이 공고의 추정가격 구간과 맞지 않음"],
  ["Price band does not match the quoted amount or boundary", "금액 구간이 근거 문장의 금액·경계와 다름"],
  ["Price band requires won amounts and explicit boundary inclusivity", "금액 구간에 원 단위 금액과 이상·미만 구분이 필요함"],
  ["Price band requires a quote from the source", "금액 구간에 원문 근거가 없음"],
  ["Price band requires a bound", "금액 구간에 경계 금액이 없음"],
  ["Price band has an empty range", "금액 구간 범위가 비어 있음"],
  ["Invalid price band", "금액 구간이 잘못됨"],
  // 근거
  ["Source quote is not in the original document", "근거 인용문이 원문 글자와 일치하지 않음"],
  ["Source quote does not occur in original", "근거 인용문이 원문 글자와 일치하지 않음"],
  ["REVIEW source quote not found; inspect original before LLM", "확인할 행의 근거 문장을 원문에서 찾지 못함"],
  ["Name and source evidence required", "항목 이름이나 근거가 없음"],
  ["Invalid source attachment", "근거 첨부 번호가 잘못됨"],
  ["Unknown source attachment", "근거 첨부 번호가 잘못됨"],
  ["Not all source documents were covered", "원문 첨부를 모두 읽지 않음"],
  ["Invalid covered attachment IDs", "읽은 첨부 번호가 잘못됨"],
  ["LLM cannot verify its own result", "AI가 스스로 '확인됨'으로 표시함"],
  // 서류
  ["Document name must be a concise single item", "서류 이름에 여러 서류가 묶여 있음"],
  ["Invalid requirement type", "필수 여부 값이 잘못됨"],
  ["Invalid stage or department", "제출 단계나 제출처가 잘못됨"],
  ["Supervisor stage/department mismatch", "감독부서 제출 단계와 제출처가 맞지 않음"],
  ["Invalid item fields", "서류 항목 칸이 잘못됨"],
  ["items must be an array", "서류 목록 형식이 잘못됨"],
  // 원문·대상
  ["No readable source; reparse or OCR before LLM", "읽을 수 있는 원문이 없음, 다시 읽기나 OCR 필요"],
  ["No readable criteria document", "읽을 수 있는 적격심사 기준서가 없음"],
  ["Readable notice and criteria are required for LLM drafts", "공고문과 기준서를 둘 다 읽어야 함"],
  ["Both NOTICE and CRITERIA documents are needed", "공고문과 기준서가 둘 다 필요함"],
  ["Missing/empty source content", "원문 내용이 비어 있음"],
  ["Missing readable source", "읽을 수 있는 원문이 없음"],
  ["No attachments for notice", "첨부파일이 없음"],
  ["LLM input exceeds the configured size limit", "원문이 너무 길어 AI에 보낼 수 없음"],
  ["Input exceeds --max-chars", "원문이 너무 길어 AI에 보낼 수 없음"],
  ["Existing LLM or user edits require manual review", "이미 AI·관리자가 고친 행이 있어 직접 검토 필요"],
  ["Existing rows have no REVIEW item; inspect parser result", "확인할 행이 없음, 규칙 추출 결과 점검 필요"],
  ["Notice is not marked for evaluation LLM fallback", "AI 초안 대상 공고가 아님"],
  ["Human-reviewed notice is protected", "관리자가 검토한 공고라 덮어쓰지 않음"],
  ["Source or parser results changed during LLM call", "AI가 작업하는 동안 원문이 바뀜"],
  ["Source changed during extraction", "AI가 작업하는 동안 원문이 바뀜"],
  ["Draft does not match current notice, mode, and source version", "초안이 지금 공고·원문 버전과 맞지 않음"],
  ["LLM did not cover every REVIEW row", "확인할 행을 모두 처리하지 않음"],
  ["REVIEW may update each existing REVIEW row once", "확인할 행을 잘못 고침"],
  ["REVIEW cannot change the target row category", "확인할 행의 분류를 바꿈"],
  // 응답·호출
  ["Model returned no items", "AI가 항목을 하나도 내지 않음"],
  ["Model refused extraction", "AI가 추출을 거부함"],
  ["Incomplete/failed response", "AI 응답이 중간에 끊기거나 실패함"],
  ["Response has no structured output", "AI 응답에 정해진 형식의 결과가 없음"],
  ["OpenAI response was not valid JSON", "AI 응답 형식이 깨짐"],
  ["Invalid provider response", "AI 응답 형식이 깨짐"],
  ["Invalid LLM result", "AI 결과 형식이 잘못됨"],
  ["Invalid extraction object", "AI 결과 형식이 잘못됨"],
  ["Invalid issues", "AI 결과 형식이 잘못됨"],
  ["Invalid rows", "AI 결과 형식이 잘못됨"],
  ["Invalid row fields", "AI 결과 형식이 잘못됨"],
  ["OpenAI connection failed", "AI 서버에 연결하지 못함"],
  ["Ollama connection failed", "AI 서버에 연결하지 못함"],
  ["OPENAI_API_KEY is required", "서버에 AI 키가 설정되지 않음"],
  ["Set OPENAI_API_KEY", "서버에 AI 키가 설정되지 않음"],
];
const REASON_KO_RE = [
  [/(OpenAI|Ollama) HTTP 429/, "AI 호출이 너무 많아 거절됨, 잠시 뒤 다시 시도"],
  [/(OpenAI|Ollama) HTTP 5\d\d/, "AI 서버 오류"],
  [/(OpenAI|Ollama) HTTP \d+/, "AI 호출이 거절됨"],
  [/Missing \w+/, "필요한 칸이 비어 있음"],
  [/Invalid \w+/, "값이 잘못됨"],
];
const reasonKo = (t) => {
  if (!t || /[가-힣]/.test(t)) return ""; // 이미 한국어면 그대로
  return REASON_KO.find(([en]) => t.includes(en))?.[1] ?? REASON_KO_RE.find(([re]) => re.test(t))?.[1] ?? "";
};
/** 영어 사유에 한국어 설명을 붙인다: "한국어 설명 (원문)". short 면 한국어만 (설명이 없으면 원문) */
const withKo = (t, short = false) => {
  const ko = reasonKo(t);
  return ko ? (short ? ko : `${ko} (${t})`) : t;
};
/** 실패 사유. 목록은 짧게(short: 한국어만), 상세는 영어 원문까지 */
const llmWhy = (llm, short = false) => (llm?.state === "FAILED" ? [AI_STATUS[llm.ai_status] ?? llm.ai_status, withKo(llm.reason, short)].filter(Boolean).join(" · ") : "");
const llmPending = (llm) => llm?.state === "QUEUED" || llm?.state === "RUNNING";
/** 검증 실패 이유·AI 확인 사항 1건 (문자열 또는 {message|reason}) → 한국어 설명 붙인 글.
 *  "버린 항목: <영어 사유>"처럼 한국어 머리말이 붙어 있으면 뒤 사유에 설명을 붙인다 */
const noteText = (x) => {
  const t = typeof x === "string" ? x : x.message ?? x.reason ?? JSON.stringify(x);
  const m = t.match(/^([가-힣 ]+: )(.+)$/s);
  return m ? m[1] + withKo(m[2]) : withKo(t);
};
const POLL_MS = 15000; // 대기·생성 중이면 이 간격으로 다시 조회

/* AI 초안에 필요한 원문 상태 (#190, 백엔드 source). AI 실패와 따로 본다 */
const DOC_KINDS = { CRITERIA: "적격심사기준", NOTICE: "공고문" };
const SOURCE_STATE = {
  READ: "읽음",
  UNREADABLE: "받았지만 읽지 못함 (깨진 파일, 공고 담당자 문의)",
  DOWNLOAD_FAILED: "SRM에 게시는 되었으나 첨부파일 다운 불가",
  MISSING: "첨부 없음",
  PENDING: "아직 확인 전 (다음 수집에서 다시 받음)",
};
const UPLOAD_EXT = /\.(hwp|hwpx|pdf)$/i;
const UPLOAD_MAX = 20 * 1024 * 1024;
const COLLECTING = "현재 수집중인 공고이므로 수정이 불가합니다. 수집이 끝난 뒤에 확인해주세요.";
const NO_ANSWERS = { sameNotice: "", latest: "" };
const UPLOAD_RESULT = {
  EXTRACTING: "올린 기준서에서 배점을 추출하는 중입니다. 끝날 때까지 다시 받지 않습니다.",
  COMPLETE: "배점 추출이 정상적으로 완료되어 올린 기준서는 자동 재수집 대상에서 제외됐습니다.",
  INCOMPLETE: "올린 기준서에서 배점 추출을 완료하지 못해 다음 수집에서 SRM 기준서를 다시 받습니다.",
  SRM_RECEIVED: "SRM 기준서를 받아, 올렸던 기준서는 더 쓰지 않습니다.",
};

/** 기준서를 올리기 전 확인 질문 (예/아니오, 처음에는 고르지 않음) */
function YesNo({ name, question, value, onChange }) {
  return (
    <fieldset className="xsmall arv-confirm">
      <legend>{question}</legend>
      {[["yes", "예"], ["no", "아니오"]].map(([v, label]) => (
        <label key={v}>
          <input type="radio" name={name} checked={value === v} onChange={() => onChange(v)} /> {label}
        </label>
      ))}
    </fieldset>
  );
}

/** 원문 파일 올리기 (source.can_upload일 때만). 올리면 서버가 본문을 읽고 AI 초안을 다시 만든다.
 *  올린 뒤에는 원문 상태가 바뀌어 이 칸이 사라질 수 있어 완료 안내는 부모(onUploaded)가 보여 준다 */
function SourceUpload({ no, source, onUploaded, blocked, reuploadCriteria }) {
  const kinds = Object.keys(DOC_KINDS).filter((k) => source[k]);
  const missing = kinds.find((k) => source[k] === "DOWNLOAD_FAILED" || source[k] === "MISSING");
  const [docKind, setDocKind] = useState(reuploadCriteria ? "CRITERIA" : (missing ?? kinds[0] ?? "CRITERIA"));
  const [file, setFile] = useState(null);
  const [st, setSt] = useState({ busy: false, error: "" });
  const [answers, setAnswers] = useState(NO_ANSWERS);
  const inputRef = useRef(null);
  const criteria = docKind === "CRITERIA";
  const confirmed = !criteria || (answers.sameNotice === "yes" && answers.latest === "yes");
  const answer = (key) => (v) => setAnswers((a) => ({ ...a, [key]: v }));
  const submit = async () => {
    if (!file) return setSt({ busy: false, error: "올릴 파일을 먼저 고르세요." });
    if (!UPLOAD_EXT.test(file.name)) return setSt({ busy: false, error: "hwp·hwpx·pdf 파일만 올릴 수 있습니다." });
    if (file.size > UPLOAD_MAX) return setSt({ busy: false, error: "파일이 너무 큽니다 (최대 20MB)." });
    if (criteria && !window.confirm("이번 업로드로 배점 추출에 성공하면 이 기준서는 자동 재수집 대상에서 제외됩니다. 업로드하시겠습니까?")) return undefined;
    setSt({ busy: true, error: "" });
    onUploaded(null);
    try {
      const r = await uploadAdminAttachment(no, docKind, file, criteria ? answers : undefined);
      setAnswers(NO_ANSWERS);
      setFile(null);
      if (inputRef.current) inputRef.current.value = "";
      setSt({ busy: false, error: "" });
      onUploaded(r);
    } catch (e) {
      setSt({ busy: false, error: e.message });
    }
  };
  return (
    <div className="arv-upload">
      <h4 className="small">원본 파일 올리기</h4>
      <p className="xsmall muted">SRM에서 받은 파일을 올리면 AI 초안을 다시 만듭니다.</p>
      <Choice value={docKind} options={DOC_KINDS} onChange={(k) => { setDocKind(k); setAnswers(NO_ANSWERS); }} label="올릴 원문 종류" />
      <input
        ref={inputRef}
        type="file"
        accept=".hwp,.hwpx,.pdf"
        aria-label="올릴 원문 파일"
        className="xsmall"
        onChange={(e) => {
          setFile(e.target.files?.[0] ?? null);
          setAnswers(NO_ANSWERS); // 파일을 바꾸면 다시 확인
          setSt({ busy: false, error: "" });
        }}
      />
      <p className="xsmall muted">hwp·hwpx·pdf, 최대 20MB</p>
      {criteria && (
        <>
          <p className="xsmall">배점 추출이 정상적으로 완료되면 이 기준서는 자동 재수집 대상에서 제외됩니다. 잘못된 자료를 올리면 사용자에게 부정확한 배점이 표시될 수 있으니 아래 항목을 확인해 주세요.</p>
          <YesNo name="same-notice" question={`기준서의 공고번호가 ${no}와 일치하나요?`} value={answers.sameNotice} onChange={answer("sameNotice")} />
          <YesNo name="latest" question="SRM에 게시된 최신 기준서가 맞나요?" value={answers.latest} onChange={answer("latest")} />
        </>
      )}
      <button type="button" className="btn btn-sm btn-primary" onClick={submit} disabled={st.busy || blocked || !confirmed}>{st.busy ? "올리는 중…" : "올리기"}</button>
      {st.error && <p className="xsmall arv-llm-why" role="alert">{st.error}</p>}
    </div>
  );
}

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
  const notes = [...(llm.validation_errors ?? []), ...(llm.issues ?? [])].map(noteText);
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
  // 목록 검색어(q)·상태 필터(st)는 주소에 둔다: 공고를 열었다 목록으로 돌아와도 유지된다
  const withParams = (patch, replace = false) => {
    const next = new URLSearchParams(params);
    Object.entries(patch).forEach(([k, v]) => (v ? next.set(k, v) : next.delete(k)));
    setParams(next, { replace });
  };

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
          <button key={k.id} type="button" aria-pressed={kind === k.id} data-leave={no ? "" : undefined} onClick={() => setParams({ kind: k.id })}>{k.label}</button>
        ))}
      </div>
      {no ? (
        <ReviewDetail key={`${kind}-${no}`} kind={kind} no={no} onBack={() => withParams({ no: "" })} />
      ) : (
        <ReviewList
          kind={kind}
          q={params.get("q") ?? ""}
          st={params.get("st") ?? ""}
          onFilter={(patch, replace) => withParams(patch, replace)}
          onOpen={(n) => withParams({ no: n })}
        />
      )}
    </div>
  );
}

// 목록 상태 필터 (st). 빈 값은 모두
const LIST_FILTERS = [
  { id: "", label: "모두", test: () => true },
  { id: "TODO", label: "검토 전", test: (r) => r.status === "TODO" },
  { id: "DRAFT", label: "임시 저장", test: (r) => r.status === "DRAFT" },
  { id: "PUBLISHED", label: "반영됨", test: (r) => r.status === "PUBLISHED" },
  { id: "LLM_FAILED", label: "AI 실패", test: (r) => r.llm?.state === "FAILED" },
  { id: "NO_SOURCE", label: "원문 없음", test: (r) => r.source?.can_upload === true },
];

function ReviewList({ kind, q, st, onFilter, onOpen }) {
  const [data, setData] = useState({ loading: true, error: "", reviews: [] });
  const [tick, setTick] = useState(0);
  useEffect(() => {
    let alive = true;
    if (tick === 0) setData((d) => ({ ...d, loading: true, error: "" }));
    fetchAdminReviews(kind)
      .then((r) => alive && setData({ loading: false, error: "", reviews: r.reviews }))
      // 다시 조회가 실패하면 보던 목록 유지. 새 객체로 바꿔 아래에서 다음 조회를 다시 예약한다 (#175)
      .catch((e) => alive && setData((d) => (tick === 0 ? { loading: false, error: e.message, reviews: [] } : { ...d })));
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
  }, [pending, data]);

  if (data.error) return <NoticeBox tone="danger" icon="!">{data.error}</NoticeBox>;
  if (data.loading) return <div className="card card-pad"><div className="skeleton" style={{ height: 120 }} /></div>;
  if (!data.reviews.length) return <div className="card"><EmptyState title="검토할 공고가 없습니다">규칙으로 만들지 못했거나 AI 초안 대상이 된 공고가 생기면 여기에 나옵니다.</EmptyState></div>;

  const llmCount = (s) => data.reviews.filter((r) => r.llm?.state === s).length;
  const filter = LIST_FILTERS.find((f) => f.id === st) ?? LIST_FILTERS[0];
  const words = q.trim().toLowerCase();
  const shown = data.reviews.filter((r) => filter.test(r) && (!words || `${r.notice_no} ${r.title}`.toLowerCase().includes(words)));
  return (
    <section className="card arv-list" aria-label="검토 대상 공고">
      <div className="arv-filter">
        <input
          className="input input-sm"
          type="search"
          placeholder="공고번호·공고명 검색"
          aria-label="검토 공고 검색"
          value={q}
          onChange={(e) => onFilter({ q: e.target.value }, true)}
        />
        <div className="arv-filter-chips" role="group" aria-label="상태 필터">
          {LIST_FILTERS.map((f) => (
            <button key={f.id || "all"} type="button" className="arv-chip" aria-pressed={filter.id === f.id} onClick={() => onFilter({ st: f.id }, true)}>
              {f.label} <span className="num">{data.reviews.filter(f.test).length}</span>
            </button>
          ))}
        </div>
      </div>
      {data.reviews.some((r) => r.llm) && (
        <p className="small arv-count">
          <span className="arv-count-llm">
            AI 초안: 대기 <span className="num">{llmCount("QUEUED")}</span> · 생성 중 <span className="num">{llmCount("RUNNING")}</span> · 완료 <span className="num">{llmCount("DONE")}</span> · 실패 <span className="num">{llmCount("FAILED")}</span>
          </span>
        </p>
      )}
      {!shown.length && (
        <p className="small muted arv-none">
          조건에 맞는 공고가 없습니다.{" "}
          <button type="button" className="btn btn-sm" onClick={() => onFilter({ q: "", st: "" }, true)}>조건 지우기</button>
        </p>
      )}
      <ul>
        {shown.map((r) => (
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
                {r.llm?.state === "FAILED" && <><br /><span className="arv-llm-why">AI 실패: {llmWhy(r.llm, true) || "사유 없음"}</span></>}
                {r.source?.can_upload && <><br /><span className="arv-source-note">원문 없음 · 상세에서 원본 파일 올리기</span></>}
              </span>
            </button>
          </li>
        ))}
      </ul>
    </section>
  );
}

/** 화면이 연 원문·초안 버전이 지금과 달라 거부된 경우 (서버 400, 문구에 새로고침 안내가 있다, #203) */
const isStale = (e) => e?.status === 400 && /새로고침/.test(e.message ?? "");

function ReviewDetail({ kind, no, onBack }) {
  const [rv, setRv] = useState(null);
  const [items, setItems] = useState([]);
  const [dirty, setDirty] = useState(false);
  const [state, setState] = useState({ busy: "", error: "", done: "" });
  const [fresh, setFresh] = useState(null); // 편집 중에 도착한 서버 초안 (#175)
  const [uploadMsg, setUploadMsg] = useState(""); // 원문 올리기 완료 안내 (#190)
  useLeaveGuard(dirty); // 저장하지 않고 나가면 묻는다
  // 저장·반영·불러오기를 시작하고 끝낼 때마다 올린다. 그 전에 보낸 조회의 응답은 늦게 와도 버린다 (#175 리뷰)
  const epoch = useRef(0);
  const bump = () => { epoch.current += 1; };
  const rvRef = useRef(null);
  rvRef.current = rv;

  const load = useCallback(() => {
    setState({ busy: "", error: "", done: "" });
    epoch.current += 1;
    const e = epoch.current;
    fetchAdminReview(kind, no)
      .then((r) => {
        if (e !== epoch.current) return;
        setRv(r);
        setItems(r.draft ?? []);
        setDirty(false);
        setFresh(null);
        setUploadMsg("");
      })
      .catch((e) => setState({ busy: "", error: e.message, done: "" }));
  }, [kind, no]);
  useEffect(() => load(), [load]);
  // AI 초안 대기·생성 중이면 다시 조회한다 (#175).
  // 편집하지 않았으면 받은 상태·초안을 편집기에 그대로 넣고, 편집 중이면 편집은 두고 새 초안이 있다고만 알린다
  const keepLocal = useRef(false);
  keepLocal.current = dirty || Boolean(state.busy);
  const pendingLlm = llmPending(rv?.llm);
  // 원문을 올린 뒤 새 AI 실행이 보일 때까지도 다시 조회한다 (#190). 값: 올리기 전 마지막 실행 번호
  const [awaitRun, setAwaitRun] = useState(undefined);
  const waiting = awaitRun !== undefined;
  useEffect(() => {
    if (!pendingLlm && !waiting) return undefined;
    const t = setInterval(() => {
      const e = epoch.current;
      fetchAdminReview(kind, no)
        .then((r) => {
          if (e !== epoch.current) return; // 조회 중에 저장·반영·불러오기가 있었음
          if ((r.llm?.run_id ?? null) !== awaitRun) setAwaitRun(undefined); // 새 실행이 생기면 위 대기·생성 중 조회로 넘어간다
          if (!keepLocal.current) {
            setRv(r);
            setItems(r.draft ?? []);
            return;
          }
          setRv((cur) => (cur ? { ...cur, llm: r.llm } : cur));
          // AI 초안은 성공(DONE)했을 때만 서버 초안으로 저장된다. 실패는 위 AI 상태에만 보인다
          if (r.llm?.state === "DONE" && r.draft_source === "LLM" && r.updated_at !== rvRef.current?.updated_at) setFresh(r);
        })
        .catch(() => {});
    }, POLL_MS);
    return () => clearInterval(t);
  }, [pendingLlm, waiting, awaitRun, kind, no]);
  useEffect(() => {
    if (!waiting) return undefined;
    const t = setTimeout(() => setAwaitRun(undefined), 5 * 60 * 1000); // 5분 지나도 안 보이면 그만 (새로고침으로 확인)
    return () => clearTimeout(t);
  }, [waiting]);
  // 올린 뒤 시작된 AI 실행이 끝나면 '만드는 중' 안내를 지운다 (결과는 위 AI 상태 안내에 나온다)
  const uploadRun = useRef(undefined);
  useEffect(() => {
    const llm = rv?.llm;
    if (uploadRun.current === undefined || !llm || llm.run_id === uploadRun.current || llmPending(llm)) return;
    uploadRun.current = undefined;
    setUploadMsg("");
  }, [rv?.llm]);
  // 원문을 올리면 첨부·원문 상태를 다시 받는다. 편집 중이면 편집은 그대로 둔다
  const uploaded = (res) => {
    if (!res) return setUploadMsg(""); // 다시 올리기 시작
    const name = DOC_KINDS[res.doc_kind] ?? res.doc_kind;
    setUploadMsg(
      res.drafting
        ? `${name}을 올렸습니다. AI 초안 만드는 중 (1~2분), 끝나면 자동으로 바뀝니다.`
        : `${name}을 올렸습니다.${res.read_status && res.read_status !== "SUCCESS" ? " 본문을 읽지 못해 AI 초안은 만들지 않았습니다." : ""}`,
    );
    if (res.drafting) {
      setAwaitRun(rv?.llm?.run_id ?? null);
      uploadRun.current = rv?.llm?.run_id ?? null;
    }
    const e = epoch.current;
    fetchAdminReview(kind, no)
      .then((r) => {
        if (e !== epoch.current) return;
        if (keepLocal.current) {
          // 편집 내용과 함께 원문·초안 버전도 유지한다. 새 원문 버전으로 기존 편집을 저장하면 안 된다.
          setRv((cur) => cur && { ...cur, llm: r.llm, source: r.source, criteria_upload: r.criteria_upload,
            collecting: r.collecting, rule_review_reason: r.rule_review_reason });
          if (r.source_version !== rvRef.current?.source_version) {
            setState((s) => ({ ...s, stale: true,
              error: "첨부 원문이 바뀌었습니다. 다시 불러와 새 원문과 초안을 확인해 주세요." }));
          }
          return;
        }
        setRv(r);
        setItems(r.draft ?? []);
      })
      .catch((e) => setState((s) => ({ ...s, error: e.message })));
  };
  const takeFresh = () => {
    if (!window.confirm("서버의 새 초안으로 바꿀까요? 저장하지 않은 편집 내용은 사라집니다.")) return;
    bump();
    setRv(fresh);
    setItems(fresh.draft ?? []);
    setDirty(false);
    setFresh(null);
  };

  // 버전이 달라 거부된 뒤 새 원문·초안을 다시 받는다. 편집 중이면 사라진다고 묻는다
  const reloadStale = () => {
    if (dirty && !window.confirm("다시 불러오면 저장하지 않은 편집 내용은 사라집니다. 다시 불러올까요?")) return;
    load();
  };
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
    bump();
    try {
      const r = await saveAdminReview(kind, no, items, rv.source_version); // 화면이 연 원문 버전 (#203)
      bump();
      setRv(r);
      setItems(r.draft ?? []);
      setDirty(false);
      setFresh(null); // 저장하면 서버 초안이 이 편집본으로 바뀐다
      setState({ busy: "", error: "", done: "임시 저장했습니다. 아직 사용자 화면에는 나가지 않습니다." });
    } catch (e) {
      setState({ busy: "", error: e.message, done: "", stale: isStale(e) });
    }
  };
  const publish = async () => {
    if (!window.confirm("이 내용을 서버에 반영할까요? 사용자 화면에 바로 나갑니다.")) return;
    setState({ busy: "publish", error: "", done: "" });
    bump();
    try {
      // 화면이 보여 주는 원문·초안 버전. 다른 탭 저장·AI 초안·정정공고로 바뀌었으면 서버가 거부한다 (#203)
      const r = await publishAdminReview(kind, no, { sourceVersion: rv.source_version, draftVersion: rv.draft_version });
      bump();
      setRv(r);
      setItems(r.draft ?? []);
      setState({ busy: "", error: "", done: "서버에 반영했습니다. 사용자 화면에 바로 나갑니다." });
    } catch (e) {
      setState({ busy: "", error: e.message, done: "", stale: isStale(e) });
    }
  };
  // 저장된 AI 초안으로 편집본을 되돌린다. 공개 목록은 다시 반영할 때까지 그대로 (#141)
  const restore = async (run) => {
    const ask = [
      dirty && "저장하지 않은 변경이 있습니다. 불러오면 지금 편집한 내용은 사라집니다.",
      `AI 초안 #${run.run_id} (${run.item_count}개)를 편집본으로 불러올까요?`,
      "지금 사용자에게 보이는 목록은 '서버 반영'을 누르기 전까지 그대로입니다.",
    ].filter(Boolean).join("\n\n");
    if (!window.confirm(ask)) return;
    setState({ busy: "restore", error: "", done: "" });
    bump();
    try {
      const r = await restoreAdminReview(kind, no, run.run_id);
      bump();
      setRv(r);
      setItems(r.draft ?? []);
      setDirty(false);
      setFresh(null);
      setState({ busy: "", error: "", done: `AI 초안(#${run.run_id})을 편집본으로 불러와 임시 저장했습니다. 원문과 비교해 확인한 뒤 '서버 반영'을 눌러야 사용자 화면이 바뀝니다.` });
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
        <button type="button" className="btn btn-sm" data-leave onClick={onBack}>← 목록으로</button>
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
      <HistoryPanel
        kind={kind}
        no={no}
        version={[rv.updated_at, rv.published_at, rv.llm?.run_id, rv.llm?.state].join("|")}
        busy={Boolean(state.busy) || rv.collecting}
        onRestore={restore}
      />

      {rv.collecting && <NoticeBox tone="warn" icon="!">{COLLECTING}</NoticeBox>}

      {fresh && (
        <NoticeBox tone="warn" icon="!">
          편집하는 동안 AI 초안 만들기가 끝나 서버에 새 초안이 있습니다. 지금 편집 내용은 그대로 두었습니다.{" "}
          <button type="button" className="btn btn-sm" onClick={takeFresh} disabled={Boolean(state.busy)}>새 초안으로 바꾸기</button>{" "}
          <button type="button" className="btn btn-sm" onClick={() => setFresh(null)}>닫기</button>
        </NoticeBox>
      )}
      {rv.draft_outdated && (
        <NoticeBox tone="warn" icon="!">이 초안은 정정 전 원문으로 작성됐습니다. 새 원문과 비교해 고치거나, 새 원문으로 만든 AI 초안을 불러온 뒤 저장하세요.</NoticeBox>
      )}
      {!rv.rule_review_reason && rv.published_at && rv.has_current_approval === false ? (
        <NoticeBox tone="warn" icon="!">반영한 뒤 첨부 원문이 바뀌었습니다. 다시 반영할 때까지 사용자에게는 &lsquo;관리자 검토 중&rsquo;으로 보입니다.</NoticeBox>
      ) : rv.status === "DRAFT" && rv.published_at && (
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
                    <span className="xsmall muted">{DOC_KINDS[a.doc_kind] ?? a.doc_kind} · #{a.id}{a.source === "ADMIN_UPLOAD" && " · 관리자 업로드"}</span>
                    <span>{a.filename}</span>
                  </button>
                </li>
              ))}
            </ul>
          ) : (
            <p className="small muted">받아 둔 첨부파일이 없습니다.</p>
          )}
          {rv.source && (
            <ul className="arv-source xsmall" aria-label="원문 상태">
              {Object.keys(DOC_KINDS).filter((k) => rv.source[k]).map((k) => (
                <li key={k} className={rv.source[k] === "READ" ? "" : "is-bad"}>
                  <strong>{DOC_KINDS[k]}</strong> {SOURCE_STATE[rv.source[k]] ?? rv.source[k]}
                </li>
              ))}
            </ul>
          )}
          {uploadMsg && <p className="xsmall arv-upload-done" role="status">{uploadMsg}</p>}
          {rv.rule_review_reason === "save_failed" && (
            <NoticeBox tone="warn">배점 저장에 실패했습니다. 기준서를 확인한 뒤 다시 업로드해 주세요.</NoticeBox>
          )}
          {rv.rule_review_reason === "source_uncertain" && (
            <NoticeBox tone="warn">정정공고에 적용할 기준서를 확인하지 못했습니다. 최신 기준서를 확인한 뒤 올려 주세요.</NoticeBox>
          )}
          {rv.criteria_upload && !rv.rule_review_reason && (
            <p className="xsmall" role="status">
              {UPLOAD_RESULT[rv.criteria_upload.state]}
              {rv.criteria_upload.reason && ` 사유: ${rv.criteria_upload.reason}`}
            </p>
          )}
          {rv.source?.can_upload && <SourceUpload no={rv.notice_no} source={rv.source} onUploaded={uploaded}
            blocked={rv.collecting} reuploadCriteria={Boolean(rv.rule_review_reason)} />}
          <p className="xsmall muted">지금 사용자에게 보이는 {kind === "documents" ? "서류" : "배점 행"}: <span className="num">{rv.live?.length ?? 0}</span>개</p>
        </aside>

        <section className="card card-pad arv-editor" aria-label="편집">
          {kind === "documents" ? <DocEditor items={items} onChange={edit} noticeNo={rv.notice_no} title={rv.title} /> : <RuleEditor items={items} onChange={edit} noticeNo={rv.notice_no} title={rv.title} />}
        </section>
      </div>

      {state.error && (
        <NoticeBox tone="danger" icon="!">
          {state.error}
          {state.stale && <>{" "}<button type="button" className="btn btn-sm" onClick={reloadStale} disabled={Boolean(state.busy)}>다시 불러오기</button></>}
        </NoticeBox>
      )}
      {state.done && <NoticeBox tone="info">{state.done}</NoticeBox>}

      <div className="form-actions arv-actions">
        {dirty && <span className="small muted">저장하지 않은 변경이 있습니다.</span>}
        {rv.draft_outdated && <span className="small arv-outdated">정정 전 원문으로 쓴 초안</span>}
        <span className="spacer" />
        <button type="button" className="btn" onClick={load} disabled={Boolean(state.busy)}>되돌리기</button>
        <button type="button" className="btn" onClick={save} disabled={Boolean(state.busy) || !dirty || rv.collecting}>{state.busy === "save" ? "저장 중…" : "저장"}</button>
        <button
          type="button"
          className="btn btn-primary"
          onClick={publish}
          disabled={Boolean(state.busy) || dirty || rv.status === "TODO" || rv.collecting}
          title={dirty ? "먼저 저장하세요" : rv.status === "TODO" ? "저장한 초안이 없습니다" : undefined}
        >
          {state.busy === "publish" ? "반영 중…" : "서버 반영"}
        </button>
      </div>
    </div>
  );
}

/* ───────── AI 초안 기록: 최초 AI 초안 ↔ 최종 반영본 비교, 실행 목록과 불러오기 (#141, 백엔드 #140) ───────── */
const FIELD_LABELS = {
  name: "이름", stage: "제출 단계", submit_to: "제출처", requirement_type: "필수 여부", alternative_group: "대체 묶음",
  condition_note: "제출 조건", validity_note: "유효기간", source_attachment_id: "근거 첨부", source_location: "근거 위치",
  source_quote: "근거 인용", item_name: "항목 이름", category: "분류", rule_type: "종류", max_score: "배점",
  formula: "산식", parameters: "설정값", input_key: "입력값", rounding_digits: "반올림 자리", rounding_mode: "반올림 방식",
  attachment_id: "근거 첨부",
};
const FIELD_VALUES = { stage: STAGES, submit_to: SUBMIT_TO, requirement_type: REQUIREMENTS, category: CATEGORIES, rule_type: RULE_TYPES };

const itemLabel = (kind, it) =>
  kind === "documents"
    ? `${STAGES[it.stage] ?? it.stage ?? "-"} · ${it.name || "(이름 없음)"}`
    : `${CATEGORIES[it.category] ?? it.category ?? "-"} · ${it.item_name || "(이름 없음)"}`;

function fieldValue(field, v) {
  if (v == null || v === "") return "(없음)";
  if (typeof v === "boolean") return v ? "예" : "아니오";
  if (typeof v === "object") return JSON.stringify(v);
  return FIELD_VALUES[field]?.[v] ?? String(v);
}
/** 이력의 original_result(검증 전 AI 응답 그대로) → 항목 목록. 서류는 items, 배점은 rows */
const rawItems = (r) => {
  const list = r?.items ?? r?.rows;
  return Array.isArray(list) ? list : null;
};
const clip = (t, n = 80) => (t.length > n ? `${t.slice(0, n)}…` : t);

/** 실행의 AI 응답 분류 (#180, 백엔드 history runs[].response). 성공·실패는 state 배지로 따로 본다. 생성 중(pending)은 배지와 같아 빼고, 서버가 안 주면 "" */
function responseText(r) {
  const oc = r.original_count;
  switch (r.response) {
    case "none": return "AI 응답 없음";
    case "empty": return "AI가 항목을 찾지 못함";
    case "all_rejected": return `응답 ${oc}개 전부 검증 탈락`;
    case "ok": return oc > r.item_count ? `응답 ${oc}개 중 ${r.item_count}개 통과 · ${oc - r.item_count}개 탈락` : `응답 ${oc}개 모두 통과`;
    case "unknown": return "응답 모양을 알아볼 수 없음";
    default: return "";
  }
}

/** 실행 1건 상세: 원래 응답 항목·검증 실패 이유 (#180). 펼칠 때만 불러온다 (원래 응답이 최대 약 17KB) */
function RunDetail({ kind, no, runId }) {
  const [d, setD] = useState(null);
  const [error, setError] = useState("");
  useEffect(() => {
    let off = false;
    fetchAdminReviewRun(kind, no, runId)
      .then((r) => !off && setD(r))
      .catch((e) => !off && setError(e.message));
    return () => { off = true; };
  }, [kind, no, runId]);

  if (error) return <div className="arv-run-detail xsmall muted">실행 기록을 불러오지 못했습니다: {error}</div>;
  if (!d) return <div className="arv-run-detail xsmall muted">불러오는 중…</div>;
  const raw = rawItems(d.original_result) ?? [];
  // 통과 여부는 검증 통과 항목(items)과 이름으로 맞춰 본다 (탈락이 있는 성공 실행만)
  const passed = new Map();
  for (const it of d.items ?? []) passed.set(itemLabel(kind, it), (passed.get(itemLabel(kind, it)) ?? 0) + 1);
  const mark = d.response === "ok" && d.original_count > d.item_count;
  const errors = (d.validation_errors ?? []).map(noteText);
  const issues = (d.issues ?? []).map(noteText);
  const meta = [
    d.started_at && `시작 ${fullDateTime(d.started_at)}`,
    d.prompt_version && `프롬프트 ${d.prompt_version}`,
    d.document_version && `문서 ${d.document_version}`,
    d.attachment_ids?.length > 0 && `첨부 ${d.attachment_ids.join(", ")}`,
  ].filter(Boolean);

  return (
    <div className="arv-run-detail xsmall">
      {d.response === "none" && <p>AI 응답을 받지 못했습니다{d.reason ? `: ${withKo(d.reason)}` : "."}</p>}
      {d.response === "empty" && <p>AI가 보낸 항목이 0개입니다.</p>}
      {errors.length > 0 && (
        <div>
          <strong>검증 실패 이유 {errors.length}건</strong>
          <ul className="arv-run-list">{errors.map((t, i) => <li key={i}>{t}</li>)}</ul>
        </div>
      )}
      {issues.length > 0 && (
        <div>
          <strong>AI가 남긴 확인 사항 {issues.length}건</strong>
          <ul className="arv-run-list">{issues.map((t, i) => <li key={i}>{t}</li>)}</ul>
        </div>
      )}
      {raw.length > 0 && (
        <div>
          <strong>AI 원래 응답 {raw.length}개 (검증 전)</strong>
          <ol className="arv-run-list arv-run-raw">
            {raw.map((it, i) => {
              const key = itemLabel(kind, it);
              const ok = passed.get(key) > 0;
              if (ok) passed.set(key, passed.get(key) - 1);
              return (
                <li key={i}>
                  {mark && <span className={`arv-run-tag ${ok ? "is-ok" : "is-out"}`}>{ok ? "통과" : "탈락"}</span>}
                  {key}
                  <details>
                    <summary className="muted">값 보기</summary>
                    <pre>{JSON.stringify(it, null, 2)}</pre>
                  </details>
                </li>
              );
            })}
          </ol>
        </div>
      )}
      {d.response === "unknown" && (
        <div>
          <strong>응답 모양을 알아볼 수 없어 받은 그대로 보여 줍니다</strong>
          <pre>{JSON.stringify(d.original_result, null, 2)}</pre>
        </div>
      )}
      {meta.length > 0 && <p className="muted num">{meta.join(" · ")}</p>}
    </div>
  );
}

function HistoryPanel({ kind, no, version, busy, onRestore }) {
  const [h, setH] = useState(null);
  const [error, setError] = useState("");
  const [open, setOpen] = useState(false);
  const [openRuns, setOpenRuns] = useState(() => new Set()); // 응답을 펼친 실행
  const toggleRun = (id) =>
    setOpenRuns((s) => {
      const n = new Set(s);
      if (!n.delete(id)) n.add(id);
      return n;
    });
  useEffect(() => {
    let off = false;
    setError("");
    fetchAdminReviewHistory(kind, no)
      .then((r) => !off && setH(r))
      .catch((e) => !off && setError(e.message));
    return () => { off = true; };
  }, [kind, no, version]);

  if (error) return <p className="xsmall muted">AI 초안 기록을 불러오지 못했습니다: {error}</p>;
  if (!h) return null;
  const c = h.compare;
  const runs = h.runs ?? [];
  const published = new Set((h.publishes ?? []).map((p) => p.llm_run_id).filter((x) => x != null));
  const changes = c?.final ? c.added.length + c.removed.length + c.changed.length : 0;
  // AI 최초 응답(검증 전)과 검증 통과 초안은 다르다. 비교·불러오기는 검증 통과 초안 기준 (#175)
  const raw = c ? rawItems(c.original_result) : null;
  const rawNote = raw && raw.length !== c.original.length ? ` (AI 최초 응답 ${raw.length}개 중)` : "";
  const summary = !c
    ? "비교할 AI 초안 기록이 없습니다"
    : c.final == null
      ? `검증 통과 AI 초안 ${c.original.length}개${rawNote} · 아직 서버에 반영하지 않음`
      : `검증 통과 AI 초안 ${c.original.length}개${rawNote} → 최종 반영 ${c.final.length}개 · ${changes ? `바뀐 곳 ${changes}개` : "AI 초안 그대로 반영"}`;

  return (
    <section className="card card-pad arv-history" aria-labelledby="arv-history-title">
      <button type="button" className="arv-history-head" aria-expanded={open} onClick={() => setOpen((o) => !o)}>
        <h3 id="arv-history-title" className="card-title">AI 초안 기록</h3>
        <span className="small muted">{summary}</span>
        <span className="arv-history-toggle small">{open ? "접기 ▴" : "펼치기 ▾"}</span>
      </button>
      {open && (
        <div className="arv-history-body">
          {c ? (
            <div className="arv-compare">
              <h4 className="small">검증 통과 AI 초안 (#{c.run_id}) ↔ {c.final ? "마지막 반영본" : "반영본 없음"}</h4>
              {c.final == null ? (
                <p className="xsmall muted">아직 서버에 반영하지 않아 비교할 최종본이 없습니다. 반영하면 여기에서 검증 통과 AI 초안과 비교합니다.</p>
              ) : changes === 0 ? (
                <p className="xsmall muted">검증 통과 AI 초안과 마지막 반영본이 같습니다.</p>
              ) : (
                <ul className="arv-diff">
                  {c.added.map((it, i) => (
                    <li key={`a${i}`} className="arv-diff-add"><span className="arv-diff-mark">추가</span>{itemLabel(kind, it)}</li>
                  ))}
                  {c.removed.map((it, i) => (
                    <li key={`r${i}`} className="arv-diff-del"><span className="arv-diff-mark">삭제</span>{itemLabel(kind, it)}</li>
                  ))}
                  {c.changed.map((x, i) => (
                    <li key={`c${i}`} className="arv-diff-mod">
                      <span className="arv-diff-mark">수정</span>{itemLabel(kind, x.after)}
                      <ul className="xsmall">
                        {x.fields.map((f) => {
                          let b = fieldValue(f, x.before[f]);
                          let a = fieldValue(f, x.after[f]);
                          // 배점 설정값은 편집기와 같은 요약으로 (요약이 같으면 원래 값 그대로)
                          if (f === "parameters" && kind === "rules" && paramSummary(x.before) !== paramSummary(x.after)) {
                            b = paramSummary(x.before) || b;
                            a = paramSummary(x.after) || a;
                          }
                          return (
                            <li key={f} title={`${b} → ${a}`}>
                              <strong>{FIELD_LABELS[f] ?? f}</strong> <span className="muted">{clip(b)}</span> → {clip(a)}
                            </li>
                          );
                        })}
                      </ul>
                    </li>
                  ))}
                </ul>
              )}
              <details className="arv-original">
                <summary className="xsmall">검증 통과 AI 초안 {c.original.length}개 보기 (불러오기에 쓰는 목록)</summary>
                <ol className="xsmall">{c.original.map((it, i) => <li key={i}>{itemLabel(kind, it)}</li>)}</ol>
              </details>
              {raw && (
                <details className="arv-original">
                  <summary className="xsmall">
                    AI 최초 응답 {raw.length}개 보기 (검증 전)
                    {raw.length > c.original.length && ` · 검증에서 ${raw.length - c.original.length}개 제외`}
                  </summary>
                  <ol className="xsmall">{raw.map((it, i) => <li key={i}>{itemLabel(kind, it)}</li>)}</ol>
                </details>
              )}
            </div>
          ) : (
            <p className="xsmall muted">이 공고는 AI가 만든 초안 기록이 없습니다. 관리자가 직접 입력했거나 기록을 남기기 전에 만든 공고입니다.</p>
          )}

          {runs.length > 0 && (
            <div className="arv-runs">
              <h4 className="small">AI 실행 {runs.length}회 (최신순)</h4>
              <ul>
                {runs.map((r) => (
                  <li key={r.run_id} className="arv-run">
                    <span className="arv-run-main">
                      <span className="num">#{r.run_id}</span>
                      <LlmBadge llm={r} />
                      {r.response ? (
                        <span className="xsmall">{responseText(r)}</span>
                      ) : (
                        r.state === "DONE" && <span className="xsmall">{r.item_count}개</span>
                      )}
                      {c?.run_id === r.run_id && <span className="badge badge-outline">비교 기준</span>}
                      {published.has(r.run_id) && <span className="badge badge-ok">반영에 사용</span>}
                      {r.source_changed && <span className="badge badge-warn">원문 바뀜(정정공고)</span>}
                    </span>
                    <span className="xsmall muted num">
                      {fullDateTime(r.finished_at || r.queued_at)}
                      {r.model && ` · ${r.model}`}
                    </span>
                    {llmWhy(r) && <span className="xsmall arv-llm-why">{llmWhy(r)}</span>}
                    {r.response && r.response !== "pending" && (
                      <button type="button" className="btn btn-sm btn-ghost" aria-expanded={openRuns.has(r.run_id)} onClick={() => toggleRun(r.run_id)}>
                        {openRuns.has(r.run_id) ? "응답 접기 ▴" : "응답 보기 ▾"}
                      </button>
                    )}
                    {r.restorable ? (
                      <button type="button" className="btn btn-sm" disabled={busy} onClick={() => onRestore(r)}>이 AI 초안 불러오기</button>
                    ) : (
                      r.state === "DONE" && (
                        <span className="xsmall muted">
                          {r.source_changed ? "원문이 바뀌어 불러올 수 없습니다. 새 원문으로 초안을 다시 만들어야 합니다." : r.item_count === 0 ? "불러올 항목이 없습니다." : "원문 버전 기록이 없어 불러올 수 없습니다."}
                        </span>
                      )
                    )}
                    {openRuns.has(r.run_id) && <RunDetail kind={kind} no={no} runId={r.run_id} />}
                  </li>
                ))}
              </ul>
              <p className="xsmall muted">불러오면 편집본만 바뀌고, 사용자 화면은 '서버 반영'을 누를 때까지 그대로입니다. '되돌리기'는 마지막 저장본을 다시 읽습니다.</p>
            </div>
          )}
        </div>
      )}
    </section>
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
  useEscape(onClose);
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
const IMPORT_MAX = 20; // 가져오기 목록에 보이는 공고 수
function RulesImport({ noticeNo, title, hasItems, onApply, onClose }) {
  const { notices } = useAppState();
  useEscape(onClose);
  const [no, setNo] = useState("");
  const [st, setSt] = useState({ loading: false, error: "", found: null });
  // 검색어(공고명·공고번호)에 맞는 공고. 비우면 이 공고와 이름이 비슷한 순. 기준서가 있는 공고만 (PQ 제외)
  const mine = useMemo(() => words(title), [title]);
  const list = useMemo(() => {
    const key = no.trim().toUpperCase();
    return notices
      .filter((n) => n.id !== noticeNo && !n.isPq && n.attachments?.some((a) => a.kind === "적격심사기준"))
      .filter((n) => !key || n.id.toUpperCase().includes(key) || n.title.toUpperCase().includes(key))
      .map((n) => ({ n, score: [...words(n.title)].filter((w) => mine.has(w)).length }))
      .sort((a, b) => b.score - a.score || a.n.id.localeCompare(b.n.id))
      .map(({ n }) => ({ id: n.id, title: n.title, criteria: n.attachments.filter((a) => a.kind === "적격심사기준").map((a) => a.name).join(", ") }));
  }, [notices, noticeNo, mine, no]);
  const find = async (pick) => {
    const q = (pick ?? no).trim().toUpperCase();
    if (!q) return;
    setSt({ loading: true, error: "", found: null });
    try {
      const ev = await fetchEvaluation(q);
      if (!ev.rules?.length) {
        setSt({ loading: false, error: ev.pq ? "PQ 공고라 배점이 없습니다." : ev.under_review ? "이 공고 배점도 아직 검토 중(반영 전)이라 가져올 수 없습니다." : "이 공고에는 가져올 배점이 없습니다.", found: null });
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
        <input className="input input-sm" value={no} placeholder="공고명·공고번호 (비우면 비슷한 공고 순)" aria-label="가져올 공고 찾기" onChange={(e) => setNo(e.target.value)} onKeyDown={(e) => e.key === "Enter" && (e.preventDefault(), find())} />
        <button type="button" className="btn btn-sm" onClick={() => find()} disabled={st.loading || !no.trim()}>{st.loading ? "찾는 중…" : "찾기"}</button>
        <button type="button" className="btn btn-ghost btn-sm" onClick={onClose}>닫기</button>
      </div>
      {list.length > 0 ? (
        <ul className="arr-import-list">
          {list.slice(0, IMPORT_MAX).map((n) => (
            <li key={n.id} className={st.found?.no === n.id ? "on" : undefined}>
              <span className="arr-import-title">
                <strong>{n.title}</strong>
                <span className="xsmall muted"><span className="num">{n.id}</span>{n.criteria && ` · 기준서: ${n.criteria}`}</span>
              </span>
              <button type="button" className="btn btn-sm" onClick={() => find(n.id)} disabled={st.loading}>배점 보기</button>
            </li>
          ))}
        </ul>
      ) : (
        <p className="xsmall muted">목록에 맞는 공고가 없습니다. 마감된 공고는 공고번호를 정확히 넣고 [찾기]를 누르세요.</p>
      )}
      {list.length > IMPORT_MAX && <p className="xsmall muted">{list.length}건 중 {IMPORT_MAX}건만 보입니다. 검색어를 더 넣어 좁혀 주세요.</p>}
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

function RuleEditor({ items, onChange, noticeNo, title }) {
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
          noticeNo={noticeNo}
          title={title}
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
