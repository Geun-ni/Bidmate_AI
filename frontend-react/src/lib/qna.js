/**
 * AI 질문 패널의 '규칙 기반' 답변 (LLM 없이, 화면이 이미 받은 API 데이터로 답한다).
 * 질문에서 핵심 단어를 찾아 유형을 정하고, 정해진 문장 틀에 데이터를 넣는다.
 * 말투 규칙: 첫 문장에 결론을 '~입니다/습니다'로 말하고, 자세한 값은 그 아래 목록으로 붙인다.
 * 백엔드 POST /api/qna 가 생기면 그쪽(LLM) 답을 먼저 쓰고, 없을 때만 이 답을 쓴다 (QnaPanel).
 *
 * answer(question, ctx) → { text, sources: [{ label, notice_no? }] }
 * ctx: { notice(질문 기준 공고, 판정 포함) | null, notices(전체 목록), company, loadEvaluation(no), loadSchedule(no) }
 */
import { GLOSSARY } from "./glossary.js";
import { fullDateTime, shortDateTime, shortKoreanWon, timeLeft, won } from "./format.js";
import { nextDeadline } from "./notice.js";

const JUDGE = { MATCH: "참가 가능(1차)", REVIEW: "입찰참가자격 확인 필요", MISMATCH: "조건 불일치", NOT_APPLICABLE: "해당 없음" };
const ITEM = { MATCH: "충족", REVIEW: "확인 필요", MISMATCH: "불일치", NOT_APPLICABLE: "제한 없음" };
const AREAS = [
  // "전라남도"가 "전라"보다 먼저 맞도록 긴 이름을 앞에 둔다
  ["충청북도", ["C"]], ["충청남도", ["R"]], ["전라북도", ["J"]], ["전라남도", ["I"]], ["경상북도", ["K"]], ["경상남도", ["M"]],
  ["서울", ["S"]], ["인천", ["H"]], ["경기", ["G"]], ["강원", ["F"]], ["충북", ["C"]], ["대전", ["D"]], ["세종", ["L"]],
  ["충남", ["R"]], ["전북", ["J"]], ["광주", ["I"]], ["전남", ["I"]], ["대구", ["T"]], ["경북", ["K"]], ["부산", ["B"]],
  ["울산", ["Z"]], ["경남", ["M"]], ["제주", ["E"]], ["수도권", ["S", "H", "G"]], ["충청", ["C", "D", "L", "R"]],
  ["호남", ["J", "I"]], ["영남", ["T", "K", "B", "Z", "M"]], ["전라", ["J", "I"]], ["경상", ["T", "K", "B", "Z", "M"]],
];
const TERM_ALIASES = { a값: "A값", 에이값: "A값", 기준점수: "낙찰자 결정 기준 점수", 통과점수: "낙찰자 결정 기준 점수", 참가신청: "입찰참가신청", 정정: "정정공고" };

const price = (v) => (v ? `${won(v)} (${shortKoreanWon(v)})` : "정보 없음");
const isActive = (n) => n.status !== "CLOSED" && n.status !== "CANCELLED";
const noticeLine = (n) => {
  const d = nextDeadline(n);
  return `· ${n.title}\n   ${d.label} ${shortDateTime(d.iso)} · 추정가격 ${n.estimatedPrice ? shortKoreanWon(n.estimatedPrice) : "-"}${n.judgment?.overall ? ` · ${JUDGE[n.judgment.overall]}` : ""}`;
};
const src = (n, label) => ({ label: label ?? n.title, notice_no: n.id });
/** 받침에 맞는 조사: topic("A값") → "A값은", topic("투찰") → "투찰은", topic("개찰일") → … (한글이 아니면 '은(는)') */
const topic = (w) => {
  const c = w.charCodeAt(w.length - 1);
  if (c < 0xac00 || c > 0xd7a3) return `${w}은(는)`;
  return `${w}${(c - 0xac00) % 28 ? "은" : "는"}`;
};
const termAnswer = (term) => ({ text: `${topic(term)} ${GLOSSARY[term]}`, sources: [{ label: "입찰 용어 사전" }] });

