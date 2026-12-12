import { useEffect, useMemo, useRef, useState } from "react";
import { Link, useSearchParams } from "react-router-dom";
import { searchNotices } from "../api/client.js";
import { isoOf } from "../lib/adapt.js";
import CompanyCard from "../components/dashboard/CompanyCard.jsx";
import FavoritesCalendar from "../components/dashboard/FavoritesCalendar.jsx";
import NoticeCard from "../components/dashboard/NoticeCard.jsx";
import Select from "../components/Select.jsx";
import { Disclaimer, EmptyState, Highlight, Money, isInactive, useEscape } from "../components/ui.jsx";
import { nextDeadline, trackStage } from "../lib/notice.js";
import { load, save } from "../lib/storage.js";
import { fullDateTime, shortDateTime } from "../lib/format.js";
import { useCountUp } from "../lib/motion.js";
import { useAppState } from "../state/AppState.jsx";
import TestLoginButton from "../components/TestLoginButton.jsx";
import { surveyDone } from "../lib/feedback.js";
import "./Dashboard.css";

/** 요약 숫자: 화면에 들어오면 0부터 올라간다. 누르면 그 공고만 보고, 다시 누르면 푼다 */
function Stat({ value, label, tone, active, onClick }) {
  const [ref, shown] = useCountUp(value);
  return (
    <li className={tone ? `stat-${tone}` : undefined}>
      <button type="button" className="stat-btn" aria-pressed={active} onClick={onClick} title={active ? "다시 누르면 전체 보기" : `${label} 공고만 보기`}>
        <span ref={ref} className="stat-num num">{shown}</span>
        <span className="stat-label">{label}</span>
      </button>
    </li>
  );
}

const DEFAULT_FILTERS = {
  judgment: "ALL", // ALL | MATCH | REVIEW
  type: "ALL", // ALL | CONSTRUCTION | SERVICE
  sort: "deadline", // deadline | newest(공고일 최신순) | price | priceAsc
  favoritesOnly: false,
  showInactive: false,
  showMismatch: false,
  region: "ALL", // ALL | MINE(우리 지역 한정 공고) | NATIONWIDE(지역 제한 없음)
  area: "", // 보고 싶은 시·도 (SRM 광역 코드, NONE=미분류). 비어 있으면 전체
  myLicense: false, // 우리 면허가 요구 조건에 들어간 공고만
  noRestriction: false, // 면허·자격·지역·주력분야 제한이 하나도 없는 공고만
  includeUnchecked: false, // 위 필터에서 조건을 아직 확인 못 한 공고도 포함 (#106)
  priceMin: null, // 추정가격 (원)
  priceMax: null,
  dateFrom: "", // 공고일 범위 (YYYY-MM-DD, 비우면 제한 없음)
  dateTo: "",
};

const SORTS = ["deadline", "newest", "price", "priceAsc"];
const DAY_RE = /^\d{4}-\d{2}-\d{2}$/;
/** 브라우저에 저장된 필터를 믿지 않고 하나씩 검사한다 (값이 깨져 목록이 비지 않게) */
function cleanFilters(raw) {
  const f = { ...DEFAULT_FILTERS };
  if (!raw || typeof raw !== "object") return f;
  for (const k of ["favoritesOnly", "showInactive", "showMismatch", "myLicense", "noRestriction", "includeUnchecked"]) if (typeof raw[k] === "boolean") f[k] = raw[k];
  if (["ALL", "MATCH", "REVIEW"].includes(raw.judgment)) f.judgment = raw.judgment;
  if (["ALL", "CONSTRUCTION", "SERVICE"].includes(raw.type)) f.type = raw.type;
  if (SORTS.includes(raw.sort)) f.sort = raw.sort;
  if (["ALL", "MINE", "NATIONWIDE"].includes(raw.region)) f.region = raw.region;
  if (AREA_LABEL[raw.area]) f.area = raw.area;
  for (const k of ["priceMin", "priceMax"]) if (typeof raw[k] === "number" && Number.isFinite(raw[k]) && raw[k] > 0) f[k] = raw[k];
  // 형식만 맞고 없는 날짜(2026-99-99 등)는 버린다
  for (const k of ["dateFrom", "dateTo"]) if (typeof raw[k] === "string" && DAY_RE.test(raw[k]) && !Number.isNaN(Date.parse(raw[k])) && new Date(raw[k]).toISOString().slice(0, 10) === raw[k]) f[k] = raw[k];
  return f;
}

/** 금액 빠른 선택 (추정가격) */
const EOK = 1e8;
const PRICE_PRESETS = [
  { label: "1억 미만", min: null, max: EOK },
  { label: "1~3억", min: EOK, max: 3 * EOK },
  { label: "3~10억", min: 3 * EOK, max: 10 * EOK },
  { label: "10~50억", min: 10 * EOK, max: 50 * EOK },
  { label: "50억 이상", min: 50 * EOK, max: null },
];
const eokText = (v) => `${Math.round((v / EOK) * 100) / 100}억`;
const priceLabel = (min, max) => (min != null && max != null ? `${eokText(min)}~${eokText(max)}` : min != null ? `${eokText(min)} 이상` : `${eokText(max)} 미만`);

/** 상세 필터(패널 안) 중 기본값에서 바뀐 것들 → 위쪽 요약 칩 */
function activeChips(f, dated = true) {
  const chips = [];
  if (f.favoritesOnly) chips.push({ key: "favoritesOnly", label: "★ 관심공고만", reset: { favoritesOnly: false } });
  if (f.showInactive) chips.push({ key: "showInactive", label: "마감건 포함", reset: { showInactive: false } });
  if (f.showMismatch) chips.push({ key: "showMismatch", label: "조건불일치 포함", reset: { showMismatch: false } });
  if (f.region === "MINE") chips.push({ key: "region", label: "우리 지역 한정 공고", reset: { region: "ALL" } });
  if (f.region === "NATIONWIDE") chips.push({ key: "region", label: "지역 제한 없음(전국)", reset: { region: "ALL" } });
  if (f.area) chips.push({ key: "area", label: `지역 ${AREA_LABEL[f.area]}`, reset: { area: "" } });
  if (f.myLicense) chips.push({ key: "myLicense", label: "우리 면허 요구 공고", reset: { myLicense: false } });
  if (f.noRestriction) chips.push({ key: "noRestriction", label: f.includeUnchecked ? "제한 조건 없는 공고 (미확인 포함)" : "제한 조건 없는 공고", reset: { noRestriction: false, includeUnchecked: false } });
  if (f.priceMin != null || f.priceMax != null)
    chips.push({ key: "price", label: `금액 ${priceLabel(f.priceMin, f.priceMax)}`, reset: { priceMin: null, priceMax: null } });
  if (dated && (f.dateFrom || f.dateTo))
    chips.push({ key: "date", label: `공고일 ${f.dateFrom ? f.dateFrom.slice(2).replace(/-/g, ".") : "처음"} ~ ${f.dateTo ? f.dateTo.slice(2).replace(/-/g, ".") : "오늘"}`, reset: { dateFrom: "", dateTo: "" } });
  return chips;
}

