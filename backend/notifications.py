"""알림: 화면(종 아이콘) + 가입 이메일.

받는 사람
- 사용자: 합류 요청 승인됨, 새 공고 (업체 소속 사용자에게 하루 1번 "새 공고 N건")
- 업체 소유자 (관리자도 자기 업체 소유자면 받음): 합류 요청 옴
- 관리자 (.env ADMIN_EMAIL): 의견 보내기, AI 초안 저장, 새 업체 등록, 수집·AI 실패

화면 알림은 항상 뜨고, 메일은 사용자가 고른 종류만 간다 (app_user.email_prefs, 가입할 때·설정에서 고름).

API: GET /api/notifications → {"items": [...], "unread": n} · POST /api/notifications/read {"id": n} (없으면 전부)
     GET·PUT /api/notifications/email-prefs {"email_prefs": ["NEW_NOTICES", ...]} → 메일 받을 종류
매일 작업: python -m backend.notifications daily (bidmate-daily.service 끝에서, 수집이 실패해도 실행)
메일은 보내기 실패해도 알림 저장·요청 처리는 그대로 된다 (SMTP 없으면 화면 알림만).
"""
import argparse
import json
import os
import sqlite3
import sys
import threading
from datetime import datetime, timedelta, timezone

from backend import auth, email_code, notices_api
from backend.db.init_db import DEFAULT_DB_PATH, init_db

KST = timezone(timedelta(hours=9))
LIST_LIMIT = 50
NO_MAIL_DOMAINS = (".test", ".example", ".invalid", ".localhost")  # 테스트 계정 (받을 수 없는 주소)
OK_RUNS = ("완료", "dry-run")
# 메일로도 받을지 고를 수 있는 종류 (관리자 종류는 관리자에게만 보여 준다)
USER_KINDS = {"NEW_NOTICES": "새 공고", "JOIN_REQUEST": "합류 요청 (업체 소유자)", "JOIN_APPROVED": "합류 승인"}
ADMIN_KINDS = {"FEEDBACK": "의견 보내기", "AI_DRAFT": "AI 초안 저장", "COMPANY_CREATED": "새 업체 등록",
               "ISSUE": "수집·AI 문제"}


def _now():
    return datetime.now(KST).isoformat(timespec="seconds")


def admin_ids(db):
    emails = sorted(auth.admin_emails())
    if not emails:
        return []
    return [r[0] for r in db.execute(f"SELECT user_id FROM app_user WHERE lower(email) IN ({','.join('?' * len(emails))})",
                                     emails)]


def owner_ids(db, company_id):
    return [r[0] for r in db.execute("SELECT user_id FROM company_user WHERE company_id=? AND role='OWNER' "
                                     "AND membership_status='ACTIVE'", (company_id,))]


def _send(db_path, rows):
    """[(알림 id, 이메일, 제목, 내용)] → 메일 (따로 스레드에서, 끝나면 emailed_at 기록)"""
    sent = []
    for nid, email, title, body in rows:
        if not email or email.lower().endswith(NO_MAIL_DOMAINS):
            continue
        text = "\n\n".join(filter(None, [title, body, "입찰메이트에 로그인해서 알림을 확인하세요."]))
        try:
            email_code.send_mail(email, f"[입찰메이트] {title}", text)
            sent.append(nid)
        except Exception as exc:  # SMTP 없음·발송 실패: 화면 알림은 이미 저장됨
            print(f"알림 메일 실패 ({nid}): {type(exc).__name__}: {exc}", file=sys.stderr)
    if sent:
        db = sqlite3.connect(db_path, timeout=30)
        try:
            with db:
                db.executemany("UPDATE notification SET emailed_at=? WHERE id=?", [(_now(), n) for n in sent])
        finally:
            db.close()


