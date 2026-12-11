import { useEffect, useRef, useState } from "react";
import { Link, useLocation, useNavigate } from "react-router-dom";
import { NoticeBox } from "../components/ui.jsx";
import { useAppState } from "../state/AppState.jsx";
import * as storage from "../lib/storage.js";
import TestLoginButton from "../components/TestLoginButton.jsx";
import EmailCode from "../components/EmailCode.jsx";
import "./CompanyForm.css";

const SAVED_EMAIL = "savedEmail";

/** 로그인·회원가입 (이메일·비밀번호, 세션 쿠키). 가입은 계정만 만들고, 업체 등록·합류는 업체정보 화면에서 한다. */
export default function Login() {
  const { user, signIn, signUp } = useAppState();
  const navigate = useNavigate();
  const location = useLocation();
  const from = location.state?.from ?? "/";
  const resetDone = location.state?.reset === true; // 비밀번호를 바꾸고 온 경우 (PasswordReset)
  const [signedUp, setSignedUp] = useState(false); // 방금 가입을 마친 경우 → 로그인 탭으로
  const [mode, setMode] = useState("login"); // login | signup
  // 아이디 저장: 이메일만 이 브라우저에 둔다 (비밀번호는 저장하지 않음)
  const [savedEmail] = useState(() => storage.load(SAVED_EMAIL, ""));
  const [form, setForm] = useState({ email: location.state?.email ?? savedEmail, password: "", password2: "", displayName: "", code: "", codeOk: false });
  const [saveId, setSaveId] = useState(Boolean(savedEmail));
  const [remember, setRemember] = useState(false); // 로그인 유지
  const [mailAlerts, setMailAlerts] = useState(false); // 가입: 메일로도 알림 받기 (#105)
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const set = (patch) => setForm((f) => ({ ...f, ...patch }));

  // 이미 로그인한 채로 들어오면 돌려보낸다 (방금 제출해서 로그인된 경우는 submit이 직접 이동)
  const submitted = useRef(false);
  const submitting = useRef(false);
  useEffect(() => {
    if (user && !submitted.current) navigate(from, { replace: true });
  }, [user, from, navigate]);

  const submit = async (e) => {
    e.preventDefault();
    if (submitting.current) return; // 연타해도 요청은 한 번만 (busy 반영 전 클릭 막기)
    setError("");
    if (mode === "signup") {
      if (form.password.length < 8) return setError("비밀번호는 8자 이상입니다.");
      if (form.password !== form.password2) return setError("비밀번호 확인이 일치하지 않습니다.");
      if (form.code.length !== 6) return setError("이메일로 받은 인증번호 6자리를 입력하세요.");
      if (!form.codeOk) return setError("인증번호 옆 [확인]을 눌러 번호를 확인해 주세요.");
    }
    setBusy(true);
    submitting.current = true;
    submitted.current = true;
    try {
      if (mode === "login") {
        await signIn(form.email, form.password, remember);
        if (saveId) storage.save(SAVED_EMAIL, form.email.trim());
        else storage.remove(SAVED_EMAIL);
      } else {
        await signUp({
          email: form.email, password: form.password, display_name: form.displayName || undefined, code: form.code,
          // 화면 알림은 항상, 체크하면 새 공고·합류 요청 알림을 메일로도 (업체정보 > 알림 설정에서 바꿀 수 있음)
          email_prefs: mailAlerts ? ["NEW_NOTICES", "JOIN_REQUEST"] : [],
        });
        // 가입 완료 → 로그인 탭에서 가입한 이메일로 로그인 (로그인 후 업체정보 화면으로)
        submitted.current = false;
        setSignedUp(true);
        setMode("login");
        setForm((f) => ({ ...f, password: "", password2: "", code: "", codeOk: false }));
        return;
      }
      navigate(signedUp ? "/company" : from, { replace: true });
    } catch (err) {
      submitted.current = false;
      setError(err.message);
    } finally {
      submitting.current = false;
      setBusy(false);
    }
  };

  const switchMode = (next) => {
    setMode(next);
    setError("");
    setSignedUp(false);
  };

  return (
    <form className="company-form auth-form" onSubmit={submit} noValidate>
      <div>
        <h1 className="page-title">{mode === "login" ? "로그인" : "회원가입"}</h1>
        <p className="page-sub">로그인하면 업체정보·관심공고·점수 계산 결과를 저장할 수 있습니다.</p>
      </div>

      {signedUp && (
        <NoticeBox tone="info">가입이 완료되었습니다. 가입한 이메일과 비밀번호로 로그인하세요.</NoticeBox>
      )}
      {resetDone && (
        <NoticeBox tone="info">비밀번호를 바꿨습니다. 새 비밀번호로 로그인하세요.</NoticeBox>
      )}

      <div className="seg-light" role="group" aria-label="로그인 또는 회원가입">
        <button type="button" aria-pressed={mode === "login"} onClick={() => switchMode("login")}>로그인</button>
        <button type="button" aria-pressed={mode === "signup"} onClick={() => switchMode("signup")}>회원가입</button>
      </div>

      <section className="card card-pad form-section">
        <div className="form-grid">
          <label className="field span-2">
            <span className="field-label">이메일<span className="req">*</span></span>
            <input className="input" type="email" autoComplete="email" required value={form.email} onChange={(e) => set({ email: e.target.value })} />
            {mode === "login" && <span className="field-hint">아이디는 가입한 이메일입니다.</span>}
          </label>
          {mode === "signup" && <EmailCode email={form.email} purpose="signup" code={form.code} verified={form.codeOk} onCode={(code) => set({ code, codeOk: false })} onVerified={() => set({ codeOk: true })} />}
          <label className="field span-2">
            <span className="field-label">비밀번호<span className="req">*</span></span>
            <input className="input" type="password" autoComplete={mode === "login" ? "current-password" : "new-password"} required value={form.password} onChange={(e) => set({ password: e.target.value })} />
            {mode === "signup" && <span className="field-hint">8자 이상</span>}
          </label>
          {mode === "signup" && (
            <>
              <label className="field span-2">
                <span className="field-label">비밀번호 확인<span className="req">*</span></span>
                <input className="input" type="password" autoComplete="new-password" value={form.password2} onChange={(e) => set({ password2: e.target.value })} />
              </label>
              <label className="field span-2">
                <span className="field-label">이름</span>
                <input className="input" placeholder="선택" value={form.displayName} onChange={(e) => set({ displayName: e.target.value })} />
              </label>
            </>
          )}
        </div>
        <div className="auth-checks">
          {mode === "login" && (
            <label className="auth-check">
              <input type="checkbox" checked={saveId} onChange={(e) => setSaveId(e.target.checked)} /> 아이디 저장
            </label>
          )}
          {mode === "login" && (
            <label className="auth-check">
              <input type="checkbox" checked={remember} onChange={(e) => setRemember(e.target.checked)} /> 로그인 유지
            </label>
          )}
          {mode === "login" && <Link to="/password-reset" state={{ email: form.email }} className="auth-find small">비밀번호 찾기</Link>}
          {mode === "signup" && (
            <label className="auth-check auth-check-wide">
              <input type="checkbox" checked={mailAlerts} onChange={(e) => setMailAlerts(e.target.checked)} />
              <span>
                메일로도 알림 받기
                <span className="xsmall muted auth-check-desc">새 공고, 다른 사용자의 합류 요청을 메일로도 알려 드려요. 화면 알림은 항상 표시돼요.</span>
              </span>
            </label>
          )}
        </div>
        {mode === "login" && remember && (
          <p className="auth-remember-note small">
            개인정보 보호를 위해 본인 소유의 기기에서만 이용해 주세요. PC방, 도서관 등 여러 사람이 함께 사용하는 공용 기기에서 이 기능을 사용하면 타인에게 계정이 노출될 위험이 있습니다.
          </p>
        )}
      </section>

      {mode === "signup" && (
        <p className="small muted auth-policy">
          가입하면 <Link to="/terms" target="_blank" rel="noreferrer">이용약관</Link>과 <Link to="/privacy" target="_blank" rel="noreferrer">개인정보처리방침</Link>에 동의한 것으로 봅니다.
        </p>
      )}
      {error && <NoticeBox tone="danger" icon="!">{error}</NoticeBox>}

      <div className="form-actions">
        <Link to="/" className="btn">취소</Link>
        <span className="spacer" />
        <button type="submit" className="btn btn-primary" disabled={busy || !form.email || !form.password || (mode === "signup" && !form.codeOk)}>
          {busy ? "처리 중…" : mode === "login" ? "로그인" : "가입하기"}
        </button>
      </div>
      <TestLoginButton to={from} />
    </form>
  );
}
