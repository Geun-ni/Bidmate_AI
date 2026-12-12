"""회원 탈퇴·보관 기간 정리 (backend/retention.py, #173) — 수집 DB 사본에 가상 회원·업체를 넣고 확인한다.

    python -m unittest tests.test_retention -v
"""
import json
import shutil
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from datetime import datetime, timedelta
from functools import partial
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest import mock

from backend import admin_members, auth, companies_api, email_code, feedback, notices_api, retention, server
from backend.db.init_db import DEFAULT_DB_PATH, init_db
from tests.test_companies import VALID

ADMIN = "retention-admin@bidmate.test"


@unittest.skipUnless(DEFAULT_DB_PATH.exists(), "수집 DB 없음")
class RetentionTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.path = Path(self.tmp) / "t.sqlite3"
        shutil.copy(DEFAULT_DB_PATH, self.path)
        init_db(self.path).close()
        self.db = companies_api.connect(self.path)
        for p in (mock.patch.dict("os.environ", {"ADMIN_EMAIL": ADMIN}), mock.patch("backend.nts.check", return_value=True)):
            p.start()
            self.addCleanup(p.stop)
        self.admin, _ = auth.signup(self.db, {"email": ADMIN, "password": "password-0"})
        self.owner, _ = auth.signup(self.db, {"email": "owner@bidmate.test", "password": "password-1"})
        self.member, _ = auth.signup(self.db, {"email": "member@bidmate.test", "password": "password-2"})
        self.company = companies_api.create_company(self.db, VALID, self.owner)["company_id"]

    def tearDown(self):
        self.db.close()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def membership(self, status):
        with self.db:
            self.db.execute("INSERT INTO company_user (company_id, user_id, role, membership_status, created_at) "
                            "VALUES (?,?,'MEMBER',?,'2026-12-12')", (self.company, self.member["user_id"], status))

    def user_row(self, user):
        return self.db.execute("SELECT * FROM app_user WHERE user_id=?", (user["user_id"],)).fetchone()

    def test_withdraw_blocks_login_session_and_reset(self):
        _, token = auth.login(self.db, {"email": "member@bidmate.test", "password": "password-2"})
        self.membership("ACTIVE")
        out = auth.withdraw(self.db, self.member, {"password": "password-2"})
        self.assertIn("30일", out["message"])
        self.assertIsNone(auth.user_from_token(self.db, token))  # 기존 세션 끊김
        with self.assertRaisesRegex(auth.AuthError, "탈퇴한 계정"):
            auth.login(self.db, {"email": "member@bidmate.test", "password": "password-2"})
        with self.assertRaises(email_code.NotRegistered):  # 비밀번호 찾기 안 됨
            email_code.request_code(self.db, {"email": "member@bidmate.test", "purpose": "reset"}, send=lambda *a: None)
        self.assertIsNone(self.db.execute("SELECT 1 FROM company_user WHERE user_id=?",
                                          (self.member["user_id"],)).fetchone())  # 업체 구성원에서 바로 빠짐
        self.assertIsNotNone(self.user_row(self.member))  # 회원 정보는 보관
        with self.assertRaisesRegex(retention.WithdrawError, "이미 탈퇴"):
            retention.withdraw(self.db, self.member["user_id"])

    def test_wrong_password_counts_and_locks(self):
        for i in range(auth.MAX_FAILED_LOGINS - 1):
            with self.assertRaisesRegex(retention.WithdrawError, f"\\({i + 1}/7회\\)"):
                auth.withdraw(self.db, self.member, {"password": "wrong"})
        with self.assertRaisesRegex(retention.WithdrawError, "잠겼습니다"):
            auth.withdraw(self.db, self.member, {"password": "wrong"})
        with self.assertRaisesRegex(retention.WithdrawError, "잠겼습니다"):  # 잠기면 맞는 비밀번호도 막음
            auth.withdraw(self.db, self.member, {"password": "password-2"})
        self.assertIsNone(self.user_row(self.member)["withdrawn_at"])

    def test_owner_rules(self):
        self.membership("PENDING")
        with self.assertRaisesRegex(retention.WithdrawError, "구성원 합류 요청이 있습니다.*가상전기"):
            auth.withdraw(self.db, self.owner, {"password": "password-1"})
        with self.db:
            self.db.execute("UPDATE company_user SET membership_status='ACTIVE' WHERE user_id=?", (self.member["user_id"],))
        with self.assertRaisesRegex(retention.WithdrawError, "소유자를 넘긴 뒤 탈퇴할 수 있습니다"):
            auth.withdraw(self.db, self.owner, {"password": "password-1"})
        with self.assertRaisesRegex(retention.WithdrawError, "관리자 계정은 탈퇴할 수 없습니다"):
            auth.withdraw(self.db, self.admin, {"password": "password-0"})
        companies_api.transfer_owner(self.db, self.company, self.member["user_id"], self.owner)  # 넘기면 탈퇴 가능
        auth.withdraw(self.db, self.owner, {"password": "password-1"})
        self.assertIsNotNone(self.db.execute("SELECT 1 FROM company WHERE company_id=?", (self.company,)).fetchone())
        with self.assertRaises(companies_api.InputError):  # 탈퇴한 회원에게는 소유자를 못 넘김
            companies_api.transfer_owner(self.db, self.company, self.owner["user_id"], self.admin)

    def test_solo_company_deleted_at_once(self):
        auth.withdraw(self.db, self.owner, {"password": "password-1"})
        self.assertIsNone(self.db.execute("SELECT 1 FROM company WHERE company_id=?", (self.company,)).fetchone())

    def test_signup_again_and_trend_keeps_count(self):
        day = auth._now()[:10]
        before = self.db.execute("SELECT signups FROM signup_daily WHERE day=?", (day,)).fetchone()[0]
        auth.withdraw(self.db, self.member, {"password": "password-2"})
        self.assertIsNone(email_code.request_code(  # 다시 가입용 인증번호는 받을 수 있다
            self.db, {"email": "member@bidmate.test", "purpose": "signup"}, send=lambda *a: None) and None)
        again, _ = auth.signup(self.db, {"email": "member@bidmate.test", "password": "password-9"})
        self.assertNotEqual(again["user_id"], self.member["user_id"])  # 새 계정
        self.assertIsNone(self.user_row(self.member))  # 예전 계정은 지움
        auth.login(self.db, {"email": "member@bidmate.test", "password": "password-9"})
        after = self.db.execute("SELECT signups FROM signup_daily WHERE day=?", (day,)).fetchone()[0]
        self.assertEqual(after, before + 1)
        out = admin_members.list_members(self.db, self.admin, "all")
        self.assertEqual(next(t for t in out["trend"] if t["day"] == day)["signups"], after)  # 지운 회원도 가입 수에 남음

    def test_admin_delete_is_withdrawal(self):
        out = admin_members.delete(self.db, self.admin, self.member["user_id"])
        self.assertEqual(out["deleted"], "member@bidmate.test")
        listed = admin_members.list_members(self.db, self.admin)
        row = next(m for m in listed["members"] if m["email"] == "member@bidmate.test")
        self.assertIsNotNone(row["withdrawn_at"])
        self.assertEqual(listed["summary"]["members"], sum(1 for m in listed["members"] if not m["withdrawn_at"]))
        with self.assertRaisesRegex(admin_members.MemberError, "탈퇴한 회원"):
            admin_members.update_email(self.db, self.admin, self.member["user_id"], {"email": "new@bidmate.test"})
        with self.assertRaisesRegex(admin_members.MemberError, "이미 탈퇴"):
            admin_members.delete(self.db, self.admin, self.member["user_id"])

    def test_feedback_withdraw_request_and_author(self):
        with self.assertRaises(auth.AuthError):  # 세션 끊긴 탈퇴 요청은 저장 안 함
            feedback.save(self.db, {"kind": "general", "category": "WITHDRAW", "message": "탈퇴할게요"})
        fid = feedback.save(self.db, {"kind": "general", "category": "WITHDRAW", "message": "탈퇴할게요",
                                      "email": "member@bidmate.test", "context": {"page": "/company", "email": "x"}},
                            self.member)["id"]
        item = feedback.get_feedback(self.db, self.admin, fid)
        self.assertEqual((item["user_email"], item["category"]), ("member@bidmate.test", "WITHDRAW"))
        auth.withdraw(self.db, self.member, {"password": "password-2"})
        item = feedback.get_feedback(self.db, self.admin, fid)
        self.assertEqual((item["user_email"], item["email"]), ("탈퇴한 회원입니다", None))
        self.assertEqual(item["context"], {"page": "/company"})
        self.assertEqual(item["message"], "탈퇴할게요")  # 내용은 남김
        retention.purge(self.db, now=datetime.now() + timedelta(hours=retention.WITHDRAW_HOURS + 1))
        self.assertEqual(feedback.get_feedback(self.db, self.admin, fid)["user_email"], "탈퇴한 회원입니다")

    def test_purge(self):
        auth.withdraw(self.db, self.member, {"password": "password-2"})
        withdrawn = datetime.fromisoformat(self.user_row(self.member)["withdrawn_at"])
        fid = feedback.save(self.db, {"kind": "general", "category": "IDEA", "message": "좋아요", "email": "o@x.test",
                                      "attachment": {"name": "a.png", "data": "data:image/png;base64,iVBORw0KGgo="}},
                            self.owner)["id"]
        with self.db:
            self.db.execute("INSERT INTO email_code (email, purpose, code_hash, expires_at, sent_at) "
                            "VALUES ('old@x.test','SIGNUP','h',?,0)", (int(time.time()) - 1,))
        old = Path(self.tmp) / "t.sqlite3.bak-20200101000000"
        new = Path(self.tmp) / f"t.sqlite3.bak-{datetime.now():%Y%m%d%H%M%S}"
        old.write_bytes(b"x")
        new.write_bytes(b"x")
        out = retention.purge(self.db, self.path, now=withdrawn + timedelta(hours=retention.WITHDRAW_HOURS - 1))
        self.assertEqual((out["withdrawn_users"], out["expired_codes"], out["backups"]), (0, 1, 1))  # 720시간 전엔 안 지움
        self.assertFalse(old.exists())
        self.assertTrue(new.exists())
        out = retention.purge(self.db, now=withdrawn + timedelta(hours=retention.WITHDRAW_HOURS))
        self.assertEqual(out["withdrawn_users"], 1)
        self.assertIsNone(self.user_row(self.member))
        row = self.db.execute("SELECT * FROM beta_feedback WHERE id=?", (fid,)).fetchone()
        self.assertEqual(row["user_id"], self.owner["user_id"])  # 1년 전에는 그대로
        retention.purge(self.db, now=datetime.now() + timedelta(days=retention.FEEDBACK_DAYS + 1))
        row = self.db.execute("SELECT * FROM beta_feedback WHERE id=?", (fid,)).fetchone()
        self.assertEqual((row["user_id"], row["email"], row["attachment_data"], row["message"]),
                         (None, None, None, "좋아요"))  # 회원정보만 지우고 내용은 남김

    def test_failure_mails_admin(self):
        sent = []
        with mock.patch.object(retention, "purge", side_effect=RuntimeError("boom")), \
                mock.patch.object(email_code, "send_mail", lambda *a: sent.append(a)), \
                mock.patch("sys.argv", ["retention", "--db", str(self.path)]):
            self.assertEqual(retention.main(), 1)
        self.assertEqual([a[0] for a in sent], [ADMIN])
        self.assertIn("boom", sent[0][2])


