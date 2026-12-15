import { useEffect, useRef, useState } from "react";
import { Link, NavLink, Outlet, useLocation, useNavigate } from "react-router-dom";
import { scrollToTop, useScrollReveal, useSmoothScroll } from "../lib/motion.js";
import { useAppState } from "../state/AppState.jsx";
import QnaPanel, { QnaProvider } from "./QnaPanel.jsx";
import { FeedbackProvider, useFeedback } from "./Feedback.jsx";
import NotificationBell from "./NotificationBell.jsx";

/** 지금 화면에 실제로 적용된 모드 (자동이면 시스템 설정을 따른다) */
function useEffectiveTheme(theme) {
  const query = "(prefers-color-scheme: dark)";
  const [systemDark, setSystemDark] = useState(() => window.matchMedia(query).matches);
  useEffect(() => {
    const mql = window.matchMedia(query);
    const onChange = (e) => setSystemDark(e.matches);
    mql.addEventListener("change", onChange);
    return () => mql.removeEventListener("change", onChange);
  }, []);
  return theme === "system" ? (systemDark ? "dark" : "light") : theme;
}
const FONTS = [
  { value: "normal", label: "가", title: "글자 크기 보통" },
  { value: "large", label: "가+", title: "글자 크기 크게" },
  { value: "xlarge", label: "가++", title: "글자 크기 아주 크게" },
];

