"""공고 목록·상세에 공고일과 처음 수집한 시각이 나온다 (새 공고 구분용).

    python -m unittest tests.test_notice_list -v
"""
import sqlite3
import unittest

from backend import notices_api
from backend.db.init_db import init_db


class NoticeListTest(unittest.TestCase):
    def setUp(self):
        self.db = init_db(":memory:")
        self.db.row_factory = sqlite3.Row  # 서버 연결과 같게
        self.addCleanup(self.db.close)
        self.db.execute("""INSERT INTO bid_notice (notice_no, title, company_id_src, purchase_type, bid_type,
            notice_date, progress_state, api_raw, first_seen_at, updated_at)
            VALUES ('E1', '공고', 'COM01', 'ConstructionService', 'QualifiedEval', '20261207', 'AttendProgress',
                    '{}', '2026-12-07T19:33:12+09:00', '')""")

    def test_list_has_notice_date_and_first_seen(self):
        row = notices_api.list_notices(self.db)["notices"][0]
        self.assertEqual((row["notice_date"], row["first_seen_at"]), ("20261207", "2026-12-07T19:33:12+09:00"))

    def test_detail_has_notice_date(self):
        self.assertEqual(notices_api.get_notice(self.db, "E1")["notice_date"], "20261207")


if __name__ == "__main__":
    unittest.main()
