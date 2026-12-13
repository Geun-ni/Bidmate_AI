import { toNotice } from "../lib/adapt.js";

/**
 * 백엔드 API (backend/server.py) 호출.
 * 같은 주소(/api)로 부른다: 배포에서는 nginx가, 개발에서는 vite 프록시(vite.config.js)가 백엔드로 넘긴다.
 * 로그인은 백엔드가 주는 HttpOnly 세션 쿠키라서 화면에서는 따로 저장하지 않는다.
 */
export class ApiError extends Error {
  /** data: 서버가 보낸 본문 (예: 409 이미 등록된 업체 → data.company) */
  constructor(status, message, data = null) {
    super(message);
    this.status = status;
    this.data = data;
  }
}

/** 서버가 '로그인 필요'(401)로 답하면 이 이벤트를 보낸다. AppState가 받아 로그아웃 상태로 바꾸고 로그인 화면으로 보낸다.
 *  로그인·회원가입·내 정보(/api/auth/*)는 401이 정상 응답(비밀번호 틀림 등)이라 빼고 알린다. */
export const UNAUTHORIZED_EVENT = "bidmate:unauthorized";
function notifyUnauthorized(status, path) {
  if (status === 401 && !path.startsWith("/api/auth/")) window.dispatchEvent(new Event(UNAUTHORIZED_EVENT));
}

async function request(method, path, body, { raw = false } = {}) {
  const init = { method, credentials: "same-origin", headers: {} };
  if (raw) {
    init.body = body;
  } else if (body !== undefined) {
    init.headers["Content-Type"] = "application/json";
    init.body = JSON.stringify(body);
  }
  let res;
  try {
    res = await fetch(path, init);
  } catch {
    throw new ApiError(0, "서버에 연결하지 못했습니다. 네트워크를 확인해 주세요.");
  }
  let data = null;
  try {
    data = await res.json();
  } catch {
    /* 본문이 JSON이 아니면 아래에서 상태 코드로만 알린다 */
  }
  if (!res.ok) {
    notifyUnauthorized(res.status, path);
    throw new ApiError(res.status, data?.error ?? `서버 오류 (HTTP ${res.status})`, data);
  }
  return data;
}

const get = (path) => request("GET", path);
const enc = encodeURIComponent;

/** 404를 '없음'(null)으로 바꾼다 (저장된 계산 결과·업로드 기준서 조회용) */
const orNull = (promise) => promise.catch((e) => (e.status === 404 ? null : Promise.reject(e)));

/** 동시에 limit개씩만 요청한다 (공고 상세를 한꺼번에 받을 때 서버 부담을 줄인다) */
async function mapPool(items, limit, fn) {
  const out = new Array(items.length);
  let next = 0;
  const worker = async () => {
    while (next < items.length) {
      const i = next++;
      try {
        out[i] = await fn(items[i]);
      } catch {
        out[i] = null; // 상세를 못 받은 공고는 조건을 '확인 필요'로 보여 준다
      }
    }
  };
  await Promise.all(Array.from({ length: Math.min(limit, items.length) }, worker));
  return out;
}

/* ───────── 공고 ───────── */
const detailCache = new Map();

export async function fetchNoticeDetail(no, { fresh = false } = {}) {
  if (!fresh && detailCache.has(no)) return detailCache.get(no);
  const detail = await get(`/api/notices/${enc(no)}`);
  detailCache.set(no, detail);
  return detail;
}

/** 목록 행마다 상세를 붙인다. ?detail=1 응답이면 행의 detail(못 받은 공고는 null)을 쓰고 상세 캐시에도 넣는다 (#184).
 *  detail 칸이 없으면(서버가 옵션을 모르는 이전 버전) 공고마다 상세를 따로 받는다 */
async function withDetails(rows, fresh) {
  if (rows.length && "detail" in rows[0]) {
    for (const row of rows) if (row.detail) detailCache.set(row.notice_no, row.detail);
    return rows.map((row) => row.detail ?? null);
  }
  return mapPool(rows, 8, (row) => fetchNoticeDetail(row.notice_no, { fresh }));
}

