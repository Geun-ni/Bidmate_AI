"""업체정보 API·점수 저장 테스트 — 수집 DB 사본(임시 폴더)에 가상 업체를 넣고 확인한다. 실제 DB는 건드리지 않는다.

    python -m unittest tests.test_companies -v
"""
import json
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from backend import admin_review, notices_api, auth, companies_api, email_code, favorites, nts, schedule, scoring
from backend.db.init_db import DEFAULT_DB_PATH, init_db

VALID = {"company_name": "가상전기(주)", "business_registration_no": "123-45-67890",
         "representative_name": "홍길동", "opening_date": "2015-03-02",
         "head_office_address": "충청북도 충주시 가상로 1", "juso": {"siNm": "충청북도", "sggNm": "충주시"},
         "licenses": [], "qualifications": []}


@unittest.skipUnless(DEFAULT_DB_PATH.exists(), "수집 DB 없음")
class CompanyTest(unittest.TestCase):
    def setUp(self):
        # 여기서는 업체·점수 저장 흐름만 본다. 버전 없는 요청 거부는 tests/test_source_race.py
        versions = mock.patch.object(admin_review, "REQUIRE_VERSIONS", False)
        versions.start()
        self.addCleanup(versions.stop)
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
        patcher = mock.patch("backend.nts.check", return_value=True)  # 국세청 호출 없이
        self.check = patcher.start()
        self.addCleanup(patcher.stop)

    def tearDown(self):
        self.db.close()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_saved_scores_hidden_when_notice_enters_review(self):
        c = companies_api.create_company(self.db, self.body, self.user)
        cid, no = c["company_id"], "E012608220"
        companies_api.save_evaluation(self.db, cid, no, {"bid_price": 1}, self.user)
        self.db.execute("UPDATE company_evaluation_draft SET item_scores='[{\"score\":95}]', total_score=95 "
                        "WHERE company_id=? AND notice_no=?", (cid, no))
        self.db.execute("DELETE FROM admin_review WHERE notice_no=? AND kind='rules'", (no,))
        self.db.execute("UPDATE bid_document_content SET rule_extracted=0 WHERE attachment_id IN "
                        "(SELECT id FROM bid_attachment WHERE notice_no=? AND doc_kind='CRITERIA')", (no,))
        self.db.execute("INSERT INTO llm_draft_run (notice_no,kind,state,queued_at,state_updated_at) "
                        "VALUES (?,'rules','QUEUED','now','now')", (no,))
        draft = companies_api.get_evaluation_draft(self.db, cid, no, self.user)
        self.assertEqual(draft["inputs"], {"bid_price": 1})
        self.assertEqual(draft["item_scores"], [])
        self.assertIsNone(draft["total_score"])
        self.assertEqual(draft["calculation_status"], "ON_HOLD")
        self.assertIsNone(draft["rules_version"])

    def test_saved_scores_follow_current_rules(self):
        """저장 점수는 저장 당시 산식 기준 → 항목 구성이 같으면 입력값으로 지금 산식에 맞춰 다시 계산"""
        c = companies_api.create_company(self.db, self.body, self.user)
        cid, no = c["company_id"], "E012608220"
        inputs = {"bid_price": 1}
        companies_api.save_evaluation(self.db, cid, no, inputs, self.user)
        expected = scoring.calculate(self.db, no, inputs, company_id=cid)
        stale = [{**i, "score": 95} for i in expected["items"]]
        self.db.execute("UPDATE company_evaluation_draft SET item_scores=?, total_score=95, "
                        "calculation_status='CALCULATED' WHERE company_id=? AND notice_no=?",
                        (json.dumps(stale), cid, no))
        draft = companies_api.get_evaluation_draft(self.db, cid, no, self.user)
        self.assertEqual(draft["inputs"], inputs)
        self.assertEqual(draft["item_scores"], expected["items"])
        self.assertEqual(draft["total_score"], expected["total"])
        self.assertFalse(draft["rules_changed"])
        self.assertEqual(draft["rules_version"], expected["rules_version"])

    def test_saved_inputs_are_not_reused_when_rules_changed(self):
        """입력은 항목 순번·선택지 순서로 저장 → 산식이 바뀌었거나(정정·재반영·선택지 순서 등) 버전 기록 전 입력이면
        빈 입력과 '산식 바뀜'을 준다. 저장한 입력은 DB 에 그대로"""
        c = companies_api.create_company(self.db, self.body, self.user)
        cid, no = c["company_id"], "E012608220"
        inputs = {"bid_price": 1}
        companies_api.save_evaluation(self.db, cid, no, inputs, self.user)
        for saved_version in ("다른 산식", None):
            with self.subTest(saved_version=saved_version):
                self.db.execute("UPDATE company_evaluation_draft SET rules_version=? WHERE company_id=?",
                                (saved_version, cid))
                draft = companies_api.get_evaluation_draft(self.db, cid, no, self.user)
                self.assertEqual(draft["inputs"], {})
                self.assertEqual(draft["previous_inputs"], inputs)
                self.assertEqual(draft["item_scores"], [])
                self.assertIsNone(draft["total_score"])
                self.assertEqual(draft["calculation_status"], "ON_HOLD")
                self.assertTrue(draft["rules_changed"])
                self.assertIsNone(draft["rules_version"])
        self.assertEqual(self.db.execute("SELECT inputs FROM company_evaluation_draft WHERE company_id=?",
                                         (cid,)).fetchone()[0], json.dumps(inputs))

    def test_saved_inputs_are_not_reused_when_item_order_changed(self):
        """항목 순서만 바뀐 경우: 저장 당시 산식 버전과 달라져 빈 입력 (예전처럼 다른 항목에 들어가지 않게)"""
        c = companies_api.create_company(self.db, self.body, self.user)
        cid, no = c["company_id"], "E012608220"
        inputs = {"bid_price": 1}
        saved = companies_api.save_evaluation(self.db, cid, no, inputs, self.user)
        old_draft = companies_api.get_evaluation_draft(self.db, cid, no, self.user)
        self.assertFalse(old_draft["rules_changed"])
        first, second = self.db.execute("SELECT id, position FROM evaluation_rule WHERE notice_no=? AND parent_id IS NULL "
                                        "ORDER BY position LIMIT 2", (no,)).fetchall()
        self.db.execute("UPDATE evaluation_rule SET position=-1 WHERE id=?", (first[0],))
        self.db.execute("UPDATE evaluation_rule SET position=? WHERE id=?", (first[1], second[0]))
        self.db.execute("UPDATE evaluation_rule SET position=? WHERE id=?", (second[1], first[0]))
        draft = companies_api.get_evaluation_draft(self.db, cid, no, self.user)
        self.assertTrue(draft["rules_changed"])
        self.assertEqual(draft["inputs"], {})
        self.assertEqual(draft["previous_inputs"], inputs)
        self.assertIsNone(draft["rules_version"])
        # 변경 전에 시작한 조회 응답이 나중에 화면에 도착해도 기존 버전을 비교할 수 있다.
        self.assertEqual(old_draft["inputs"], inputs)
        self.assertEqual(old_draft["rules_version"], saved["rules_version"])
        self.assertNotEqual(old_draft["rules_version"], notices_api.get_evaluation(self.db, no)["rules_version"])

    def test_saved_inputs_not_used_when_input_type_changed(self):
        """등급 칸과 숫자 칸 위치가 바뀌면: 저장 입력('AA0')을 숫자 칸에 넣어 계산하다 실패(400)하지 않고 빈 입력"""
        c = companies_api.create_company(self.db, self.body, self.user)
        cid, no = c["company_id"], "E012608220"
        pos = lambda key: self.db.execute("SELECT id FROM evaluation_rule WHERE notice_no=? AND position=?",
                                          (no, key)).fetchone()[0]
        grade, number = pos(11), pos(13)  # 11 = 신용평가등급 표, 13 = 실적 산식(숫자 입력)
        saved = {"11": "AA0"}
        companies_api.save_evaluation(self.db, cid, no, saved, self.user)
        self.db.execute("UPDATE evaluation_rule SET position=-1 WHERE id=?", (grade,))
        self.db.execute("UPDATE evaluation_rule SET position=11 WHERE id=?", (number,))
        self.db.execute("UPDATE evaluation_rule SET position=13 WHERE id=?", (grade,))
        with self.assertRaises(ValueError):  # 계산부터 하면 'AA0' 를 숫자로 바꾸다 실패하던 입력 (리뷰 재현: HTTP 400)
            scoring.calculate(self.db, no, saved, company_id=cid)
        draft = companies_api.get_evaluation_draft(self.db, cid, no, self.user)
        self.assertTrue(draft["rules_changed"])
        self.assertEqual(draft["inputs"], {})
        self.assertEqual(draft["previous_inputs"], saved)

    def test_save_rejects_inputs_made_for_other_rules(self):
        """화면이 그린 산식 버전(배점 응답의 rules_version)을 보내면, 그사이 산식이 바뀐 경우 저장을 거부"""
        c = companies_api.create_company(self.db, self.body, self.user)
        cid, no = c["company_id"], "E012608220"
        shown = notices_api.get_evaluation(self.db, no)["rules_version"]
        self.assertTrue(shown)
        companies_api.save_evaluation(self.db, cid, no, {"bid_price": 1}, self.user, rules_version=shown)
        self.db.execute("UPDATE evaluation_rule SET max_score=max_score+1 WHERE notice_no=? AND position=11", (no,))
        with self.assertRaises(scoring.RulesChanged):
            companies_api.save_evaluation(self.db, cid, no, {"bid_price": 2}, self.user, rules_version=shown)
        saved = self.db.execute("SELECT inputs FROM company_evaluation_draft WHERE company_id=?", (cid,)).fetchone()[0]
        self.assertEqual(json.loads(saved), {"bid_price": 1})

    def test_live_calculation_checks_screen_rules_version(self):
        """실시간 계산도 화면이 그린 산식 버전을 확인한다 (열어 둔 사이 선택지 순서가 바뀌면 2점이 1점으로 보이던 문제)"""
        no = "E012608220"
        shown = notices_api.get_evaluation(self.db, no)["rules_version"]
        self.assertEqual(scoring.calculate(self.db, no, {}, rules_version=shown)["rules_version"], shown)
        self.db.execute("UPDATE evaluation_rule SET max_score=max_score+1 WHERE notice_no=? AND position=11", (no,))
        with self.assertRaises(scoring.RulesChanged):
            scoring.calculate(self.db, no, {"11": "AA0"}, rules_version=shown)

    def test_save_uses_the_rules_it_verified(self):
        """버전 확인 직후 산식이 바뀌어도, 옛 입력이 새 산식 버전으로 저장되지 않는다 (확인한 산식으로 계산·기록)"""
        c = companies_api.create_company(self.db, self.body, self.user)
        cid, no = c["company_id"], "E012608220"
        shown = notices_api.get_evaluation(self.db, no)["rules_version"]
        real = scoring.current_rules

        def then_rules_replaced(*args, **kwargs):
            ev = real(*args, **kwargs)  # 이 산식으로 확인·계산하는 사이 관리자가 산식을 바꾼다
            self.db.execute("UPDATE evaluation_rule SET max_score=max_score+1 WHERE notice_no=? AND position=11", (no,))
            return ev

        with mock.patch.object(scoring, "current_rules", side_effect=then_rules_replaced):
            result = companies_api.save_evaluation(self.db, cid, no, {"bid_price": 1}, self.user, rules_version=shown)
        self.assertEqual(result["rules_version"], shown)  # 확인한 그 산식으로 계산
        saved = self.db.execute("SELECT rules_version FROM company_evaluation_draft WHERE company_id=?",
                                (cid,)).fetchone()[0]
        self.assertEqual(saved, shown)  # 새 산식 버전으로 기록되지 않음
        draft = companies_api.get_evaluation_draft(self.db, cid, no, self.user)
        self.assertTrue(draft["rules_changed"])  # 다음 조회에서 다시 입력
        self.assertEqual(draft["inputs"], {})

    def test_rules_version_follows_choice_order(self):
        """선택지 순서만 바뀌어도 산식 버전이 달라진다"""
        node = {"key": "3", "category": "MANAGEMENT", "name": "신용등급", "rule_type": "TABLE", "max_score": 2,
                "parameters": {"rows": [{"label": "A", "score": 2}, {"label": "B", "score": 1}]}, "children": []}
        swapped = {**node, "parameters": {"rows": node["parameters"]["rows"][::-1]}}
        self.assertNotEqual(notices_api.rules_version([node]), notices_api.rules_version([swapped]))
        self.assertEqual(notices_api.rules_version([node]), notices_api.rules_version([{**node, "id": 99}]))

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
        self.assertEqual(companies_api.list_companies(self.db, admin)["companies"], [])  # 목록에는 소속 업체만

    def test_admin_company_list(self):
        c = companies_api.create_company(self.db, self.body, self.user)
        admin = {**self.other, "is_admin": True}
        with self.assertRaises(PermissionError):
            companies_api.admin_companies(self.db, self.user)
        got = companies_api.admin_companies(self.db, admin, limit=200)
        row = next(r for r in got["companies"] if r["company_id"] == c["company_id"])
        self.assertEqual((row["owner_email"], row["member_count"], row["pending_count"]), (self.user["email"], 1, 0))
        self.assertTrue(row["area_limit_name"] and row["region_name"])
        found = companies_api.admin_companies(self.db, admin, q="123-45-67890")  # 사업자번호 검색 (하이픈 무시)
        self.assertEqual([r["company_id"] for r in found["companies"]], [c["company_id"]])
        self.assertEqual(found["total"], 1)
        with self.assertRaises(ValueError):
            companies_api.admin_companies(self.db, admin, limit=500)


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

    def test_only_brn_required(self):
        """대표자명·개업일자는 안 넣어도 되고, 업체명만 바꾸면 중복·국세청 확인도 안 함"""
        c = companies_api.create_company(self.db, {**self.body, "representative_name": "", "opening_date": ""},
                                         self.user)
        self.assertIsNone(c["representative_name"])
        with self.assertRaises(companies_api.InputError):  # 사업자번호는 필수
            companies_api.create_company(self.db, {**self.body, "business_registration_no": ""}, self.other)
        u = companies_api.update_company(self.db, c["company_id"], {"company_name": "새이름"}, self.user)
        self.assertEqual(u["company_name"], "새이름")

    def test_nts_status_on_new_number(self):
        c = companies_api.create_company(self.db, self.body, self.user)
        self.assertEqual(self.check.call_args.args, ("1234567890",))  # 번호만 보냄
        self.check.reset_mock()
        companies_api.update_company(self.db, c["company_id"], {"company_name": "새이름"}, self.user)
        self.check.assert_not_called()                                   # 번호 그대로면 확인 안 함
        self.check.side_effect = nts.NtsError("국세청에 등록되지 않은 사업자등록번호입니다. 번호를 확인하세요.")
        with self.assertRaisesRegex(companies_api.InputError, "등록되지 않은"):
            companies_api.update_company(self.db, c["company_id"], {"business_registration_no": "1112233333"},
                                         self.user)
        self.assertEqual(companies_api.get_company(self.db, c["company_id"])["business_registration_no"], "1234567890")
        with self.assertRaises(companies_api.DuplicateCompany):         # 중복이면 국세청보다 먼저 합류 안내
            companies_api.create_company(self.db, self.body, self.other)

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
        self.assertEqual(name(companies_api.match_region(self.db, "전남광주통합특별시", "나주시")), "나주시")  # 2026 통합 시도명
        self.assertEqual(name(companies_api.match_region(self.db, "전남광주통합특별시", "광산구")), "광산구")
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