function Header() {
  const { theme, setTheme, fontSize, setFontSize, user, signOut } = useAppState();
  const { openFeedback } = useFeedback();
  const effective = useEffectiveTheme(theme);
  const isDark = effective === "dark";
  const toggleLabel = isDark ? "라이트 모드로 전환" : "다크 모드로 전환";
  // 스크롤하면 헤더 아래에 얇은 선이 생긴다
  const [scrolled, setScrolled] = useState(false);
  // 휴대폰: 아래로 스크롤하면 헤더를 위로 숨기고, 위로 스크롤하면 다시 보인다 (헤더가 2~3줄이라 목록을 많이 가린다)
  const [hidden, setHidden] = useState(false);
  const headerRef = useRef(null);
  const headerHRef = useRef(64); // 헤더 높이 (스크롤마다 다시 재지 않게 크기가 바뀔 때만 갱신)
  useEffect(() => {
    const phone = window.matchMedia("(max-width: 560px)");
    // 맨 위 근처, 휴대폰이 아닐 때, 헤더 안에 초점이 있을 때(키보드로 메뉴를 쓰는 중)는 늘 보인다
    const mustShow = () => {
      const el = headerRef.current;
      return !phone.matches || !el || window.scrollY <= headerHRef.current || el.contains(document.activeElement);
    };
    // 방향은 스크롤 위치가 아니라 손가락·휠 움직임으로 판단한다.
    // (필터 영역이 고정되며 줄어들 때 브라우저가 스크롤 위치를 위로 보정해서, 위치로 보면 헤더가 도로 나타난다)
    const toward = (down) => setHidden(down && !mustShow());
    let touchY = null;
    const onTouchStart = (e) => { touchY = e.touches[0]?.clientY ?? null; };
    const onTouchMove = (e) => {
      const y = e.touches[0]?.clientY;
      if (touchY == null || y == null || Math.abs(y - touchY) < 10) return;
      toward(y < touchY); // 손가락을 위로 밀면 아래로 스크롤
      touchY = y;
    };
    const onWheel = (e) => { if (Math.abs(e.deltaY) > 2) toward(e.deltaY > 0); };
    const onScroll = () => {
      setScrolled(window.scrollY > 8);
      if (mustShow()) setHidden(false);
    };
    onScroll();
    const opt = { passive: true };
    window.addEventListener("scroll", onScroll, opt);
    window.addEventListener("touchstart", onTouchStart, opt);
    window.addEventListener("touchmove", onTouchMove, opt);
    window.addEventListener("wheel", onWheel, opt);
    phone.addEventListener("change", onScroll);
    return () => {
      window.removeEventListener("scroll", onScroll);
      window.removeEventListener("touchstart", onTouchStart);
      window.removeEventListener("touchmove", onTouchMove);
      window.removeEventListener("wheel", onWheel);
      phone.removeEventListener("change", onScroll);
    };
  }, []);
  // 헤더가 두 줄이 되면(메뉴가 많거나 글자를 키웠을 때) 실제 높이를 --header-h 로 알려 준다
  // (그 아래에 고정되는 필터·점수 요약·알림 패널 등이 헤더에 가려지지 않게). 숨긴 동안은 0
  useEffect(() => {
    const el = headerRef.current;
    if (!el) return undefined;
    const root = document.documentElement;
    const set = () => {
      headerHRef.current = el.offsetHeight;
      root.style.setProperty("--header-h", hidden ? "0px" : `${Math.round(headerHRef.current)}px`);
    };
    set();
    const ro = new ResizeObserver(set);
    ro.observe(el);
    return () => ro.disconnect();
  }, [hidden]);
  useEffect(() => () => document.documentElement.style.removeProperty("--header-h"), []);

  return (
    <header ref={headerRef} className={`topbar${scrolled ? " scrolled" : ""}${hidden ? " topbar-hidden" : ""}`} onFocus={() => setHidden(false)}>
      <div className={`wrap topbar-inner${user?.is_admin ? " many-menus" : ""}`}>
        <NavLink to="/" className="brand">
          <img className="brand-logo" src="/favicon.svg" alt="" aria-hidden="true" width="30" height="30" />
          입찰메이트
        </NavLink>
        <nav className="topbar-nav" aria-label="주 메뉴">
          <NavLink to="/" end>추천 공고</NavLink>
          <NavLink to="/company">업체정보</NavLink>
          {user?.is_admin && <NavLink to="/admin/companies">업체 목록</NavLink>}
          {user?.is_admin && <NavLink to="/admin/feedback">의견 관리</NavLink>}
          {user?.is_admin && <NavLink to="/admin/reviews">관리자 검토</NavLink>}
          {user?.is_admin && <NavLink to="/admin/llm">LLM 사용량</NavLink>}
        </nav>
        <div className="topbar-tools">
          <button type="button" className="btn btn-sm btn-ghost fb-open" onClick={() => openFeedback()} title="의견 보내기">
            <svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true"><path d="M21 15a2 2 0 0 1-2 2H7l-4 4V5a2 2 0 0 1 2-2h14a2 2 0 0 1 2 2z" /><path d="M8 9h8M8 13h5" /></svg>
            <span className="fb-open-label">의견 보내기</span>
          </button>
          <NotificationBell />
          {user === undefined ? null : user ? (
            <span className="user-menu">
              <span className="small muted user-name" title={user.email}>
                {/* 이름이 없으면 이메일 @ 앞부분만 (전체 이메일은 마우스를 올리면) */}
                {user.display_name || user.email.split("@")[0]}
                {user.is_admin && <span className="badge badge-brand" style={{ marginLeft: 6 }}>관리자</span>}
                {user.test && <span className="badge badge-warn" style={{ marginLeft: 6 }}>테스트 모드</span>}
              </span>
              <button type="button" className="btn btn-sm btn-ghost" onClick={signOut}>로그아웃</button>
            </span>
          ) : (
            <NavLink to="/login" className="btn btn-sm">로그인/회원가입</NavLink>
          )}
          <div className="seg" role="group" aria-label="글자 크기">
            {FONTS.map((f) => (
              <button key={f.value} type="button" title={f.title} aria-label={f.title} aria-pressed={fontSize === f.value} onClick={() => setFontSize(f.value)}>
                {f.label}
              </button>
            ))}
          </div>
          {/* 한 번 누르면 지금 보이는 모드의 반대로 바로 바뀐다 */}
          <button type="button" className="tool-btn" onClick={() => setTheme(isDark ? "light" : "dark")} title={toggleLabel} aria-label={toggleLabel}>
            {isDark ? (
              <svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" aria-hidden="true">
                <circle cx="12" cy="12" r="4.5" />
                <path d="M12 2v2M12 20v2M4.9 4.9l1.4 1.4M17.7 17.7l1.4 1.4M2 12h2M20 12h2M4.9 19.1l1.4-1.4M17.7 6.3l1.4-1.4" />
              </svg>
            ) : (
              <svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinejoin="round" aria-hidden="true">
                <path d="M20 14.5A8 8 0 0 1 9.5 4a8 8 0 1 0 10.5 10.5Z" />
              </svg>
            )}
            <span className="theme-label">{isDark ? "라이트" : "다크"}</span>
          </button>
        </div>
      </div>
    </header>
  );
}