/** 진행 중 공고 목록 + 공고별 상세(조건·첨부·A값). 목록에는 조건이 없어 상세를 함께 받는다. */
export async function fetchNotices() {
  const list = await get("/api/notices?detail=1");
  const details = await withDetails(list.notices, true);
  return { notices: list.notices.map((row, i) => toNotice(row, details[i])), lastRun: list.last_run };
}

/** 마감 공고 중 상세(조건·첨부)를 수집한 것만. 상세 없이 기본정보만 있는 공고는 판정할 수 없어 뺀다 (검색으로는 찾을 수 있음).
 *  except: 이미 가진 공고번호(진행 중 목록) */
export async function fetchClosedNotices(except = new Set()) {
  const list = await get("/api/notices?include_closed=1&detail=1");
  const rows = list.notices.filter((r) => !except.has(r.notice_no) && r.detail_status === "완료");
  const details = await withDetails(rows, false);
  return rows.map((row, i) => (details[i] ? toNotice(row, details[i]) : null)).filter(Boolean);
}

/** 목록에 없는 공고(마감된 관심공고, 주소로 바로 들어온 공고) 1건 */
export async function fetchNotice(no) {
  const detail = await fetchNoticeDetail(no);
  return toNotice(detail, detail);
}

/** 공고 검색 (공고명·공고번호). includeClosed면 마감 공고까지 → { notices: 목록 행, count } */
export const searchNotices = (q, includeClosed = false) =>
  get(`/api/notices?q=${enc(q)}${includeClosed ? "&include_closed=1" : ""}`);

export const fetchEvaluation = (no) => get(`/api/notices/${enc(no)}/evaluation`);
/** AI 브리핑: 저장된 요약만 (LLM 안 부름) → {status: ready|missing|generating|unavailable, briefing} */
export const fetchBriefing = (no) => get(`/api/notices/${enc(no)}/briefing`);
/** AI 브리핑 만들기 (로그인 필요). 만드는 중이면 202 generating, 하루 한도 429 */
export const createBriefing = (no) => request("POST", `/api/notices/${enc(no)}/briefing`);
export const fetchNoticeSchedule = (no) => get(`/api/notices/${enc(no)}/schedule`);
/** rulesVersion: 화면이 그린 산식 버전 (배점 응답 rules_version 그대로). 그사이 산식이 바뀌면 서버가 400 */
export const calculateScore = (no, inputs, companyId, rulesVersion) =>
  request("POST", `/api/notices/${enc(no)}/score`, { inputs, company_id: companyId || undefined, rules_version: rulesVersion ?? undefined });

/* ───────── 로그인 ───────── */
export const fetchMe = () => get("/api/auth/me");
/** remember: 로그인 유지 (true면 7일, 아니면 브라우저를 닫거나 12시간 지나면 로그아웃) */
export const login = (email, password, remember) => request("POST", "/api/auth/login", { email, password, remember });
export const signup = (body) => request("POST", "/api/auth/signup", body);
/** 인증번호 메일 (purpose: signup | reset) → { message, expires_in } */
export const requestEmailCode = (email, purpose) => request("POST", "/api/auth/email-code", { email, purpose });
/** 인증번호만 미리 확인 → { ok: true }. 틀리면 400 (틀린 횟수는 가입·비밀번호 변경과 같이 센다) */
export const checkEmailCode = (email, purpose, code) => request("POST", "/api/auth/email-code/check", { email, purpose, code });
export const resetPassword = (email, code, password) => request("POST", "/api/auth/password/reset", { email, code, password });
export const logout = () => request("POST", "/api/auth/logout");
/** 회원 탈퇴 (#166) {password} → 탈퇴 상태로 바꾸고 30일 뒤 삭제. 백엔드 API 준비 중 (없으면 404) */
export const withdraw = (password) => request("DELETE", "/api/auth/me", { password });

