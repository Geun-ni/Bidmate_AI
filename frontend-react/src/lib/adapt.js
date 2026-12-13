/**
 * 백엔드 응답 → 화면에서 쓰는 모양.
 * 화면 컴포넌트는 이 파일이 만든 필드만 쓰므로, API 형식이 바뀌면 여기만 고치면 된다.
 */

/** "2026-11-25 18:00:00" → "2026-11-25T18:00:00" (Safari는 공백 형식을 못 읽는다). ISO는 그대로 */
/** PQ 공고 안내 (서버 문구와 같게. 서버가 reason/note 를 주면 그것을 먼저 쓴다) */
export const PQ_MESSAGE = "PQ 공고건 요약은 아직 준비 중입니다. 공고문과 적격심사기준 원문을 확인해주세요";

export function isoOf(value) {
  if (!value) return null;
  const s = String(value);
  return /^\d{4}-\d{2}-\d{2} \d/.test(s) ? s.replace(" ", "T") : s;
}

/** 공고일 → YYYY-MM-DD. 20261207 과 2026-12-07 둘 다 받는다 (모르면 null) */
function toDay(value) {
  const m = String(value ?? "").replace(/\D/g, "").match(/^(\d{4})(\d{2})(\d{2})/);
  return m ? `${m[1]}-${m[2]}-${m[3]}` : null;
}

const KIND = { NOTICE: "공고문", CRITERIA: "적격심사기준" };
const ORIGIN = { OPEN_API: "공식 Open API", SRM_FALLBACK: "SRM 추가 조회", ADMIN_UPLOAD: "관리자 업로드" };

function fileSize(bytes) {
  if (!bytes && bytes !== 0) return "";
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 * 1024) return `${Math.round(bytes / 1024)} KB`;
  return `${(bytes / 1024 / 1024).toFixed(1)} MB`;
}

/** 공고문·적격심사기준 확보 상태: 받은 파일이 있으면 OK, 파일은 찾았는데 아직 못 받았으면 RETRY(수집기가 다시 받는다, #125),
 *  수집 전이면 PENDING, 못 찾았으면 MISSING */
function docState(found, attachments, kind) {
  const file = attachments.find((a) => a.doc_kind === kind && a.download_status === "SUCCESS");
  if (file) return { status: "OK", fileName: file.filename };
  const tried = attachments.find((a) => a.doc_kind === kind);
  if (tried) return { status: "RETRY", fileName: tried.filename };
  return { status: found === null || found === undefined ? "PENDING" : "MISSING", fileName: null };
}

/** 지역 제한 조건 → "강원 전체", "경기 · 수원시", 제한이 없으면 "지역 제한 없음" */
export function regionLabel(region) {
  if (!region) return "지역 확인 필요";
  if (region.status === "제한 없음") return "지역 제한 없음";
  if (region.status !== "수집됨") return "지역 확인 필요";
  return region.items.map((i) => (i.sub_area_name ? `${i.name} · ${i.sub_area_name}` : `${i.name} 전체`)).join(", ");
}

/* ───────── 공사 / 용역 ─────────
 * DB(bid_notice.item_type)에는 Construction / Service 가 있지만 API 응답에 아직 없다.
 * API가 item_type 을 주면 그 값을 쓰고, 없으면 공고명으로 추정한다
 * (공고명에 용역·감리·설계·측량 등이 있으면 용역. 진행 중 141건에서 면허 종류 기준 추정과 140건 일치).
 */
const SERVICE_WORDS = /용역|감리|설계|측량|조사|진단|점검|컨설팅|평가/;
export const NOTICE_TYPE = { CONSTRUCTION: "공사", SERVICE: "용역" };

function noticeType(row, d) {
  const raw = row.item_type ?? d.item_type;
  if (raw === "Construction") return { type: "CONSTRUCTION", typeEstimated: false };
  if (raw === "Service") return { type: "SERVICE", typeEstimated: false };
  return { type: SERVICE_WORDS.test(row.title ?? "") ? "SERVICE" : "CONSTRUCTION", typeEstimated: true };
}

/* ───────── 공고 지역 (광역) ─────────
 * API에 공사 현장 위치가 없어 이렇게 정한다.
 * 1) 지역 제한이 있으면 그 광역 (정확)  2) 없으면 발주 지역본부 이름으로 추정 (예: 경기본부 → 경기)
 * 건설본부·상생조달처처럼 여러 지역을 맡는 부서나 발주부서가 비어 있으면 '미분류'.
 */