/* ───────── 용어 ───────── */
function findTerm(q) {
  const lower = q.toLowerCase().replace(/\s+/g, "");
  for (const [alias, term] of Object.entries(TERM_ALIASES)) if (lower.includes(alias)) return term;
  return Object.keys(GLOSSARY)
    .sort((a, b) => b.length - a.length)
    .find((k) => lower.includes(k.toLowerCase().replace(/\s+/g, "")));
}

/* ───────── 공고 1건 ───────── */
function judgmentAnswer(n, company) {
  if (!company) return { text: "업체정보를 등록하면 이 공고의 참가 자격을 우리 업체와 비교해 드립니다. 업체정보 메뉴에서 등록해 주세요.", sources: [] };
  const j = n.judgment;
  const lead = {
    MATCH: "우리 업체 정보로 확인해 보니 이 공고는 참가할 수 있는 것으로 보입니다(1차 판정).",
    REVIEW: "우리 업체 정보로 확인해 보니 직접 확인이 필요한 조건이 있습니다.",
    MISMATCH: "우리 업체 정보로 확인해 보니 맞지 않는 조건이 있어 참가가 어려워 보입니다.",
  }[j.overall] ?? "우리 업체 정보로 확인했지만 판정을 내리지 못했습니다. 아래 조건을 직접 확인해 주세요.";
  const lines = [lead, "", "조건별 결과는 다음과 같습니다."];
  for (const it of j.items) lines.push(`· ${it.label}: ${ITEM[it.status] ?? "-"} — ${it.reason}`);
  if (j.overall === "REVIEW") lines.push("\n'확인 필요' 항목은 공고문의 입찰참가자격에서 직접 확인해 주세요.");
  if (j.overall === "MATCH") lines.push("\nSRM 조건만 비교한 1차 결과입니다. 공고문의 추가 조건(실적·공동수급 등)은 따로 확인해 주세요.");
  return { text: lines.join("\n"), sources: [src(n, "공고 상세 · 판정표")] };
}

function conditionAnswer(n, key, company) {
  const it = n.judgment.items.find((i) => i.key === key);
  if (!it) return null;
  const lines = [`이 공고의 ${it.label} 조건은 '${it.required}'입니다.`];
  if (company && it.status) lines.push(`우리 업체 정보${it.company && it.company !== "-" ? `(${it.company})` : ""}와 비교하면 '${ITEM[it.status]}'입니다. ${it.reason}`);
  else if (!company) lines.push("업체정보를 등록하면 우리 업체와 비교해 드립니다.");
  if (it.mode === "MANUAL") lines.push("이 조건은 발주처 담당자가 직접 심사하는 수동심사 항목입니다.");
  return { text: lines.join("\n"), sources: [src(n, "공고 상세 · 판정표")] };
}

/** 날짜가 오늘(0)·내일(1)·그 밖(null)인지 (내 컴퓨터 시간 기준) */
const dayOffset = (iso) => {
  const a = new Date(iso); const b = new Date();
  a.setHours(0, 0, 0, 0); b.setHours(0, 0, 0, 0);
  const d = Math.round((a - b) / 86400000);
  return d === 0 || d === 1 ? d : null;
};

