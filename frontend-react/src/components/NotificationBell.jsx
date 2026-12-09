import { useCallback, useEffect, useRef, useState } from "react";
import { useLocation, useNavigate } from "react-router-dom";
import { fetchNotifications, readNotifications } from "../api/client.js";
import { useAppState } from "../state/AppState.jsx";
import NotificationSettings from "./NotificationSettings.jsx";
import "./NotificationBell.css";

/**
 * 알림 종 아이콘 (#102). 로그인했을 때만 보인다.
 * - 안 읽은 개수 배지 (0이면 숨김), 누르면 목록 패널 (새것부터, 안 읽은 건 강조)
 * - 항목을 누르면 그 건 읽음 + link 가 있으면 이동, "모두 읽음"
 * - 톱니바퀴: 같은 패널에서 알림 설정(메일 수신)
 * - 화면이 열려 있으면 90초마다, 그리고 페이지를 옮길 때마다 다시 불러온다
 */
const POLL_MS = 90 * 1000;
const KIND_ICON = { NEW_NOTICES: "📢", JOIN_REQUEST: "🙋", JOIN_APPROVED: "✅", FEEDBACK: "💬", AI_DRAFT: "📝", COMPANY_CREATED: "🏢", ISSUE: "⚠️" };

function ago(iso) {
  const t = new Date(iso).getTime();
  if (Number.isNaN(t)) return "";
  const m = Math.floor((Date.now() - t) / 60000);
  if (m < 1) return "방금";
  if (m < 60) return `${m}분 전`;
  const h = Math.floor(m / 60);
  if (h < 24) return `${h}시간 전`;
  const d = Math.floor(h / 24);
  return d < 7 ? `${d}일 전` : new Date(t).toLocaleDateString("ko-KR", { month: "numeric", day: "numeric" });
}

export default function NotificationBell() {
  const { user } = useAppState();
  const navigate = useNavigate();
  const location = useLocation();
  const [data, setData] = useState({ items: [], unread: 0 });
  const [open, setOpen] = useState(false);
  const [view, setView] = useState("list"); // list | settings
  const [error, setError] = useState("");
  const box = useRef(null);
  const enabled = Boolean(user) && !user.test;

  const load = useCallback(() => {
    if (!enabled) return;
    fetchNotifications()
      .then((r) => {
        setData({ items: r.items ?? [], unread: r.unread ?? 0 });
        setError("");
      })
      .catch((e) => setError(e.status === 404 ? "알림 기능이 아직 서버에 없습니다." : e.message));
  }, [enabled]);

  // 페이지를 옮길 때마다, 그리고 90초마다
  useEffect(() => {
    load();
  }, [load, location.pathname]);
  useEffect(() => {
    if (!enabled) return undefined;
    const t = setInterval(() => document.visibilityState === "visible" && load(), POLL_MS);
    return () => clearInterval(t);
  }, [enabled, load]);

  // 바깥을 누르거나 Esc 를 누르면 닫기
  useEffect(() => {
    if (!open) return undefined;
    const onDown = (e) => box.current && !box.current.contains(e.target) && setOpen(false);
    const onKey = (e) => e.key === "Escape" && setOpen(false);
    document.addEventListener("mousedown", onDown);
    document.addEventListener("keydown", onKey);
    return () => {
      document.removeEventListener("mousedown", onDown);
      document.removeEventListener("keydown", onKey);
    };
  }, [open]);

  if (!enabled) return null;

  const markRead = async (id) => {
    try {
      const r = await readNotifications(id);
      setData({ items: r.items ?? [], unread: r.unread ?? 0 });
    } catch (e) {
      setError(e.message);
    }
  };
  const openItem = (n) => {
    if (!n.read_at) markRead(n.id);
    if (n.link) {
      setOpen(false);
      navigate(n.link);
    }
  };

  return (
    <div className="noti" ref={box}>
      <button
        type="button"
        className="noti-bell"
        aria-label={data.unread ? `알림 ${data.unread}개 안 읽음` : "알림"}
        aria-expanded={open}
        onClick={() => {
          setOpen((o) => !o);
          setView("list");
          if (!open) load();
        }}
      >
        <svg width="17" height="17" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
          <path d="M6 8a6 6 0 0 1 12 0c0 7 3 9 3 9H3s3-2 3-9" />
          <path d="M10.3 21a1.94 1.94 0 0 0 3.4 0" />
        </svg>
        {data.unread > 0 && <span className="noti-count num">{data.unread > 99 ? "99+" : data.unread}</span>}
      </button>

      {open && (
        <div className="noti-panel card" role="dialog" aria-label={view === "list" ? "알림" : "알림 설정"}>
          <div className="noti-head">
            {view === "list" ? (
              <>
                <strong>알림</strong>
                <span className="noti-head-tools">
                  {data.unread > 0 && <button type="button" className="btn btn-ghost btn-sm" onClick={() => markRead()}>모두 읽음</button>}
                  <button type="button" className="btn btn-ghost btn-sm noti-gear" onClick={() => setView("settings")} aria-label="알림 설정" title="알림 설정">⚙</button>
                </span>
              </>
            ) : (
              <>
                <button type="button" className="btn btn-ghost btn-sm" onClick={() => setView("list")}>← 알림</button>
                <strong>알림 설정</strong>
              </>
            )}
          </div>

          {view === "settings" ? (
            <div className="noti-body"><NotificationSettings compact /></div>
          ) : error ? (
            <p className="small noti-empty">{error}</p>
          ) : data.items.length === 0 ? (
            <p className="small muted noti-empty">새 알림이 없어요.</p>
          ) : (
            <ul className="noti-list" data-lenis-prevent>
              {data.items.map((n) => (
                <li key={n.id}>
                  <button type="button" className={`noti-item${n.read_at ? "" : " unread"}`} onClick={() => openItem(n)}>
                    <span className="noti-icon" aria-hidden="true">{KIND_ICON[n.kind] ?? "🔔"}</span>
                    <span className="noti-text">
                      <strong>{n.title}</strong>
                      {n.body && <span className="small noti-body-text">{n.body}</span>}
                      <span className="xsmall muted">{ago(n.created_at)}{n.link ? " · 눌러서 보기" : ""}</span>
                    </span>
                    {!n.read_at && <span className="noti-dot" aria-label="안 읽음" />}
                  </button>
                </li>
              ))}
            </ul>
          )}
        </div>
      )}
    </div>
  );
}
