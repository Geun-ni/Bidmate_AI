import { createContext, useCallback, useContext, useEffect, useMemo, useRef, useState } from "react";
import { useLocation, useNavigate } from "react-router-dom";
import * as api from "../api/client.js";
import { toCompany, toNotice } from "../lib/adapt.js";
import { judge } from "../lib/judgment.js";
import { load, remove, save } from "../lib/storage.js";

const AppState = createContext(null);

/**
 * 테스트 모드 (개발 서버 + VITE_TEST_LOGIN=1 일 때만): 서버 계정 없이 '테스트 사용자'로 로그인한 것처럼 쓴다.
 * 업체정보·관심공고·점수 입력값은 서버가 아니라 이 브라우저에만 저장해, 팀 운영 DB에 테스트 데이터가 쌓이지 않게 한다.
 * 공고·배점·점수 계산은 실제 API를 그대로 쓴다.
 */
// 기본은 꺼짐(일반 로그인만). 켜려면 frontend-react/.env.local 에 VITE_TEST_LOGIN=1 을 적고 개발 서버를 다시 켠다.
// 배포 빌드에서는 설정과 상관없이 항상 꺼진다. 꺼져 있으면 예전에 저장된 테스트 상태도 무시한다.
const TEST_ENABLED = import.meta.env.DEV && import.meta.env.VITE_TEST_LOGIN === "1";
const TEST_USER = { user_id: "test-user", email: "test@localhost", display_name: "테스트 사용자", is_admin: false, test: true };
export const DEFAULT_TEST_COMPANY = {
  id: "test-company",
  name: "테스트 전기공사 (가상)",
  bizNo: "",
  address: "서울특별시 강남구 (가상 주소)",
  areaLimit: "S",
  areaName: "서울",
  subAreaCode: "091001",
  subAreaName: "강남구",
  licenses: [{ code: "A06", name: "전기공사업", regNo: "TEST-0001", regDate: "2015-03-02" }],
  qualifications: [],
};

function usePersistent(key, initial) {
  const [value, setValue] = useState(() => load(key, initial));
  useEffect(() => save(key, value), [key, value]);
  return [value, setValue];
}

/** 계정 owner의 값. 예전에 계정 구분 없이 저장한 값(base)이 있으면 처음 로그인한 계정으로 옮긴다 */
function loadOwned(base, key, initial) {
  const own = load(key, undefined);
  if (own !== undefined) return own;
  const legacy = load(base, undefined);
  if (legacy === undefined) return initial;
  remove(base);
  save(key, legacy);
  return legacy;
}

/**
 * 계정별로 나눠 브라우저에 저장하는 값 (같은 PC에서 다른 계정이 보지 못하게).
 * owner가 바뀌면 그 계정의 값으로 바뀌고, owner가 없으면(로그아웃) 빈 값이며 저장하지 않는다.
 */
function useOwnedPersistent(base, owner, initial) {
  const key = owner ? `${base}:${owner}` : null;
  const [state, setState] = useState(() => ({ key, value: key ? loadOwned(base, key, initial) : initial }));
  let current = state;
  if (state.key !== key) {
    current = { key, value: key ? loadOwned(base, key, initial) : initial };
    setState(current);
  }
  const setValue = useCallback(
    (next) => setState((s) => ({ key: s.key, value: typeof next === "function" ? next(s.value) : next })),
    [],
  );
  useEffect(() => {
    if (state.key) save(state.key, state.value);
  }, [state]);
  return [current.value, setValue];
}