/* ───────── 관심공고 ───────── */
export const fetchFavorites = () => get("/api/favorites");
export const addFavorite = (no) => request("PUT", `/api/favorites/${enc(no)}`);
export const removeFavorite = (no) => request("DELETE", `/api/favorites/${enc(no)}`);

/* ───────── 업체 ───────── */
export const fetchCompanies = () => get("/api/companies");
export const fetchCompany = (id) => get(`/api/companies/${enc(id)}`);
export const createCompany = (body) => request("POST", "/api/companies", body);
export const updateCompany = (id, body) => request("PUT", `/api/companies/${enc(id)}`, body);
export const lookupCompany = (brn) => get(`/api/companies/lookup?brn=${enc(brn)}`);
/** 관리자: 전체 업체 목록 (최근 수정순, q: 업체명 일부·사업자번호) → { total, companies } (#119, 서버 PR #117 배포 전에는 404) */
export const fetchAdminCompanies = ({ q = "", limit = 50, offset = 0 } = {}) =>
  get(`/api/admin/companies?q=${enc(q)}&limit=${limit}&offset=${offset}`);
/** 가입 후 기존 업체 합류 요청 (소유자 승인 전까지 대기) */
export const requestJoin = (id) => request("POST", `/api/companies/${enc(id)}/join-requests`);
/** 업체 삭제 (소유자, 다른 승인된 구성원이 없을 때만). 업체 데이터가 모두 지워진다 */
export const deleteCompany = (id) => request("DELETE", `/api/companies/${enc(id)}`);
/** 업체 나가기 (구성원) · 합류 요청 취소 (승인 대기 중) */
export const leaveCompany = (id) => request("DELETE", `/api/companies/${enc(id)}/members/me`);
/** 소유자 넘기기 (승인된 구성원에게). 넘긴 사람은 구성원으로 남는다 */
export const transferOwner = (id, userId) => request("PUT", `/api/companies/${enc(id)}/owner`, { user_id: userId });
export const fetchMembers = (id) => get(`/api/companies/${enc(id)}/members`);
export const setMemberStatus = (id, userId, status) =>
  request("PUT", `/api/companies/${enc(id)}/members/${enc(userId)}`, { status });

export const fetchDraft = (cid, no) => orNull(get(`/api/companies/${enc(cid)}/evaluation-drafts/${enc(no)}`));
export const saveDraft = (cid, no, inputs, rulesVersion) =>
  request("PUT", `/api/companies/${enc(cid)}/evaluation-drafts/${enc(no)}`, { inputs, rules_version: rulesVersion ?? undefined });

export const fetchUploadedCriteria = (cid, no) => orNull(get(`/api/companies/${enc(cid)}/uploaded-criteria/${enc(no)}`));
export const uploadCriteria = (cid, no, file) =>
  request("PUT", `/api/companies/${enc(cid)}/uploaded-criteria/${enc(no)}?filename=${enc(file.name)}`, file, { raw: true });
export const deleteUploadedCriteria = (cid, no) => request("DELETE", `/api/companies/${enc(cid)}/uploaded-criteria/${enc(no)}`);

/* ───────── 기준정보 ───────── */
export const searchLicenses = (q) => get(`/api/reference/licenses?q=${enc(q)}`);
export const fetchQualifications = () => get("/api/reference/qualifications");
export const fetchRegions = () => get("/api/reference/regions");
export const matchRegion = (si, sgg) => get(`/api/reference/region-match?si=${enc(si)}&sgg=${enc(sgg ?? "")}`);

/* ───────── 첨부파일 다운로드 ─────────
 * 서버에 저장된 원본(공고문·적격심사기준)을 받는다: GET /api/attachments/<첨부 id>
 * (백엔드에 이 경로가 아직 없으면 404 → 화면에서 SRM 안내로 대신한다)
 */
export const downloadAttachment = (id, filename) => downloadFile(`/api/attachments/${enc(id)}`, filename);

