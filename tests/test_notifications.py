"""알림 (화면 + 메일) — 수집 DB 사본으로 확인한다. 메일은 실제로 안 보낸다.

    python -m unittest tests.test_notifications -v
"""
import shutil
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

from backend import auth, companies_api, feedback, notices_api, notifications
from backend.db.init_db import DEFAULT_DB_PATH, init_db

KST = timezone(timedelta(hours=9))


class RunNow:
    """메일 스레드를 바로 실행 (테스트에서 순서대로 확인)"""

    def __init__(self, target, args):
        self.target, self.args = target, args

    def start(self):
        self.target(*self.args)


@unittest.skipUnless(DEFAULT_DB_PATH.exists(), "수집 DB 없음")
class NotificationTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        path = Path(self.tmp) / "t.sqlite3"
        shutil.copy(DEFAULT_DB_PATH, path)
        init_db(path).close()
        self.db = companies_api.connect(path)
        self.sent = []
        for p in (mock.patch("backend.nts.check", return_value=True),
                  mock.patch("backend.auth.admin_emails", return_value={"admin@mail.com"}),
                  mock.patch.object(notifications.threading, "Thread", RunNow),
                  mock.patch.object(notifications.email_code, "send_mail",
                                    lambda to, subject, text, html=None: self.sent.append((to, subject)))):
            p.start()
            self.addCleanup(p.stop)
        self.admin, _ = auth.signup(self.db, {"email": "admin@mail.com", "password": "password-1"})
        self.owner, _ = auth.signup(self.db, {"email": "owner@mail.com", "password": "password-1",
                                              "email_prefs": ["JOIN_REQUEST"]})  # 가입할 때 메일 받을 종류 고름
        self.other, _ = auth.signup(self.db, {"email": "other@bidmate.test", "password": "password-1"})
        lic = self.db.execute("SELECT license_code FROM license_master WHERE license_name='전기공사업'").fetchone()[0]
        self.body = {"company_name": "가상전기(주)", "business_registration_no": "123-45-67890",
                     "head_office_address": "충청북도 충주시 가상로 1", "juso": {"siNm": "충청북도", "sggNm": "충주시"},
                     "licenses": [{"license_code": lic, "license_registration_no": "충북-123",
                                   "license_registration_date": "2020-01-02"}]}

    def tearDown(self):
        self.db.close()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def kinds(self, user):
        return [i["kind"] for i in notifications.list_notifications(self.db, user)["items"]]

    def test_company_and_join_flow(self):
        c = companies_api.create_company(self.db, self.body, self.owner)
        self.assertEqual(self.kinds(self.admin), ["COMPANY_CREATED"])     # 관리자: 새 업체
        self.assertEqual(self.kinds(self.owner), [])                       # 등록한 본인은 안 받음
        companies_api.request_join(self.db, c["company_id"], self.other)
        self.assertEqual(self.kinds(self.owner), ["JOIN_REQUEST"])         # 소유자: 합류 요청
        companies_api.set_member_status(self.db, c["company_id"], self.other["user_id"], "ACTIVE", self.owner)
        self.assertEqual(self.kinds(self.other), ["JOIN_APPROVED"])        # 요청한 사람: 승인됨
        self.assertIn(("owner@mail.com", "[입찰메이트] 가상전기(주) 합류 요청"), self.sent)
        self.assertNotIn("other@bidmate.test", [to for to, _ in self.sent])  # 테스트 주소는 메일 안 보냄
        self.assertNotIn("admin@mail.com", [to for to, _ in self.sent])      # 메일 안 고르면 화면 알림만

    def test_admin_owner_gets_join_request(self):
        c = companies_api.create_company(self.db, self.body, self.admin)
        self.assertEqual(self.kinds(self.admin), [])
        companies_api.request_join(self.db, c["company_id"], self.owner)
        self.assertEqual(self.kinds(self.admin), ["JOIN_REQUEST"])

    def test_feedback_and_drafts_to_admin(self):
        feedback.save(self.db, {"kind": "general", "category": "BUG", "message": "버튼이 안 눌려요"}, self.owner)
        feedback.save(self.db, {"kind": "reaction", "target": "judgment", "value": "up"}, self.owner)
        self.assertEqual(self.kinds(self.admin), ["FEEDBACK"])            # 👍👎 반응은 알림 안 함
        notifications.drafts_done(self.db, {"documents": {"saved": ["E1"], "failed": [], "skipped": [], "waiting": 0},
                                            "rules": {"saved": [], "failed": [("E2", "ValueError: x")],
                                                      "skipped": [], "waiting": 0}})
        self.assertEqual(self.kinds(self.admin), ["ISSUE", "AI_DRAFT", "FEEDBACK"])

    def test_daily_new_notices_and_issues(self):
        c = companies_api.create_company(self.db, self.body, self.owner)
        no = self.db.execute(f"SELECT notice_no FROM bid_notice WHERE {notices_api.SCOPE} LIMIT 1").fetchone()[0]
        now = datetime.now(KST)
        with self.db:
            self.db.execute("UPDATE bid_notice SET first_seen_at=?, progress_state='AttendProgress', attend_req_close_at=? WHERE notice_no=?",
                            (now.isoformat(timespec="seconds"), (now + timedelta(days=3)).strftime("%Y-%m-%d %H:%M:%S"),
                             no))
            self.db.execute("INSERT INTO notification_job(name, last_run_at) VALUES ('daily', ?)",
                            ((now - timedelta(hours=1)).isoformat(timespec="seconds"),))
            self.db.execute("INSERT INTO collect_run (started_at, stopped_reason, mode) VALUES (?, ?, 'daily')",
                            (now.isoformat(timespec="seconds"), "SRM 차단 의심으로 중단: HTTP 403"))
        out = notifications.daily(self.db, "exit-code")
        self.assertEqual(out["new_notices"], 1)
        self.assertEqual(self.kinds(self.owner), ["NEW_NOTICES"])          # 업체 소속 사용자
        self.assertEqual(self.kinds(self.other), [])                       # 업체 없는 사용자는 안 받음
        issue = notifications.list_notifications(self.db, self.admin)["items"][0]
        self.assertEqual(issue["kind"], "ISSUE")
        self.assertIn("HTTP 403", issue["body"])
        self.assertIn("exit-code", issue["body"])
        notifications.daily(self.db)                                        # 같은 공고·중단은 두 번 안 알림
        self.assertEqual(self.kinds(self.owner), ["NEW_NOTICES"])
        self.assertIsNotNone(c)

    def test_email_prefs(self):
        res = notifications.email_prefs(self.db, self.owner)
        self.assertEqual(res["email_prefs"], ["JOIN_REQUEST"])
        self.assertNotIn("ISSUE", [o["kind"] for o in res["options"]])     # 관리자 종류는 관리자에게만
        self.assertIn("ISSUE", [o["kind"] for o in notifications.email_prefs(self.db, {**self.admin, "is_admin": True})["options"]])
        res = notifications.set_email_prefs(self.db, self.admin, {"email_prefs": ["FEEDBACK", "FEEDBACK"]})
        self.assertEqual(res["email_prefs"], ["FEEDBACK"])
        with self.assertRaises(ValueError):
            notifications.set_email_prefs(self.db, self.admin, {"email_prefs": ["SPAM"]})
        with self.assertRaises(ValueError):
            auth.signup(self.db, {"email": "x@mail.com", "password": "password-1", "email_prefs": "all"})
        feedback.save(self.db, {"kind": "general", "category": "BUG", "message": "메일 확인"}, self.owner)
        self.assertEqual([to for to, _ in self.sent], ["admin@mail.com"])  # 고른 종류만 메일
        notifications.set_email_prefs(self.db, self.admin, {"email_prefs": []})
        feedback.save(self.db, {"kind": "general", "category": "BUG", "message": "다시"}, self.owner)
        self.assertEqual(len(self.sent), 1)                                 # 끄면 화면 알림만
        self.assertEqual(notifications.list_notifications(self.db, self.admin)["unread"], 2)

    def test_read(self):
        companies_api.create_company(self.db, self.body, self.owner)
        feedback.save(self.db, {"kind": "general", "category": "BUG", "message": "두 번째"}, self.owner)
        res = notifications.list_notifications(self.db, self.admin)
        self.assertEqual(res["unread"], 2)
        res = notifications.mark_read(self.db, self.admin, {"id": res["items"][0]["id"]})
        self.assertEqual(res["unread"], 1)
        self.assertEqual(notifications.mark_read(self.db, self.admin, {})["unread"], 0)
        self.assertEqual(notifications.mark_read(self.db, self.owner, {})["unread"], 0)  # 남의 알림은 못 건드림


if __name__ == "__main__":
    unittest.main()
