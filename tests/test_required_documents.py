"""제출서류 분석 결과 → 공고 상세 응답(required_documents), 일괄 실행은 규칙만 (LLM 호출 없음).

    python -m unittest tests.test_required_documents -v
"""
import shutil
import sqlite3
import tempfile
import unittest
from pathlib import Path

from ai.notice_extraction import process_notice_extraction
from backend import notices_api
from backend.collector.analyze_documents import rule_only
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

    def tearDown(self):
        self.db.close()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_not_analyzed_yet(self):
        self.db.execute("DELETE FROM required_document_item WHERE notice_no=?", (self.no,))
        self.db.execute("DELETE FROM notice_analysis_cache WHERE notice_no=?", (self.no,))
        self.db.commit()
        self.assertEqual(notices_api.get_notice(self.db, self.no)["required_documents"],
                         {"status": None, "analyzed_at": None, "items": []})

    def test_rule_only_saves_parser_items_without_llm(self):
        calls = []

        def spy(payload, key):
            calls.append(payload)
            return rule_only(payload, key)

        result = process_notice_extraction(self.db, self.no, caller=spy)
        docs = notices_api.get_notice(self.db, self.no)["required_documents"]
        self.assertIn(docs["status"], ("DONE", "FAILED"))           # 규칙만으로 끝났거나, LLM 보완을 못 했거나
        self.assertTrue(all(i["updated_by"] == "PARSER" for i in docs["items"]))
        if docs["items"]:
            item = docs["items"][0]
            self.assertTrue({"stage", "name", "requirement_type", "source_quote"} <= item.keys())
        self.assertNotEqual(result["evaluation"]["status"], "review")  # LLM 산식 보완은 안 함