/** 공고 지역 고르기: SRM 광역 코드 묶음 (지역 제한 광역 또는 발주 본부로 정한 notice.areas 와 비교) */
/** 공고 지역 고르기 (시·도): SRM 광역 코드. 공고의 notice.areas(지역 제한 광역 또는 발주 본부로 정한 광역)와 비교 */
const AREA_OPTIONS = [
  ["S", "서울"], ["H", "인천"], ["G", "경기"], ["F", "강원"], ["C", "충북"], ["D", "대전"], ["L", "세종"], ["R", "충남"],
  ["J", "전북"], ["I", "광주·전남"], ["T", "대구"], ["K", "경북"], ["B", "부산"], ["Z", "울산"], ["M", "경남"], ["E", "제주"],
  ["NONE", "지역 미분류"],
];
const AREA_LABEL = Object.fromEntries(AREA_OPTIONS);
const inArea = (n, code) => (code === "NONE" ? !n.areas?.length : n.areas?.includes(code));

const COND_KEYS = ["license", "qualification", "region", "licenseMain"];
const isRestrictionFree = (n) => COND_KEYS.every((k) => n.conditions[k]?.status === "제한 없음");
/** 확인된 제한은 없음 (제한 없음 + 아직 확인 못 함). 수집 실패를 제한 없음으로 단정하지 않으려고 따로 둔다 */
const hasNoKnownRestriction = (n) => COND_KEYS.every((k) => !n.conditions[k] || ["제한 없음", "확인 필요"].includes(n.conditions[k].status));

