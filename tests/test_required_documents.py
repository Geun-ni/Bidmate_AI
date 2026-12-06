"""제출서류 규칙 추출 (backend/collector/analyze_documents.py, LLM 호출 없음) → 공고 상세 응답(required_documents).

    python -m unittest tests.test_required_documents -v
"""
import shutil
import sqlite3
import tempfile
import unittest
from pathlib import Path

from backend import notices_api
from backend.collector.analyze_documents import analyze_notice
from backend.db.init_db import DEFAULT_DB_PATH, init_db


@unittest.skipUnless(DEFAULT_DB_PATH.exists(), "수집 DB 없음")
class RequiredDocumentsTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.path = Path(self.tmp) / "t.sqlite3"
        shutil.copy(DEFAULT_DB_PATH, self.path)
        self.db = init_db(self.path)
        self.db.row_factory = sqlite3.Row
        # 공고문·기준서 본문이 다 있는 공고 하나
        self.no = self.db.execute("""
            SELECT a.notice_no FROM bid_attachment a JOIN bid_document_content c ON c.attachment_id = a.id
            WHERE c.read_status = 'SUCCESS' GROUP BY a.notice_no
            HAVING sum(a.doc_kind = 'NOTICE') > 0 AND sum(a.doc_kind = 'CRITERIA') > 0 LIMIT 1""").fetchone()[0]
        self.db.execute("DELETE FROM required_document_item WHERE notice_no=?", (self.no,))
        self.db.execute("DELETE FROM notice_analysis_cache WHERE notice_no=?", (self.no,))
        self.db.commit()

    def tearDown(self):
        self.db.close()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_not_analyzed_yet(self):
        self.assertEqual(notices_api.get_notice(self.db, self.no)["required_documents"],
                         {"status": None, "analyzed_at": None, "items": []})

    def test_rule_saves_parser_items(self):
        analyze_notice(self.db, self.no)
        docs = notices_api.get_notice(self.db, self.no)["required_documents"]
        self.assertEqual(docs["status"], "DONE")
        self.assertTrue(all(i["updated_by"] == "PARSER" for i in docs["items"]))
        if docs["items"]:
            self.assertTrue({"stage", "name", "requirement_type", "source_quote"} <= docs["items"][0].keys())


class AnalyzeNoticeTest(unittest.TestCase):
    """규칙만으로 저장하고 DONE. 같은 원문은 다시 안 돌고, 사람이 고친 행은 덮어쓰지 않는다"""

    CRITERIA = "제출서류는 다음과 같다\n1. 실적증명서 1부\n2. 경영상태 확인서류 또는 신용평가등급 확인서\n\n가격 50점"

    def setUp(self):
        self.db = init_db(":memory:")
        self.addCleanup(self.db.close)
        self.db.row_factory = sqlite3.Row
        self.db.execute("INSERT INTO bid_notice (notice_no,title,api_raw,first_seen_at,updated_at,attend_req_close_at) "
                        "VALUES ('N1','공고','{}','now','now','2099-01-01 18:00:00')")
        self.db.execute("INSERT INTO bid_attachment (id,notice_no,doc_kind,filename,source,download_status,"
                        "fetched_at,sha256) VALUES (1,'N1','CRITERIA','기준서.hwp','OPEN_API','SUCCESS','now','h1')")
        self.db.execute("INSERT INTO bid_document_content (attachment_id,read_status,text,read_at,rule_extracted) "
                        "VALUES (1,'SUCCESS',?,'now',0)", (self.CRITERIA,))
        self.db.commit()

    def names(self):
        return [r[0] for r in self.db.execute("SELECT name FROM required_document_item ORDER BY position")]

    def test_saves_certain_items_only(self):
        self.assertEqual(analyze_notice(self.db, "N1"), {"status": "done", "saved": 1})
        self.assertEqual(self.names(), ["실적증명서"])                      # "또는" 이 든 줄은 저장 안 함
        self.assertEqual(self.db.execute("SELECT analysis_status FROM notice_analysis_cache").fetchone()[0], "DONE")

    def test_same_source_skipped(self):
        analyze_notice(self.db, "N1")
        self.assertEqual(analyze_notice(self.db, "N1"), {"status": "already_processed"})

    def test_user_edit_kept(self):
        analyze_notice(self.db, "N1")
        self.db.execute("UPDATE required_document_item SET updated_by='USER', condition_note='직접 고침'")
        self.db.execute("UPDATE notice_analysis_cache SET analysis_status='INVALIDATED'")
        self.db.commit()
        self.assertEqual(analyze_notice(self.db, "N1")["saved"], 0)
        self.assertEqual(self.db.execute("SELECT updated_by, condition_note FROM required_document_item").fetchone()[:],
                         ("USER", "직접 고침"))


if __name__ == "__main__":
    unittest.main()