/** 파일 받아서 저장. 실패하면 서버가 준 이유(error)로 ApiError를 던진다.
 *  이름은 fallbackName이 없으면 서버의 Content-Disposition(filename*=UTF-8'')을 쓴다 */
async function downloadFile(path, fallbackName) {
  let res;
  try {
    res = await fetch(path, { credentials: "same-origin" });
  } catch {
    throw new ApiError(0, "서버에 연결하지 못했습니다.");
  }
  const type = res.headers.get("Content-Type") ?? "";
  notifyUnauthorized(res.status, path);
  if (!res.ok || type.includes("application/json")) {
    let message = `HTTP ${res.status}`;
    try {
      message = (await res.json()).error ?? message;
    } catch {
      /* 본문 없음 */
    }
    throw new ApiError(res.ok ? 404 : res.status, message);
  }
  const disp = res.headers.get("Content-Disposition") ?? "";
  const fromServer = disp.match(/filename\*=UTF-8''([^;]+)/i)?.[1] ?? disp.match(/filename="?([^";]+)"?/i)?.[1];
  const filename = fallbackName || (fromServer ? decodeURIComponent(fromServer) : "download");
  const blob = await res.blob();
  const url = URL.createObjectURL(blob);
  const a = document.createElement("a");
  a.href = url;
  a.download = filename;
  document.body.appendChild(a);
  a.click();
  a.remove();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
}

/* ───────── AI 질문 (Q&A) ─────────
 * POST /api/qna  { question, notice_no?, company_id?, history? }
 *   → { answer, sources?: [{ label, notice_no?, field?, excerpt? }] }   백엔드가 답한 경우
 *   → { delegate: "local" }                                            화면 데이터로 답하라는 뜻 (QnaPanel이 규칙 기반 답변 실행)
 * 백엔드가 질문을 받아 DB 표 설명과 함께 LLM에 넘기고, 조회한 데이터로 답을 만든다 (백엔드 담당).
 * 아직 경로가 없으면 404 → 화면에서 '준비 중'으로 안내한다.
 */
export const askQna = (body) => request("POST", "/api/qna", body);

/* ───────── 베타 의견 ───────── */
export const sendFeedback = (body) => request("POST", "/api/feedback", body);

/* ───────── 의견 관리 (관리자만. 관리자가 아니면 403, 로그인 안 했으면 401) ───────── */
const feedbackQuery = (filters = {}) => {
  const q = new URLSearchParams();
  for (const [k, v] of Object.entries(filters)) if (v !== undefined && v !== null && v !== "") q.set(k, v);
  return q.toString();
};
/** → { items, count, summary }. filters: kind·category·target·value·status·limit·offset */
export const fetchAdminFeedback = (filters) => get(`/api/admin/feedback?${feedbackQuery(filters)}`);
/** → 1건 + attachment (이미지 data URL) */
export const fetchAdminFeedbackItem = (id) => get(`/api/admin/feedback/${enc(id)}`);
/** status: NEW(미확인) · CHECKED(확인함) · DONE(반영함) → 바뀐 1건 */
export const setAdminFeedbackStatus = (id, status) => request("PUT", `/api/admin/feedback/${enc(id)}`, { status });
/** CSV 내려받기 (목록과 같은 필터). 파일 이름은 서버가 준다 (bidmate_feedback_YYYYMMDD.csv) */
/* ───────── 알림 (#102, #105) ───────── */
/** 내 알림 목록(새것부터) + 안 읽은 개수 → {items: [{id, kind, title, body, link, created_at, read_at}], unread} */
export const fetchNotifications = () => get("/api/notifications?limit=50");
/** 읽음 처리: id 를 주면 1건, 안 주면 전부. 응답은 목록과 같은 모양 */
export const readNotifications = (id) => request("POST", "/api/notifications/read", id == null ? {} : { id });
/** 메일로 받을 알림 종류 → {email_prefs: [...], options: [{kind, label}]} (화면 알림은 항상) */
export const fetchEmailPrefs = () => get("/api/notifications/email-prefs");
export const saveEmailPrefs = (prefs) => request("PUT", "/api/notifications/email-prefs", { email_prefs: prefs });

