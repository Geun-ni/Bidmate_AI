import { useState } from "react";
import { Link, useLocation, useNavigate } from "react-router-dom";
import { resetPassword } from "../api/client.js";
import { NoticeBox } from "../components/ui.jsx";
import EmailCode from "../components/EmailCode.jsx";
import "./CompanyForm.css";

/** 비밀번호 찾기: 가입한 이메일로 인증번호를 받아 새 비밀번호로 바꾼다. 바꾸면 다른 기기 로그인은 모두 풀린다. */
export default function PasswordReset() {
  const navigate = useNavigate();
  const location = useLocation();
  const [form, setForm] = useState({ email: location.state?.email ?? "", code: "", codeOk: false, password: "", password2: "" });
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const set = (patch) => setForm((f) => ({ ...f, ...patch }));

  const submit = async (e) => {
    e.preventDefault();
    setError("");
    if (form.code.length !== 6) return setError("이메일로 받은 인증번호 6자리를 입력하세요.");
    if (!form.codeOk) return setError("인증번호 옆 [확인]을 눌러 번호를 확인해 주세요.");
    if (form.password.length < 8) return setError("비밀번호는 8자 이상입니다.");
    if (form.password !== form.password2) return setError("비밀번호 확인이 일치하지 않습니다.");
    setBusy(true);
    try {
      await resetPassword(form.email.trim(), form.code, form.password);
      navigate("/login", { replace: true, state: { reset: true, email: form.email.trim() } });
    } catch (err) {
      setError(err.message);
    } finally {
      setBusy(false);
    }
  };

  return (
    <form className="company-form auth-form" onSubmit={submit} noValidate>
      <div>
        <h1 className="page-title">비밀번호 찾기</h1>
        <p className="page-sub">가입한 이메일로 인증번호를 받아 새 비밀번호를 정합니다. 아이디는 가입한 이메일입니다.</p>
      </div>

      <section className="card card-pad form-section">
        <div className="form-grid">
          <label className="field span-2">
            <span className="field-label">가입한 이메일<span className="req">*</span></span>
            <input className="input" type="email" autoComplete="email" required value={form.email} onChange={(e) => set({ email: e.target.value })} />
          </label>
          <EmailCode email={form.email} purpose="reset" code={form.code} verified={form.codeOk} onCode={(code) => set({ code, codeOk: false })} onVerified={() => set({ codeOk: true })} />
          <label className="field span-2">
            <span className="field-label">새 비밀번호<span className="req">*</span></span>
            <input className="input" type="password" autoComplete="new-password" value={form.password} onChange={(e) => set({ password: e.target.value })} />
            <span className="field-hint">8자 이상. 바꾸면 다른 기기에서 로그인한 상태는 모두 풀립니다.</span>
          </label>
          <label className="field span-2">
            <span className="field-label">새 비밀번호 확인<span className="req">*</span></span>
            <input className="input" type="password" autoComplete="new-password" value={form.password2} onChange={(e) => set({ password2: e.target.value })} />
          </label>
        </div>
      </section>

      {error && <NoticeBox tone="danger" icon="!">{error}</NoticeBox>}

      <div className="form-actions">
        <Link to="/login" className="btn">로그인으로</Link>
        <span className="spacer" />
        <button type="submit" className="btn btn-primary" disabled={busy || !form.email || !form.codeOk || !form.password}>
          {busy ? "처리 중…" : "비밀번호 바꾸기"}
        </button>
      </div>
    </form>
  );
}
