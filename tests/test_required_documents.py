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
        # 수집 DB 복사본에 이미 LLM 결과가 있으면 규칙만 실행해도 지워지지 않으므로 먼저 비운다
        self.db.execute("DELETE FROM required_document_item WHERE notice_no=?", (self.no,))
        self.db.execute("DELETE FROM notice_analysis_cache WHERE notice_no=?", (self.no,))
        self.db.commit()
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


class LlmBudgetTest(unittest.TestCase):
    """수집 실행당 산식·서류 LLM 각각 1회 시도 (이슈 #54): 실패해도 같은 실행에서 다시 부르지 않고,
    한도로 대기한 공고는 규칙 결과·PENDING 을 유지하다 다음 실행에서 다시 대상이 된다"""

    def setUp(self):
        import json
        from unittest.mock import patch
        self.json = json
        self.db = init_db(":memory:")
        self.addCleanup(self.db.close)
        self.db.row_factory = sqlite3.Row
        for n, no in enumerate(("N1", "N2", "N3")):
            self.db.execute("INSERT INTO bid_notice (notice_no,title,api_raw,first_seen_at,updated_at,attend_req_close_at) "
                            "VALUES (?,'공고','{}','now','now',?)", (no, f"2099-01-0{n + 1} 18:00:00"))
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
        self.calls = []

    def fake_call(self, payload, key):
        data = self.json.loads(payload["input"][0]["content"])
        self.calls.append(data["notice_no"])
        ids = [r[0] for r in self.db.execute("SELECT id FROM bid_attachment WHERE notice_no=?", (data["notice_no"],))]
        result = {"covered_attachment_ids": ids, "issues": [], "items": []}
        return {"status": "completed", "output": [{"content": [{"type": "output_text", "text": self.json.dumps(result)}]}]}

    def run_docs(self, notices, budget, caller=None):
        return [process_notice_extraction(self.db, no, caller=caller or self.fake_call, skip_evaluation=True,
                                          reserve_document_llm=budget.reserve)["documents"]["status"]
                for no in notices]

    def pending(self):
        return [r[0] for r in self.db.execute("SELECT notice_no FROM notice_analysis_cache "
                                              "WHERE analysis_status='PENDING' ORDER BY notice_no")]

    def test_one_attempt_per_run_and_pending_kept(self):
        from backend.collector.collect import LlmBudget
        self.assertEqual(self.run_docs(("N1", "N2", "N3"), LlmBudget()), ["review", "deferred", "deferred"])
        self.assertEqual(self.calls, ["N1"])
        self.assertEqual(self.pending(), ["N2", "N3"])               # 규칙 결과·PENDING 유지

    def test_failed_attempt_still_counts(self):
        from backend.collector.collect import LlmBudget

        def down(payload, key):
            self.calls.append("시도")
            raise RuntimeError("API unavailable")

        self.assertEqual(self.run_docs(("N1", "N2"), LlmBudget(), caller=down), ["failed", "deferred"])
        self.assertEqual(self.calls, ["시도"])                          # 실패해도 같은 실행에서 두 번째 호출 없음

    def test_next_run_retries_waiting_notices_by_deadline(self):
        from backend.collector.collect import LlmBudget, pending_document_targets
        self.run_docs(("N1", "N2", "N3"), LlmBudget())                 # 1일차: N1 만 LLM
        self.assertEqual(pending_document_targets(self.db), ["N2", "N3"])
        budget = LlmBudget()                                           # 2일차: 새 실행, 대기 공고를 마감 가까운 순으로
        for no in pending_document_targets(self.db):
            self.run_docs((no,), budget)
            if budget.spent:
                break
        self.assertEqual(self.calls, ["N1", "N2"])
        self.assertEqual(self.pending(), ["N3"])

    def test_budget_counts(self):
        from backend.collector.collect import LlmBudget
        budget = LlmBudget()
        self.assertEqual((budget.reserve("N1"), budget.reserve("N1"), budget.reserve("N2"), budget.spent),
                         (True, False, False, True))