export default function Dashboard() {
  const { user, company, companyLoading, notices: allNotices, lastRun, loading: noticesLoading, error, reload, favorites, loadClosedNotices, closedLoading } = useAppState();
  // 업체 기준 판정 전에는 목록을 보여 주지 않는다 (판정 없는 목록이 추천처럼 보이지 않게)
  const loading = noticesLoading || user === undefined || companyLoading;
  const notices = allNotices;
  // 업체가 있어야 맞춤 추천(판정·우리 조건 필터). 로그인 전이나 업체가 없으면 전체 공고 목록만
  const personal = Boolean(company);
  const [saved, setFilters] = useState(() => cleanFilters(load("filters", {})));
  // 저장된 필터 중 업체·로그인이 있어야 의미 있는 것은 지금 상태에 맞게 끈다 (저장값은 그대로 둔다)
  const filters = useMemo(
    () =>
      personal
        ? saved
        : { ...saved, judgment: "ALL", showMismatch: false, myLicense: false, region: saved.region === "MINE" ? "ALL" : saved.region, favoritesOnly: user ? saved.favoritesOnly : false },
    [saved, personal, user],
  );
  const sentinelRef = useRef(null);
  const sideRef = useRef(null);
  const stickyRef = useRef(null);
  const stuckRef = useRef(false);
  // 왼쪽 업체 카드 높이: 아래 달력이 오른쪽 공고 목록(안내 문구)과 같은 높이에서 시작하도록 맞춘다
  const [companyHeight, setCompanyHeight] = useState(null);
  // 왼쪽 칸이 화면보다 길면 고정을 푼다 (칸 안 스크롤바 없이 아래까지 보이게)
  const [sideTooTall, setSideTooTall] = useState(false);
  useEffect(() => {
    const side = sideRef.current;
    if (!side) return undefined;
    const check = () => {
      const header = parseFloat(getComputedStyle(document.documentElement).getPropertyValue("--header-h")) || 64;
      setSideTooTall(side.offsetHeight > window.innerHeight - header - 36);
    };
    check();
    const ro = new ResizeObserver(check);
    ro.observe(side);
    window.addEventListener("resize", check);
    return () => {
      ro.disconnect();
      window.removeEventListener("resize", check);
    };
  }, []);
  useEffect(() => {
    const layoutTop = (el) => {
      let y = 0;
      for (let e = el; e; e = e.offsetParent) y += e.offsetTop; // transform(등장 효과)의 영향을 받지 않는 위치
      return y;
    };
    const measure = () => {
      const side = sideRef.current;
      const next = stickyRef.current?.nextElementSibling;
      // 두 열 배치일 때만, 그리고 고정(축소) 상태가 아닐 때만 잰다 (스크롤 중 카드가 커졌다 작아졌다 하지 않게)
      if (!side || !next || window.innerWidth <= 960) return setCompanyHeight(null);
      if (stuckRef.current) return undefined;
      const gap = parseFloat(getComputedStyle(side).rowGap) || 16;
      // 상세 필터 패널을 잠깐 여는 동안에는 다시 재지 않는다 (열고 닫을 때 왼쪽 카드가 늘었다 줄었다 하지 않게)
      if (stickyRef.current.querySelector(".filter-panel")) return undefined;
      const h = layoutTop(next) - layoutTop(side) - gap;
      setCompanyHeight(h > 0 ? Math.round(h) : null);
      return undefined;
    };
    measure();
    const ro = new ResizeObserver(measure);
    if (stickyRef.current) ro.observe(stickyRef.current);
    window.addEventListener("resize", measure);
    return () => {
      ro.disconnect();
      window.removeEventListener("resize", measure);
    };
  }, []);
  const [stuck, setStuck] = useState(false);
  useEffect(() => {
    // 표시가 상단 헤더 위로 올라가면 고정 상태로 본다 (헤더는 두 줄이 되면 높아진다)
    // (값이 같으면 React가 다시 그리지 않으므로 스크롤마다 호출해도 가볍다)
    const check = () => {
      const el = sentinelRef.current;
      if (el) {
        const header = parseFloat(getComputedStyle(document.documentElement).getPropertyValue("--header-h")) || 64;
        stuckRef.current = el.getBoundingClientRect().top < header + 1;
        setStuck(stuckRef.current);
      }
    };
    check();
    window.addEventListener("scroll", check, { passive: true });
    window.addEventListener("resize", check);
    return () => {
      window.removeEventListener("scroll", check);
      window.removeEventListener("resize", check);
    };
  }, []);

  /* ───────── 검색 (백엔드 GET /api/notices?q=, 공고명·공고번호) ─────────
   * 검색어는 주소(?q=)에 남겨 상세를 보고 돌아와도 유지한다.
   * 진행 중 공고는 지금 목록(판정 포함)에서 결과만 남기고, '마감건 포함'이면 마감 공고도 서버에서 찾아 따로 보여 준다. */
  const [params, setParams] = useSearchParams();
  const q = (params.get("q") ?? "").trim();
  const [text, setText] = useState(q);
  const [search, setSearch] = useState({ q: "", ids: null, closed: [], loading: false, error: null });
  const [closedShown, setClosedShown] = useState(20);
  useEffect(() => setText(q), [q]);
  useEffect(() => {
    // 입력이 멈추면(0.3초) 주소의 검색어를 바꾼다
    const next = text.trim();
    if (next === q) return undefined;
    const t = setTimeout(() => setParams(next ? { q: next } : {}, { replace: true }), 300);
    return () => clearTimeout(t);
  }, [text, q, setParams]);
  const noticesRef = useRef(notices);
  noticesRef.current = notices;
  useEffect(() => {
    if (!q) {
      setSearch({ q: "", ids: null, closed: [], loading: false, error: null });
      return undefined;
    }
    let alive = true;
    setSearch((s) => ({ ...s, loading: true, error: null }));
    setClosedShown(20);
    searchNotices(q, filters.showInactive)
      .then((r) => {
        if (!alive) return;
        const ids = new Set(r.notices.map((n) => n.notice_no));
        // 서버 검색은 공고명·공고번호만 본다 → 지금 목록(진행 중·관심공고)은 발주부서로도 찾는다
        const key = q.toLowerCase();
        noticesRef.current.forEach((n) => n.placeName?.toLowerCase().includes(key) && ids.add(n.id));
        // 지금 목록(진행 중)에 없는 결과 = 참가신청이 끝난 공고 → 가벼운 목록으로 (판정 없이). 걸러내기는 closedExtra에서
        setSearch({ q, ids, closed: filters.showInactive ? r.notices : [], loading: false, error: null });
      })
      .catch((e) => alive && setSearch({ q, ids: null, closed: [], loading: false, error: e }));
    return () => {
      alive = false;
    };
    // 공고 목록을 다 받은 뒤 한 번 더 (발주부서 검색은 목록이 있어야 해서)
  }, [q, filters.showInactive, noticesLoading]);
  const searching = Boolean(q);

  // '마감건 포함'을 켜면 마감 공고(상세 수집된 것)를 한 번 받아 목록에 넣는다
  useEffect(() => {
    if (filters.showInactive && !noticesLoading) loadClosedNotices();
  }, [filters.showInactive, noticesLoading, loadClosedNotices]);

  // 요약 칸으로 고른 보기 (active | review | soon | favorites). 하나만 고르고, 판정·상세 필터와 같이 걸린다. 저장하지 않는다
  const [picked, setQuick] = useState([]);
  // 업체가 없으면 '확인 필요'(업체 조건 비교) 칸이 없고, 로그인 전에는 '관심공고' 칸도 없다
  const statKeys = personal ? ["active", "review", "soon", "favorites"] : user ? ["active", "soon", "favorites"] : ["active", "soon"];
  const quick = picked.filter((k) => statKeys.includes(k));
  // 요약 칸은 탭처럼 하나만 고른다 (다른 칸을 누르면 바뀌고, 같은 칸을 다시 누르면 풀린다)
  const toggleQuick = (key) => setQuick((ks) => (ks.includes(key) ? [] : [key]));

  const update = (patch) => {
    setFilters((f) => {
      const next = { ...f, ...patch };
      save("filters", next);
      return next;
    });
  };
  // 걸러내는 것을 모두 푼다: 요약 칸·판정·공사/용역·상세 필터·검색어. 정렬은 거르는 게 아니라 둔다
  const resetAll = () => {
    setQuick([]);
    update({ ...DEFAULT_FILTERS, sort: filters.sort });
    setText("");
    setParams({}, { replace: true });
  };

  // 서버가 공고일을 아직 안 주면(공고일 값이 하나도 없으면) 공고일 필터는 쓰지 않는다. 걸면 목록이 통째로 비기 때문
  const dated = useMemo(() => notices.some((n) => n.noticeDate), [notices]);

  /** 이 공고를 지금 필터가 숨기는지 (모든 필터를 한곳에서 판단).
   * track: 관심공고 보기(상세 필터 '관심공고만' 또는 관심공고 칸). 사용자가 직접 고른 공고라 마감·조건불일치여도 숨기지 않는다
   * (참가한 공고의 투찰·개찰 일정을 따라가기 위해) */
  const filterOut = useMemo(() => {
    const held = new Set((company?.licenses ?? []).map((l) => l.code));
    return (n, track) => {
      if (track && !favorites.includes(n.id)) return true;
      if (!track && !filters.showMismatch && n.judgment.overall === "MISMATCH") return true;
      // "참가 가능"/"확인 필요" 필터에는 마감된 공고를 넣지 않는다 (참가할 수 없으므로). 관심공고 보기에서는 판정만 본다
      if (filters.judgment !== "ALL" && (n.judgment.overall !== filters.judgment || (!track && isInactive(n)))) return true;
      if (!track && !filters.showInactive && isInactive(n)) return true;
      if (filters.type !== "ALL" && n.type !== filters.type) return true;
      const region = n.conditions.region;
      if (filters.region === "NATIONWIDE" && region?.status !== "제한 없음") return true;
      if (filters.region === "MINE" && !(region?.status === "수집됨" && n.judgment.items.find((i) => i.key === "region")?.status === "MATCH")) return true;
      if (filters.area && !inArea(n, filters.area)) return true;
      if (filters.myLicense && !(n.conditions.license?.status === "수집됨" && n.conditions.license.items.some((i) => held.has(i.code)))) return true;
      if (filters.noRestriction && !(filters.includeUnchecked ? hasNoKnownRestriction(n) : isRestrictionFree(n))) return true;
      const price = n.estimatedPrice;
      if (filters.priceMin != null && !(price != null && price >= filters.priceMin)) return true;
      if (filters.priceMax != null && !(price != null && price < filters.priceMax)) return true;
      // 공고일 범위 (공고일을 모르는 공고는 범위를 정하면 뺀다)
      if (dated && filters.dateFrom && !(n.noticeDate && n.noticeDate >= filters.dateFrom)) return true;
      if (dated && filters.dateTo && !(n.noticeDate && n.noticeDate <= filters.dateTo)) return true;
      return false;
    };
  }, [filters, favorites, company, dated]);
  const chips = activeChips(filters, dated);
  const [panelOpen, setPanelOpen] = useState(false);
  // 휴대폰에서는 패널이 화면보다 길어 스크롤해야 아래 줄(추정가격·공고일)이 보인다.
  // 그래서 패널을 연 동안은 상단 고정을 풀고, 스크롤해도 닫지 않는다
  const scrollPanel = panelOpen && window.matchMedia("(max-width: 560px)").matches;
  // 스크롤해서 상단이 고정되면 상세 필터 패널은 닫는다 (고정 영역이 목록을 너무 가리지 않게)
  useEffect(() => {
    if (stuck && !scrollPanel) setPanelOpen(false);
  }, [stuck]); // eslint-disable-line react-hooks/exhaustive-deps
  // 검색 결과에 든 공고 (검색 중이 아니면 전체)
  const matched = useMemo(
    () => (searching && search.ids ? notices.filter((n) => search.ids.has(n.id)) : searching ? [] : notices),
    [notices, searching, search.ids],
  );
  const closedExtra = useMemo(() => {
    const known = new Set(notices.map((n) => n.id));
    return search.closed.filter((r) => !known.has(r.notice_no));
  }, [search.closed, notices]);

  // 요약 칸의 기준. 숫자와 눌렀을 때 보이는 목록이 같은 기준을 쓴다
  const quickTests = useMemo(() => {
    // 3일 내 마감 (#192): 지금부터 72시간(주말 포함) 안에 다음 마감(참가신청 → 투찰)이 있는 공고. 지난 마감·마감 시각 모름은 뺀다
    const now = Date.now();
    const soonLimit = now + 72 * 3600000;
    const active = (n) => !isInactive(n) && n.judgment.overall !== "MISMATCH";
    return {
      active,
      review: (n) => active(n) && n.judgment.overall === "REVIEW",
      soon: (n) => {
        const iso = nextDeadline(n).iso;
        const t = iso ? new Date(iso).getTime() : NaN;
        return active(n) && t > now && t <= soonLimit;
      },
      favorites: (n) => favorites.includes(n.id), // 목록에 실제로 있는 관심공고만
    };
  }, [favorites]);
  // 판정·상세 필터·검색어에 고른 요약 칸 기준을 모두 겹쳐 건다. 관심공고 칸도 관심공고 보기처럼 다음 일정 순으로 정렬한다
  const pass = (n, keys) => !filterOut(n, filters.favoritesOnly || keys.includes("favorites")) && keys.every((k) => quickTests[k](n));
  const track = filters.favoritesOnly || quick.includes("favorites");

  const visible = useMemo(() => {
    const list = matched.filter((n) => pass(n, quick));
    const byDeadline = (a, b) => new Date(nextDeadline(a).iso) - new Date(nextDeadline(b).iso);
    const byPrice = (a, b) => (b.estimatedPrice ?? 0) - (a.estimatedPrice ?? 0);
    // 금액 낮은순: 금액이 없는 공고는 맨 뒤로
    const byPriceAsc = (a, b) => (a.estimatedPrice ?? Infinity) - (b.estimatedPrice ?? Infinity);
    // 공고일 최신순: 공고일이 같으면 먼저 수집된 순서 반대로 (공고일이 없는 공고는 맨 뒤)
    const byNewest = (a, b) => (b.noticeDate ?? "").localeCompare(a.noticeDate ?? "") || (b.firstSeenAt ?? "").localeCompare(a.firstSeenAt ?? "");
    const bySort = { price: byPrice, priceAsc: byPriceAsc, deadline: byDeadline, newest: byNewest };
    // 관심공고 보기: 다음 일정(신청 마감·투찰 마감·개찰)이 가까운 순. 일정이 다 지난 공고는 아래로, 최근에 끝난 것부터
    if (track) {
      const st = new Map(list.map((n) => [n.id, trackStage(n)]));
      const t = (n) => new Date(st.get(n.id).iso ?? 0).getTime();
      return list.sort((a, b) => {
        const da = st.get(a.id).done, db = st.get(b.id).done;
        if (da !== db) return da - db;
        if ((filters.sort ?? "deadline") !== "deadline") return bySort[filters.sort](a, b);
        return da ? t(b) - t(a) : t(a) - t(b);
      });
    }
    // 종료(마감·취소) 공고는 항상 아래로. 종료 공고끼리 마감순이면 최근에 끝난 것부터
    return list.sort((a, b) => {
      const ia = isInactive(a), ib = isInactive(b);
      if (ia !== ib) return ia - ib;
      if (ia && (filters.sort ?? "deadline") === "deadline") return byDeadline(b, a);
      return (bySort[filters.sort] ?? byDeadline)(a, b);
    });
  }, [matched, filters, filterOut, quick, quickTests, track]); // eslint-disable-line react-hooks/exhaustive-deps

  // 검색어에 맞지만 지금 칸·필터 때문에 숨겨진 공고 (#137): 이유별 건수. 한 공고에 이유가 여럿이면 앞의 것 하나로 센다
  const hiddenBy = useMemo(() => {
    if (!searching || !search.ids) return null;
    const shown = new Set(visible.map((n) => n.id));
    const out = { mismatch: 0, closed: 0, other: 0, total: 0 };
    for (const n of matched) {
      if (shown.has(n.id)) continue;
      out.total += 1;
      if (!filters.showMismatch && n.judgment.overall === "MISMATCH") out.mismatch += 1;
      else if (!filters.showInactive && isInactive(n)) out.closed += 1;
      else out.other += 1;
    }
    return out.total ? out : null;
  }, [searching, search.ids, visible, matched, filters.showMismatch, filters.showInactive]);
  // 검색어는 남기고 칸·판정·필터만 푼다 (숨겨진 검색 결과를 보여 줄 때)
  const clearFiltersKeepSearch = () => {
    setQuick([]);
    update({ ...DEFAULT_FILTERS, sort: filters.sort, showMismatch: personal, showInactive: true });
  };

  // 칸 숫자 = 전체 현황 (고른 칸·판정·상세 필터·검색과 상관없이 고정). 칸을 눌러도 숫자는 그대로, 아래 목록만 걸러진다
  const stats = useMemo(
    () => Object.fromEntries(Object.entries(quickTests).map(([k, test]) => [k, notices.filter(test).length])),
    [notices, quickTests],
  );
  // 칸·필터로 목록을 좁혔을 때는 칸 숫자와 목록 건수가 다를 수 있어 실제 표시 건수를 따로 보여 준다
  const narrowed = quick.length > 0 || filters.judgment !== "ALL" || filters.type !== "ALL" || chips.length > 0;
  const STAT_ITEMS = [
    ["active", personal ? "진행 중 추천" : "진행 중"],
    ["review", "확인 필요", "warn"],
    ["soon", "3일 내 마감", "hot"],
    ["favorites", "관심공고"],
  ].filter(([key]) => statKeys.includes(key));


  return (
    <>
    <SurveyBanner />
    <div className="dashboard">
      <aside ref={sideRef} className={`dash-side${sideTooTall ? " too-tall" : ""}`}>
        <div data-reveal className="company-slot" style={companyHeight ? { minHeight: companyHeight } : undefined}><CompanyCard company={company} /></div>
        <div data-reveal style={{ "--i": 1 }}><FavoritesCalendar notices={notices.filter((n) => favorites.includes(n.id))} /></div>
      </aside>

      <section className="dash-main" aria-labelledby="list-title">
        {/* 이 표시가 화면 위로 사라지면 = 제목~필터 영역이 상단에 고정된 상태 */}
        <div ref={sentinelRef} className="sticky-sentinel" aria-hidden="true" />
        <div ref={stickyRef} className={`dash-sticky${stuck && !scrollPanel ? " is-stuck" : ""}${scrollPanel ? " panel-scroll" : ""}`}>
        <div className="dash-head" data-reveal>
          <div>
            <h1 id="list-title" className="page-title">{personal ? "맞춤 입찰 공고" : "한전 SRM 입찰 공고"}</h1>
            <p className="page-sub">
              {personal ? "우리 업체의 면허·자격·지역과 한전 SRM 공고 조건을 비교한 결과입니다." : "진행 중인 한전 SRM 공고 전체입니다."}
              {lastRun?.finished_at && <span className="muted"> 마지막 수집 {fullDateTime(lastRun.finished_at)}</span>}
              <Link to="/connect" className="dash-connect small">내가 쓰는 AI에 연결<span className="dash-connect-arrow" aria-hidden="true">→</span></Link>
            </p>
          </div>
          {/* 숫자 박스 위 따로 있던 줄을 없애고 제목 영역 오른쪽 끝(설명 마지막 줄과 같은 선)에 둔다. 스크롤 고정 중에도 보인다 */}
          {!error && (
            <button type="button" className="stat-reset" onClick={resetAll} title="요약 칸·판정·공사/용역·상세 필터·검색어를 모두 지웁니다 (정렬은 유지)">
              ↺ 초기화
            </button>
          )}
        </div>

        {!error && (
          <div className="stat-box" data-reveal style={{ "--i": 1 }}>
            <ul className="stat-row" data-cols={STAT_ITEMS.length} aria-label="요약 (누르면 그 공고만 보기)">
              {STAT_ITEMS.map(([key, label, tone]) => (
                <Stat
                  key={key}
                  value={loading && key !== "favorites" ? null : stats[key]}
                  label={label}
                  tone={tone}
                  active={quick.includes(key)}
                  onClick={() => toggleQuick(key)}
                />
              ))}
            </ul>
          </div>
        )}

        {!error && (
          <div className="filter-box" data-reveal style={{ "--i": 2 }}>
            <div className="toolbar card" role="group" aria-label="필터와 정렬">
              {personal && <div className="seg-light" role="group" aria-label="판정 상태">
                {[
                  ["ALL", "전체"],
                  ["MATCH", "참가 가능"],
                  ["REVIEW", "확인 필요"],
                ].map(([value, label]) => (
                  <button key={value} type="button" aria-pressed={filters.judgment === value} onClick={() => update({ judgment: value })}>
                    {label}
                  </button>
                ))}
              </div>}
              <div className="seg-light" role="group" aria-label="공사·용역">
                {[
                  ["ALL", "공사+용역"],
                  ["CONSTRUCTION", "공사"],
                  ["SERVICE", "용역"],
                ].map(([value, label]) => (
                  <button key={value} type="button" aria-pressed={filters.type === value} onClick={() => update({ type: value })}>
                    {label}
                  </button>
                ))}
              </div>
              <button
                type="button"
                className={`filter-toggle${panelOpen ? " open" : ""}${chips.length ? " on" : ""}`}
                aria-expanded={panelOpen}
                aria-controls="filter-panel"
                onClick={() => setPanelOpen((o) => !o)}
              >
                <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2.2" strokeLinecap="round" aria-hidden="true"><path d="M4 6h16M7 12h10M10 18h4" /></svg>
                상세 필터{chips.length > 0 && <span className="filter-count num">{chips.length}</span>}
              </button>
              <div className="sort">
                <Select
                  size="sm"
                  ariaLabel="정렬"
                  value={filters.sort}
                  onChange={(v) => update({ sort: v })}
                  options={[
                    { value: "deadline", label: "마감 임박순" },
                    { value: "newest", label: "공고일 최신순" },
                    { value: "price", label: "금액 높은순" },
                    { value: "priceAsc", label: "금액 낮은순" },
                  ]}
                />
              </div>
            </div>

            {panelOpen && <FilterPanel filters={filters} update={update} onReset={resetAll} onClose={() => setPanelOpen(false)} personal={personal} signedIn={Boolean(user)} dated={dated} />}

            {!panelOpen && chips.length > 0 && (
              <div className="filter-chips" aria-label="적용된 상세 필터">
                {chips.map((c) => (
                  <button key={c.key} type="button" className="filter-chip" onClick={() => update(c.reset)} aria-label={`${c.label} 필터 해제`}>
                    {c.label} <span aria-hidden="true">✕</span>
                  </button>
                ))}
                <button type="button" className="btn btn-ghost btn-sm" onClick={() => update({ ...activeChips(filters, dated).reduce((o, c) => ({ ...o, ...c.reset }), {}) })}>모두 해제</button>
              </div>
            )}
          </div>
        )}

        {!error && (
          <div className="dash-search" role="search" data-reveal>
            <svg className="dash-search-icon" width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2.2" strokeLinecap="round" aria-hidden="true">
              <circle cx="11" cy="11" r="7" /><path d="m20 20-3.5-3.5" />
            </svg>
            <input
              type="search"
              value={text}
              onChange={(e) => setText(e.target.value)}
              onKeyDown={(e) => {
                if (e.key === "Enter") setParams(text.trim() ? { q: text.trim() } : {}, { replace: true });
                if (e.key === "Escape") setText("");
              }}
              placeholder="공고명·공고번호·발주부서로 검색 (예: 배전, E012608055, 경기본부)"
              aria-label="공고 검색"
            />
            {searching && (
              <span className="dash-search-meta" aria-live="polite">
                {search.loading ? "찾는 중…" : search.error ? "검색 실패" : `${visible.length}건${closedExtra.length ? ` · 마감 ${closedExtra.length}건` : ""}`}
              </span>
            )}
            {text && <button type="button" className="dash-search-clear" onClick={() => setText("")} aria-label="검색어 지우기">✕</button>}
          </div>
        )}
        </div>

        {error?.status === 401 && !user ? (
          // 서버가 로그인 전 공고 조회를 막고 있을 때
          <PersonalHint signedIn={false} blocked />
        ) : error ? (
          <div className="card">
            <EmptyState title="공고를 불러오지 못했습니다" action={<button type="button" className="btn btn-primary" onClick={reload}>다시 시도</button>}>
              {error.message} 잠시 후 다시 시도해 주세요. 문제가 계속되면 관리자에게 알려 주세요.
            </EmptyState>
          </div>
        ) : loading ? (
          <ul className="notice-list" aria-busy="true" aria-label="공고 불러오는 중">
            {[0, 1, 2].map((i) => (
              <li key={i} className="card card-pad">
                <div className="skeleton" style={{ height: 18, width: "40%" }} />
                <div className="skeleton" style={{ height: 22, width: "75%", marginTop: 10 }} />
                <div className="skeleton" style={{ height: 14, width: "55%", marginTop: 10 }} />
              </li>
            ))}
          </ul>
        ) : searching && search.error ? (
          <div className="card">
            <EmptyState title="검색하지 못했습니다" action={<button type="button" className="btn" onClick={() => setParams({ q }, { replace: true })}>다시 시도</button>}>
              {search.error.message}
            </EmptyState>
          </div>
        ) : searching && (search.loading || search.q !== q) ? (
          <div className="card card-pad"><div className="skeleton" style={{ height: 80 }} /></div>
        ) : visible.length === 0 && !closedExtra.length ? (
          <div className="card">
            {searching && hiddenBy ? (
              <EmptyState
                title={`‘${q}’에 맞는 공고 ${hiddenBy.total}건이 지금 필터 때문에 숨겨져 있습니다`}
                action={
                  <div className="form-actions" style={{ justifyContent: "center" }}>
                    {hiddenBy.mismatch > 0 && hiddenBy.mismatch === hiddenBy.total && (
                      <button type="button" className="btn" onClick={() => update({ showMismatch: true })}>조건불일치 포함해서 보기</button>
                    )}
                    {hiddenBy.closed > 0 && hiddenBy.closed === hiddenBy.total && (
                      <button type="button" className="btn" onClick={() => update({ showInactive: true })}>마감건 포함해서 보기</button>
                    )}
                    <button type="button" className="btn btn-primary" onClick={clearFiltersKeepSearch}>필터 풀고 모두 보기</button>
                  </div>
                }
              >
                {[
                  hiddenBy.mismatch && `우리 업체 조건과 맞지 않음 ${hiddenBy.mismatch}건`,
                  hiddenBy.closed && `마감 ${hiddenBy.closed}건`,
                  hiddenBy.other && `고른 칸·판정·공사/용역·상세 필터 ${hiddenBy.other}건`,
                ].filter(Boolean).join(" · ")}
              </EmptyState>
            ) : searching ? (
              <EmptyState
                title={`‘${q}’ 검색 결과가 없습니다`}
                action={
                  <div className="form-actions" style={{ justifyContent: "center" }}>
                    {!filters.showInactive && <button type="button" className="btn" onClick={() => update({ showInactive: true })}>마감 공고까지 찾기</button>}
                  </div>
                }
              >
                공고명이나 공고번호의 일부로 다시 검색해 보세요.
              </EmptyState>
            ) : notices.length === 0 ? (
              <EmptyState title="지금은 진행 중인 공고가 없습니다">새 공고가 올라오면 이곳에 표시됩니다.</EmptyState>
            ) : (
              <EmptyState title="필터 조건에 맞는 공고가 없습니다" action={<button type="button" className="btn" onClick={resetAll}>필터 초기화</button>} />
            )}
          </div>
        ) : (
          <>
            {!personal && <PersonalHint signedIn={Boolean(user)} />}
            {personal && visible.length > 0 && <div data-reveal><Disclaimer /></div>}
            {narrowed && !searching && (
              <p className="list-count small muted" aria-live="polite">
                <span className="num">{visible.length}</span>건 표시 중 (고른 칸·필터 적용)
              </p>
            )}
            <ul className="notice-list">
              {visible.map((n, i) => (
                <li key={n.id} data-reveal style={{ "--i": Math.min(i, 4) }}>
                  <NoticeCard notice={n} highlight={searching ? q : undefined} track={track} />
                </li>
              ))}
            </ul>
            {filters.showInactive && !searching && (
              <p className="small muted closed-note" aria-live="polite">
                {closedLoading
                  ? "마감 공고를 불러오는 중…"
                  : "마감 공고는 참가조건까지 수집된 공고만 보입니다. 그 밖의 마감 공고는 위 검색창에서 공고명이나 공고번호로 찾을 수 있습니다."}
              </p>
            )}
            {searching && closedExtra.length > 0 && (
              <section className="card card-pad closed-results" aria-labelledby="closed-title">
                <h2 id="closed-title">참가신청이 끝난 공고 <span className="muted small num">{closedExtra.length}건</span></h2>
                <p className="xsmall muted">참가가 끝난 공고라 업체 조건 판정 없이 보여 줍니다. 눌러서 상세를 볼 수 있습니다.</p>
                {closedExtra.slice(0, closedShown).map((r) => (
                  <Link key={r.notice_no} to={`/notices/${r.notice_no}`} className="closed-row">
                    <span className="ct"><Highlight text={r.title} query={q} /></span>
                    <span className="xsmall muted num"><Highlight text={r.notice_no} query={q} /> · 투찰 마감 {shortDateTime(isoOf(r.bid_end_at))}</span>
                    <span className="small"><Money value={r.presumed_price} showKorean={false} /></span>
                  </Link>
                ))}
                {closedExtra.length > closedShown && (
                  <button type="button" className="btn btn-sm" onClick={() => setClosedShown((n) => n + 20)}>
                    더 보기 ({closedExtra.length - closedShown}건 남음)
                  </button>
                )}
              </section>
            )}
          </>
        )}

      </section>
    </div>
    </>
  );
}

