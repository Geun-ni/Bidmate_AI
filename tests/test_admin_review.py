"""관리자 검토 (제출서류·배점 초안 → 임시 저장 → 반영) 테스트 — 수집 DB 사본에서만.

    python -m unittest tests.test_admin_review -v
"""
import json
import shutil
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from backend import admin_review, auth, notices_api, scoring
from backend.collector import analyze_documents
from backend.db import extract_evaluation_rules
from backend.db.init_db import DEFAULT_DB_PATH, init_db

DOC = {"stage": "BASIC", "name": "사업자등록증 사본", "requirement_type": "REQUIRED"}
RULES = [  # ai/llm_evaluation.py 초안 행 모양 (row_id·verification_status 같은 칸은 무시)
    {"row_id": 1, "parent_position": None, "category": "PASS_SCORE", "item_name": "낙찰자 결정 기준점수",
     "rule_type": "THRESHOLD", "max_score": None, "formula": None, "parameters": '{"pass_score": 95}',
     "input_key": None, "rounding_digits": None, "rounding_mode": None, "source_location": "본문",
     "source_quote": "95점 이상", "verification_status": "REVIEW"},
    {"parent_position": None, "category": "PERFORMANCE", "item_name": "수행능력", "rule_type": "GROUP",
     "max_score": 30},
    {"parent_position": 2, "category": "PERFORMANCE", "item_name": "시공경험", "rule_type": "FIXED",
     "max_score": 30, "parameters": {"score": 30}, "input_key": "pq_check"},
]


