import sqlite3
import unittest

from ai import qna
from backend.db.init_db import init_db


class VerifiedDocumentAnswerTest(unittest.TestCase):
    def setUp(self):
        self.db = init_db(":memory:")
        self.addCleanup(self.db.close)
        self.db.row_factory = sqlite3.Row
        self.db.execute("INSERT INTO bid_notice (notice_no,title,api_raw,first_seen_at,updated_at) "
                        "VALUES ('N1','공고','{}','now','now')")
        self.db.execute("""INSERT INTO bid_attachment
            (id,notice_no,doc_kind,filename,source,download_status,fetched_at,sha256)
            VALUES (1,'N1','CRITERIA','기준','OPEN_API','SUCCESS','now','h')""")

    def rows_for(self, updated_by):
        self.db.execute("DELETE FROM required_document_item")
        self.db.execute("""INSERT INTO required_document_item
            (notice_no,position,stage,submit_to,name,requirement_type,verification_status,
             source_attachment_id,source_location,source_quote,updated_by)
            VALUES ('N1',1,'QUALIFICATION','CONTRACT_DEPT','실적증명서','REQUIRED','VERIFIED',
                    1,'제출서류','1. 실적증명서 1부',?)""", (updated_by,))
        return qna.document_rows(self.db, "N1")

    def test_auto_verified_answer_is_hedged_and_carries_ids(self):
        rows = self.rows_for("PARSER")
        answer = qna.verified_document_answer("N1", "실적증명서 제출해야 해?", rows)
        self.assertIn("필수 제출", answer["answer"])
        self.assertIn("사람이 확인하지 않았습니다", answer["answer"])
        self.assertEqual(answer["document_item_ids"], [rows[0]["id"]])
        self.assertTrue(answer["answer_id"])

    def test_user_checked_answer_is_stated_plainly(self):
        rows = self.rows_for("USER")
        answer = qna.verified_document_answer("N1", "실적증명서 제출해야 해?", rows)
        self.assertEqual(answer["answer"].splitlines()[0], "실적증명서: 필수 제출")


if __name__ == "__main__":
    unittest.main()