/* ───────── 관리자 LLM 사용량·실패 사례 (#101) ───────── */
/** 날짜·기능별 호출 수·토큰·예상 비용 + 합계 (days: 최근 며칠, 한국 날짜) */
export const fetchLlmUsage = (days) => get(`/api/llm-usage?days=${enc(days)}`);
/** 실패 사례 목록·유형별 건수 (task: evaluation_rules | required_documents | notice_qna | notice_briefing, 비우면 전체) */
export const fetchLlmFailures = (days, task) => get(`/api/admin/llm-failures?days=${enc(days)}${task ? `&task=${enc(task)}` : ""}&limit=200`);
/** 실패 1건 + AI 응답 본문 */
export const fetchLlmFailure = (id) => get(`/api/admin/llm-failures/${enc(id)}`);

/* ───────── 관리자 검토 (규칙으로 못 만든 제출서류·배점, kind: documents | rules) ───────── */
export const fetchAdminReviews = (kind) => get(`/api/admin/reviews?kind=${enc(kind)}`);
export const fetchAdminReview = (kind, no) => get(`/api/admin/reviews/${enc(kind)}/${enc(no)}`);
/** 임시 저장 (사용자에게 안 보임). sourceVersion: 화면이 연 원문 버전 (조회 응답 source_version 그대로, #203) */
export const saveAdminReview = (kind, no, items, sourceVersion) =>
  request("PUT", `/api/admin/reviews/${enc(kind)}/${enc(no)}`, { items, source_version: sourceVersion ?? undefined });
/** 서버 반영 (사용자 화면에 바로 나감). 화면이 연 원문·초안 버전을 그대로 보낸다. 다르면 서버가 400 (#203) */
export const publishAdminReview = (kind, no, { sourceVersion, draftVersion } = {}) =>
  request("POST", `/api/admin/reviews/${enc(kind)}/${enc(no)}/publish`, { source_version: sourceVersion ?? undefined, draft_version: draftVersion ?? undefined });
/** AI 실행·반영 기록, 최초 AI 초안 ↔ 최종 반영본 비교 (#141) */
/** 관리자가 SRM에서 받은 공고 원문을 올린다 (#190). kind: NOTICE(공고문)·CRITERIA(적격심사기준), 본문 = 파일 그대로
 *  → {notice_no, attachment_id, doc_kind, filename, read_status, rules, drafting}. drafting이면 뒤에서 AI 초안을 만든다 (1~2분) */
/** 기준서(CRITERIA)는 answers={ sameNotice, latest } 가 둘 다 "yes" 여야 서버가 받는다 */
export const uploadAdminAttachment = (no, kind, file, answers) =>
  request("PUT", `/api/admin/notices/${enc(no)}/attachments?kind=${enc(kind)}&filename=${enc(file.name)}${answers ? `&same_notice=${answers.sameNotice}&latest=${answers.latest}` : ""}`, file, { raw: true });
export const fetchAdminReviewHistory = (kind, no) => get(`/api/admin/reviews/${enc(kind)}/${enc(no)}/history`);
/** AI 실행 1건: 검증 전 원래 응답(original_result)·검증 실패 이유 (#180). 응답이 커서 실행을 열 때만 부른다 */
export const fetchAdminReviewRun = (kind, no, runId) => get(`/api/admin/reviews/${enc(kind)}/${enc(no)}/runs/${enc(runId)}`);
/** AI 초안 불러오기 → 상세와 같은 응답. 편집본(DRAFT)만 바뀌고 공개 목록은 그대로 */
export const restoreAdminReview = (kind, no, runId) => request("POST", `/api/admin/reviews/${enc(kind)}/${enc(no)}/restore`, { run_id: runId });

export const downloadAdminFeedbackCsv = (filters) => downloadFile(`/api/admin/feedback/export?${feedbackQuery(filters)}`);
