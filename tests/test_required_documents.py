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


class DocumentLlmBudgetTest(unittest.TestCase):
    """수집 실행당 제출서류 LLM 1건: 여러 공고를 처리해도 LLM 은 1번, 나머지는 규칙만 남고 PENDING"""

    def setUp(self):
        import json
        from unittest.mock import patch
        self.json = json
        self.db = init_db(":memory:")
        self.addCleanup(self.db.close)
        self.db.row_factory = sqlite3.Row
        for n, no in enumerate(("N1", "N2", "N3")):
            self.db.execute("INSERT INTO bid_notice (notice_no,title,api_raw,first_seen_at,updated_at) "
                            "VALUES (?,'공고','{}','now','now')", (no,))
            for k, (kind, body) in enumerate((("CRITERIA", "제출서류는 다음과 같다\n1. 실적증명서 1부\n\n가격 50점"),
                                              ("NOTICE", "가점 신청 시 특허증 제출서류"))):
                aid = n * 2 + k + 1
                self.db.execute("INSERT INTO bid_attachment (id,notice_no,doc_kind,filename,source,download_status,"
                                "fetched_at,sha256) VALUES (?,?,?,?,'OPEN_API','SUCCESS','now',?)",
                                (aid, no, kind, kind, f"h{aid}"))
                self.db.execute("INSERT INTO bid_document_content (attachment_id,read_status,text,read_at,"
                                "rule_extracted) VALUES (?,'SUCCESS',?,'now',0)", (aid, body))
        self.db.commit()
        p = patch("ai.notice_extraction.load_env")
        p.start()
        self.addCleanup(p.stop)

    def test_one_llm_call_per_run(self):
        from backend.collector.collect import DocumentLlmBudget
        calls = []

        def fake_call(payload, key):
            data = self.json.loads(payload["input"][0]["content"])
            calls.append(data["notice_no"])
            ids = [r[0] for r in self.db.execute("SELECT id FROM bid_attachment WHERE notice_no=?",
                                                 (data["notice_no"],))]
            result = {"covered_attachment_ids": ids, "issues": [], "items": []}
            return {"status": "completed", "output": [{"content": [{"type": "output_text",
                                                                    "text": self.json.dumps(result)}]}]}

        budget = DocumentLlmBudget(1)
        status = [process_notice_extraction(self.db, no, caller=fake_call, skip_evaluation=True,
                                            **budget.callbacks())["documents"]["status"]
                  for no in ("N1", "N2", "N3")]
        self.assertEqual(calls, ["N1"])
        self.assertEqual(status, ["review", "deferred", "deferred"])
        pending = self.db.execute("SELECT notice_no FROM notice_analysis_cache WHERE analysis_status='PENDING' "
                                  "ORDER BY notice_no").fetchall()
        self.assertEqual([r[0] for r in pending], ["N2", "N3"])       # 다음 실행에서 다시 대상

    def test_failed_call_gives_slot_back(self):
        from backend.collector.collect import DocumentLlmBudget
        budget = DocumentLlmBudget(1)
        self.assertTrue(budget.reserve("N1"))
        self.assertFalse(budget.reserve("N2"))
        budget.release("N1")                                         # 저장 실패 → 자리 반납
        self.assertTrue(budget.reserve("N2"))