function scheduleAnswer(n, q = "") {
  const s = n.schedule;
  const row = (label, iso) => `· ${label}: ${iso ? fullDateTime(iso) : "미정"}${iso && timeLeft(iso) ? ` (${timeLeft(iso)})` : iso ? " (지남)" : ""}`;
  const lines = [
    row("참가신청 시작", s.applyStart),
    row("참가신청 마감", s.applyEnd),
    row("투찰 마감", s.bidEnd),
    row("개찰", s.opening),
  ];
  // 물어본 일정을 첫 문장에 답한다 (개찰 / 투찰 / 참가신청, 없으면 다음 마감)
  const asked = /개찰/.test(q) ? ["개찰", s.opening] : /투찰/.test(q) ? ["투찰 마감", s.bidEnd] : /신청/.test(q) ? ["참가신청 마감", s.applyEnd] : null;
  const d = nextDeadline(n);
  const left = d.iso && timeLeft(d.iso);
  let lead;
  if (asked) {
    const [label, iso] = asked;
    lead = !iso ? `${topic(label)} 아직 정해지지 않았습니다.`
      : `${topic(label)} ${fullDateTime(iso)}입니다${timeLeft(iso) ? `(${timeLeft(iso)})` : "(이미 지났습니다)"}.`;
  } else if (/오늘|내일/.test(q)) {
    const day = /오늘/.test(q) ? 0 : 1;
    const word = day ? "내일" : "오늘";
    lead = left && dayOffset(d.iso) === day
      ? `네, 이 공고는 ${word} 마감입니다. ${d.label} ${fullDateTime(d.iso)}입니다(${left}).`
      : left ? `아니요, 이 공고는 ${word} 마감이 아닙니다. 다음 마감은 ${d.label} ${fullDateTime(d.iso)}입니다(${left}).`
        : "아니요, 이 공고는 참가신청과 투찰 마감이 모두 지났습니다.";
  } else {
    lead = left ? `다음 마감은 ${d.label} ${fullDateTime(d.iso)}입니다(${left}).` : "참가신청과 투찰 마감이 모두 지났습니다.";
  }
  return { text: `${lead}\n\n전체 일정은 다음과 같습니다.\n${lines.join("\n")}`, sources: [src(n, "공고 상세 · 일정")] };
}

function amountAnswer(n, q) {
  const lines = [];
  const wantA = /a값|에이값/i.test(q);
  const val = (v) => (v ? price(v) : null);
  const est = () => lines.push(val(n.estimatedPrice) ? `이 공고의 추정가격은 ${val(n.estimatedPrice)}입니다.` : "이 공고는 추정가격 정보가 없습니다.");
  const base = () => lines.push(val(n.basePrice) ? `이 공고의 기초금액은 ${val(n.basePrice)}입니다.` : "기초금액은 아직 공개되지 않았습니다.");
  // 물어본 금액을 먼저 말한다
  if (/예정\s*가격/.test(q)) {
    lines.push("예정가격은 개찰 때 정해져 공개되므로 지금은 알 수 없습니다.");
    base();
    return { text: lines.join("\n"), sources: [src(n, "공고 상세 · 금액")] };
  }
  if (/기초/.test(q)) { base(); if (/추정/.test(q)) est(); }
  else if (!wantA || /추정/.test(q)) { est(); base(); }
  if (n.aAmount === 0) lines.push("A값은 없습니다. SRM에 0으로 등록되어 있으며, 주로 A값을 쓰지 않는 용역 공고입니다.");
  else lines.push(n.aAmount == null ? "A값은 아직 수집되지 않았습니다." : `A값은 ${price(n.aAmount)}입니다.`);
  return { text: lines.join("\n"), sources: [src(n, "공고 상세 · 금액")] };
}

async function evaluationAnswer(n, ctx) {
  const ev = await ctx.loadEvaluation(n.id);
  if (ev.under_review) return { text: "이 공고의 배점은 관리자가 확인하고 있어 아직 알려 드릴 수 없습니다. 확인이 끝나면 점수 계산 탭에 표시됩니다. 그동안은 적격심사기준 원문을 확인해 주세요.", sources: [src(n, "점수 계산 탭")] };
  if (!ev.rules?.length) return { text: `이 공고는 배점을 아직 확인하지 못했습니다 (${ev.reason ?? "사유 없음"}). 점수 계산 탭에서 적격심사기준을 직접 올릴 수 있습니다.`, sources: [src(n, "점수 계산 탭")] };
  const pass = ev.summary?.pass_score;
  const lines = [];
  lines.push(pass != null ? `통과 기준을 확인해 보니 낙찰자 결정 기준 점수는 ${pass}점 이상입니다.` : "이 공고의 배점을 확인했습니다. 통과 기준 점수는 저장된 값이 없습니다.");
  lines.push("", "배점은 다음과 같습니다.");
  const priceRule = ev.rules.find((r) => r.category === "PRICE");
  if (priceRule) lines.push(`· 입찰가격 ${priceRule.max_score}점: ${priceRule.formula ?? "산식은 아직 저장되지 않음"}${priceRule.parameters?.subtract_a ? " (A값을 뺀 금액으로 계산)" : ""}`);
  for (const r of ev.rules.filter((x) => !["PASS_SCORE", "PRICE"].includes(x.category))) {
    lines.push(`· ${r.name} ${r.max_score == null ? "(가감점)" : `${r.max_score}점`}${r.children?.length ? ` — ${r.children.map((c) => c.name).slice(0, 4).join(", ")}${r.children.length > 4 ? " 등" : ""}` : ""}`);
  }
  if (ev.status === "확인 필요") lines.push(`\n${ev.reason}. 원문과 한 번 더 비교해 주세요.`);
  lines.push("\n예상 점수는 '점수 계산' 탭에서 직접 계산해 보실 수 있습니다.");
  return { text: lines.join("\n"), sources: [src(n, "점수 계산 탭 · 배점")] };
}

