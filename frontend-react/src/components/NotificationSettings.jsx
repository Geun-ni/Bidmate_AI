import { useEffect, useState } from "react";
import { fetchEmailPrefs, saveEmailPrefs } from "../api/client.js";
import { useAppState } from "../state/AppState.jsx";
import { NoticeBox } from "./ui.jsx";

/**
 * 알림 설정 (#102, #105) — 사용자 개인 설정 (업체가 없어도 바꿀 수 있다).
 * 화면 알림은 항상 뜨고, 여기서는 메일로도 받을 종류만 고른다.
 * 보여 주는 종류: 새 공고(모두), 합류 요청(업체 소유자·관리자만). 서버가 주는 다른 종류(합류 승인·관리자 종류)는
 * 화면에 안 보이지만 저장할 때 그대로 유지한다.
 */
const SHOWN = [
  { kind: "NEW_NOTICES", label: "새 공고 알림", desc: "매일 새로 올라온 공고 수를 알려 드려요" },
  { kind: "JOIN_REQUEST", label: "합류 요청 알림", desc: "다른 사용자가 우리 업체에 합류를 요청하면 알려 드려요", ownerOnly: true },
];

export default function NotificationSettings({ compact = false }) {
  const { user, companies } = useAppState();
  const [prefs, setPrefs] = useState(null); // 서버에 저장된 메일 종류 전체
  const [state, setState] = useState({ busy: false, error: "", saved: false });
  // 업체 소유자 (관리자는 내 업체 목록에 role 이 없어서 관리자면 항상 보여 준다)
  const owner = user?.is_admin || companies.some((c) => c.role === "OWNER");

  useEffect(() => {
    let alive = true;
    fetchEmailPrefs()
      .then((r) => alive && setPrefs(r.email_prefs ?? []))
      .catch((e) => alive && setState({ busy: false, error: e.message, saved: false }));
    return () => {
      alive = false;
    };
  }, []);

  const toggle = async (kind, on) => {
    const next = on ? [...new Set([...prefs, kind])] : prefs.filter((k) => k !== kind);
    const before = prefs;
    setPrefs(next);
    setState({ busy: true, error: "", saved: false });
    try {
      const r = await saveEmailPrefs(next);
      setPrefs(r.email_prefs ?? next);
      setState({ busy: false, error: "", saved: true });
    } catch (e) {
      setPrefs(before);
      setState({ busy: false, error: e.message, saved: false });
    }
  };

  if (!user || user.test) return null;
  return (
    <div className={`noti-settings${compact ? " compact" : ""}`}>
      <p className="small noti-me">
        내 아이디 <strong className="num">{user.email}</strong>
      </p>
      <p className="xsmall muted">화면 알림은 항상 표시돼요. 켜 둔 알림은 이 메일로도 보내 드려요.</p>
      {prefs === null && !state.error ? (
        <div className="skeleton" style={{ height: 60, marginTop: 8 }} />
      ) : (
        <ul className="noti-prefs">
          {SHOWN.filter((o) => !o.ownerOnly || owner).map((o) => (
            <li key={o.kind}>
              <label className="noti-pref">
                <input type="checkbox" checked={prefs?.includes(o.kind) ?? false} disabled={state.busy || prefs === null} onChange={(e) => toggle(o.kind, e.target.checked)} />
                <span>
                  <strong>{o.label}</strong> <span className="muted">메일로도 받기</span>
                  <span className="xsmall muted noti-pref-desc">{o.desc}</span>
                </span>
              </label>
            </li>
          ))}
        </ul>
      )}
      {state.saved && <p className="xsmall muted" aria-live="polite">저장했어요.</p>}
      {state.error && <NoticeBox tone="danger" icon="!">{state.error}</NoticeBox>}
    </div>
  );
}
