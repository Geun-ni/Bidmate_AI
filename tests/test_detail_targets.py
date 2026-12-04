"""상세 수집 대상: 오늘 공고된 건은 다음 날, 나머지는 신청 마감이 가까운 순.

    python -m unittest tests.test_detail_targets -v
"""
import json
import unittest
from argparse import Namespace
from datetime import datetime, timedelta

from backend.collector.collect import detail_targets
from backend.db.init_db import init_db


class DetailTargetsTest(unittest.TestCase):
    def setUp(self):
        self.db = init_db(":memory:")
        self.addCleanup(self.db.close)
        day = lambda n: (datetime.now() + timedelta(days=n))
        rows = [("E1", day(0).strftime("%Y%m%d"), day(5)),     # 오늘 공고 → 내일
                ("E2", day(-1).strftime("%Y%m%d"), day(7)),    # 어제 공고, 마감 늦음
                ("E3", day(-3).strftime("%Y-%m-%d"), day(2)),  # 하이픈 형식, 마감 빠름
                ("E4", None, day(3))]                           # 공고일 모름 → 받음
        for no, notice_date, close in rows:
            raw = {"noticeDate": notice_date}
            self.db.execute("""INSERT INTO bid_notice (notice_no, title, company_id_src, purchase_type, bid_type,
                notice_date, attend_req_close_at, progress_state, api_raw, first_seen_at, updated_at)
                VALUES (?, ?, 'COM01', 'ConstructionService', 'QualifiedEval', ?, ?, 'AttendProgress', ?, '', '')""",
                            (no, no, notice_date, close.strftime("%Y-%m-%d %H:%M:%S"), json.dumps(raw)))

    def args(self, **kw):
        return Namespace(**{"notice": None, "refresh": False, "include_closed": False, **kw})

    def test_today_held_and_deadline_order(self):
        self.assertEqual([r["no"] for r in detail_targets(self.db, self.args())], ["E3", "E4", "E2"])

    def test_explicit_notice_not_held(self):
        self.assertEqual([r["no"] for r in detail_targets(self.db, self.args(notice=["E1"]))], ["E1"])