async function docDueAnswer(n, ctx) {
  const r = await ctx.loadSchedule(n.id);
  const due = r.events?.find((e) => e.event_type === "QUALIFICATION_DOC_DUE");
  if (!due) return { text: "이 공고의 기준서에서 적격심사 서류 제출기한 문구를 찾지 못했습니다. 공고문과 적격심사기준 원문을 확인해 주세요.", sources: [src(n, "원본 문서")] };
  const days = due.note?.match(/(\d+)\s*일\s*이상/)?.[1];
  return {
    text: [
      "적격심사 서류 제출기한은 미리 정해진 날짜가 없습니다. 개찰 후 적격심사 대상자로 통보를 받으면 그때 정해집니다.",
      days ? `기준서상 통보일로부터 ${days}일 이상의 기한이 주어집니다.` : null,
      `\n기준서 원문: "${due.note}"`,
    ].filter(Boolean).join("\n"),
    sources: [src(n, "공고 상세 · 서류 기한")],
  };
}

function summaryAnswer(n) {
  const d = nextDeadline(n);
  return {
    text: [
      "이 공고의 주요 내용은 다음과 같습니다.",
      `· ${n.title}`,
      `· ${n.issuer} · ${n.category}`,
      `· 추정가격 ${price(n.estimatedPrice)}`,
      `· ${d.label} ${fullDateTime(d.iso)}${timeLeft(d.iso) ? ` (${timeLeft(d.iso)})` : ""}`,
      `· 지역: ${n.regionLabel}`,
      n.judgment?.overall ? `· 1차 판정: ${JUDGE[n.judgment.overall]}` : null,
    ].filter(Boolean).join("\n"),
    sources: [src(n, "공고 상세")],
  };
}

/* ───────── 목록 질문 ───────── */
// "참가할 수 있는 공고", "참가 가능한 공고" (이슈 #208)
const ELIGIBLE = /(참가|참여|입찰)\s*(할\s*수|가능)/;
// 업체 기준으로 골라 달라는 질문: 참가 가능 / 추천 / 맞춤 / 우리 업체
const FOR_COMPANY = /(참가|참여|입찰)\s*(할\s*수|가능)|추천|맞춤|우리\s*(업체|회사)/;

