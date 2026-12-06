"""업체정보 API·점수 저장 테스트 — 수집 DB 사본(임시 폴더)에 가상 업체를 넣고 확인한다. 실제 DB는 건드리지 않는다.

    python -m unittest tests.test_companies -v
"""
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from backend import auth, companies_api, email_code, favorites, nts, schedule
from backend.db.init_db import DEFAULT_DB_PATH, init_db

VALID = {"company_name": "가상전기(주)", "business_registration_no": "123-45-67890",
         "representative_name": "홍길동", "opening_date": "2015-03-02",
         "head_office_address": "충청북도 충주시 가상로 1", "juso": {"siNm": "충청북도", "sggNm": "충주시"},
         "licenses": [], "qualifications": []}


@unittest.skipUnless(DEFAULT_DB_PATH.exists(), "수집 DB 없음")
class CompanyTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        path = Path(self.tmp) / "t.sqlite3"
        shutil.copy(DEFAULT_DB_PATH, path)
        init_db(path).close()  # 사본에 최신 스키마 적용 (대표자명·개업일자 칸 등)
        self.db = companies_api.connect(path)
        lic = self.db.execute("SELECT license_code FROM license_master WHERE license_name='전기공사업'").fetchone()[0]
        self.body = {**VALID,
                     "licenses": [{"license_code": lic, "license_registration_no": "충북-123",
                                   "license_registration_date": "2020-01-02"}]}
        self.user, _ = auth.signup(self.db, {"email": "owner@bidmate.test", "password": "password-1"})
        self.other, _ = auth.signup(self.db, {"email": "other@bidmate.test", "password": "password-2"})
        patcher = mock.patch("backend.nts.verify", return_value=True)  # 국세청 호출 없이
        self.verify = patcher.start()
        self.addCleanup(patcher.stop)

    def tearDown(self):
        self.db.close()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_create_and_get(self):
        c = companies_api.create_company(self.db, self.body, self.user)
        self.assertEqual(c["business_registration_no"], "1234567890")
        self.assertEqual(c["region"]["region_name"][:2], "충주")
        self.assertEqual(c["licenses"][0]["license_name"], "전기공사업")

    def test_address_must_come_from_search(self):
        no_juso = {k: v for k, v in self.body.items() if k != "juso"}
        with self.assertRaises(companies_api.InputError):  # 직접 입력(주소 검색 없음)은 거부
            companies_api.create_company(self.db, {**no_juso, "area_limit": "C"}, self.user)
        with self.assertRaises(companies_api.InputError):  # SRM 기준정보에 없는 시군구
            companies_api.create_company(self.db, {**self.body, "juso": {"siNm": "충청북도", "sggNm": "없는군"}},
                                         self.user)

    def test_invalid_business_no_rejected(self):
        with self.assertRaises(companies_api.InputError):
            companies_api.create_company(self.db, {**self.body, "business_registration_no": "12345"}, self.user)

    def test_update_replaces_licenses(self):
        c = companies_api.create_company(self.db, self.body, self.user)
        u = companies_api.update_company(self.db, c["company_id"], {"company_name": "새이름", "licenses": []},
                                       self.user)
        self.assertEqual(u["company_name"], "새이름")
        self.assertEqual(u["licenses"], [])

    def test_save_evaluation_draft(self):
        c = companies_api.create_company(self.db, self.body, self.user)
        r = companies_api.save_evaluation(self.db, c["company_id"], "E012608220", {"bid_price": 1}, self.user)
        self.assertEqual(r["status"], "IN_PROGRESS")
        d = companies_api.get_evaluation_draft(self.db, c["company_id"], "E012608220", self.user)
        self.assertEqual(d["calculation_status"], "IN_PROGRESS")
        self.assertEqual(d["inputs"], {"bid_price": 1})
        self.assertEqual(d["updated_by"], self.user["user_id"])

    def test_other_user_cannot_see_company(self):
        c = companies_api.create_company(self.db, self.body, self.user)
        self.assertIsNone(companies_api.get_company(self.db, c["company_id"], self.other))
        self.assertIsNone(companies_api.update_company(self.db, c["company_id"], {"company_name": "x"}, self.other))
        self.assertIsNone(companies_api.save_evaluation(self.db, c["company_id"], "E012608220", {}, self.other))
        self.assertEqual(companies_api.list_companies(self.db, self.other)["companies"], [])
        self.assertEqual(len(companies_api.list_companies(self.db, self.user)["companies"]), 1)

    def test_admin_sees_all(self):
        c = companies_api.create_company(self.db, self.body, self.user)
        admin = {**self.other, "is_admin": True}
        self.assertIsNotNone(companies_api.get_company(self.db, c["company_id"], admin))


    def test_join_requires_owner_approval(self):
        c = companies_api.create_company(self.db, self.body, self.user)  # 사업자번호 123-45-67890
        found = companies_api.lookup_by_brn(self.db, "1234567890")["companies"]
        self.assertEqual([x["company_id"] for x in found], [c["company_id"]])
        joiner, _ = auth.signup(self.db, {"email": "join@bidmate.test", "password": "password-3",
                                          "join_company_id": c["company_id"]})
        self.assertIsNone(companies_api.get_company(self.db, c["company_id"], joiner))  # 승인 전: 못 봄
        self.assertEqual(companies_api.list_companies(self.db, joiner)["join_requests"][0]["membership_status"], "PENDING")
        self.assertIsNone(companies_api.members(self.db, c["company_id"], self.other))  # 소유자 아님
        self.assertIsNone(companies_api.set_member_status(self.db, c["company_id"], joiner["user_id"], "ACTIVE", joiner))
        companies_api.set_member_status(self.db, c["company_id"], joiner["user_id"], "ACTIVE", self.user)
        self.assertIsNotNone(companies_api.get_company(self.db, c["company_id"], joiner))  # 승인 후: 봄
        with self.assertRaises(companies_api.InputError):  # 소유자 상태는 못 바꿈
            companies_api.set_member_status(self.db, c["company_id"], self.user["user_id"], "REJECTED", self.user)
        with self.assertRaises(ValueError):  # 없는 업체로 합류 요청
            auth.signup(self.db, {"email": "x@bidmate.test", "password": "password-4", "join_company_id": "nope"})

    def test_same_brn_is_one_company(self):
        c = companies_api.create_company(self.db, self.body, self.user)
        with self.assertRaises(companies_api.DuplicateCompany) as ctx:  # 409 → 합류 안내
            companies_api.create_company(self.db, {**self.body, "company_name": "다른이름"}, self.other)
        self.assertEqual((ctx.exception.company["company_id"], ctx.exception.company["business_registration_no"]),
                         (c["company_id"], "1234567890"))
        other = companies_api.create_company(self.db, {**self.body, "business_registration_no": "1112233333"},
                                             self.other)
        with self.assertRaises(companies_api.DuplicateCompany):  # 수정으로 남의 번호를 가져가도 같음
            companies_api.update_company(self.db, other["company_id"], {"business_registration_no": "1234567890"},
                                         self.other)

    def test_nts_check_on_identity(self):
        c = companies_api.create_company(self.db, self.body, self.user)
        self.assertIsNotNone(c["nts_verified_at"])
        self.assertEqual(self.verify.call_args.args, ("1234567890", "홍길동", "2015-03-02", "가상전기(주)"))
        with self.assertRaises(companies_api.InputError):  # 대표자명·개업일자 없음
            companies_api.create_company(self.db, {**self.body, "business_registration_no": "1112233333",
                                                   "representative_name": ""}, self.other)
        self.verify.reset_mock()
        companies_api.update_company(self.db, c["company_id"], {"licenses": []}, self.user)
        self.verify.assert_not_called()  # 번호·업체명 그대로면 확인 안 함
        self.verify.side_effect = nts.NtsError("국세청 사업자등록정보와 맞지 않습니다.")
        with self.assertRaises(companies_api.InputError):  # 업체명 바꾸면 다시 확인 → 실패 시 저장 안 됨
            companies_api.update_company(self.db, c["company_id"], {"company_name": "새이름"}, self.user)
        self.assertEqual(companies_api.get_company(self.db, c["company_id"])["company_name"], "가상전기(주)")

    def test_only_owner_edits(self):
        c = companies_api.create_company(self.db, self.body, self.user)
        companies_api.request_join(self.db, c["company_id"], self.other)
        companies_api.set_member_status(self.db, c["company_id"], self.other["user_id"], "ACTIVE", self.user)
        self.assertIsNotNone(companies_api.get_company(self.db, c["company_id"], self.other))  # 구성원은 보기만
        with self.assertRaises(PermissionError):
            companies_api.update_company(self.db, c["company_id"], {"licenses": []}, self.other)

    def test_join_after_signup(self):
        c = companies_api.create_company(self.db, self.body, self.user)
        self.assertIsNone(companies_api.request_join(self.db, "nope", self.other))
        r = companies_api.request_join(self.db, c["company_id"], self.other)
        self.assertEqual(r["join_requests"][0]["membership_status"], "PENDING")
        with self.assertRaises(companies_api.InputError):  # 두 번 요청
            companies_api.request_join(self.db, c["company_id"], self.other)
        with self.assertRaises(companies_api.InputError):  # 소유자 본인
            companies_api.request_join(self.db, c["company_id"], self.user)
        companies_api.set_member_status(self.db, c["company_id"], self.other["user_id"], "REJECTED", self.user)
        r = companies_api.request_join(self.db, c["company_id"], self.other)  # 거절 후 다시 요청
        self.assertEqual(r["join_requests"][0]["membership_status"], "PENDING")

    def test_transfer_owner(self):
        c = companies_api.create_company(self.db, self.body, self.user)
        cid, other_id = c["company_id"], self.other["user_id"]
        self.assertIsNone(companies_api.transfer_owner(self.db, cid, other_id, self.other))  # 소유자 아님
        with self.assertRaises(companies_api.InputError):  # 승인 안 된 사람에게는 못 넘김
            companies_api.transfer_owner(self.db, cid, other_id, self.user)
        companies_api.request_join(self.db, cid, self.other)
        companies_api.set_member_status(self.db, cid, other_id, "ACTIVE", self.user)
        self.assertEqual(companies_api.transfer_owner(self.db, cid, other_id, self.user)["owner_user_id"], other_id)
        roles = dict(self.db.execute("SELECT user_id, role FROM company_user WHERE company_id=?", (cid,)).fetchall())
        self.assertEqual((roles[other_id], roles[self.user["user_id"]]), ("OWNER", "MEMBER"))
        with self.assertRaises(PermissionError):  # 넘긴 뒤 원래 소유자는 수정 불가
            companies_api.update_company(self.db, cid, {"licenses": []}, self.user)
        outsider, _ = auth.signup(self.db, {"email": "claim@bidmate.test", "password": "password-5"})
        admin = {**self.user, "user_id": "admin", "is_admin": True}
        companies_api.transfer_owner(self.db, cid, outsider["user_id"], admin)  # 관리자: 선점 신고 처리
        self.assertEqual(self.db.execute("SELECT user_id FROM company_user WHERE company_id=? AND role='OWNER'",
                                         (cid,)).fetchall()[0][0], outsider["user_id"])

    def test_leave_company(self):
        c = companies_api.create_company(self.db, self.body, self.user)
        cid, other_id = c["company_id"], self.other["user_id"]
        self.assertIsNone(companies_api.leave_company(self.db, cid, self.other))  # 소속 아님 → 404
        companies_api.request_join(self.db, cid, self.other)
        self.assertEqual(companies_api.leave_company(self.db, cid, self.other)["join_requests"], [])  # 요청 취소
        companies_api.request_join(self.db, cid, self.other)
        companies_api.set_member_status(self.db, cid, other_id, "ACTIVE", self.user)
        with self.assertRaises(companies_api.InputError):  # 소유자는 나가기 불가
            companies_api.leave_company(self.db, cid, self.user)
        self.assertIsNone(companies_api.delete_company(self.db, cid, self.other))  # 구성원은 삭제 불가
        with self.assertRaises(companies_api.InputError):  # 구성원이 있으면 삭제 불가
            companies_api.delete_company(self.db, cid, self.user)
        self.assertEqual(companies_api.leave_company(self.db, cid, self.other)["companies"], [])  # 구성원 나가기
        companies_api.save_evaluation(self.db, cid, "E012608220", {"bid_price": 1}, self.user)
        self.assertEqual(companies_api.delete_company(self.db, cid, self.user)["companies"], [])  # 혼자면 삭제
        for table in ("company", "company_user", "company_license", "company_evaluation_draft"):
            self.assertEqual(self.db.execute(f"SELECT count(*) FROM {table} WHERE company_id=?", (cid,)).fetchone()[0],
                             0, table)

    def test_region_match(self):
        name = lambda r: self.db.execute("SELECT region_name FROM srm_region_district_master WHERE area_limit=? "
                                         "AND region_code=?", r).fetchone()[0]
        self.assertEqual(name(companies_api.match_region(self.db, "충청북도", "충주시")), "충주시")
        self.assertEqual(name(companies_api.match_region(self.db, "광주광역시", "광산구")), "광산구")  # 전남광주
        self.assertEqual(companies_api.match_region(self.db, "광주광역시", "광산구")[0], "I")
        self.assertEqual(name(companies_api.match_region(self.db, "전북특별자치도", "전주시 덕진구")), "전주시 덕진구")
        self.assertEqual(name(companies_api.match_region(self.db, "세종특별자치시", "")), "세종시")
        self.assertEqual(name(companies_api.match_region(self.db, "경기도", "화성시 동탄구")), "화성시")  # SRM 에 구 없음
        self.assertEqual(name(companies_api.match_region(self.db, "인천광역시", "미추홀구")), "남구")  # SRM 옛 이름
        self.assertIsNone(companies_api.match_region(self.db, "없는도", "충주시"))

    def test_address_validation_status(self):
        c = companies_api.create_company(self.db, {**self.body, "area_limit": "B"}, self.user)  # 지역 직접값은 무시
        self.assertEqual((c["area_limit"], c["region"]["region_name"], c["address_validation_status"]),
                         ("C", "충주시", "MATCH"))
        with self.assertRaises(companies_api.InputError):  # 주소만 바꾸고 주소 검색 결과가 없으면 거부
            companies_api.update_company(self.db, c["company_id"], {"head_office_address": "다른 주소"}, self.user)
        u = companies_api.update_company(self.db, c["company_id"], {
            "head_office_address": "세종특별자치시 도움6로 42", "juso": {"siNm": "세종특별자치시", "sggNm": ""}}, self.user)
        self.assertEqual((u["area_limit"], u["region"]["region_name"]), ("L", "세종시"))
        self.assertEqual(companies_api.update_company(self.db, c["company_id"], {"company_name": "새이름"},
                                                      self.user)["area_limit"], "L")  # 이름만 바꾸면 주소 그대로

