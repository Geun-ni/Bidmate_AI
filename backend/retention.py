"""회원 탈퇴와 개인정보 보관 기간 (#173) — 약관(개인정보처리방침)에 적은 기간대로 지운다.

- 탈퇴(본인 DELETE /api/auth/me, 관리자 DELETE /api/admin/members/<id>): 바로 지우지 않고 withdrawn_at 만 적는다.
  그때부터 로그인·기존 세션·비밀번호 찾기·알림이 막히고, 업체 소속은 바로 빠진다. 혼자인 업체는 바로 지운다.
  같은 이메일로 다시 가입하면 탈퇴한 계정은 그 자리에서 지우고 새로 만든다 (auth.signup).
  막는 경우: 관리자 계정 / 승인된 구성원이 있는 업체의 소유자 (소유자를 넘겨야 함) / 합류 요청이 와 있는 업체의 소유자.
- 매일 정리 (python -m backend.retention, deploy/bidmate-cleanup.timer 새벽 4시. SRM 요청 없음):
    탈퇴하고 WITHDRAW_HOURS(720시간) 지난 회원 삭제 (소속·알림·관심공고 등은 외래키로 같이 지워짐)
    접수하고 FEEDBACK_DAYS(1년) 지난 의견: 내용은 남기고 회원 연결·답변 받을 이메일·첨부 이미지만 지움
    만료된 이메일 인증번호 삭제, 30일 지난 LLM 실패 응답 본문 삭제 (llm_usage_store), 30일 지난 DB 백업 파일 삭제
  실패하면 관리자(.env ADMIN_EMAIL)에게 메일.
- 의견을 보낸 회원이 탈퇴하면 그 의견의 답변 받을 이메일을 지우고 관리자 화면에 '탈퇴한 회원입니다'로 보인다.
"""
import argparse
import json
import re
import sqlite3
import sys
import traceback
from datetime import datetime, timedelta
from pathlib import Path

from backend import auth
from backend.db.init_db import DEFAULT_DB_PATH

WITHDRAW_HOURS = 720
FEEDBACK_DAYS = 365
BACKUP_DAYS = 30
BACKUP_NAME = re.compile(r"\.bak-(\d{14})$")  # 배포 때 만드는 bidmate.sqlite3.bak-YYYYmmddHHMMSS


class WithdrawError(ValueError):
    """400: 탈퇴(삭제)할 수 없음"""


def _now():
    return datetime.now().isoformat(timespec="seconds")


def check(db, user_id, email, action="탈퇴"):
    """→ (막는 이유 또는 None, 같이 지워질 업체 이름들). action: 문구에 쓸 말 (탈퇴 / 삭제)"""
    if email.lower() in auth.admin_emails():
        return f"관리자 계정은 {action}할 수 없습니다.", []
    owned = db.execute("""
        SELECT c.company_name,
               (SELECT count(*) FROM company_user o WHERE o.company_id = c.company_id AND o.user_id <> cu.user_id
                  AND o.membership_status = 'ACTIVE') AS active,
               (SELECT count(*) FROM company_user o WHERE o.company_id = c.company_id AND o.user_id <> cu.user_id
                  AND o.membership_status = 'PENDING') AS pending
        FROM company_user cu JOIN company c ON c.company_id = cu.company_id
        WHERE cu.user_id = ? AND cu.role = 'OWNER' ORDER BY c.company_name""", (user_id,)).fetchall()
    busy = [r["company_name"] for r in owned if r["active"]]
    if busy:
        return (f"구성원이 있는 업체의 소유자입니다. 업체정보 > 업체 구성원에서 다른 구성원에게 소유자를 넘긴 뒤 "
                f"{action}할 수 있습니다: {', '.join(busy)}"), []
    waiting = [r["company_name"] for r in owned if r["pending"]]
    if waiting:
        return (f"구성원 합류 요청이 있습니다. 업체정보 > 업체 구성원에서 승인하거나 거절한 뒤 "
                f"{action}할 수 있습니다: {', '.join(waiting)}"), []
    return None, [r["company_name"] for r in owned]