export default function Layout() {
  const location = useLocation();
  useSmoothScroll();
  // 화면을 옮기면 맨 위에서 시작 (같은 화면 안의 탭 전환은 제외)
  useEffect(() => {
    scrollToTop();
  }, [location.pathname]);
  useScrollReveal([location.pathname, location.search]);
  // 고정 하단 줄의 실제 높이 (글자 크기·화면 폭에 따라 줄 수가 달라진다)
  const footerRef = useRef(null);
  useEffect(() => {
    const el = footerRef.current;
    if (!el) return;
    const root = document.documentElement;
    const ro = new ResizeObserver(() => root.style.setProperty("--footer-h", `${el.offsetHeight}px`));
    ro.observe(el);
    return () => { ro.disconnect(); root.style.removeProperty("--footer-h"); };
  }, []);

  return (
    <QnaProvider>
      <FeedbackProvider>
      <Header />
      <main className="wrap page">
        <SessionNotice />
        <FlashNotice />
        <Outlet />
      </main>
      <LoginPrompt />
      {/* 하단 안내 줄: 스크롤과 상관없이 화면 맨 아래에 고정. 높이는 --footer-h로 알려 AI 질문 버튼·저장 줄을 그 위로 올린다 (#166) */}
      <footer className="site-footer" ref={footerRef}>
        <div className="wrap">
          <span className="footer-legal">입찰메이트는 참고용 서비스이며 법적 효력이 없습니다. 추천·예상 점수는 1차 검토 결과이며 낙찰을 보장하지 않습니다. 최종 확인은 공고 원문과 발주처 기준에 따릅니다.</span>
          <Link to="/connect" className="footer-connect">AI 앱 연결</Link>
          <Link to="/privacy" className="footer-connect footer-privacy">개인정보처리방침</Link>
          <Link to="/terms" className="footer-connect">이용약관</Link>
        </div>
      </footer>
      <QnaPanel />
      </FeedbackProvider>
    </QnaProvider>
  );
}

/** 로그인이 풀렸을 때 위쪽 안내 (보던 화면은 로그인 전 상태로 계속 볼 수 있다) */
function SessionNotice() {
  const { user, sessionNotice, closeSessionNotice } = useAppState();
  const location = useLocation();
  // 로그인 화면에서는 숨긴다 (안내의 "다시 로그인"을 눌러 온 곳)
  if (!sessionNotice || user || location.pathname === "/login") return null;
  return (
    <div className="session-notice" role="status">
      <span>로그인이 만료되었거나 다른 창에서 로그아웃했어요. 공고는 그대로 볼 수 있고, AI 기능과 점수 계산은 다시 로그인하면 이용할 수 있어요.</span>
      <span className="session-notice-actions">
        <Link to="/login" state={{ from: location.pathname + location.search }} className="btn btn-sm btn-primary">다시 로그인</Link>
        <button type="button" className="btn btn-sm btn-ghost" onClick={closeSessionNotice} aria-label="안내 닫기">✕</button>
      </span>
    </div>
  );
}

/** 로그인이 필요한 기능을 눌렀을 때 팝업. [로그인]은 로그인 화면으로 갔다가 보던 화면으로 돌아온다. Esc·바깥 누르기·[닫기]로 닫는다 */
function LoginPrompt() {
  const { user, loginPrompt, closeLoginPrompt } = useAppState();
  const navigate = useNavigate();
  const okRef = useRef(null);
  const open = Boolean(loginPrompt) && !user;
  useEffect(() => {
    if (!open) return undefined;
    const back = document.activeElement;
    okRef.current?.focus();
    const onKey = (e) => e.key === "Escape" && closeLoginPrompt();
    window.addEventListener("keydown", onKey);
    return () => {
      window.removeEventListener("keydown", onKey);
      back?.focus?.(); // 닫으면 누른 버튼으로 돌아간다
    };
  }, [open]); // eslint-disable-line react-hooks/exhaustive-deps
  if (!open) return null;
  const goLogin = () => {
    closeLoginPrompt();
    navigate("/login", { state: { from: loginPrompt.from } });
  };
  return (
    <div className="login-prompt-backdrop" onMouseDown={(e) => e.target === e.currentTarget && closeLoginPrompt()}>
      <div className="login-prompt card" role="alertdialog" aria-modal="true" aria-labelledby="login-prompt-title" aria-describedby="login-prompt-text">
        <h2 id="login-prompt-title" className="login-prompt-title">로그인이 필요합니다</h2>
        <p id="login-prompt-text" className="small">{loginPrompt.text}</p>
        <div className="login-prompt-actions">
          <button type="button" className="btn btn-sm" onClick={closeLoginPrompt}>닫기</button>
          <button type="button" className="btn btn-sm btn-primary" ref={okRef} onClick={goLogin}>로그인</button>
        </div>
      </div>
    </div>
  );
}

/** 잠깐 보여 주는 위쪽 안내 (저장 실패 등). 6초 뒤 저절로 닫힌다 */
function FlashNotice() {
  const { flash, closeFlash } = useAppState();
  useEffect(() => {
    if (!flash) return undefined;
    const t = setTimeout(closeFlash, 6000);
    return () => clearTimeout(t);
  }, [flash]); // eslint-disable-line react-hooks/exhaustive-deps
  if (!flash) return null;
  return (
    <div className="session-notice flash-notice" role="alert">
      <span>{flash.text}</span>
      <button type="button" className="btn btn-sm btn-ghost" onClick={closeFlash} aria-label="안내 닫기">✕</button>
    </div>
  );
}