@unittest.skipUnless(DEFAULT_DB_PATH.exists(), "수집 DB 없음")
class AuthTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        path = Path(self.tmp) / "t.sqlite3"
        shutil.copy(DEFAULT_DB_PATH, path)
        init_db(path).close()
        self.db = companies_api.connect(path)

    def tearDown(self):
        self.db.close()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_login_and_token(self):
        auth.signup(self.db, {"email": "A@bidmate.test", "password": "password-1"})
        user, token = auth.login(self.db, {"email": "a@bidmate.test", "password": "password-1"})
        self.assertEqual(auth.user_from_token(self.db, token)["user_id"], user["user_id"])
        self.assertIsNone(auth.user_from_token(self.db, token[:-1] + ("0" if token[-1] != "0" else "1")))

    def test_wrong_password(self):
        auth.signup(self.db, {"email": "a@bidmate.test", "password": "password-1"})
        with self.assertRaises(auth.AuthError):
            auth.login(self.db, {"email": "a@bidmate.test", "password": "wrong-pass"})

    def test_lock_after_seven_failures(self):
        auth.signup(self.db, {"email": "a@bidmate.test", "password": "password-1"})
        bad, good = {"email": "a@bidmate.test", "password": "wrong-pass"}, {"email": "a@bidmate.test", "password": "password-1"}
        for _ in range(3):
            with self.assertRaises(auth.AuthError):
                auth.login(self.db, bad)
        auth.login(self.db, good)  # 맞게 로그인하면 횟수 0
        for i in range(7):
            with self.assertRaises(auth.AuthError) as ctx:
                auth.login(self.db, bad)
        self.assertEqual(str(ctx.exception), auth.LOCKED_MESSAGE)
        with self.assertRaises(auth.AuthError):  # 잠기면 맞는 비밀번호도 막힘
            auth.login(self.db, good)
        with mock.patch("backend.email_code.check"):  # 비밀번호 찾기로 새 비밀번호 → 풀림
            email_code.reset_password(self.db, {"email": "a@bidmate.test", "code": "x", "password": "password-9"})
        auth.login(self.db, {"email": "a@bidmate.test", "password": "password-9"})

    def test_password_not_stored_plain(self):
        auth.signup(self.db, {"email": "a@bidmate.test", "password": "password-1"})
        stored = self.db.execute("SELECT password_hash FROM app_user").fetchone()[0]
        self.assertNotIn("password-1", stored)
        self.assertTrue(stored.startswith("scrypt$"))

    def test_duplicate_and_short_password(self):
        auth.signup(self.db, {"email": "a@bidmate.test", "password": "password-1"})
        with self.assertRaises(ValueError):
            auth.signup(self.db, {"email": "a@bidmate.test", "password": "password-1"})
        with self.assertRaises(ValueError):
            auth.signup(self.db, {"email": "b@bidmate.test", "password": "short"})


    def test_favorites_per_user_and_calendar(self):
        a, _ = auth.signup(self.db, {"email": "a@bidmate.test", "password": "password-1"})
        b, _ = auth.signup(self.db, {"email": "b@bidmate.test", "password": "password-2"})
        no = self.db.execute("SELECT notice_no FROM notice_schedule_event WHERE event_at IS NOT NULL LIMIT 1").fetchone()[0]
        self.assertEqual(favorites.add(self.db, a, no)["count"], 1)
        self.assertEqual(favorites.add(self.db, a, no)["count"], 1)  # 두 번 눌러도 1건
        self.assertIsNone(favorites.add(self.db, a, "없는공고"))
        self.assertEqual(favorites.list_favorites(self.db, b)["count"], 0)
        events = schedule.list_events(self.db, user_id=a["user_id"])["events"]
        self.assertTrue(events and all(e["notice_no"] == no for e in events))
        self.assertEqual(schedule.list_events(self.db, user_id=b["user_id"])["events"], [])
        self.assertEqual(favorites.remove(self.db, a, no)["count"], 0)


