import json
import unittest

from ai.feedback_report import report
from backend.db.init_db import init_db


class FeedbackReportTest(unittest.TestCase):
    def test_reactions_grouped_by_confidence_and_source(self):
        db = init_db(":memory:")
        self.addCleanup(db.close)
        db.execute("INSERT INTO bid_notice (notice_no,title,api_raw,first_seen_at,updated_at) "
                   "VALUES ('N1','공고','{}','now','now')")
        for position, (status, by) in enumerate((("VERIFIED", "PARSER"), ("REVIEW", "LLM")), 1):
            db.execute("""INSERT INTO required_document_item
                (notice_no,position,stage,submit_to,name,requirement_type,verification_status,updated_by)
                VALUES ('N1',?,'QUALIFICATION','CONTRACT_DEPT','서류','REQUIRED',?,?)""", (position, status, by))
        db.execute("PRAGMA ignore_check_constraints=ON")  # beta_feedback.target does not allow documents/rules yet
        for target, value, ref, payload in (
                ("documents", "up", "1", None), ("documents", "down", "2", None),
                ("qna", "up", "a1", json.dumps({"document_item_ids": [1]})), ("qna", "down", "a2", None)):
            db.execute("INSERT INTO beta_feedback (kind,target,value,ref_id,payload,created_at) "
                       "VALUES ('reaction',?,?,?,?,'now')", (target, value, ref, payload))
        result = report(db)
        self.assertEqual(result[("documents", "VERIFIED", "PARSER")]["up"], 1)
        self.assertEqual(result[("documents", "REVIEW", "LLM")]["down"], 1)
        self.assertEqual(result[("qna", "VERIFIED", "PARSER")]["up"], 1)
        self.assertEqual(result[("qna", "-", "-")]["down"], 1)


if __name__ == "__main__":
    unittest.main()
