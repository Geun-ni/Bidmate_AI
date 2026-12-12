"""이메일 인증번호 — 회원가입(SIGNUP)과 비밀번호 찾기(RESET).

- POST /api/auth/email-code {email, purpose: "signup"|"reset"}: 6자리 번호를 메일로 보낸다.
  signup: 이미 가입된 이메일이면 400. reset: 가입 안 된 이메일이면 404 "등록된 회원정보가 없습니다."
  (가입 여부는 가입 화면이 이미 알려 주므로 숨기지 않는다). 같은 이메일·용도는 RESEND_SECONDS 안에 다시 안 보낸다.
- 번호는 CODE_SECONDS 동안만 맞고, MAX_ATTEMPTS 번 틀리면 다시 받아야 한다. 맞게 쓰면 지운다 (한 번만 사용).
- 회원가입: POST /api/auth/signup 에 code 를 같이 보낸다 (server.handle_auth 가 check → signup → discard).
- 비밀번호 찾기: POST /api/auth/password/reset {email, code, password}. 바꾸면 기존 로그인은 모두 풀린다
  (세션 서명에 password_hash 가 들어 있음).
- 메일: .env SMTP_HOST·SMTP_PORT(기본 587, STARTTLS)·SMTP_USER·SMTP_PASSWORD·MAIL_FROM(없으면 SMTP_USER).
"""
import hashlib
import hmac
import secrets
import smtplib
import sys
import time
from email.message import EmailMessage

from backend import auth
from backend.companies_api import InputError  # 400, 문구 그대로 보냄

CODE_SECONDS = 10 * 60
RESEND_SECONDS = 60
MAX_ATTEMPTS = 5
PURPOSES = {"signup": "SIGNUP", "reset": "RESET"}
NOT_REGISTERED = "등록된 회원정보가 없습니다."
SUBJECT = "[입찰메이트] E-mail 인증번호 안내"
WHAT = {"SIGNUP": "회원가입", "RESET": "비밀번호 재설정"}
NOT_ME = {"SIGNUP": "본인이 직접 요청하지 않은 경우 이 메일은 무시하셔도 됩니다. 인증번호를 입력하지 않으면 가입되지 않습니다.",
          "RESET": "본인이 직접 요청하지 않은 경우 계정 비밀번호를 바꾸시는 것을 권합니다."}
NEVER_ASK = "입찰메이트의 관리자는 절대 인증번호를 직접 요구하지 않습니다."


class NotRegistered(LookupError):
    """404: 비밀번호 찾기에서 가입 안 된 이메일"""


class MailError(Exception):
    """503: 인증 메일을 못 보냄"""


def _email(value):
    return (value or "").strip().lower()


def _hash(email, purpose, code):
    return hmac.new(auth._secret(), f"code.{purpose}.{email}.{code}".encode(), hashlib.sha256).hexdigest()


def message(purpose, code):
    """인증 메일 → (글자 본문, HTML 본문). HTML 을 못 보는 메일 앱은 글자 본문을 보여 준다"""
    minutes = CODE_SECONDS // 60
    site = (auth._env("APP_BASE_URL") or "").rstrip("/")
    footer = "입찰메이트 · 한전 적격심사 입찰공고 도우미" + (f"\n{site}" if site else "") + "\n이 메일은 발신 전용입니다."
    text = (f"E-mail 인증번호 안내\n\n안녕하세요. 입찰메이트입니다.\n\n"
            f"{WHAT[purpose]}을 위한 E-mail 인증번호는 다음과 같습니다.\n\n    {code}\n\n"
            f"안내 드린 인증번호를 입력 후 인증을 완료하세요. 인증번호는 {minutes}분 동안만 유효합니다.\n\n"
            f"{NOT_ME[purpose]}\n{NEVER_ASK}\n\n──────────\n{footer}\n")
    link = f'<br><a href="{site}" style="color:#8a94a6">{site}</a>' if site else ""
    html = f"""<!DOCTYPE html><html lang="ko"><body style="margin:0;padding:24px;background:#f4f6f9">
<table role="presentation" width="100%" cellpadding="0" cellspacing="0"><tr><td align="center">
<table role="presentation" width="480" cellpadding="0" cellspacing="0" style="max-width:480px;width:100%;background:#ffffff;border-radius:12px;font-family:'Apple SD Gothic Neo','Malgun Gothic',sans-serif;color:#1f2937">
<tr><td style="padding:24px 32px;border-bottom:1px solid #e5e7eb;font-size:18px;font-weight:700;color:#1d4ed8">입찰메이트</td></tr>
<tr><td style="padding:32px">
<p style="margin:0 0 16px;font-size:20px;font-weight:700">E-mail 인증번호 안내</p>
<p style="margin:0 0 8px;font-size:15px;line-height:1.6">안녕하세요. 입찰메이트입니다.</p>
<p style="margin:0 0 20px;font-size:15px;line-height:1.6">{WHAT[purpose]}을 위한 E-mail 인증번호는 다음과 같습니다.</p>
<div style="margin:0 0 20px;padding:20px;background:#eff6ff;border-radius:8px;text-align:center;font-size:32px;font-weight:700;letter-spacing:8px;color:#1d4ed8">{code}</div>
<p style="margin:0 0 24px;font-size:15px;line-height:1.6">안내 드린 인증번호를 입력 후 인증을 완료하세요.<br>인증번호는 <b>{minutes}분</b> 동안만 유효합니다.</p>
<p style="margin:0;padding:16px;background:#f9fafb;border-radius:8px;font-size:13px;line-height:1.6;color:#4b5563">{NOT_ME[purpose]}<br>{NEVER_ASK}</p>
</td></tr>
<tr><td style="padding:20px 32px;border-top:1px solid #e5e7eb;font-size:12px;line-height:1.6;color:#8a94a6">입찰메이트 · 한전 적격심사 입찰공고 도우미{link}<br>이 메일은 발신 전용입니다.</td></tr>
</table></td></tr></table></body></html>"""
    return text, html