if __name__ == "__main__":
    unittest.main()


class NtsTest(unittest.TestCase):
    """국세청 진위확인 응답 해석 (네트워크 호출 없이)"""

    def call(self, data, key="key"):
        resp = mock.MagicMock()
        resp.__enter__.return_value = resp
        resp.read.return_value = __import__("json").dumps({"data": [data]}).encode()
        with mock.patch("backend.auth._env", return_value=key), \
                mock.patch("urllib.request.urlopen", return_value=resp) as urlopen:
            return nts.verify("1234567890", "홍길동", "2015-03-02", "가상전기(주)"), urlopen

    def test_results(self):
        ok, urlopen = self.call({"valid": "01", "status": {"b_stt_cd": "01", "b_stt": "계속사업자"}})
        self.assertTrue(ok)
        sent = __import__("json").loads(urlopen.call_args.args[0].data)["businesses"][0]
        self.assertEqual((sent["start_dt"], sent["p_nm"]), ("20150302", "홍길동"))
        with self.assertRaises(nts.NtsError):
            self.call({"valid": "02", "valid_msg": "확인할 수 없습니다."})
        with self.assertRaisesRegex(nts.NtsError, "폐업자"):
            self.call({"valid": "01", "status": {"b_stt_cd": "03", "b_stt": "폐업자"}})
        self.assertFalse(self.call({}, key=None)[0])  # 키 없으면 건너뜀
