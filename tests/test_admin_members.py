"""관리자 회원관리 (backend/admin_members.py) — 수집 DB 사본에 가상 회원·업체를 넣고 확인한다.

    python -m unittest tests.test_admin_members -v
"""
import gzip
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from backend import admin_members, auth, companies_api
from backend.db.init_db import DEFAULT_DB_PATH, init_db
from tests.test_companies import VALID

ADMIN = "members-admin@bidmate.test"


@unittest.skipUnless(DEFAULT_DB_PATH.exists(), "수집 DB 없음")
class AdminMembersTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        path = Path(self.tmp) / "t.sqlite3"
        shutil.copy(DEFAULT_DB_PATH, path)
        init_db(path).close()
        self.db = companies_api.connect(path)
        env = mock.patch.dict("os.environ", {"ADMIN_EMAIL": ADMIN})
        env.start()
        self.addCleanup(env.stop)
        nts = mock.patch("backend.nts.check", return_value=True)
        nts.start()
        self.addCleanup(nts.stop)
        self.admin, _ = auth.signup(self.db, {"email": ADMIN, "password": "password-0"})
        self.owner, _ = auth.signup(self.db, {"email": "owner@bidmate.test", "password": "password-1"})
        self.member, _ = auth.signup(self.db, {"email": "member@bidmate.test", "password": "password-2"})
        lic = self.db.execute("SELECT license_code FROM license_master WHERE license_name='전기공사업'").fetchone()[0]
        body = {**VALID, "licenses": [{"license_code": lic, "license_registration_no": "충북-1",
                                       "license_registration_date": "2020-01-02"}]}
        self.company = companies_api.create_company(self.db, body, self.owner)["company_id"]

    def tearDown(self):
        self.db.close()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def join(self):
        with self.db:
            self.db.execute("INSERT INTO company_user (company_id, user_id, role, membership_status, created_at) "
                            "VALUES (?,?,'MEMBER','ACTIVE','2026-12-11')", (self.company, self.member["user_id"]))

    def row(self, email):
        return next(m for m in admin_members.list_members(self.db, self.admin)["members"] if m["email"] == email)

    def test_page_shows_login_notice(self):
        self.assertIn('id="login"', admin_members.render_page(None))  # 그 자리에서 로그인
        page = admin_members.render_page(self.owner)
        self.assertIn("관리자 계정이 아니에요", page)
        self.assertNotIn('id="tabs"', page)  # 회원 화면은 안 보임
        self.assertIn('id="tabs"', admin_members.render_page(self.admin))

    def test_admin_only(self):
        for call in (lambda: admin_members.list_members(self.db, self.owner),
                     lambda: admin_members.delete(self.db, self.owner, self.member["user_id"])):
            with self.assertRaises(PermissionError):
                call()

    def test_list_shows_company_and_delete_rules(self):
        out = admin_members.list_members(self.db, self.admin)
        self.assertEqual(out["summary"]["members"], len(out["members"]))
        self.assertEqual(out["me"], ADMIN)  # 화면 위 "관리자 (계정)"
        self.assertEqual(len(out["trend"]), admin_members.DAYS)
        self.assertNotIn("password_hash", out["members"][0])
        company = next(c for c in out["company_list"] if c["company_id"] == self.company)
        self.assertEqual((company["owner_email"], company["members"], company["pending"]), ("owner@bidmate.test", 1, 0))
        self.assertEqual(self.row(ADMIN)["delete_blocked"], "관리자 계정은 삭제할 수 없습니다.")
        self.assertEqual(self.row("owner@bidmate.test")["delete_companies"], ["가상전기(주)"])  # 혼자인 업체는 같이 삭제
        self.join()
        self.assertIn("구성원이 남아 있는", self.row("owner@bidmate.test")["delete_blocked"])

    def test_delete_owner_blocked_while_members_remain(self):
        self.join()
        with self.assertRaises(admin_members.MemberError):
            admin_members.delete(self.db, self.admin, self.owner["user_id"])
        out = admin_members.delete(self.db, self.admin, self.member["user_id"])  # 구성원은 지울 수 있다
        self.assertEqual(out["deleted"], "member@bidmate.test")
        self.assertIsNone(self.db.execute("SELECT 1 FROM company_user WHERE user_id=?",
                                          (self.member["user_id"],)).fetchone())  # 소속도 같이 정리
        out = admin_members.delete(self.db, self.admin, self.owner["user_id"])  # 이제 혼자 → 업체도 삭제
        self.assertEqual(out["deleted_companies"], ["가상전기(주)"])
        self.assertIsNone(self.db.execute("SELECT 1 FROM company WHERE company_id=?", (self.company,)).fetchone())

    def test_delete_rolls_back_on_failure(self):
        second = companies_api.create_company(self.db, {**VALID, "company_name": "둘째전기",
                                                        "business_registration_no": "2208162517"}, self.owner)["company_id"]
        with self.db:  # 두 번째 업체를 지울 때 실패하게
            self.db.execute(f"CREATE TEMP TRIGGER boom BEFORE DELETE ON company WHEN OLD.company_id='{second}' "
                            "BEGIN SELECT RAISE(ABORT, 'boom'); END")
        with self.assertRaises(Exception):
            admin_members.delete(self.db, self.admin, self.owner["user_id"])
        self.assertFalse(self.db.in_transaction)
        for cid in (self.company, second):  # 첫 번째 업체도 회원도 그대로
            self.assertIsNotNone(self.db.execute("SELECT 1 FROM company WHERE company_id=?", (cid,)).fetchone())
        self.assertIsNotNone(self.db.execute("SELECT 1 FROM app_user WHERE user_id=?", (self.owner["user_id"],)).fetchone())
        with self.db:
            self.db.execute("DROP TRIGGER boom")
        out = admin_members.delete(self.db, self.admin, self.owner["user_id"])
        self.assertEqual(sorted(out["deleted_companies"]), sorted(["가상전기(주)", "둘째전기"]))

    def test_make_owner(self):
        with self.assertRaises(admin_members.MemberError):  # 승인 대기는 안 됨
            with self.db:
                self.db.execute("INSERT INTO company_user (company_id, user_id, role, membership_status, created_at) "
                                "VALUES (?,?,'MEMBER','PENDING','2026-12-11')", (self.company, self.member["user_id"]))
            admin_members.make_owner(self.db, self.admin, self.member["user_id"], {"company_id": self.company})
        with self.db:
            self.db.execute("UPDATE company_user SET membership_status='ACTIVE' WHERE user_id=?", (self.member["user_id"],))
        admin_members.make_owner(self.db, self.admin, self.member["user_id"], {"company_id": self.company})
        roles = dict(self.db.execute("SELECT user_id, role FROM company_user WHERE company_id=?", (self.company,)).fetchall())
        self.assertEqual((roles[self.member["user_id"]], roles[self.owner["user_id"]]), ("OWNER", "MEMBER"))
        self.assertIsNone(admin_members.make_owner(self.db, self.admin, self.member["user_id"], {"company_id": "없음"}))

    def test_period(self):
        out = admin_members.list_members(self.db, self.admin, today="2026-12-11")
        self.assertEqual((out["from"], out["to"], len(out["trend"])), ("2026-12-05", "2026-12-11", 7))  # 기본 최근 7일
        out = admin_members.list_members(self.db, self.admin, "2026-11-28", "2026-12-04", today="2026-12-11")
        self.assertEqual([t["day"] for t in out["trend"]][::6], ["2026-11-28", "2026-12-04"])
        for bad in (("2026-12-10", "2026-12-01"), ("2026/12/01", ""), ("2020-01-01", "2026-12-11")):  # 거꾸로·형식·너무 김
            with self.assertRaises(admin_members.MemberError):
                admin_members.list_members(self.db, self.admin, *bad, today="2026-12-11")

    def test_admin_cannot_be_deleted(self):
        with self.assertRaises(admin_members.MemberError):
            admin_members.delete(self.db, self.admin, self.admin["user_id"])

    def test_update_email(self):
        uid = self.member["user_id"]
        self.assertEqual(admin_members.update_email(self.db, self.admin, uid, {"email": " New@Bidmate.test "})["email"],
                         "new@bidmate.test")
        for bad in ("not-an-email", "owner@bidmate.test", ADMIN):  # 형식·중복·관리자 이메일
            with self.assertRaises(admin_members.MemberError):
                admin_members.update_email(self.db, self.admin, uid, {"email": bad})
        with self.assertRaises(admin_members.MemberError):  # 관리자 계정 이메일은 .env 로 관리
            admin_members.update_email(self.db, self.admin, self.admin["user_id"], {"email": "x@bidmate.test"})
        self.assertIsNone(admin_members.update_email(self.db, self.admin, "없는-id", {"email": "y@bidmate.test"}))

    def test_unlock(self):
        with self.db:
            self.db.execute("UPDATE app_user SET failed_logins=7, locked_at='2026-12-11T10:00:00' WHERE user_id=?",
                            (self.member["user_id"],))
        self.assertTrue(self.row("member@bidmate.test")["locked_at"])
        out = admin_members.unlock(self.db, self.admin, self.member["user_id"])
        self.assertEqual((out["failed_logins"], out["locked_at"]), (0, None))
        auth.login(self.db, {"email": "member@bidmate.test", "password": "password-2"})  # 다시 로그인 됨

    def test_visitors_from_nginx_log(self):
        def line(ip, when, vid_got="-", vid_set="-", ua="Mozilla/5.0", path="/assets/index-abc.js"):
            return (f'{ip} - - [{when} +0900] "GET {path} HTTP/1.1" 200 10 "-" "{ua}" '
                    f'"{vid_got}" "{vid_set}"')
        log = Path(self.tmp) / "access.log"
        log.write_text("\n".join([
            '9.9.9.9 - - [09/Dec/2026:09:00:00 +0900] "GET /assets/index-abc.js HTTP/1.1" 200 10 "-" "Mozilla/5.0"',  # 쿠키 적용 전 형식
            line("1.1.1.1", "10/Dec/2026:09:00:00", vid_set="bm_vid=A"),   # A 처음 (쿠키를 이번에 받음)
            line("1.1.1.1", "10/Dec/2026:09:10:00", "bm_vid=A"),           # 30분 안 → 같은 방문
            line("1.1.1.1", "10/Dec/2026:11:00:00", "bm_vid=A"),           # 30분 넘게 쉼 → 새 방문
            line("1.1.1.1", "10/Dec/2026:09:30:00", "bm_vid=B"),           # 같은 IP(와이파이)라도 다른 브라우저
            line("2.2.2.2", "10/Dec/2026:10:00:00", "bm_vid=C", ua="Googlebot/2.1"),  # 봇 제외
            line("3.3.3.3", "10/Dec/2026:10:00:00", "bm_vid=D", path="/api/notices"),  # 화면 아님
        ]), encoding="utf-8")
        with gzip.open(Path(self.tmp) / "access.log.2.gz", "wt", encoding="utf-8") as f:
            f.write(line("4.4.4.4", "11/Dec/2026:08:00:00", "bm_vid=A") + "\n")  # A 다음 날 다시 → 재방문
            f.write(line("4.4.4.4", "11/Dec/2026:08:05:00", vid_set="bm_vid=E") + "\n")
        got = admin_members.visitor_stats(str(Path(self.tmp) / "access.log*"))
        self.assertEqual(got, {"days": {"2026-12-10": {"visitors": 2, "visits": 3, "returning": 0},
                                        "2026-12-11": {"visitors": 2, "visits": 2, "returning": 1}},
                               "total": 3})  # A·B·E (봇·API 제외)
        self.assertIsNone(admin_members.visitor_stats(str(Path(self.tmp) / "none.log*")))
        with mock.patch.object(admin_members, "visitor_stats", return_value=got):
            out = admin_members.list_members(self.db, self.admin, "2026-12-09", "2026-12-11", today="2026-12-12")
        self.assertEqual([t["visitors"] for t in out["trend"]], [None, 2, 2])  # 쿠키 적용 전 날은 비움
        self.assertEqual((out["visitors_since"], out["summary"]["visitors"]), ("2026-12-10", 3))

if __name__ == "__main__":
    unittest.main()