@unittest.skipUnless(DEFAULT_DB_PATH.exists(), "수집 DB 없음")
class WithdrawApiTest(unittest.TestCase):
    """DELETE /api/auth/me {password} — 서버에 띄워서 쿠키 삭제·오류 코드 확인"""

    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        path = Path(self.tmp) / "t.sqlite3"
        shutil.copy(DEFAULT_DB_PATH, path)
        init_db(path).close()
        for p in (mock.patch.object(notices_api, "DEFAULT_DB_PATH", path),
                  mock.patch.object(companies_api, "DEFAULT_DB_PATH", path)):
            p.start()
            self.addCleanup(p.stop)
        db = companies_api.connect(path)
        _, token = auth.signup(db, {"email": "api@bidmate.test", "password": "password-1"})
        db.close()
        self.cookie = f"{auth.COOKIE}={token}"
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), partial(server.DemoHandler, directory=self.tmp))
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.addCleanup(lambda: (self.server.shutdown(), self.server.server_close(),
                                 shutil.rmtree(self.tmp, ignore_errors=True)))

    def call(self, password, cookie):
        req = urllib.request.Request(f"http://127.0.0.1:{self.server.server_port}/api/auth/me", method="DELETE",
                                     data=json.dumps({"password": password}).encode(),
                                     headers={"Content-Type": "application/json", "Cookie": cookie})
        try:
            with urllib.request.urlopen(req) as res:
                return res.status, json.loads(res.read()), res.headers.get_all("Set-Cookie") or []
        except urllib.error.HTTPError as exc:
            return exc.code, json.loads(exc.read()), []

    def test_withdraw_api(self):
        self.assertEqual(self.call("password-1", "")[0], 401)  # 로그인 안 됨
        status, body, _ = self.call("wrong", self.cookie)
        self.assertEqual(status, 400)
        self.assertIn("비밀번호가 맞지 않습니다", body["error"])
        status, body, cookies = self.call("password-1", self.cookie)
        self.assertEqual(status, 200)
        self.assertIn("message", body)
        self.assertTrue(cookies[0].startswith(auth.COOKIE + "=;") and "Max-Age=0" in cookies[0])  # 로그아웃
        self.assertEqual(self.call("password-1", self.cookie)[0], 401)  # 같은 쿠키는 이제 안 됨


if __name__ == "__main__":
    unittest.main()
