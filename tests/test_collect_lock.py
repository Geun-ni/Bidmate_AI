"""수집기가 SRM 요청을 기다리는 동안 DB 쓰기 잠금을 잡고 있지 않는지 (사이트 저장이 database is locked 로 막혔던 일, 2026-12-09).

    python -m unittest tests.test_collect_lock -v
"""
import json
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from backend.collector import collect
from backend.db.init_db import init_db


class FakeSrm:
    """SRM 요청이 올 때마다 다른 연결(사이트)이 바로 쓸 수 있는지 확인한다."""

    def __init__(self, path):
        self.path, self.calls = path, []

    def check(self, name):
        other = sqlite3.connect(self.path, timeout=0)
        try:
            other.execute("BEGIN IMMEDIATE")  # 쓰기 잠금을 누가 잡고 있으면 바로 database is locked
            other.rollback()
        finally:
            other.close()
        self.calls.append(name)

    def download_link(self, link):
        self.check("download_link")
        return b"not a document"

    def find_bid(self, notice_no):
        self.check("find_bid")
        return {"id": "B1"}

    def basic_info(self, bid_id):
        self.check("basic_info")
        return {"attachFileGroupId": "G1"}

    def restriction(self, bid_id, cat):
        self.check(f"restriction:{cat}")
        return []

    def attachments(self, group_id):
        self.check("attachments")
        return [{"id": "A1", "name": "적격심사기준.hwp"}]

    def download(self, att_id):
        self.check("download")
        return b"not a document"


class CollectLockTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = str(Path(tmp.name) / "t.sqlite3")
        self.db = init_db(self.path)
        self.addCleanup(self.db.close)
        self.db.execute("""INSERT INTO bid_notice (notice_no, title, company_id_src, purchase_type, bid_type,
            notice_date, attend_req_close_at, progress_state, api_raw, first_seen_at, updated_at)
            VALUES ('E1', 'E1', 'COM01', 'ConstructionService', 'QualifiedEval', '20261201', '2099-01-01 18:00:00',
                    'AttendProgress', ?, '', '')""", (json.dumps({}),))
        self.db.commit()
        patcher = mock.patch.object(collect, "ROOT", Path(tmp.name))  # 받은 파일은 임시 폴더에
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_lock_released_during_srm_requests(self):
        srm = FakeSrm(self.path)
        row = {"no": "E1", "noticeDate": "20261201", "filename1": "입찰공고문.hwp", "filenlink1": "http://x"}
        collect.process_notice(self.db, srm, row)
        # 모든 SRM 요청 시점에 다른 연결이 쓸 수 있었다 (잠금이면 check 에서 OperationalError)
        self.assertIn("download_link", srm.calls)
        self.assertIn("download", srm.calls)
        self.assertEqual(len([c for c in srm.calls if c.startswith("restriction:")]), len(collect.CATEGORIES))
        status = self.db.execute("SELECT fetch_status FROM bid_restriction_snapshot WHERE notice_no='E1'").fetchone()
        self.assertEqual(status[0], "SUCCESS")
        self.assertEqual(self.db.execute("SELECT count(*) FROM bid_restriction_category WHERE notice_no='E1'")
                         .fetchone()[0], len(collect.CATEGORIES))

    def test_documents_analyzed_right_after_notice(self):
        """제출서류 분석을 실행 끝까지 기다리지 않고 공고 1건 받자마자 돌린다"""
        collect.process_notice(self.db, FakeSrm(self.path), {"no": "E1", "noticeDate": "20261201"})
        status = self.db.execute("SELECT analysis_status FROM notice_analysis_cache WHERE notice_no='E1'").fetchone()
        self.assertEqual(status[0], "DONE")
        self.assertIsNone(self.db.row_factory)  # 수집기 연결 설정은 원래대로


if __name__ == "__main__":
    unittest.main()