const HQ_AREAS = [
  [/^남서울본부|^서울본부/, ["S"]],
  [/^인천본부/, ["H"]],
  [/^경기북부본부|^경기본부/, ["G"]],
  [/^강원본부/, ["F"]],
  [/^충북본부/, ["C"]],
  [/^대전세종충남본부/, ["D", "L", "R"]],
  [/^전북본부/, ["J"]],
  [/^광주전남본부/, ["I"]],
  [/^대구본부/, ["T"]],
  [/^경북본부/, ["K"]],
  [/^부산울산본부/, ["B", "Z"]],
  [/^경남본부/, ["M"]],
  [/^제주본부/, ["E"]],
];

function noticeAreas(region, placeName) {
  if (region?.status === "수집됨" && region.items.length) return { areas: [...new Set(region.items.map((i) => i.area_code))], areaSource: "지역 제한" };
  const hit = placeName ? HQ_AREAS.find(([re]) => re.test(placeName)) : null;
  return hit ? { areas: hit[1], areaSource: "발주 본부" } : { areas: [], areaSource: null };
}

/**
 * row: 목록 행(/api/notices) 또는 상세, detail: 상세(/api/notices/<번호>). 상세를 못 받았으면 null.
 */
export function toNotice(row, detail, now = new Date()) {
  const d = detail ?? {};
  const attachmentsRaw = d.attachments ?? [];
  const schedule = {
    applyStart: isoOf(row.attend_req_begin_at),
    applyEnd: isoOf(row.attend_req_close_at),
    bidStart: isoOf(row.bid_begin_at),
    bidEnd: isoOf(row.bid_end_at),
    opening: isoOf(d.open_bid_at),
    qualifyDue: null, // 통보일 이후 정해져 날짜가 없다 (상세 화면에서 원문 문구로 안내)
  };
  // 마감 = 참가신청 마감이 지남 (새로 참가할 수 없으므로). 서버 진행 중 목록·관심공고 closed 와 같은 기준 (#124).
  // 참가신청 마감일이 없으면 투찰 마감으로. 신청한 공고의 투찰·개찰 일정은 관심공고 보기에서 따라간다
  const lastDate = schedule.applyEnd ?? schedule.bidEnd;
  const closed = row.closed === true || (lastDate && new Date(lastDate) < now);
  const corrected = d.corrected === true;
  const kind = noticeType(row, d);

  return {
    id: row.notice_no,
    title: row.title,
    // 한전 공고일 ("20261207" → "2026-12-07"), 입찰메이트가 처음 수집한 시각 (#105, 서버에 없으면 null)
    noticeDate: toDay(row.notice_date ?? d.notice_date),
    firstSeenAt: row.first_seen_at ?? null,
    isNew: Boolean(row.first_seen_at) && now - new Date(row.first_seen_at) < 24 * 3600 * 1000,
    issuer: d.place_name ? `한국전력공사 ${d.place_name}` : "한국전력공사",
    ...kind,
    ...noticeAreas(d.region, d.place_name),
    placeName: d.place_name ?? null,
    category: `${NOTICE_TYPE[kind.type]} · 적격심사`,
    status: closed ? "CLOSED" : corrected ? "CORRECTED" : "OPEN",
    // 참가신청 기간이 아직 시작되지 않음 (SRM '참가신청전'). 저장된 progress_state는 수집 시점 값이라 날짜로 판단한다
    notStarted: !closed && Boolean(schedule.applyStart) && new Date(schedule.applyStart) > now,
    correction: corrected ? `정정 공고입니다 (SRM 정정 ${d.revision}차). 바뀐 내용은 공고 원문에서 확인하세요.` : null,
    revision: d.revision ?? null,
    estimatedPrice: row.presumed_price ?? null,
    basePrice: d.estimated_price_basic_amount ?? null,
    aAmount: d.a_amount ?? null,
    regionLabel: regionLabel(d.region),
    schedule,
    scheduleMeta: {
      applyEnd: { confirmed: true, source: "공식 Open API 공고 일정" },
      bidEnd: { confirmed: true, source: "공식 Open API 공고 일정" },
      opening: { confirmed: true, source: "SRM 상세 개찰일시" },
    },
    detailLoaded: Boolean(detail),
    detailStatus: row.detail_status ?? d.detail_status ?? null,
    conditions: {
      license: d.license ?? null,
      qualification: d.qualification ?? null,
      region: d.region ?? null,
      licenseMain: d.license_main ?? null,
    },
    documents: {
      notice: docState(d.notice_doc_found, attachmentsRaw, "NOTICE"),
      criteria: docState(d.criteria_doc_found, attachmentsRaw, "CRITERIA"),
    },
    attachments: attachmentsRaw.map((a) => ({
      id: a.id,
      kind: KIND[a.doc_kind] ?? "기타",
      name: a.filename,
      ext: a.file_ext,
      size: fileSize(a.size_bytes),
      origin: ORIGIN[a.source] ?? a.source ?? "",
      ok: a.download_status === "SUCCESS",
    })),
    // 공고문 입찰참가자격 조항 원문 (#65). 상세를 못 받았거나 서버에 아직 없으면 null
    participation: toParticipation(d.participation),
    // 제출서류 추출 결과 (#61). status: null(분석 전) · PENDING · DONE · FAILED
    requiredDocs: (d.required_documents?.items ?? []).map(toRequiredDoc),
    requiredDocsStatus: d.required_documents?.status ?? null,
    requiredDocsBand: d.required_documents?.band ?? null, // 추정가격 구간마다 목록이 다를 때 구간 이름
    requiredDocsNote: d.required_documents?.note ?? null, // 목록 참고 문구
    requiredDocsUnderReview: Boolean(d.required_documents?.under_review), // 관리자가 검토 중 (승인 전이라 목록을 주지 않음)
    requiredDocsReviewReason: d.required_documents?.review_reason ?? null, // "corrected" = 공고가 정정되어 다시 확인 중
    // PQ(사전심사) 공고: 서버가 배점·필요서류를 주지 않고 안내 문구만 준다 (#131)
    isPq: Boolean(d.is_pq || d.required_documents?.pq),
  };
}