def withdraw(db, user_id, action="탈퇴"):
    """탈퇴 처리 → {"email", "withdrawn_at", "deleted_companies"} (없는 회원이면 None). 막히면 WithdrawError"""
    with db:  # 확인부터 처리까지 한 트랜잭션: 그 사이에 합류 요청·승인이 끼어들지 못하게
        db.execute("BEGIN IMMEDIATE")
        row = db.execute("SELECT email, withdrawn_at FROM app_user WHERE user_id=?", (user_id,)).fetchone()
        if row is None:
            return None
        if row["withdrawn_at"]:
            raise WithdrawError("이미 탈퇴 처리된 계정입니다.")
        blocked, _ = check(db, user_id, row["email"], action)
        if blocked:
            raise WithdrawError(blocked)
        solo = db.execute("""SELECT c.company_id, c.company_name FROM company_user cu JOIN company c
                             ON c.company_id = cu.company_id WHERE cu.user_id=? AND cu.role='OWNER'""",
                          (user_id,)).fetchall()
        for c in solo:  # 혼자인 업체: 업체 데이터까지 바로 지운다 (하위 데이터는 외래키 CASCADE)
            db.execute("DELETE FROM company WHERE company_id=?", (c["company_id"],))
        db.execute("DELETE FROM company_user WHERE user_id=?", (user_id,))  # 다른 업체 소속·합류 요청
        now = _now()
        db.execute("UPDATE app_user SET withdrawn_at=?, email_prefs=NULL, updated_at=? WHERE user_id=?",
                   (now, now, user_id))
        db.execute("""UPDATE beta_feedback SET author_withdrawn=1, email=NULL,
                      context=json_remove(context, '$.user_id', '$.email') WHERE user_id=?""", (user_id,))
        db.execute("DELETE FROM email_code WHERE email=?", (row["email"],))
    return {"email": row["email"], "withdrawn_at": now, "deleted_companies": [c["company_name"] for c in solo]}


def _old_backups(db_path, now):
    cutoff = now - timedelta(days=BACKUP_DAYS)
    for path in Path(db_path).parent.glob(Path(db_path).name + ".bak-*"):
        m = BACKUP_NAME.search(path.name)
        if m and datetime.strptime(m.group(1), "%Y%m%d%H%M%S") < cutoff:
            yield path


def purge(db, db_path=None, now=None):
    """매일 정리 → 지운 건수 dict"""
    from backend import llm_usage_store
    now = now or datetime.now()
    out = {}
    with db:
        cutoff = (now - timedelta(hours=WITHDRAW_HOURS)).isoformat(timespec="seconds")
        out["withdrawn_users"] = db.execute("DELETE FROM app_user WHERE withdrawn_at IS NOT NULL AND withdrawn_at <= ?",
                                            (cutoff,)).rowcount
        year = (now - timedelta(days=FEEDBACK_DAYS)).isoformat(timespec="seconds")
        out["old_feedback"] = db.execute("""
            UPDATE beta_feedback SET user_id=NULL, email=NULL, attachment_name=NULL, attachment_type=NULL,
                   attachment_data=NULL, context=json_remove(context, '$.user_id', '$.email')
            WHERE created_at < ? AND (user_id IS NOT NULL OR email IS NOT NULL OR attachment_data IS NOT NULL)""",
                                         (year,)).rowcount
        out["expired_codes"] = db.execute("DELETE FROM email_code WHERE expires_at < ?",
                                          (int(now.timestamp()),)).rowcount
    out["llm_raw_outputs"] = llm_usage_store.purge_raw_outputs(db)
    out["backups"] = 0
    if db_path:
        for path in _old_backups(db_path, now):
            path.unlink()
            out["backups"] += 1
    return out


def _alert(error):
    """정리 실패 → 관리자 메일 (메일도 못 보내면 로그에만)"""
    from backend import email_code
    for email in sorted(auth.admin_emails()):
        try:
            email_code.send_mail(email, "[입찰메이트] 개인정보 정리 작업 실패",
                                 f"매일 정리 작업(backend.retention)이 실패했습니다. 서버 로그를 확인하세요.\n"
                                 f"journalctl -u bidmate-cleanup\n\n{error}")
        except Exception as exc:  # noqa: BLE001 — 알림 실패는 로그만
            print(f"실패 알림 메일 못 보냄 ({email}): {type(exc).__name__}: {exc}", file=sys.stderr)


def main():
    ap = argparse.ArgumentParser(description="회원 탈퇴·의견·인증번호·LLM 응답·DB 백업 보관 기간 정리 (매일)")
    ap.add_argument("--db", default=str(DEFAULT_DB_PATH))
    args = ap.parse_args()
    try:
        db = sqlite3.connect(args.db, timeout=60)
        db.execute("PRAGMA foreign_keys = ON")  # 회원 삭제 → 소속·알림·관심공고 CASCADE
        try:
            print(json.dumps({"event": "retention", "at": _now(), **purge(db, args.db)}, ensure_ascii=False), flush=True)
        finally:
            db.close()
    except Exception:  # noqa: BLE001 — 무엇이 실패하든 관리자에게 알린다
        error = traceback.format_exc()
        print(error, file=sys.stderr, flush=True)
        _alert(error[-2000:])
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