function listAnswer(q, ctx) {
  const { notices, company } = ctx;
  // 업체 없이 추천을 물으면 전체 공고로 대신 답하지 않는다
  if (!company && FOR_COMPANY.test(q)) {
    return { text: "선택된 업체가 없어 우리 업체에 맞는 공고를 고를 수 없습니다.\n업체정보 메뉴에서 업체를 등록하거나 선택한 뒤 다시 물어봐 주세요.", sources: [] };
  }
  let list = notices.filter(isActive);
  const conds = [];
  // 업체가 있으면 기본은 추천(조건 불일치 제외)
  if (company && !/전체|모든|불일치/.test(q)) {
    list = list.filter((n) => n.judgment?.overall !== "MISMATCH");
    conds.push("추천 공고");
  }
  if (company && ELIGIBLE.test(q)) {
    list = list.filter((n) => n.judgment?.overall === "MATCH");
    conds.push("참가 가능");
  } else if (/확인\s*필요/.test(q)) {
    list = list.filter((n) => n.judgment?.overall === "REVIEW");
    conds.push("확인 필요");
  }
  if (/용역/.test(q)) {
    list = list.filter((n) => n.type === "SERVICE");
    conds.push("용역");
  } else if (/공사\s*(공고|만|는|가)/.test(q) || /^공사/.test(q)) {
    list = list.filter((n) => n.type === "CONSTRUCTION");
    conds.push("공사");
  }
  const area = AREAS.find(([name]) => q.includes(name));
  // 모르는 지역 이름이면 지역 조건 없이 전체 목록으로 대신 답하지 않는다
  const areaWord = !area && q.match(/([가-힣]{2,4}?)\s*(?:지역|도)\s*(?:의\s*)?공고/)?.[1];
  if (areaWord && !/전체|모든|모두/.test(areaWord)) {
    return { text: `'${areaWord}' 지역을 알아듣지 못했습니다.\n서울·경기·전남 같은 시도 이름이나 수도권·충청·호남(전라)·영남(경상)으로 물어봐 주세요.`, sources: [] };
  }
  if (area) {
    list = list.filter((n) => n.areas?.some((c) => area[1].includes(c)));
    conds.push(`${area[0]} 지역(지역 제한 또는 발주 본부 기준)`);
  }
  // 추정가격 기준 ("10억 이상", "5억 미만")
  const amt = q.match(/(\d+(?:\.\d+)?)\s*억\s*(?:원\s*)?(이상|넘|초과|이하|미만|아래|안\s*되)/);
  if (amt) {
    const v = Number(amt[1]) * 1e8;
    const op = amt[2] === "이상" ? "이상" : amt[2] === "이하" ? "이하" : /넘|초과/.test(amt[2]) ? "초과" : "미만";
    const ok = { 이상: (p) => p >= v, 이하: (p) => p <= v, 초과: (p) => p > v, 미만: (p) => p < v }[op];
    list = list.filter((n) => n.estimatedPrice != null && ok(n.estimatedPrice));
    conds.push(`추정가격 ${amt[1]}억 ${op}`);
  }
  const now = Date.now();
  const within = (days) => (n) => new Date(nextDeadline(n).iso).getTime() - now <= days * 86400000;
  if (/오늘/.test(q)) {
    const end = new Date(); end.setHours(23, 59, 59, 999);
    list = list.filter((n) => new Date(nextDeadline(n).iso) <= end);
    conds.push("오늘 마감");
  } else if (/내일/.test(q)) {
    const end = new Date(); end.setDate(end.getDate() + 1); end.setHours(23, 59, 59, 999);
    list = list.filter((n) => new Date(nextDeadline(n).iso) <= end);
    conds.push("내일까지 마감");
  } else if (/이번\s*주|일주일|7일/.test(q)) {
    list = list.filter(within(7));
    conds.push("7일 안에 마감");
  }
  let sortLabel = "마감 임박순";
  if (/(금액|가격).*(큰|높|많)|(큰|높은|비싼)\s*(공고|금액)/.test(q)) {
    list = [...list].sort((a, b) => (b.estimatedPrice ?? 0) - (a.estimatedPrice ?? 0));
    sortLabel = "금액 높은순";
  } else if (/(금액|가격).*(작|낮|적)|(작은|낮은|싼)\s*(공고|금액)/.test(q)) {
    list = [...list].sort((a, b) => (a.estimatedPrice ?? Infinity) - (b.estimatedPrice ?? Infinity));
    sortLabel = "금액 낮은순";
  } else {
    list = [...list].sort((a, b) => new Date(nextDeadline(a).iso) - new Date(nextDeadline(b).iso));
  }
  const what = conds.length ? `조건(${conds.join(" · ")})에 맞는 공고` : "진행 중인 공고";
  if (!list.length) return { text: `${what}는 지금 없습니다.\n조건을 바꿔 다시 물어보시거나, 추천 공고 목록의 필터를 이용해 보세요.`, sources: [] };
  const top = list.slice(0, 5);
  // 업체 판정으로 고른 목록은 참가 가능·확인 필요 건수를 나눠 알리고 1차 판정임을 밝힌다
  const judged = company && conds.some((c) => ["추천 공고", "참가 가능", "확인 필요"].includes(c));
  const count = (o) => list.filter((n) => n.judgment?.overall === o).length;
  const split = judged && count("MATCH") && count("REVIEW") ? ` (${JUDGE.MATCH} ${count("MATCH")}건 · ${JUDGE.REVIEW} ${count("REVIEW")}건)` : "";
  const head = `${what}는 ${list.length}건입니다${split}.${list.length > 5 ? ` ${sortLabel}으로 5건을 먼저 보여 드립니다.` : ""}`;
  const note = judged ? `\n\n${company.name ?? "선택한 업체"} 정보와 SRM 조건만 비교한 1차 판정입니다. 공고문의 추가 조건은 공고 상세에서 확인해 주세요.` : "";
  return {
    text: `${head}\n${top.map(noticeLine).join("\n")}${note}`,
    sources: top.map((n) => src(n)),
  };
}