def send_mail(to, subject, text, html=None):
    host, user, password = auth._env("SMTP_HOST"), auth._env("SMTP_USER"), auth._env("SMTP_PASSWORD")
    if not (host and user and password):
        raise RuntimeError("SMTP 설정(.env SMTP_HOST·SMTP_USER·SMTP_PASSWORD)이 없습니다.")
    msg = EmailMessage()
    msg["From"], msg["To"], msg["Subject"] = auth._env("MAIL_FROM") or user, to, subject
    msg.set_content(text)
    if html:
        msg.add_alternative(html, subtype="html")
    with smtplib.SMTP(host, int(auth._env("SMTP_PORT") or 587), timeout=20) as smtp:
        smtp.starttls()
        smtp.login(user, password)
        smtp.send_message(msg)


def request_code(db, body, send=None):
    send = send or send_mail
    email, purpose = _email(body.get("email")), PURPOSES.get(body.get("purpose"))
    if purpose is None:
        raise InputError("purpose 는 signup 또는 reset 입니다.")
    if not auth.EMAIL_RE.fullmatch(email):
        raise InputError("이메일 형식을 확인하세요.")
    registered = db.execute("SELECT 1 FROM app_user WHERE email=? AND password_hash IS NOT NULL "
                            "AND withdrawn_at IS NULL", (email,)).fetchone()  # 탈퇴한 이메일은 다시 가입 가능 (#173)
    if purpose == "SIGNUP" and registered:
        raise InputError("이미 가입된 이메일입니다.")
    if purpose == "RESET" and not registered:
        raise NotRegistered(NOT_REGISTERED)
    now = int(time.time())
    row = db.execute("SELECT sent_at FROM email_code WHERE email=? AND purpose=?", (email, purpose)).fetchone()
    if row and now - row[0] < RESEND_SECONDS:
        raise InputError(f"인증번호는 {RESEND_SECONDS - (now - row[0])}초 뒤에 다시 받을 수 있습니다.")
    code = f"{secrets.randbelow(10 ** 6):06d}"
    with db:
        db.execute("""INSERT INTO email_code (email, purpose, code_hash, expires_at, attempts, sent_at)
            VALUES (?, ?, ?, ?, 0, ?) ON CONFLICT(email, purpose) DO UPDATE SET code_hash=excluded.code_hash,
            expires_at=excluded.expires_at, attempts=0, sent_at=excluded.sent_at""",
                   (email, purpose, _hash(email, purpose, code), now + CODE_SECONDS, now))
    try:
        send(email, SUBJECT, *message(purpose, code))
    except (OSError, RuntimeError, smtplib.SMTPException) as exc:
        with db:
            db.execute("DELETE FROM email_code WHERE email=? AND purpose=?", (email, purpose))
        print(f"인증 메일 실패: {type(exc).__name__}: {exc}", file=sys.stderr)
        raise MailError("인증 메일을 보내지 못했습니다. 잠시 뒤 다시 시도하세요.") from None
    return {"message": "인증번호를 보냈습니다. 메일함을 확인하세요.", "expires_in": CODE_SECONDS}


def check(db, email, purpose, code):
    """번호가 맞으면 통과 (지우지는 않음 → 가입·변경이 끝난 뒤 discard). 틀리면 InputError"""
    email = _email(email)
    row = db.execute("SELECT code_hash, expires_at, attempts FROM email_code WHERE email=? AND purpose=?",
                     (email, purpose)).fetchone()
    if row is None or row[1] < time.time() or row[2] >= MAX_ATTEMPTS:
        raise InputError("인증번호를 다시 받아 주세요.")
    if not hmac.compare_digest(row[0], _hash(email, purpose, (code or "").strip())):
        with db:
            db.execute("UPDATE email_code SET attempts=attempts+1 WHERE email=? AND purpose=?", (email, purpose))
        left = MAX_ATTEMPTS - row[2] - 1
        raise InputError(f"인증번호가 맞지 않습니다. (남은 횟수 {left}번)" if left else "인증번호를 다시 받아 주세요.")


def check_code(db, body):
    """POST /api/auth/email-code/check {email, purpose: signup|reset, code} — 번호만 미리 확인 (#89).
    번호는 지우지 않아 가입·비밀번호 변경 때 다시 확인한다. 틀린 횟수는 그쪽과 같이 센다"""
    purpose = PURPOSES.get(body.get("purpose"))
    if purpose is None:
        raise InputError("purpose 는 signup 또는 reset 입니다.")
    check(db, body.get("email"), purpose, body.get("code"))
    return {"ok": True}


def discard(db, email, purpose):
    with db:
        db.execute("DELETE FROM email_code WHERE email=? AND purpose=?", (_email(email), purpose))


def reset_password(db, body):
    email = _email(body.get("email"))
    password = body.get("password") or ""
    if len(password) < 8:
        raise InputError("비밀번호는 8자 이상입니다.")
    check(db, email, "RESET", body.get("code"))
    with db:
        db.execute("UPDATE app_user SET password_hash=?, updated_at=?, failed_logins=0, locked_at=NULL "
                   "WHERE email=? AND withdrawn_at IS NULL", (auth.hash_password(password), auth._now(), email))
        db.execute("DELETE FROM email_code WHERE email=? AND purpose='RESET'", (email,))
    return {"message": "비밀번호를 바꿨습니다. 새 비밀번호로 로그인하세요."}