/** 맞춤 추천을 쓰지 않는 상태(로그인 전, 업체 없음)에서 목록 위에 두는 안내 */
function PersonalHint({ signedIn, blocked = false }) {
  return (
    <div className="card card-pad personal-hint" data-reveal>
      <p className="small">
        {blocked
          ? "로그인하면 공고 목록을 볼 수 있습니다. 업체를 등록하면 참가할 수 있는 공고를 골라 드립니다."
          : signedIn
          ? "업체를 등록하거나 동료의 업체에 합류하면, 보유 면허·자격·본점 소재지로 참가할 수 있는 공고를 골라 드립니다."
          : "로그인하고 업체를 등록하면, 보유 면허·자격·본점 소재지로 참가할 수 있는 공고를 골라 드립니다."}
      </p>
      <div className="personal-hint-actions">
        {signedIn ? (
          <Link to="/company" className="btn btn-primary btn-sm">업체정보 등록·합류</Link>
        ) : (
          <>
            <Link to="/login" className="btn btn-primary btn-sm">로그인 / 회원가입</Link>
            <TestLoginButton />
          </>
        )}
      </div>
    </div>
  );
}

/** 오늘에서 n일 전 (한국 날짜 YYYY-MM-DD) */
function daysAgo(n) {
  const d = new Date(Date.now() + 9 * 3600 * 1000 - n * 86400000);
  return d.toISOString().slice(0, 10);
}
/** 시작이 끝보다 뒤면 서로 바꾼다 */
const orderDates = (from, to) => (from && to && from > to ? { dateFrom: to, dateTo: from } : { dateFrom: from || "", dateTo: to || "" });