/* ───────── 도움말 ───────── */
const HELP = (hasNotice) =>
  [
    "죄송합니다. 이 질문에는 아직 답하지 못합니다. 지금은 이런 질문에 답할 수 있습니다.",
    hasNotice ? "· 이 공고: 참가할 수 있어? / 면허·지역 조건은? / 마감 언제야? / 추정가격·A값 얼마야? / 기준점수는? / 적격심사 서류 언제까지?" : "· 공고를 열고 질문하면 그 공고의 조건·일정·금액·배점을 알려 드립니다.",
    "· 공고 찾기: 이번 주 마감 공고 / 참가 가능한 공고 / 경기 지역 공고 / 용역 공고 / 금액 큰 공고",
    "· 용어: A값이 뭐야? / 적격심사가 뭐야?",
  ].join("\n");

/** 질문 → 답 (비동기: 배점·일정은 필요할 때만 서버에서 받는다) */
export async function answer(question, ctx) {
  const q = question.trim();
  const n = ctx.notice;
  const asksMeaning = /(뭐야|뭔가요|뭐예요|무엇|뜻|의미|이란|란\?|설명해)/.test(q);
  const term = findTerm(q);

  // 0) 짧은 인사·감사 인사
  if (q.length <= 15 && /^(안녕|하이|hi\b|hello)/i.test(q)) return { text: "안녕하세요. 공고나 입찰에 대해 궁금한 점을 물어봐 주세요.", sources: [] };
  if (q.length <= 15 && /고마워|고맙|감사|땡큐|ㄳ|ㄱㅅ/.test(q)) return { text: "도움이 되어 다행입니다. 더 궁금한 점이 있으면 물어봐 주세요.", sources: [] };

  // 1) 용어 설명 ("A값이 뭐야?") — 단, 공고 기준에서 '얼마'·'이 공고'로 물으면 그 공고의 값으로
  if (term && asksMeaning && !(n && /얼마|금액은|몇|이\s*공고/.test(q))) {
    return termAnswer(term);
  }

  // 2) 공고 1건에 대한 질문
  // 날짜 단어는 입찰 관련 단어와 함께일 때만 공고 찾기로 본다 ("오늘 날씨"는 제외).
  // 공고를 연 상태에서 "오늘 마감이야?"는 이 공고의 일정 질문이라 '공고·목록·추천'이 있어야 찾기로 본다
  const dated = /이번\s*주|오늘|내일|일주일|7일/.test(q) && (n ? /(공고|목록|추천)/ : /(공고|마감|일정|목록|입찰|개찰|투찰|추천)/).test(q);
  // "참가할 수 있는 공고 추천해줘"처럼 업체 기준 공고 찾기도 목록 질문으로 본다 (이슈 #208)
  const listy = (/(공고|목록).*(알려|보여|찾아|있어|몇)|몇\s*(개|건)/.test(q) || dated || (/공고|목록/.test(q) && FOR_COMPANY.test(q))) && !/(이|해당|그)\s*공고|정정/.test(q);
  // 투찰 금액 추천 요청은 공고 추천(목록)으로 넘기지 않는다
  if (/(얼마로|얼마에|얼마를)\s*(써|쓰|투찰|넣|내)|투찰\s*(금액|가)\s*(추천|정해|얼마)/.test(q)) {
    return { text: "입찰메이트는 투찰 금액을 추천하지 않습니다.\n공고 상세의 '점수 계산' 탭에서 금액을 넣어 보면 예상 가격점수를 계산할 수 있습니다.", sources: n ? [src(n, "점수 계산 탭")] : [] };
  }
  if (n && !listy) {
    const source = [src(n, "공고 상세 · 원본 문서")];
    if (/정정/.test(q)) return { text: n.correction ?? "이 공고는 정정 공고로 표시되어 있지 않습니다. 최신 내용은 공고 원문에서 확인해 주세요.", sources: source };
    if (/서류/.test(q) && /(기한|언제|마감|까지)/.test(q)) return docDueAnswer(n, ctx);
    if (/서류/.test(q)) return { text: "제출 서류 목록은 공고 상세의 '필요서류' 탭에서 확인해 주세요.", sources: [src(n, "공고 상세 · 필요서류")] };
    if (/면허/.test(q)) return conditionAnswer(n, "license", ctx.company) ?? judgmentAnswer(n, ctx.company);
    if (/지역/.test(q)) return conditionAnswer(n, "region", ctx.company) ?? judgmentAnswer(n, ctx.company);
    if (/주력\s*분야/.test(q)) return conditionAnswer(n, "licenseMain", ctx.company) ?? judgmentAnswer(n, ctx.company);
    if (/제한경쟁|자격\s*조건|중소기업|소기업|소상공인/.test(q)) return conditionAnswer(n, "qualification", ctx.company) ?? judgmentAnswer(n, ctx.company);
    if (/(기준\s*점수|통과|커트|배점|산식|점수|적격\s*심사)/.test(q)) return evaluationAnswer(n, ctx);
    // 화면 데이터에 없는 항목은 다른 값으로 대신 답하지 않는다
    if (/보증금|공동\s*(수급|도급)|하도급|실적|공사\s*기간|공기\s*는|현장\s*설명|하한율|낙찰률/.test(q)) {
      return { text: "이 내용은 입찰메이트 화면에 정리된 정보에 없습니다. 공고문 원문에서 확인해 주세요.\n원문은 공고 상세의 '원본 문서'에서 내려받을 수 있습니다.", sources: source };
    }
    if (/(추정\s*가격|기초\s*금액|예정\s*가격|a값|에이값|금액|얼마|가격|규모)/i.test(q)) return amountAnswer(n, q);
    if (/(마감|언제|일정|개찰|투찰|남은|시간|며칠)/.test(q)) return scheduleAnswer(n, q);
    if (/(참가|참여|입찰할\s*수|자격|가능|될까|되나)/.test(q)) return judgmentAnswer(n, ctx.company);
    if (/(어디|발주|부서|요약|정리|알려|뭐야|무슨)/.test(q)) return summaryAnswer(n);
  }

  // 공고를 열지 않고 한 공고에 대한 것을 물으면 공고부터 고르도록 안내한다
  if (!n && !listy && /(이|해당|그)\s*공고|정정|마감\s*(언제|이야|일|까지)|언제\s*마감|(추정\s*가격|기초\s*금액|예정\s*가격|a값|에이값).*얼마|기준\s*점수|통과\s*(점수|기준)|참가할\s*수|입찰할\s*수|(면허|지역)\s*조건|서류/i.test(q)) {
    return { text: "어느 공고에 대한 질문인지 알 수 없어 답하지 못했습니다.\n공고 상세에서 '💬 이 공고에 대해 묻기'를 누르거나, 질문에 공고번호(예: E012608362)를 넣어 주세요.", sources: [] };
  }

  // 3) 공고 찾기·개수
  if (listy || /(공고|목록|추천)/.test(q)) return listAnswer(q, ctx);

  // 4) 용어 (물음 표현 없이 용어만: "A값?")
  if (term) return termAnswer(term);

  return { text: HELP(Boolean(n)), sources: [], help: true };
}
