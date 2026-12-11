import { useEffect, useRef, useState } from "react";
import { checkEmailCode, requestEmailCode } from "../api/client.js";

const RESEND_SECONDS = 60; // 서버(email_code.RESEND_SECONDS)와 같게

const mmss = (s) => `${Math.floor(s / 60)}:${String(s % 60).padStart(2, "0")}`;

/**
 * 이메일 인증번호 받기 + 번호 입력칸 (회원가입·비밀번호 찾기).
 * 이메일을 바꾸면 받은 번호는 무효로 보고 처음부터 다시 받게 한다.
 * [확인]으로 번호만 미리 확인한다 (onVerified). 번호를 고치면 onCode 쪽에서 확인을 풀어야 한다.
 */
export default function EmailCode({ email, purpose, code, onCode, verified, onVerified }) {
  const [sent, setSent] = useState(null); // { at, expiresAt } 보낸 시각 (ms)
  const [busy, setBusy] = useState(false);
  const [checking, setChecking] = useState(false);
  const [message, setMessage] = useState("");
  const [error, setError] = useState("");
  const [now, setNow] = useState(Date.now());
  // 지금 입력된 이메일·번호. 확인 응답이 늦게 오면 그사이 바뀐 값에 적용하지 않으려고 쓴다 (#175)
  const latest = useRef({ email, code });
  latest.current = { email, code };

  useEffect(() => {
    setSent(null);
    setMessage("");
    setError("");
    onCode("");
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [email]);

  useEffect(() => {
    if (!sent) return undefined;
    const t = setInterval(() => setNow(Date.now()), 1000);
    return () => clearInterval(t);
  }, [sent]);

  const left = sent ? Math.max(0, Math.ceil((sent.expiresAt - now) / 1000)) : 0;
  const waitResend = sent ? Math.max(0, RESEND_SECONDS - Math.floor((now - sent.at) / 1000)) : 0;

  const send = async () => {
    setBusy(true);
    setError("");
    try {
      const r = await requestEmailCode(email.trim(), purpose);
      const at = Date.now();
      setSent({ at, expiresAt: at + (r.expires_in ?? 600) * 1000 });
      setNow(at);
      setMessage(r.message ?? "인증번호를 보냈습니다. 메일함을 확인하세요.");
      onCode("");
    } catch (e) {
      setError(e.message);
    } finally {
      setBusy(false);
    }
  };

  const check = async () => {
    const asked = { email, code };
    const same = () => latest.current.email === asked.email && latest.current.code === asked.code;
    setChecking(true);
    setError("");
    try {
      await checkEmailCode(email.trim(), purpose, code);
      if (same()) onVerified(); // 응답을 기다리는 동안 이메일·번호를 바꿨으면 새 값은 확인 전으로 둔다
    } catch (e) {
      if (same()) setError(e.message);
    } finally {
      setChecking(false);
    }
  };

  const validEmail = /^[^@\s]+@[^@\s]+\.[^@\s]+$/.test(email.trim());

  return (
    <div className="field span-2">
      <span className="field-label">인증번호<span className="req">*</span></span>
      <div className="join-row email-code-row">
        <input
          className="input num"
          inputMode="numeric"
          autoComplete="one-time-code"
          placeholder={sent ? "숫자 6자리" : "먼저 인증번호를 받아 주세요"}
          disabled={!sent}
          value={code}
          onChange={(e) => { setError(""); onCode(e.target.value.replace(/\D/g, "").slice(0, 6)); }}
          aria-label="인증번호"
        />
        {sent && (
          <button type="button" className="btn" onClick={check} disabled={checking || verified || code.length !== 6 || left === 0}>
            {checking ? "확인 중…" : verified ? "확인됨" : "확인"}
          </button>
        )}
        <button type="button" className="btn" onClick={send} disabled={busy || !validEmail || waitResend > 0}>
          {busy ? "보내는 중…" : !sent ? "인증번호 받기" : waitResend > 0 ? `다시 받기 (${waitResend}초)` : "다시 받기"}
        </button>
      </div>
      {error ? (
        <p className="field-error">{error}</p>
      ) : verified ? (
        <span className="field-ok">✓ 인증번호가 확인되었습니다.</span>
      ) : sent ? (
        <span className="field-hint">
          {left > 0 ? <>{code.length === 6 ? "[확인]을 눌러 번호를 확인해 주세요." : message} 남은 시간 <strong className="num">{mmss(left)}</strong></> : "인증번호 시간이 지났습니다. 다시 받아 주세요."}
        </span>
      ) : (
        <span className="field-hint">{validEmail ? "이메일로 받은 6자리 번호를 입력합니다." : "이메일을 먼저 입력하세요."}</span>
      )}
    </div>
  );
}