export function AppStateProvider({ children }) {
  const navigate = useNavigate();
  const location = useLocation();

  // 화면 설정 (브라우저 저장)
  const [theme, setTheme] = usePersistent("theme", "system"); // system | light | dark
  const [fontSize, setFontSize] = usePersistent("fontSize", "normal"); // normal | large | xlarge
  // 테스트 모드 상태 (브라우저 저장)
  const [testFlag, setTestFlag] = usePersistent("testMode", false);
  const testMode = TEST_ENABLED && testFlag;
  const [testCompany, setTestCompany] = usePersistent("testCompany", DEFAULT_TEST_COMPANY);
  const [testFavorites, setTestFavorites] = usePersistent("testFavorites", []);

  // 로그인 사용자: undefined = 확인 중, null = 로그인 안 함
  const [user, setUser] = useState(undefined);
  const userRef = useRef(user);
  userRef.current = user;
  // 서류 준비 상태·고른 업체: 백엔드에 저장 API가 없어 이 브라우저에 계정별로 남긴다
  const owner = user?.user_id ?? null;
  const [checklists, setChecklists] = useOwnedPersistent("checklists", owner, {});
  const [companyId, setCompanyId] = useOwnedPersistent("companyId", owner, null);
  // 업체: 내 업체 목록과 고른 업체 상세
  const [companies, setCompanies] = useState([]);
  const [joinRequests, setJoinRequests] = useState([]);
  const [company, setCompany] = useState(null);
  const [companyLoading, setCompanyLoading] = useState(false);
  // 공고
  const [baseNotices, setBaseNotices] = useState([]);
  const [lastRun, setLastRun] = useState(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState(null);
  // 관심공고 (로그인 사용자별, 서버 저장)
  const [favoriteRows, setFavoriteRows] = useState([]);
  const [extraNotices, setExtraNotices] = useState([]); // 진행 중 목록에 없는 관심공고 (마감 등)
  // '마감건 포함'을 처음 켤 때 받는 마감 공고. null=아직 안 받음
  const [closedNotices, setClosedNotices] = useState(null);
  const [closedLoading, setClosedLoading] = useState(false);
  const closedRequested = useRef(false);

  useEffect(() => {
    const root = document.documentElement;
    if (theme === "system") delete root.dataset.theme;
    else root.dataset.theme = theme;
    if (fontSize === "normal") delete root.dataset.font;
    else root.dataset.font = fontSize;
  }, [theme, fontSize]);

  /* 로그인 확인 */
  useEffect(() => {
    if (testMode) {
      setUser(TEST_USER);
      return;
    }
    api.fetchMe().then((r) => setUser(r.user)).catch(() => setUser(null));
  }, [testMode]);

  /**
   * 로그인이 풀렸을 때(만료, 다른 창에서 로그아웃): 보던 화면에 그대로 두고 로그인 전 상태로 바꾼다.
   * 공고 목록·상세·원본 문서는 로그인 없이도 보이므로 로그인 화면으로 보내지 않고, 위쪽에 안내만 띄운다.
   */
  const [sessionNotice, setSessionNotice] = useState(false);
  // 잠깐 보여 줄 위쪽 안내 (예: 관심공고 저장 실패). 몇 초 뒤 Layout 이 지운다
  const [flash, setFlash] = useState(null);
  const showFlash = useCallback((text) => setFlash({ text, at: Date.now() }), []);
  const sessionLost = useCallback(() => {
    if (testMode || !userRef.current) return;
    setUser(null);
    setSessionNotice(true);
  }, [testMode]);

  // 서버가 '로그인 필요'(401)로 답하면 (api/client.js 가 알림)
  useEffect(() => {
    window.addEventListener(api.UNAUTHORIZED_EVENT, sessionLost);
    return () => window.removeEventListener(api.UNAUTHORIZED_EVENT, sessionLost);
  }, [sessionLost]);

  // 이 탭으로 돌아올 때 로그인 상태를 다시 확인한다 (다른 탭에서 로그아웃·로그인·계정 변경)
  useEffect(() => {
    if (testMode) return undefined;
    let last = 0;
    const check = () => {
      if (document.visibilityState !== "visible" || userRef.current === undefined) return;
      if (Date.now() - last < 5000) return; // 탭을 빠르게 오가도 한 번만
      last = Date.now();
      api
        .fetchMe()
        .then((r) => {
          const now = r.user ?? null;
          const before = userRef.current;
          if (before && !now) sessionLost();
          else if ((before?.user_id ?? null) !== (now?.user_id ?? null)) setUser(now);
        })
        .catch(() => {}); // 네트워크 오류는 무시 (다음에 다시 확인)
    };
    document.addEventListener("visibilitychange", check);
    window.addEventListener("focus", check);
    return () => {
      document.removeEventListener("visibilitychange", check);
      window.removeEventListener("focus", check);
    };
  }, [testMode, sessionLost]);

  /* 공고 목록: SRM 공개 정보라 로그인하지 않아도 받는다 (판정·맞춤 필터는 업체가 있을 때만) */
  const reload = useCallback(() => {
    let alive = true;
    setLoading(true);
    setError(null);
    api
      .fetchNotices()
      .then((r) => {
        if (!alive) return;
        setBaseNotices(r.notices);
        setLastRun(r.lastRun);
      })
      .catch((e) => alive && setError(e))
      .finally(() => alive && setLoading(false));
    return () => {
      alive = false;
    };
  }, []);
  // 로그인 상태가 정해지거나 바뀌면 다시 받는다 (서버가 로그인 전 요청을 막으면 로그인 뒤에 받아야 하므로)
  const signedIn = user === undefined ? undefined : Boolean(user);
  useEffect(() => {
    if (signedIn === undefined) return undefined; // 로그인 확인 중
    return reload();
  }, [signedIn, reload]);

  /* 업체 */
  // 고른 업체 ID는 ref로도 들고 있어, 바꿔도 refreshCompany가 새로 만들어지지 않게 한다
  const companyIdRef = useRef(companyId);
  companyIdRef.current = companyId; // 계정이 바뀌면 그 계정이 고른 업체로
  const refreshCompany = useCallback(
    async (preferId = companyIdRef.current) => {
      if (testMode) {
        setCompanies([]);
        setJoinRequests([]);
        setCompany(testCompany);
        return testCompany;
      }
      if (!user) {
        setCompanies([]);
        setJoinRequests([]);
        setCompany(null);
        return null;
      }
      setCompanyLoading(true);
      try {
        const list = await api.fetchCompanies();
        // 관리자는 서버가 전체 업체를 역할 없이 준다 → 구성원 목록으로 내가 속한 업체만 남긴다 (일반 사용자와 같게)
        if (user.is_admin) {
          const roles = await Promise.all(
            list.companies.map((c) =>
              api.fetchMembers(c.company_id)
                .then((r) => r.members.find((m) => m.user_id === user.user_id && m.membership_status === "ACTIVE")?.role)
                .catch(() => undefined),
            ),
          );
          list.companies = list.companies.map((c, i) => ({ ...c, role: roles[i] })).filter((c) => c.role);
        }
        setCompanies(list.companies);
        setJoinRequests(list.join_requests ?? []);
        const pick = list.companies.find((c) => c.company_id === preferId) ?? list.companies[0];
        const detail = pick ? toCompany(await api.fetchCompany(pick.company_id)) : null;
        setCompany(detail);
        companyIdRef.current = detail?.id ?? null;
        setCompanyId(companyIdRef.current);
        return detail;
      } catch {
        setCompany(null);
        return null;
      } finally {
        setCompanyLoading(false);
      }
    },
    [user, setCompanyId, testMode, testCompany],
  );
  useEffect(() => {
    if (user !== undefined) refreshCompany();
  }, [user, refreshCompany]);
  const selectCompany = useCallback((id) => refreshCompany(id), [refreshCompany]);

  /* 관심공고 */
  useEffect(() => {
    if (testMode) {
      setFavoriteRows(testFavorites.map((no) => ({ notice_no: no })));
      return;
    }
    if (!user) {
      setFavoriteRows([]);
      return;
    }
    api.fetchFavorites().then((r) => setFavoriteRows(r.favorites)).catch(() => setFavoriteRows([]));
  }, [user, testMode, testFavorites]);

  // 진행 중 목록에 없는 관심공고는 따로 상세를 받아 마감 공고로 함께 보여 준다
  useEffect(() => {
    if (loading) return;
    const known = new Set(baseNotices.map((n) => n.id));
    const missing = favoriteRows.filter((f) => !known.has(f.notice_no));
    if (!missing.length) {
      setExtraNotices([]);
      return;
    }
    let alive = true;
    Promise.all(
      missing.map((f) =>
        api
          .fetchNoticeDetail(f.notice_no)
          .catch(() => null)
          .then((detail) => (detail || f.title ? toNotice({ ...(detail ?? {}), ...f }, detail) : null)),
      ),
    ).then((list) => alive && setExtraNotices(list.filter(Boolean)));
    return () => {
      alive = false;
    };
  }, [favoriteRows, baseNotices, loading]);

  const favorites = useMemo(() => favoriteRows.map((f) => f.notice_no), [favoriteRows]);

  const requireLogin = useCallback(() => navigate("/login", { state: { from: location.pathname + location.search } }), [navigate, location]);

  const toggleFavorite = useCallback(
    async (id) => {
      if (!user) {
        requireLogin();
        return;
      }
      const on = favorites.includes(id);
      if (testMode) {
        setTestFavorites((list) => (on ? list.filter((x) => x !== id) : [...list, id]));
        return;
      }
      // 바로 반영하고, 실패하면 되돌린다
      setFavoriteRows((rows) => (on ? rows.filter((r) => r.notice_no !== id) : [...rows, { notice_no: id }]));
      try {
        const r = on ? await api.removeFavorite(id) : await api.addFavorite(id);
        // 응답 모양이 다르면 화면 상태를 그대로 둔다 (목록이 없는 응답으로 전체 화면이 멈추지 않게)
        if (Array.isArray(r?.favorites)) setFavoriteRows(r.favorites);
      } catch (e) {
        setFavoriteRows((rows) => (on ? [...rows, { notice_no: id }] : rows.filter((r) => r.notice_no !== id)));
        // 로그인이 풀린 경우(401)는 위쪽 로그인 안내가 따로 뜬다
        if (e?.status !== 401) showFlash(on ? "관심공고에서 빼지 못했어요. 잠시 뒤 다시 시도해 주세요." : "관심공고에 넣지 못했어요. 잠시 뒤 다시 시도해 주세요.");
      }
    },
    [user, favorites, requireLogin, testMode, setTestFavorites, showFlash],
  );

  /* 로그인·로그아웃 */
  const signIn = useCallback(async (email, password, remember = false) => {
    const r = await api.login(email, password, remember);
    setSessionNotice(false);
    setUser(r.user);
    return r.user;
  }, []);
  /** 회원가입: 계정만 만들고 로그인 상태로 두지 않는다 (가입한 이메일로 다시 로그인, #89).
   *  서버는 가입하면서 로그인 쿠키를 주므로 바로 로그아웃해 쿠키를 지운다 */
  const signUp = useCallback(async (body) => {
    const r = await api.signup(body);
    await api.logout().catch(() => {});
    return r.user;
  }, []);
  /** 자동 로그인 (테스트 모드 시작) */
  const startTestMode = useCallback(() => {
    setTestFlag(true);
    setUser(TEST_USER);
  }, [setTestFlag]);
  /** 테스트 업체 저장 (서버 대신 브라우저에) */
  const saveTestCompany = useCallback((c) => {
    setTestCompany(c);
    setCompany(c);
  }, [setTestCompany]);

  const signOut = useCallback(async () => {
    if (testMode) {
      setTestFlag(false);
      setUser(null);
      navigate("/");
      return;
    }
    await api.logout().catch(() => {});
    setUser(null);
    setSessionNotice(false);
    // 보던 화면에 그대로 두고 로그인 전 상태로 보여 준다. 관리자 화면만 메인으로
    if (location.pathname.startsWith("/admin")) navigate("/");
  }, [navigate, testMode, setTestFlag, location.pathname]);

  /** 서류 상태 (FUNC-025): ready 준비 / todo 미준비 / na 해당 없음 / check 확인 필요. */
  const docStatuses = useCallback((noticeId) => checklists[noticeId] ?? {}, [checklists]);
  const setDocStatus = useCallback(
    (noticeId, docName, status) => {
      if (!user) return requireLogin(); // 서류 준비 상태는 계정별로 저장한다
      return setChecklists((all) => {
        const current = { ...(all[noticeId] ?? {}) };
        if (status === "todo") delete current[docName];
        else current[docName] = status;
        return { ...all, [noticeId]: current };
      });
    },
    [setChecklists, user, requireLogin],
  );

  /* 업체 기준 판정을 붙인 공고 */
  const loadClosedNotices = useCallback(() => {
    if (closedRequested.current || loading) return;
    closedRequested.current = true;
    setClosedLoading(true);
    api
      .fetchClosedNotices(new Set(baseNotices.map((n) => n.id)))
      .then(setClosedNotices)
      .catch(() => {
        closedRequested.current = false; // 실패하면 다음에 다시 시도
      })
      .finally(() => setClosedLoading(false));
  }, [baseNotices, loading]);

  const notices = useMemo(() => {
    const seen = new Set();
    return [...baseNotices, ...extraNotices, ...(closedNotices ?? [])]
      .filter((n) => !seen.has(n.id) && seen.add(n.id))
      .map((n) => ({ ...n, judgment: judge(n, company) }));
  }, [baseNotices, extraNotices, closedNotices, company]);
  const withJudgment = useCallback((n) => (n ? { ...n, judgment: judge(n, company) } : n), [company]);

  const value = useMemo(
    () => ({
      theme, setTheme, fontSize, setFontSize,
      user, signIn, signUp, signOut, requireLogin, sessionNotice, closeSessionNotice: () => setSessionNotice(false),
      flash, showFlash, closeFlash: () => setFlash(null),
      testEnabled: TEST_ENABLED, testMode, startTestMode, saveTestCompany,
      company, companies, joinRequests, companyLoading, refreshCompany, selectCompany,
      favorites, toggleFavorite, isFavorite: (id) => favorites.includes(id),
      docStatuses, setDocStatus,
      notices, lastRun, loading, error, reload, withJudgment, loadClosedNotices, closedLoading,
    }),
    [theme, setTheme, fontSize, setFontSize, user, signIn, signUp, signOut, requireLogin, sessionNotice, flash, showFlash, startTestMode, saveTestCompany, testMode, company, companies, joinRequests, companyLoading, refreshCompany, selectCompany, favorites, toggleFavorite, docStatuses, setDocStatus, notices, lastRun, loading, error, reload, withJudgment, loadClosedNotices, closedLoading],
  );

  return <AppState.Provider value={value}>{children}</AppState.Provider>;
}

export function useAppState() {
  const ctx = useContext(AppState);
  if (!ctx) throw new Error("AppStateProvider 안에서 사용하세요.");
  return ctx;
}
