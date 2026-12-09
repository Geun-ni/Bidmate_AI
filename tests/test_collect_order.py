"""수집 대상 순서 (#125): 정정 공고 → 한 번도 안 받은 공고(마감 임박 순) → 받으려다 못 끝낸 공고(오래전 시도 순).

    python -m unittest tests.test_collect_order -v
"""
import argparse
import json
import shutil
import sqlite3
import tempfile
import unittest
from pathlib import Path

from backend.collector import collect
from backend.db.init_db import init_db


class CollectOrderTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        init_db(Path(self.tmp) / "t.sqlite3").close()
        self.db = sqlite3.connect(Path(self.tmp) / "t.sqlite3")

    def tearDown(self):
        self.db.close()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def add(self, no, close, tried=None, flagged=0):
        self.db.execute("""INSERT INTO bid_notice (notice_no, title, purchase_type, bid_type, attend_req_close_at,
            api_raw, needs_recollect, last_collected_at, first_seen_at, updated_at)
            VALUES (?, ?, 'ConstructionService', 'QualifiedEval', ?, ?, ?, ?, '2026-12-01', '2026-12-01')""",
                        (no, no, close, json.dumps({"no": no}), flagged, tried))

    def test_failed_notices_go_after_untried(self):
        self.add("FAIL_OLD", "2026-12-16 18:00:00", tried="2026-12-09T20:00:00+09:00")
        self.add("FAIL_NEW", "2026-12-15 18:00:00", tried="2026-12-09T22:00:00+09:00")
        self.add("NEW_LATE", "2026-12-30 18:00:00")
        self.add("NEW_SOON", "2026-12-20 18:00:00")
        self.add("FLAGGED", "2026-12-31 18:00:00", tried="2026-12-09T23:00:00+09:00", flagged=1)
        self.db.commit()
        args = argparse.Namespace(notice=None, include_closed=True, refresh=False)
        order = [r["no"] for r in collect.detail_targets(self.db, args)]
        self.assertEqual(order, ["FLAGGED", "NEW_SOON", "NEW_LATE", "FAIL_OLD", "FAIL_NEW"])


if __name__ == "__main__":
    unittest.main()