/* ───────── 제출서류 (#61) ───────── */

function toRequiredDoc(i) {
  const quote = i.source_quote?.trim();
  return {
    key: `${i.stage}-${i.position}-${i.name}`,
    stage: i.stage,
    submitTo: i.submit_to ?? null, // CONTRACT_DEPT · SUPERVISOR_DEPT
    position: i.position ?? 0,
    name: i.name,
    requirement: i.requirement_type ?? "REQUIRED", // REQUIRED · CONDITIONAL · OPTIONAL
    altGroup: i.alternative_group ?? null, // 같은 값끼리 택1
    condition: i.condition_note ?? null,
    validity: i.validity_note ?? null,
    source: quote ? (i.source_location ? `${quote}\n(${i.source_location})` : quote) : null,
    sourceAttachmentId: i.source_attachment_id ?? null,
    // VERIFIED: 공종별 기준 목록에서 나온 서류(원문 문장 없음), 그 밖(REVIEW): 원문에서 찾은 서류라 원문과 같이 확인
    fromList: i.verification_status === "VERIFIED",
    by: i.updated_by ?? null,
  };
}

/* ───────── 공고문 참가자격 조항 (#65) ───────── */

/** 새 줄로 볼 줄: ○ - ① ※ 1) 가. 같은 표시로 시작하거나, 표의 한 줄(" | ") */
const LINE_START = /^\s*(?:[○●◦·\-※□■▪◎•▶►]|[①-⑳]|\(?\d{1,2}[).]|[가-하][.)]|\([가-하]\))/;

/**
 * 원문을 읽기 쉽게만 다듬는다. 글자는 바꾸지 않는다.
 * - 표 표시([표], [표 끝])를 지우고 "○ | …"를 "○ …"로
 * - 원문 파일(HWP)에서 문장 중간에 줄이 바뀐 곳은 앞 줄에 이어 붙인다 (예: "…마감\n일까지로 합니다")
 */
function tidyClause(text) {
  const lines = String(text ?? "")
    .split("\n")
    .filter((line) => line.trim() && !/^\[표( 끝)?\]$/.test(line.trim()))
    .map((line) => line.replace(/^(\s*[○●◦·\-※□■▪]+)\s*\|\s*/, "$1 "));
  const out = [];
  for (const line of lines) {
    const prev = out[out.length - 1];
    if (prev === undefined || LINE_START.test(line) || line.includes(" | ") || prev.includes(" | ")) {
      out.push(line);
      continue;
    }
    // 낱말 중간에서 끊긴 줄(한글끼리)은 붙이고, 그 밖에는 한 칸 띄워 잇는다
    const glue = /[가-힣0-9]$/.test(prev) && /^[가-힣]/.test(line.trimStart()) ? "" : " ";
    out[out.length - 1] = prev.replace(/\s+$/, "") + glue + line.trimStart();
  }
  return out;
}

