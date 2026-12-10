"""매일 수집 끝 AI 초안 → 관리자 검토 임시 저장 (backend/llm_drafts.py). AI 함수는 가짜로 바꿔 끼운다.

    python -m unittest tests.test_llm_drafts -v
"""
import shutil
import sqlite3
import tempfile
import unittest
from pathlib import Path

from backend import admin_review, llm_drafts, notices_api
from backend.db.init_db import DEFAULT_DB_PATH, init_db

READABLE = """SELECT a.notice_no FROM bid_attachment a JOIN bid_document_content c ON c.attachment_id = a.id
              WHERE c.read_status = 'SUCCESS' AND trim(coalesce(c.text, '')) <> '' AND a.doc_kind IN ('NOTICE', 'CRITERIA')
                AND a.notice_no NOT IN (SELECT notice_no FROM bid_notice WHERE instr(title, 'PQ') > 0)  -- PQ 는 검토·초안 대상이 아니다
              GROUP BY a.notice_no HAVING count(DISTINCT a.doc_kind) = 2"""


@unittest.skipUnless(DEFAULT_DB_PATH.exists(), "수집 DB 없음")
class LlmDraftsTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        path = Path(self.tmp) / "t.sqlite3"
        shutil.copy(DEFAULT_DB_PATH, path)
        init_db(path).close()
        self.db = sqlite3.connect(path)
        self.db.row_factory = sqlite3.Row
        self.db.execute("PRAGMA foreign_keys = ON")
        ok, empty = [r[0] for r in self.db.execute(READABLE + " LIMIT 2")]
        self.ok, self.empty = ok, empty
        with self.db:
            for no in (ok, empty):  # 두 공고 다 제출서류·배점 검토 대상으로
                self.db.execute("DELETE FROM required_document_item WHERE notice_no=?", (no,))
                self.db.execute("DELETE FROM evaluation_rule WHERE notice_no=?", (no,))
                self.db.execute("""INSERT OR REPLACE INTO notice_analysis_cache (notice_no, analysis_status, analyzed_at)
                                   VALUES (?, 'DONE', '2026-12-06')""", (no,))
                # 실행 기준 시각(2000-01-01)에는 마감 전, 실제 오늘은 이미 마감 → 결과가 시스템 날짜에 안 흔들려야 함 (#120)
                self.db.execute("UPDATE bid_notice SET attend_req_close_at='2001-01-01 18:00:00' WHERE notice_no=?", (no,))
            self.db.execute("""UPDATE bid_document_content SET text='' WHERE attachment_id IN
                               (SELECT id FROM bid_attachment WHERE notice_no=?)""", (empty,))  # 본문 안 읽힘
        self.att = self.db.execute("SELECT id FROM bid_attachment WHERE notice_no=? AND doc_kind='NOTICE'",
                                   (ok,)).fetchone()[0]
        self.calls = []

    def tearDown(self):
        self.db.close()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def drafters(self, documents, rules):
        def wrap(kind, fn):
            def call(db, no):
                self.calls.append((kind, no))
                return fn(no)
            return call
        return {"documents": (wrap("documents", documents), "items"), "rules": (wrap("rules", rules), "rows")}

    def status(self, kind, no):
        return {r["notice_no"]: r["status"] for r in
                admin_review.list_reviews(self.db, llm_drafts.SYSTEM, kind, "2000-01-01")["reviews"]}[no]

    def test_saves_drafts_and_skips_unreadable(self):
        doc = {"stage": "BASIC", "name": "사업자등록증 사본", "requirement_type": "REQUIRED",
               "source_attachment_id": self.att}
        row = {"category": "PASS_SCORE", "item_name": "기준점수", "rule_type": "THRESHOLD",
               "parameters": {"pass_score": 95}}
        out = llm_drafts.run(self.db, self.drafters(lambda no: {"items": [doc], "issues": []},
                                                    lambda no: {"rows": [row], "issues": []}),
                             now="2000-01-01", log=lambda s: None)
        self.assertIn(self.ok, out["documents"]["saved"])
        self.assertIn(self.empty, out["documents"]["skipped"])
        self.assertNotIn(("documents", self.empty), self.calls)  # 본문 없으면 AI 를 안 부름
        review = admin_review.get_review(self.db, llm_drafts.SYSTEM, "documents", self.ok)
        self.assertEqual((review["status"], review["draft_source"], review["draft"][0]["name"]),
                         ("DRAFT", "LLM", "사업자등록증 사본"))
        self.assertEqual(notices_api._required_documents(self.db, self.ok)["items"], [])  # 반영 전엔 안 보임
        self.assertEqual(self.status("rules", self.ok), "DRAFT")
        self.calls.clear()  # 다음 날: 이미 초안 있는 공고는 다시 안 부름
        llm_drafts.run(self.db, self.drafters(lambda no: None, lambda no: None), now="2000-01-01", log=lambda s: None)
        self.assertNotIn(("documents", self.ok), self.calls)

    def test_none_and_failure_retry_next_day(self):
        def boom(no):
            raise ValueError("검증 실패")
        out = llm_drafts.run(self.db, self.drafters(lambda no: None, boom), now="2000-01-01", log=lambda s: None)
        self.assertGreaterEqual(out["documents"]["waiting"], 1)
        self.assertIn(self.ok, [no for no, _ in out["rules"]["failed"]])
        self.assertEqual((self.status("documents", self.ok), self.status("rules", self.ok)), ("TODO", "TODO"))
        bad = {"stage": "BASIC", "name": "x", "requirement_type": "REQUIRED", "source_attachment_id": 1}
        out = llm_drafts.run(self.db, self.drafters(lambda no: {"items": [bad], "issues": []}, lambda no: None),
                             now="2000-01-01", log=lambda s: None)  # 남의 첨부 → 저장 거절, 다음 날 다시
        self.assertIn(self.ok, [no for no, _ in out["documents"]["failed"]])
        self.assertEqual(self.status("documents", self.ok), "TODO")

    def test_closed_notices_are_not_targets(self):
        llm_drafts.run(self.db, self.drafters(lambda no: None, lambda no: None), now="9999-01-01", log=lambda s: None)
        self.assertEqual(self.calls, [])


if __name__ == "__main__":
    unittest.main()
