"""공고 목록·상세에 공고일과 처음 수집한 시각이 나온다 (새 공고 구분용).

    python -m unittest tests.test_notice_list -v
"""
import sqlite3
import unittest
from unittest import mock

from backend import notices_api
from backend.db.init_db import init_db


class NoticeListTest(unittest.TestCase):
    def setUp(self):
        self.db = init_db(":memory:")
        self.db.row_factory = sqlite3.Row  # 서버 연결과 같게
        self.addCleanup(self.db.close)
        self.db.execute("""INSERT INTO bid_notice (notice_no, title, company_id_src, purchase_type, item_type, bid_type,
            notice_date, progress_state, api_raw, first_seen_at, updated_at)
            VALUES ('E1', '공고', 'COM01', 'ConstructionService', 'Service', 'QualifiedEval', '20261207', 'AttendProgress',
                    '{}', '2026-12-07T19:33:12+09:00', '')""")

    def test_list_has_notice_date_and_first_seen(self):
        row = notices_api.list_notices(self.db)["notices"][0]
        self.assertEqual((row["notice_date"], row["first_seen_at"]), ("20261207", "2026-12-07T19:33:12+09:00"))

    def test_list_has_item_type(self):  # 인스타 수집 완료 게시물의 공사·용역 건수
        self.assertEqual(notices_api.list_notices(self.db)["notices"][0]["item_type"], "Service")

    def test_detail_has_notice_date(self):
        self.assertEqual(notices_api.get_notice(self.db, "E1")["notice_date"], "20261207")

    def add(self, no, close_at):
        self.db.execute("""INSERT INTO bid_notice (notice_no, title, company_id_src, purchase_type, item_type, bid_type,
            notice_date, progress_state, api_raw, first_seen_at, updated_at, attend_req_close_at)
            VALUES (?, '공고', 'COM01', 'ConstructionService', 'Service', 'QualifiedEval', '20261207', 'AttendProgress',
                    '{}', '', '', ?)""", (no, close_at))

    def test_detail_option_same_as_detail_api(self):
        self.add("E2", "2999-01-01 18:00:00")
        rows = notices_api.list_notices(self.db, detail=True)["notices"]
        self.assertEqual([r["detail"] for r in rows], [notices_api.get_notice(self.db, r["notice_no"]) for r in rows])
        self.assertNotIn("detail", notices_api.list_notices(self.db)["notices"][0])  # 옵션 없으면 그대로

    def test_detail_error_only_that_notice(self):
        self.add("E2", "2999-01-01 18:00:00")
        real = notices_api.get_notice
        def broken(db, no):
            if no == "E1":
                raise ValueError("깨진 공고")
            return real(db, no)
        with mock.patch.object(notices_api, "get_notice", broken), mock.patch("traceback.print_exc"):
            rows = {r["notice_no"]: r["detail"] for r in notices_api.list_notices(self.db, detail=True)["notices"]}
        self.assertIsNone(rows["E1"])
        self.assertEqual(rows["E2"]["notice_no"], "E2")

    def test_closed_detail_only_when_collected(self):
        self.add("C1", "2000-01-01 18:00:00")  # 마감, 상세 미수집
        rows = {r["notice_no"]: r for r in notices_api.list_notices(self.db, include_closed=True, detail=True)["notices"]}
        self.assertEqual(rows["C1"]["detail_status"], "미수집")
        self.assertIsNone(rows["C1"]["detail"])
        self.assertIsNotNone(rows["E1"]["detail"])  # 진행 중은 상태와 상관없이 붙인다


if __name__ == "__main__":
    unittest.main()