/** 상세 필터 패널: 보기 범위 · 지역 · 면허·제한 조건 · 금액. personal(업체 있음)이 아니면 우리 업체 기준 항목은 뺀다 */
function FilterPanel({ filters, update, onReset, onClose, personal, signedIn, dated }) {
  useEscape(onClose);
  const [min, setMin] = useState(filters.priceMin != null ? String(filters.priceMin / EOK) : "");
  const [max, setMax] = useState(filters.priceMax != null ? String(filters.priceMax / EOK) : "");
  useEffect(() => {
    setMin(filters.priceMin != null ? String(filters.priceMin / EOK) : "");
    setMax(filters.priceMax != null ? String(filters.priceMax / EOK) : "");
  }, [filters.priceMin, filters.priceMax]);
  const applyRange = () => {
    // 비었거나 숫자가 아니거나 0 이하면 그 쪽은 제한 없음 (음수를 넣으면 목록이 통째로 비던 것)
    const toWon = (t) => {
      const v = Number(String(t).replace(/,/g, "").trim());
      return String(t).trim() === "" || !Number.isFinite(v) || v <= 0 ? null : Math.round(v * EOK);
    };
    let a = toWon(min);
    let b = toWon(max);
    if (a != null && b != null && a > b) [a, b] = [b, a];
    update({ priceMin: a, priceMax: b });
  };
  const presetOn = (p) => filters.priceMin === p.min && filters.priceMax === p.max;
  const noPrice = filters.priceMin == null && filters.priceMax == null;
  const check = (key, label, hint, disabled = false) => (
    <label className={`chip-check${disabled ? " is-disabled" : ""}`} title={hint}>
      <input type="checkbox" checked={filters[key]} disabled={disabled} onChange={(e) => update({ [key]: e.target.checked })} />
      {label}
    </label>
  );
  return (
    <div id="filter-panel" className="filter-panel card" role="group" aria-label="상세 필터">
      <div className="fp-row">
        <span className="fp-label">보기 범위</span>
        <div className="fp-items">
          {signedIn && check("favoritesOnly", "★ 관심공고만", "별표한 공고는 마감·조건불일치여도 모두 보이고, 투찰·개찰까지 다음 일정이 가까운 순으로 정렬합니다")}
          {/* 관심공고만을 켜면 마감·조건불일치 공고도 이미 다 보여서 두 칸은 쓰지 않는다 */}
          {check("showInactive", "마감건 포함", filters.favoritesOnly ? "관심공고만 보기에서는 마감 공고도 늘 함께 보입니다" : "투찰이 끝난 공고도 함께", filters.favoritesOnly)}
          {personal && check("showMismatch", "조건불일치 포함", filters.favoritesOnly ? "관심공고만 보기에서는 조건불일치 공고도 늘 함께 보입니다" : "우리 업체 조건과 맞지 않아 기본으로 숨긴 공고도 함께", filters.favoritesOnly)}
        </div>
      </div>
      <div className="fp-row">
        <span className="fp-label">지역</span>
        <div className="fp-items">
          <div className="seg-light" role="group" aria-label="지역 제한">
            {[
              ["ALL", "전체"],
              ...(personal ? [["MINE", "우리 지역 한정"]] : []),
              ["NATIONWIDE", "지역 제한 없음(전국)"],
            ].map(([value, label]) => (
              <button key={value} type="button" aria-pressed={filters.region === value} onClick={() => update({ region: value })}>{label}</button>
            ))}
          </div>
          <div className="fp-area" title="지역 제한이 있으면 그 지역, 없으면 발주 지역본부 기준(추정). 건설본부·본사 발주 등은 '지역 미분류'.">
            <Select
              size="sm"
              ariaLabel="공고 지역 (시·도)"
              value={filters.area}
              onChange={(v) => update({ area: v })}
              placeholder="시·도 전체"
              options={[{ value: "", label: "시·도 전체" }, ...AREA_OPTIONS.map(([value, label]) => ({ value, label }))]}
            />
          </div>
        </div>
      </div>
      <div className="fp-row">
        <span className="fp-label">조건</span>
        <div className="fp-items">
          {personal && check("myLicense", "우리 면허가 요구되는 공고만", "면허 제한에 우리 업체 보유 면허가 들어간 공고")}
          {check("noRestriction", "제한 조건이 하나도 없는 공고만", "면허·자격·지역·주력분야 제한이 모두 없는 공고")}
          {check("includeUnchecked", "조건 미확인 공고도 포함", filters.noRestriction ? "SRM 조건을 아직 수집하지 못해 제한 여부를 모르는 공고도 함께 (확인된 제한이 있는 공고는 빠짐)" : "'제한 조건이 하나도 없는 공고만'을 켜면 쓸 수 있어요", !filters.noRestriction)}
        </div>
      </div>
      <div className="fp-row">
        <span className="fp-label">추정가격</span>
        <div className="fp-items">
          <button type="button" className={`fp-preset${noPrice ? " on" : ""}`} onClick={() => update({ priceMin: null, priceMax: null })}>전체</button>
          {PRICE_PRESETS.map((p) => (
            <button key={p.label} type="button" className={`fp-preset${presetOn(p) ? " on" : ""}`} onClick={() => update({ priceMin: p.min, priceMax: p.max })}>{p.label}</button>
          ))}
          <span className="fp-range">
            <input className="input num" inputMode="decimal" value={min} onChange={(e) => setMin(e.target.value)} onBlur={applyRange} onKeyDown={(e) => e.key === "Enter" && applyRange()} placeholder="최소" aria-label="최소 금액(억)" />
            <span className="muted small">~</span>
            <input className="input num" inputMode="decimal" value={max} onChange={(e) => setMax(e.target.value)} onBlur={applyRange} onKeyDown={(e) => e.key === "Enter" && applyRange()} placeholder="최대" aria-label="최대 금액(억)" />
            <span className="muted small">억</span>
          </span>
        </div>
      </div>
      <div className="fp-row">
        <span className="fp-label">공고일</span>
        <div className="fp-items">
          {[["", "전체"], [1, "오늘"], [3, "최근 3일"], [7, "최근 7일"]].map(([d, label]) => {
            const from = d ? daysAgo(d - 1) : "";
            const on = dated && (d ? filters.dateFrom === from && !filters.dateTo : !filters.dateFrom && !filters.dateTo);
            return <button key={label} type="button" disabled={!dated} className={`fp-preset${on ? " on" : ""}`} onClick={() => update({ dateFrom: from, dateTo: "" })}>{label}</button>;
          })}
          <span className="fp-range fp-dates">
            <input className="input num" type="date" disabled={!dated} value={dated ? filters.dateFrom : ""} max={filters.dateTo || undefined} onChange={(e) => update(orderDates(e.target.value, filters.dateTo))} aria-label="공고일 시작" />
            <span className="muted small">~</span>
            <input className="input num" type="date" disabled={!dated} value={dated ? filters.dateTo : ""} min={filters.dateFrom || undefined} onChange={(e) => update(orderDates(filters.dateFrom, e.target.value))} aria-label="공고일 끝" />
          </span>
          {!dated && <span className="muted small">아직 공고일 정보가 없어 쓸 수 없어요</span>}
        </div>
      </div>
      <div className="fp-foot">
        {/* 상단 [↺ 초기화]와 같은 동작: 요약 칸·판정·공사/용역·상세 필터·검색어를 모두 지운다 (정렬은 유지) */}
        <button type="button" className="btn btn-ghost btn-sm" onClick={onReset} title="요약 칸·판정·공사/용역·상세 필터·검색어를 모두 지웁니다 (정렬은 유지)">
          ↺ 초기화
        </button>
        <button type="button" className="btn btn-primary btn-sm" onClick={onClose}>닫기</button>
      </div>
    </div>
  );
}

/**
 * 베타 설문 안내 띠 (추천 공고 화면 맨 위). 닫기 버튼 없이 늘 보인다.
 * 제출 여부는 이 브라우저에 계정별로 저장한다(비로그인은 따로, #192). 한 계정을 여러 명이 쓰기도 해서
 * 제출한 뒤에도 숨기지 않고 "추가로 제출하기"로 바꿔 보여 준다.
 */
function SurveyBanner() {
  const { user } = useAppState();
  const done = surveyDone(user);
  return (
    <div className="survey-banner" role="region" aria-label="베타 설문 안내">
      <span className="survey-banner-icon" aria-hidden="true">🧪</span>
      <p>
        {done ? (
          <><strong>설문에 참여해 주셔서 고맙습니다.</strong> 같은 계정을 쓰는 다른 분도 각자 의견을 보낼 수 있어요.</>
        ) : (
          <><strong>베타테스트 중입니다.</strong> 써 보신 소감을 알려 주시면 정식 서비스에 반영할게요.</>
        )}
      </p>
      <Link to="/feedback" className={`btn btn-sm${done ? "" : " btn-primary"}`}>{done ? "추가로 제출하기" : "설문 참여 (약 3분)"}</Link>
    </div>
  );
}