class NtsTest(unittest.TestCase):
    """국세청 상태조회 응답 해석 (네트워크 호출 없이)"""

    def call(self, data, key="key"):
        resp = mock.MagicMock()
        resp.__enter__.return_value = resp
        resp.read.return_value = __import__("json").dumps({"data": [data]}).encode()
        with mock.patch("backend.auth._env", return_value=key), \
                mock.patch("urllib.request.urlopen", return_value=resp) as urlopen:
            return nts.check("1234567890"), urlopen

    def test_results(self):
        ok, urlopen = self.call({"b_no": "1234567890", "b_stt": "계속사업자", "b_stt_cd": "01"})
        self.assertTrue(ok)
        self.assertEqual(__import__("json").loads(urlopen.call_args.args[0].data), {"b_no": ["1234567890"]})
        with self.assertRaisesRegex(nts.NtsError, "등록되지 않은"):
            self.call({"b_no": "1234567890", "b_stt": "", "b_stt_cd": "",
                       "tax_type": "국세청에 등록되지 않은 사업자등록번호입니다."})
        with self.assertRaisesRegex(nts.NtsError, "폐업자"):
            self.call({"b_no": "1234567890", "b_stt": "폐업자", "b_stt_cd": "03"})
        self.assertFalse(self.call({}, key=None)[0])                     # 키 없으면 건너뜀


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