@unittest.skipUnless(DEFAULT_DB_PATH.exists(), "수집 DB 없음")
class AdminReviewTest(unittest.TestCase):
    def setUp(self):
        # 여기서는 검토 흐름만 본다. 버전 없는 요청 거부는 tests/test_source_race.py
        versions = mock.patch.object(admin_review, "REQUIRE_VERSIONS", False)
        versions.start()
        self.addCleanup(versions.stop)
        self.tmp = tempfile.mkdtemp()
        path = Path(self.tmp) / "t.sqlite3"
        shutil.copy(DEFAULT_DB_PATH, path)
        init_db(path).close()
        self.db = sqlite3.connect(path)
        self.db.row_factory = sqlite3.Row
        self.db.execute("PRAGMA foreign_keys = ON")
        user, _ = auth.signup(self.db, {"email": "review-admin@bidmate.test", "password": "password-1"})
        self.admin = {**user, "is_admin": True}
        self.user = {**user, "is_admin": False}
        # 제출서류: 분석은 끝났는데 서류 0개(GUIDE)인 공고
        self.doc_no, self.att = self.db.execute("""SELECT a.notice_no, a.id FROM bid_attachment a
            JOIN bid_document_content d ON d.attachment_id = a.id WHERE d.read_status='SUCCESS' ORDER BY a.id LIMIT 1""").fetchone()
        with self.db:
            self.db.execute("DELETE FROM required_document_item WHERE notice_no=?", (self.doc_no,))
            self.db.execute("""INSERT OR REPLACE INTO notice_analysis_cache (notice_no, analysis_status, analyzed_at)
                               VALUES (?, 'DONE', '2026-12-06')""", (self.doc_no,))
        # 배점: 기준서는 있는데 배점이 없는 공고
        self.rule_no = self.db.execute("""SELECT notice_no FROM bid_attachment a WHERE doc_kind='CRITERIA'
            AND NOT EXISTS (SELECT 1 FROM evaluation_rule e WHERE e.notice_no=a.notice_no) LIMIT 1""").fetchone()[0]
        with self.db:  # 흐름 테스트는 마감 전 공고로
            self.db.execute("UPDATE bid_notice SET attend_req_close_at='2099-01-01 18:00:00' WHERE notice_no IN (?, ?)",
                            (self.doc_no, self.rule_no))

    def tearDown(self):
        self.db.close()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def required(self):
        return notices_api._required_documents(self.db, self.doc_no)

    def test_admin_only(self):
        with self.assertRaises(PermissionError):
            admin_review.list_reviews(self.db, self.user, "documents")
        with self.assertRaises(admin_review.ReviewError):
            admin_review.list_reviews(self.db, self.admin, "nope")

    def test_documents_skip_not_collected(self):
        """원문(첨부)을 아직 못 받은 공고는 서류 0개여도 검토 목록에 안 올린다"""
        no = self.db.execute(f"""SELECT notice_no FROM bid_notice n WHERE {admin_review._NOT_PQ} AND NOT EXISTS (SELECT 1 FROM bid_attachment a
            WHERE a.notice_no = n.notice_no) LIMIT 1""").fetchone()[0]
        with self.db:
            self.db.execute("""INSERT OR REPLACE INTO notice_analysis_cache (notice_no, analysis_status, analyzed_at)
                               VALUES (?, 'DONE', '2026-12-06')""", (no,))
        listed = [r["notice_no"] for r in admin_review.list_reviews(self.db, self.admin, "documents")["reviews"]]
        self.assertIn(self.doc_no, listed)
        self.assertNotIn(no, listed)
        # 상세 화면도 "관리자 검토 중"이라고 하지 않는다 (검토 목록과 같은 기준)
        self.assertFalse(notices_api._required_documents(self.db, no)["under_review"])
        self.assertTrue(notices_api._required_documents(self.db, self.doc_no)["under_review"])

    def test_closed_notices_skipped(self):
        """참가신청 마감이 지난 공고는 검토 전(TODO) 목록에서 빠지고, 이미 초안을 쓴 공고는 마감 뒤에도 남는다.
        기준 시각을 고정해 시스템 날짜와 상관없이 같은 결과 (#120)"""
        with self.db:
            self.db.execute("UPDATE bid_notice SET attend_req_close_at='2030-06-01 18:00:00' WHERE notice_no IN (?, ?)",
                            (self.doc_no, self.rule_no))

        def listed(kind, now):
            return [r["notice_no"] for r in admin_review.list_reviews(self.db, self.admin, kind, now)["reviews"]]
        self.assertIn(self.doc_no, listed("documents", "2030-06-01 17:59:59"))
        self.assertIn(self.rule_no, listed("rules", "2030-06-01 17:59:59"))
        self.assertNotIn(self.doc_no, listed("documents", "2030-06-01 18:00:01"))
        self.assertNotIn(self.rule_no, listed("rules", "2030-06-01 18:00:01"))
        admin_review.save_draft(self.db, self.admin, "documents", self.doc_no, {"items": [DOC]})
        self.assertIn(self.doc_no, listed("documents", "2030-06-01 18:00:01"))  # DRAFT 는 마감 뒤에도 보임

    def test_documents_flow(self):
        listed = {r["notice_no"]: r for r in admin_review.list_reviews(self.db, self.admin, "documents")["reviews"]}
        self.assertEqual(listed[self.doc_no]["status"], "TODO")
        self.assertTrue(self.required()["under_review"])  # 사용자: 관리자 검토 중
        with self.assertRaises(admin_review.ReviewError):  # 없는 단계
            admin_review.save_draft(self.db, self.admin, "documents", self.doc_no, {"items": [{**DOC, "stage": "X"}]})
        with self.assertRaises(admin_review.ReviewError):  # 다른 공고 첨부
            admin_review.save_draft(self.db, self.admin, "documents", self.doc_no,
                                    {"items": [{**DOC, "source_attachment_id": -1}]})
        r = admin_review.save_draft(self.db, self.admin, "documents", self.doc_no,
                                    {"items": [{**DOC, "source_attachment_id": self.att}]})
        self.assertEqual((r["status"], len(r["draft"]), r["live"]), ("DRAFT", 1, []))
        self.assertEqual(self.required()["items"], [])  # 저장만 하면 아직 안 보임
        r = admin_review.publish(self.db, self.admin, "documents", self.doc_no)
        self.assertEqual(r["status"], "PUBLISHED")
        req = self.required()
        self.assertFalse(req["under_review"])
        self.assertEqual([(i["name"], i["updated_by"], i["verification_status"]) for i in req["items"]],
                         [("사업자등록증 사본", "USER", "VERIFIED")])
        # 반영 후 다시 고쳐 저장 → DRAFT, 다시 반영할 때까지 이전 목록이 보임
        admin_review.save_draft(self.db, self.admin, "documents", self.doc_no, {"items": [DOC, {**DOC, "name": "등기부"}]})
        self.assertEqual(len(self.required()["items"]), 1)
        # 규칙 재실행이 관리자 반영 목록을 덮어쓰지 않음
        self.db.execute("UPDATE notice_analysis_cache SET document_version='old' WHERE notice_no=?", (self.doc_no,))
        self.assertEqual(analyze_documents.analyze_notice(self.db, self.doc_no)["status"], "kept")

    def test_rules_flow(self):
        no = self.rule_no
        self.assertIn(no, [r["notice_no"] for r in admin_review.list_reviews(self.db, self.admin, "rules")["reviews"]])
        with self.assertRaises(admin_review.ReviewError):  # 상위 행이 뒤에 있음
            admin_review.save_draft(self.db, self.admin, "rules", no, {"items": [{**RULES[2], "parent_position": 1}]})
        with self.assertRaises(admin_review.ReviewError):  # 저장 전 반영
            admin_review.publish(self.db, self.admin, "rules", no)
        admin_review.save_draft(self.db, self.admin, "rules", no, {"items": RULES})
        self.assertEqual(scoring.calculate(self.db, no, {})["items"], [])  # 반영 전: 배점 없음
        admin_review.publish(self.db, self.admin, "rules", no)
        rows = self.db.execute("SELECT item_name, parent_id, updated_by, verification_status FROM evaluation_rule "
                               "WHERE notice_no=? ORDER BY position", (no,)).fetchall()
        self.assertEqual([(r[0], r[2], r[3]) for r in rows][0], ("낙찰자 결정 기준점수", "USER", "VERIFIED"))
        self.assertIsNotNone(rows[2][1])  # 시공경험 → 수행능력 아래
        self.assertGreater(len(scoring.calculate(self.db, no, {})["items"]), 0)
        # 배점 규칙 재실행도 관리자 반영 공고는 그대로
        extract_evaluation_rules.insert(self.db, [extract_evaluation_rules.extract_notice(self.db, no)], "now", True)
        self.assertEqual(self.db.execute("SELECT count(*) FROM evaluation_rule WHERE notice_no=?", (no,)).fetchone()[0], 3)

    def test_export_and_import(self):
        out = Path(self.tmp) / "export"
        self.assertGreater(admin_review.export(self.db, "rules", out), 0)
        data = json.loads((out / f"{self.rule_no}.json").read_text(encoding="utf-8"))
        self.assertTrue(any(d["doc_kind"] == "CRITERIA" for d in data["documents"]))
        draft = Path(self.tmp) / "draft.json"  # ai/llm_evaluation.py 가 쓰는 파일 모양
        draft.write_text(json.dumps({"notice_no": self.rule_no, "mode": "FULL", "source_version": data["source_version"],
                                     "result": {"issues": [], "rows": RULES}}), encoding="utf-8")
        done, failed = admin_review.import_drafts(self.db, "rules", [draft])
        self.assertEqual((done, failed), ([self.rule_no], []))
        r = admin_review.get_review(self.db, self.admin, "rules", self.rule_no)
        self.assertEqual((r["status"], r["draft_source"], len(r["draft"])), ("DRAFT", "LLM", 3))


if __name__ == "__main__":
    unittest.main()
