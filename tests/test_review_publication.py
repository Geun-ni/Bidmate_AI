"""미승인 파서 결과의 공개 차단 (#140). 원본 DB와 LLM 호출 없이 검증한다."""
import sqlite3
import unittest
from unittest.mock import patch

from ai import qna
from backend import admin_review, briefing, notices_api, scoring, uploaded_criteria
from backend.db.init_db import init_db


class ReviewPublicationTest(unittest.TestCase):
    def setUp(self):
        self.db = init_db(":memory:")
        self.addCleanup(self.db.close)
        self.db.row_factory = sqlite3.Row
        self.db.execute("UPDATE llm_draft_policy SET full_draft_since='2026-12-10T15:00:00+09:00'")
        self.db.execute("""INSERT INTO bid_notice
            (notice_no,title,company_id_src,purchase_type,bid_type,api_raw,first_seen_at,updated_at)
            VALUES ('N1','공고','COM01','ConstructionService','QualifiedEval','{}',
                    '2026-12-10T16:00:00+09:00','now')""")
        self.db.execute("""INSERT INTO bid_attachment
            (id,notice_no,doc_kind,filename,source,download_status,fetched_at,sha256)
            VALUES (1,'N1','CRITERIA','기준서','OPEN_API','SUCCESS','now','h')""")
        self.db.execute("""INSERT INTO bid_document_content
            (attachment_id,read_status,text,read_at) VALUES (1,'SUCCESS','기준서 원문','now')""")
        self.db.execute("""INSERT INTO notice_analysis_cache (notice_no,analysis_status,document_band,document_note)
            VALUES ('N1','DONE','미승인 구간','미승인 주석')""")
        self.db.execute("""INSERT INTO required_document_item
            (notice_no,stage,position,name,requirement_type,updated_by)
            VALUES ('N1','BASIC',1,'미승인 서류','REQUIRED','PARSER')""")
        self.db.execute("""INSERT INTO evaluation_rule
            (notice_no,position,category,item_name,rule_type,parameters,verification_status,updated_by,
             extracted_at,updated_at)
            VALUES ('N1',1,'PASS_SCORE','기준점수','THRESHOLD','{"pass_score":95}',
                    'VERIFIED','PARSER','now','now')""")
        self.classify = patch("backend.document_sets.for_notice", return_value={"mode": "EVALUATION"})
        self.classify.start()
        self.addCleanup(self.classify.stop)

    def run_state(self, kind, state):
        self.db.execute("""INSERT INTO llm_draft_run
            (notice_no,kind,state,queued_at,state_updated_at) VALUES ('N1',?,?,'now','now')""", (kind, state))

    def assert_hidden(self):
        docs = notices_api._required_documents(self.db, "N1")
        self.assertEqual(docs["items"], [])
        self.assertTrue(docs["under_review"])
        self.assertIsNone(docs["band"])
        self.assertIsNone(docs["note"])
        ev = notices_api.get_evaluation(self.db, "N1")
        self.assertEqual(ev["rules"], [])
        self.assertIsNone(ev["summary"])
        self.assertTrue(ev["under_review"])

    def test_hidden_before_worker_and_through_all_run_states(self):
        self.assert_hidden()
        for state in ("QUEUED", "RUNNING", "DONE", "FAILED"):
            with self.subTest(state=state):
                for kind in ("documents", "rules"):
                    self.run_state(kind, state)
                self.assert_hidden()
        # 공개에서 숨겨도 원래 파서 결과를 지우지 않는다.
        self.assertEqual(len(admin_review._live(self.db, "documents", "N1")), 1)
        review = admin_review.get_review(self.db, {"is_admin": True}, "documents", "N1")
        self.assertEqual(review["live"], [])
        self.assertEqual(review["draft"][0]["name"], "미승인 서류")

    def test_publish_exposes_only_approved_kind_and_redraft_keeps_public_copy(self):
        user = {"is_admin": True}
        doc = {"stage": "BASIC", "name": "승인 서류", "requirement_type": "REQUIRED"}
        admin_review.save_draft(self.db, user, "documents", "N1", {"items": [doc]})
        self.assert_hidden()
        admin_review.publish(self.db, user, "documents", "N1")
        self.assertEqual(notices_api._required_documents(self.db, "N1")["items"][0]["name"], "승인 서류")
        self.assertTrue(notices_api.get_evaluation(self.db, "N1")["under_review"])
        admin_review.save_draft(self.db, user, "documents", "N1", {"items": [{**doc, "name": "편집 중"}]})
        self.assertEqual(notices_api._required_documents(self.db, "N1")["items"][0]["name"], "승인 서류")
        rule = {"category": "PASS_SCORE", "item_name": "승인 기준점수", "rule_type": "THRESHOLD",
                "parameters": {"pass_score": 90}}
        admin_review.save_draft(self.db, user, "rules", "N1", {"items": [rule]})
        admin_review.publish(self.db, user, "rules", "N1")
        self.assertEqual(notices_api.get_evaluation(self.db, "N1")["summary"]["pass_score"], 90)

    def test_legacy_notice_stays_public_until_explicit_llm_selection(self):
        self.db.execute("UPDATE bid_notice SET first_seen_at='2026-12-01T09:00:00+09:00'")
        self.assertEqual(len(notices_api._required_documents(self.db, "N1")["items"]), 1)
        self.assertEqual(len(notices_api.get_evaluation(self.db, "N1")["rules"]), 1)
        for kind in ("documents", "rules"):
            self.run_state(kind, "FAILED")
        self.assert_hidden()

    def test_uncollected_notice_without_parser_results_keeps_existing_pending_state(self):
        self.db.execute("DELETE FROM required_document_item")
        self.db.execute("DELETE FROM evaluation_rule")
        self.db.execute("DELETE FROM bid_document_content")
        self.db.execute("UPDATE notice_analysis_cache SET analysis_status='PENDING'")
        self.assertFalse(notices_api._required_documents(self.db, "N1")["under_review"])
        self.assertFalse(notices_api.get_evaluation(self.db, "N1").get("under_review", False))

    def test_registered_document_list_remains_public_but_rules_need_review(self):
        with patch("backend.document_sets.for_notice", return_value={"mode": "LIST"}):
            self.run_state("documents", "DONE")  # 유형 정책 변경 전 이력이 있어도 확정 목록은 유지
            self.assertFalse(notices_api._required_documents(self.db, "N1")["under_review"])
            self.assertEqual(len(qna.document_rows(self.db, "N1")), 1)
            self.assertTrue(notices_api.get_evaluation(self.db, "N1")["under_review"])

    def test_review_selection_invalidates_previously_cached_briefing(self):
        self.db.execute("UPDATE bid_notice SET first_seen_at='2026-12-01T09:00:00+09:00'")
        evidence, under_review = briefing.evidence(self.db, "N1")
        version = briefing._version("N1", evidence, under_review)
        briefing._save(self.db, "N1", version, "READY", {"checks": [], "document_ids": [], "sources": []})
        self.assertEqual(briefing.get_briefing(self.db, "N1")["status"], "ready")
        for kind in ("documents", "rules"):
            self.run_state(kind, "QUEUED")
        self.assertEqual(briefing.get_briefing(self.db, "N1")["status"], "missing")

    def test_briefing_qna_and_calculation_cannot_reuse_unapproved_rows(self):
        evidence, under_review = briefing.evidence(self.db, "N1")
        self.assertTrue(under_review)
        self.assertFalse(any(e["kind"] in ("document", "evaluation") for e in evidence))
        self.assertEqual(qna.document_rows(self.db, "N1"), [])
        self.assertEqual(list(qna.evaluation_rows(self.db, "N1")), [])
        notice = notices_api.get_notice(self.db, "N1")
        self.assertIsNone(qna.direct_answer(self.db, "통과점수 알려줘", "N1", notice))
        with patch.object(uploaded_criteria, "evaluation") as upload:
            result = scoring.calculate(self.db, "N1", {}, company_id="C1")
            upload.assert_not_called()
        self.assertIsNone(result["total"])
        self.assertEqual(result["items"], [])
        self.assertTrue(uploaded_criteria.evaluation(self.db, "C1", "N1")["under_review"])


if __name__ == "__main__":
    unittest.main()