def notify(db, user_ids, kind, title, body=None, link=None, exclude=None, mail=True):
    """알림 저장 + 메일. exclude: 알림을 일으킨 본인은 빼기. → 저장한 건수"""
    ids = sorted({u for u in user_ids if u and u != exclude})
    if not ids:
        return 0
    now, rows = _now(), []
    with db:
        for uid in ids:
            cur = db.execute("INSERT INTO notification (user_id, kind, title, body, link, created_at) VALUES (?,?,?,?,?,?)",
                             (uid, kind, title, body, link, now))
            email, prefs = db.execute("SELECT email, email_prefs FROM app_user WHERE user_id=?", (uid,)).fetchone()
            if kind in json.loads(prefs or "[]"):  # 메일은 고른 종류만
                rows.append((cur.lastrowid, email, title, body))
    if mail and rows:
        path = db.execute("PRAGMA database_list").fetchone()[2]  # 메일 스레드가 다시 열 DB 파일
        threading.Thread(target=_send, args=(path, rows)).start()  # 데몬 아님: 명령 실행(매일 작업)도 메일 다 보내고 끝남
    return len(ids)


def safe_notify(db, *args, **kwargs):
    """알림 실패가 원래 요청(가입·업체 등록·의견)을 망치지 않게"""
    try:
        return notify(db, *args, **kwargs)
    except Exception as exc:
        print(f"알림 저장 실패: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 0


# ------------------------------------------------------------------ 발생 지점에서 부르는 것
def join_requested(db, company_id, requester):
    c = db.execute("SELECT company_name FROM company WHERE company_id=?", (company_id,)).fetchone()
    safe_notify(db, owner_ids(db, company_id), "JOIN_REQUEST", f"{c[0]} 합류 요청",
                f"{requester['email']} 님이 합류를 요청했습니다. 업체정보에서 승인하거나 거절하세요.", "/company",
                exclude=requester["user_id"])


def join_approved(db, company_id, member_id):
    c = db.execute("SELECT company_name FROM company WHERE company_id=?", (company_id,)).fetchone()
    safe_notify(db, [member_id], "JOIN_APPROVED", f"{c[0]} 합류 승인",
                "업체 합류가 승인됐습니다. 이제 이 업체 정보로 공고를 추천받을 수 있습니다.", "/company")


def company_created(db, company, user):
    safe_notify(db, admin_ids(db), "COMPANY_CREATED", f"새 업체 등록: {company['company_name']}",
                f"사업자등록번호 {company['business_registration_no']} · 등록한 계정 {user['email']}", None,
                exclude=user["user_id"])


def feedback_received(db, row, user=None):
    who = row.get("email") or (user or {}).get("email") or "로그인 안 한 사용자"
    safe_notify(db, admin_ids(db), "FEEDBACK", "새 의견이 들어왔습니다",
                f"{who}: {(row.get('message') or '')[:200]}", "/admin/feedback", exclude=row.get("user_id"))


def drafts_done(db, result):
    """llm_drafts.run 결과 → 관리자 알림 (저장된 초안, 실패)"""
    names = {"documents": "제출서류", "rules": "배점"}
    saved = [f"{names.get(k, k)} {len(r['saved'])}건" for k, r in result.items() if r["saved"]]
    if saved:
        safe_notify(db, admin_ids(db), "AI_DRAFT", "AI 초안이 관리자 검토에 저장됐습니다",
                    ", ".join(saved) + ". 확인 후 반영하세요.", "/admin/reviews")
    failed = [f"{names.get(k, k)} {no}: {why[:150]}" for k, r in result.items() for no, why in r["failed"]]
    if failed:
        safe_notify(db, admin_ids(db), "ISSUE", f"AI 초안 실패 {len(failed)}건", "\n".join(failed))


# ------------------------------------------------------------------ 매일 작업
def daily(db, service_result=None):
    """새 공고 → 업체 소속 사용자, 수집 중단·실패 → 관리자. 지난번 실행 뒤로 생긴 것만"""
    now = _now()
    row = db.execute("SELECT last_run_at FROM notification_job WHERE name='daily'").fetchone()
    since = row[0] if row else (datetime.now(KST) - timedelta(days=1)).isoformat(timespec="seconds")
    out = {"new_notices": 0, "notified_users": 0, "issues": 0}
    new = db.execute(f"""SELECT count(*) FROM bid_notice WHERE {notices_api.SCOPE} AND first_seen_at > ?
                         AND is_open=1 AND (attend_req_close_at IS NULL OR attend_req_close_at >= ?)""",
                     (since, datetime.now(KST).strftime("%Y-%m-%d %H:%M:%S"))).fetchone()[0]
    out["new_notices"] = new
    if new:
        members = [r[0] for r in db.execute("SELECT DISTINCT user_id FROM company_user WHERE membership_status='ACTIVE'")]
        out["notified_users"] = notify(db, members, "NEW_NOTICES", f"새 공고 {new}건",
                                       "새로 올라온 적격심사 공고가 있습니다. 추천 공고에서 우리 업체 조건과 맞는지 확인하세요.", "/")
    problems = [f"수집 중단: {r[0][:200]} (시작 {r[1]})" for r in db.execute(
        "SELECT stopped_reason, started_at FROM collect_run WHERE started_at > ? AND stopped_reason IS NOT NULL "
        f"AND stopped_reason NOT IN ({','.join('?' * len(OK_RUNS))}) ORDER BY id", (since, *OK_RUNS))]
    if service_result and service_result != "success":
        problems.append(f"매일 수집 작업이 실패로 끝났습니다 ({service_result}). 서버 로그를 확인하세요.")
    if problems:
        out["issues"] = notify(db, admin_ids(db), "ISSUE", "수집 문제 발생", "\n".join(problems))
    with db:
        db.execute("INSERT INTO notification_job(name, last_run_at) VALUES ('daily', ?) "
                   "ON CONFLICT(name) DO UPDATE SET last_run_at=excluded.last_run_at", (now,))
    return out


# ------------------------------------------------------------------ API
def list_notifications(db, user, limit=LIST_LIMIT):
    items = [dict(r) for r in db.execute("""SELECT id, kind, title, body, link, created_at, read_at FROM notification
        WHERE user_id=? ORDER BY id DESC LIMIT ?""", (user["user_id"], min(int(limit or LIST_LIMIT), 200)))]
    unread = db.execute("SELECT count(*) FROM notification WHERE user_id=? AND read_at IS NULL",
                        (user["user_id"],)).fetchone()[0]
    return {"items": items, "unread": unread}


def mark_read(db, user, body):
    nid = (body or {}).get("id")
    with db:
        if nid is None:
            db.execute("UPDATE notification SET read_at=? WHERE user_id=? AND read_at IS NULL", (_now(), user["user_id"]))
        else:
            db.execute("UPDATE notification SET read_at=COALESCE(read_at, ?) WHERE id=? AND user_id=?",
                       (_now(), int(nid), user["user_id"]))
    return list_notifications(db, user)


def parse_prefs(value):
    """가입·설정에서 받은 메일 종류 목록 → JSON 문자열 (모르는 종류는 400)"""
    if value is None:
        return None
    if not isinstance(value, list) or any(k not in USER_KINDS and k not in ADMIN_KINDS for k in value):
        raise ValueError(f"email_prefs 는 {', '.join([*USER_KINDS, *ADMIN_KINDS])} 중에서 고른 목록입니다.")
    return json.dumps(sorted(set(value)))


def email_prefs(db, user):
    """GET: 내가 메일로 받는 종류 + 고를 수 있는 종류 (관리자면 관리자 종류도)"""
    row = db.execute("SELECT email_prefs FROM app_user WHERE user_id=?", (user["user_id"],)).fetchone()
    kinds = {**USER_KINDS, **(ADMIN_KINDS if user.get("is_admin") else {})}
    return {"email_prefs": json.loads(row[0] or "[]"),
            "options": [{"kind": k, "label": v} for k, v in kinds.items()]}


def set_email_prefs(db, user, body):
    """PUT {"email_prefs": [...]}: 고른 종류만 메일로 (빈 목록이면 메일 안 받음)"""
    prefs = parse_prefs((body or {}).get("email_prefs"))
    if prefs is None:
        raise ValueError("email_prefs 목록을 보내세요.")
    with db:
        db.execute("UPDATE app_user SET email_prefs=?, updated_at=? WHERE user_id=?",
                   (prefs, _now(), user["user_id"]))
    return email_prefs(db, user)


def main():
    ap = argparse.ArgumentParser(description="알림 매일 작업 (새 공고·수집 실패)")
    ap.add_argument("command", choices=["daily"])
    ap.add_argument("--db", default=str(DEFAULT_DB_PATH))
    args = ap.parse_args()
    db = init_db(args.db)
    try:
        print(daily(db, os.environ.get("SERVICE_RESULT")), flush=True)  # systemd ExecStopPost 가 넘겨 줌
    finally:
        db.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