/**
 * 거의 모든 한전 공고에 똑같이 들어가는 법령상 일반 제한 조항.
 * (진행 중 127건 기준: 조세포탈 115건, 입찰참가자격 제한 기간 108건)
 * 화면에서는 접어 두고, 공고마다 다른 조건만 먼저 보여 준다.
 */
const COMMON_CLAUSES = [
  [/제27조의5|조세포탈/, "조세포탈 유죄 판결자 참가 제한"],
  [/입찰\s*참가\s*자격\s*제한\s*기간/, "입찰참가자격 제한 기간 중인 자 참가 제한"],
  [/공공기관의\s*운영에\s*관한\s*법률\D{0,6}제39조|부정당업자/, "부정당업자 참가 제한"],
];

/** ①, ② 또는 1), 2) 로 시작하는 줄: "①, ② 중 1개 충족" 같은 선택 조건이라 접지 않는다 */
const OPTION_LINE = /^\s*(?:[①-⑳]|\(?\d{1,2}\))/;

/** 놓치면 안 되는 안내 (자동 부적격, 담당자 연락 등). 접지 않고 주의 표시로 보여 준다 */
const MUST_READ = /부적격|연락\s*요망|요망|반드시/;

function toParticipation(p) {
  if (!p) return null;
  return {
    status: p.status, // 추출됨 · 조항 못 찾음 · 공고문 없음
    heading: p.heading ?? null,
    intro: p.intro ?? null,
    items: (p.items ?? []).map((it, i) => {
      const [head = "", ...rest] = tidyClause(it.text).map((l) => l.trim());
      return {
        key: `${i}-${it.label}`,
        label: it.label,
        head, // 첫 문장. 화면에 먼저 보이는 부분
        options: rest.filter((l) => OPTION_LINE.test(l)), // ①·② 같은 고를 수 있는 조건. 항상 보인다
        details: rest.filter((l) => !MUST_READ.test(l) && !OPTION_LINE.test(l)), // 세부 줄(○·-·표). '세부 내용 보기'로 펼친다
        mustRead: rest.filter((l) => MUST_READ.test(l)), // 세부 줄 중 꼭 봐야 하는 줄. 항상 보인다
        note: it.label === "※", // ※ 항목은 자격 조건이 아니라 참고 사항
        important: MUST_READ.test(head),
        common: COMMON_CLAUSES.find(([re]) => re.test(head))?.[1] ?? null,
        source: it.source ?? null,
      };
    }),
    attachmentId: p.attachment_id ?? null,
    fileName: p.filename ?? null,
  };
}

/* ───────── 업체 ───────── */

/** GET /api/companies/<id> → 화면 모양 */
export function toCompany(c) {
  if (!c) return null;
  return {
    id: c.company_id,
    name: c.company_name,
    bizNo: c.business_registration_no ?? "",
    representative: c.representative_name ?? "",
    openingDate: c.opening_date ?? "",
    address: c.head_office_address ?? "",
    areaLimit: c.area_limit,
    areaName: c.region?.area_limit_name ?? c.area_limit,
    subAreaCode: c.sub_area_code,
    subAreaName: c.region?.region_name ?? "",
    addressStatus: c.address_validation_status,
    licenses: (c.licenses ?? []).map((l) => ({
      code: l.license_code,
      name: l.license_name,
      regNo: l.license_registration_no ?? "",
      regDate: l.license_registration_date ?? "",
    })),
    qualifications: (c.qualifications ?? []).map((q) => ({ code: q.qualification_code, name: q.qualification_name })),
    updatedAt: c.updated_at,
  };
}

/** 업체정보 화면 → POST/PUT 본문. 주소를 새로 고르지 않았으면 주소 칸을 보내지 않는다 (서버가 기존 값 유지). */
export function toCompanyPayload(form, { includeAddress }) {
  const body = {
    company_name: form.name.trim(),
    business_registration_no: form.bizNo.replace(/\D/g, "") || null,
    representative_name: form.representative.trim() || null,
    opening_date: form.openingDate || null,
    licenses: form.licenses.map((l) => ({
      license_code: l.code,
      license_registration_no: l.regNo.trim(),
      license_registration_date: l.regDate,
    })),
    qualifications: form.qualifications.map((q) => q.code),
  };
  if (includeAddress) {
    const detail = form.addressDetail?.trim();
    body.head_office_address = detail ? `${form.address} ${detail}` : form.address;
    body.juso = form.juso;
  }
  return body;
}
