"""미승인 파서 결과의 공개 차단 (#140). 원본 DB와 LLM 호출 없이 검증한다."""
import sqlite3
import unittest
from unittest.mock import Mock, patch

from ai import qna
from backend import admin_review, briefing, llm_drafts, notices_api, scoring, uploaded_criteria
from backend.db.init_db import init_db


class ReviewPublicationTest(unittest.TestCase):
    def setUp(self):
        # 여기서는 공개·검토 흐름만 본다. 버전 없는 요청 거부는 tests/test_source_race.py
        versions = patch.object(admin_review, "REQUIRE_VERSIONS", False)
        versions.start()
        self.addCleanup(versions.stop)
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
        self.assertIsNone(notices_api.get_evaluation(self.db, "N1")["review_reason"])  # 처음 확인 중 (정정 아님)
        self.assertIsNone(notices_api._required_documents(self.db, "N1")["review_reason"])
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

    def test_legacy_documents_keep_policy_but_incomplete_rules_are_hidden(self):
        self.db.execute("UPDATE bid_notice SET first_seen_at='2026-12-01T09:00:00+09:00'")
        self.assertEqual(len(notices_api._required_documents(self.db, "N1")["items"]), 1)
        self.assertEqual(notices_api.get_evaluation(self.db, "N1")["rules"], [])
        for kind in ("documents", "rules"):
            self.run_state(kind, "FAILED")
        self.assert_hidden()

    def complete_rules(self):
        self.db.execute("UPDATE bid_document_content SET rule_extracted=1")
        self.db.execute("UPDATE evaluation_rule SET attachment_id=1, "
                        "source_sha256=(SELECT sha256 FROM bid_attachment WHERE id=1)")
        self.db.execute("UPDATE bid_notice SET attend_req_close_at='2099-01-01 18:00:00'")

    def test_complete_rules_are_public_and_never_call_llm(self):
        self.complete_rules()
        self.assertTrue(admin_review.rules_complete(self.db, "N1"))
        self.assertEqual(notices_api.get_evaluation(self.db, "N1")["summary"]["pass_score"], 95)
        self.assertEqual(len(list(qna.evaluation_rows(self.db, "N1"))), 1)
        self.assertTrue(any(e["kind"] == "evaluation" for e in briefing.evidence(self.db, "N1")[0]))
        self.assertEqual(notices_api._required_documents(self.db, "N1")["items"], [])
        for options in ({}, {"all_notices": True}, {"notices": {"N1"}}):
            with self.subTest(options=options):
                caller = Mock(side_effect=AssertionError("완전 추출은 LLM 호출 금지"))
                out = llm_drafts.run(self.db, {"rules": (caller, "rows")}, now="2000-01-01",
                                     log=lambda _: None, **options)
                caller.assert_not_called()
                self.assertEqual(out["rules"]["saved"], [])
        self.assertEqual(self.db.execute("SELECT count(*) FROM llm_draft_run").fetchone()[0], 0)

    def test_complete_rules_with_old_llm_draft_still_show_parser_copy(self):
        self.complete_rules()
        self.run_state("rules", "FAILED")
        admin_review.save_draft(self.db, {"is_admin": True}, "rules", "N1", {"items": [
            {"category": "PASS_SCORE", "item_name": "초안", "rule_type": "THRESHOLD",
             "parameters": {"pass_score": 90}}]})
        self.assertEqual(notices_api.get_evaluation(self.db, "N1")["summary"]["pass_score"], 95)
        review = admin_review.get_review(self.db, {"is_admin": True}, "rules", "N1")
        self.assertEqual(review["draft"][0]["parameters"]["pass_score"], 90)
        self.assertEqual(review["live"][0]["parameters"]["pass_score"], 95)

    def test_partial_unknown_stale_or_nonparser_rules_are_not_complete(self):
        self.complete_rules()
        for value in (0, None):
            with self.subTest(flag=value):
                self.db.execute("UPDATE bid_document_content SET rule_extracted=?", (value,))
                self.assertFalse(admin_review.rules_complete(self.db, "N1"))
                self.assert_hidden()
        self.db.execute("UPDATE bid_document_content SET rule_extracted=1")
        self.db.execute("UPDATE evaluation_rule SET verification_status='REVIEW'")
        self.assert_hidden()
        self.db.execute("UPDATE evaluation_rule SET verification_status='VERIFIED', updated_by='LLM'")
        self.assert_hidden()
        self.db.execute("UPDATE evaluation_rule SET updated_by='PARSER'")
        self.db.execute("UPDATE bid_attachment SET sha256='changed'")
        self.assert_hidden()
        self.db.execute("DELETE FROM evaluation_rule")
        self.assertFalse(admin_review.rules_complete(self.db, "N1"))

    def test_old_partial_rules_are_automatic_llm_targets(self):
        self.db.execute("UPDATE bid_notice SET first_seen_at='2026-12-01T09:00:00+09:00', "
                        "attend_req_close_at='2099-01-01 18:00:00'")
        self.assertEqual([r["notice_no"] for r in llm_drafts.targets(self.db, "rules", "2000-01-01")], ["N1"])
        self.assertEqual(llm_drafts.targets(self.db, "documents", "2000-01-01"), [])

    def test_correction_after_publish_returns_both_kinds_to_review(self):
        """정정으로 첨부가 바뀌면 이미 반영한 공고도 다시 검토·AI 초안 대상 (반영 이력은 남김).
        AI 실행 이력 없이 관리자가 직접 반영한 옛 공고도 새 규칙 결과가 승인 없이 보이면 안 된다"""
        from backend.collector.collect import invalidate_edited_documents, invalidate_edited_rules
        self.db.execute("UPDATE bid_notice SET first_seen_at='2026-12-01T09:00:00+09:00', "
                        "attend_req_close_at='2099-01-01 18:00:00'")
        user = {"is_admin": True}
        doc = {"stage": "BASIC", "name": "승인 서류", "requirement_type": "REQUIRED"}
        rule = {"category": "PASS_SCORE", "item_name": "승인 기준점수", "rule_type": "THRESHOLD",
                "parameters": {"pass_score": 90}}
        for kind, item in (("documents", doc), ("rules", rule)):
            admin_review.save_draft(self.db, user, kind, "N1", {"items": [item]})
            admin_review.publish(self.db, user, kind, "N1")
            self.assertEqual(llm_drafts.targets(self.db, kind, "2000-01-01"), [])
        self.assertEqual(notices_api._required_documents(self.db, "N1")["items"][0]["name"], "승인 서류")

        self.assertGreater(invalidate_edited_rules(self.db, "N1"), 0)
        self.assertGreater(invalidate_edited_documents(self.db, "N1"), 0)
        self.db.execute("UPDATE bid_notice SET source_changed_at='now' WHERE notice_no='N1'")  # 수집기가 남기는 정정 표시
        # 새 원문으로 규칙이 다시 돈 결과 (일부 추출)
        self.db.execute("""INSERT INTO required_document_item (notice_no,stage,position,name,requirement_type,updated_by)
            VALUES ('N1','BASIC',1,'새 규칙 서류','REQUIRED','PARSER')""")
        self.db.execute("""INSERT INTO evaluation_rule (notice_no,position,category,item_name,rule_type,parameters,
            verification_status,updated_by,extracted_at,updated_at) VALUES ('N1',1,'PASS_SCORE','기준점수','THRESHOLD',
            '{"pass_score":95}','REVIEW','PARSER','now','now')""")

        self.assertEqual(self.db.execute("SELECT count(*) FROM admin_review WHERE reopened_at IS NOT NULL "
                                         "AND published_at IS NULL").fetchone()[0], 2)
        self.assertEqual(self.db.execute("SELECT count(*) FROM admin_review_publish").fetchone()[0], 2)
        self.assertEqual(self.db.execute("SELECT count(*) FROM llm_draft_run").fetchone()[0], 0)
        self.assert_hidden()
        self.assertEqual(notices_api._required_documents(self.db, "N1")["review_reason"], "corrected")
        self.assertEqual(notices_api.get_evaluation(self.db, "N1")["review_reason"], "corrected")
        for kind in ("documents", "rules"):
            with self.subTest(kind=kind):
                self.assertEqual([r["notice_no"] for r in llm_drafts.targets(self.db, kind, "2000-01-01")], ["N1"])
                listed = admin_review.list_reviews(self.db, user, kind, "2000-01-01")["reviews"]
                self.assertEqual([(r["notice_no"], r["status"]) for r in listed], [("N1", "TODO")])
        # AI 초안이나 관리자 저장이 들어오면 다시 검토 표시가 풀려 AI 를 또 부르지 않는다
        admin_review.save_draft(self.db, llm_drafts.SYSTEM, "documents", "N1", {"items": [doc], "source_version": admin_review.source_fingerprint(self.db, "N1")},
                                source="LLM")
        self.assertEqual(llm_drafts.targets(self.db, "documents", "2000-01-01"), [])
        self.assert_hidden()  # 반영 전까지는 계속 숨김

    def reopen_published_rules(self):
        from backend.collector.collect import reopen_review
        self.db.execute("UPDATE bid_notice SET attend_req_close_at='2099-01-01 18:00:00'")
        self.db.execute("INSERT INTO app_user (user_id, email, created_at, updated_at) VALUES ('admin1', 'admin@example.test', 'now', 'now')")
        user = {"is_admin": True, "user_id": "admin1"}
        rule = {"category": "PASS_SCORE", "item_name": "승인 기준점수", "rule_type": "THRESHOLD",
                "parameters": {"pass_score": 90}}
        self.run_state("rules", "DONE")
        admin_review.save_draft(self.db, user, "rules", "N1", {"items": [rule]})
        admin_review.publish(self.db, user, "rules", "N1")
        self.old_version = admin_review.get_review(self.db, user, "rules", "N1")["source_version"]  # 정정 전에 연 화면
        self.db.execute("UPDATE bid_attachment SET sha256='h2' WHERE id=1")  # 정정공고: 기준서가 바뀜
        self.db.execute("DELETE FROM evaluation_rule")  # 정정 → 관리자 행 삭제, 새 원문으로 파서가 다시 넣음
        self.db.execute("""INSERT INTO evaluation_rule (notice_no,position,category,item_name,rule_type,parameters,
            verification_status,updated_by,extracted_at,updated_at) VALUES ('N1',1,'PASS_SCORE','기준점수','THRESHOLD',
            '{"pass_score":95}','VERIFIED','PARSER','now','now')""")
        reopen_review(self.db, "N1", "rules")
        self.db.execute("UPDATE bid_notice SET source_changed_at='now' WHERE notice_no='N1'")  # 수집기가 남기는 정정 표시
        return user, rule

    def test_corrected_ai_draft_is_not_published_without_admin_check(self):
        """정정 뒤 AI 초안이 들어와 '다시 검토' 표시가 풀려도, 정정 전에 열어 둔 화면에서 저장·반영하면 안 된다.
        AI 초안은 관리자가 확인(새 화면에서 열거나 'AI 초안 불러오기')한 뒤에만 반영"""
        user, rule = self.reopen_published_rules()
        admin_review.save_draft(self.db, llm_drafts.SYSTEM, "rules", "N1",
                                {"items": [{**rule, "item_name": "AI 새 초안"}], "source_version": admin_review.source_fingerprint(self.db, "N1")},
                                source="LLM")
        self.assertIsNone(self.db.execute("SELECT reopened_at FROM admin_review WHERE kind='rules'").fetchone()[0])
        for body in ({"items": [rule]}, {"items": [rule], "source_version": self.old_version}):  # 옛 탭에서 저장
            with self.subTest(save=sorted(body)), self.assertRaises(admin_review.ReviewError):
                admin_review.save_draft(self.db, user, "rules", "N1", body)
        for body in (None, {"source_version": self.old_version}):  # 옛 탭에서 바로 반영 (AI 초안을 안 봄)
            with self.subTest(publish=body), self.assertRaises(admin_review.ReviewError):
                admin_review.publish(self.db, user, "rules", "N1", body)
        self.assert_hidden()
        opened = admin_review.get_review(self.db, user, "rules", "N1")  # 새 화면에서 AI 초안을 열어 본다
        admin_review.save_draft(self.db, llm_drafts.SYSTEM, "rules", "N1",  # 그사이 AI 초안이 또 바뀌면
                                {"items": [{**rule, "item_name": "AI 다른 초안"}], "source_version": admin_review.source_fingerprint(self.db, "N1")},
                                source="LLM")
        with self.assertRaises(admin_review.ReviewError):
            admin_review.publish(self.db, user, "rules", "N1",
                                 {"source_version": opened["source_version"], "draft_version": opened["draft_version"]})
        self.assert_hidden()
        opened = admin_review.get_review(self.db, user, "rules", "N1")
        admin_review.publish(self.db, user, "rules", "N1",
                             {"source_version": opened["source_version"], "draft_version": opened["draft_version"]})
        self.assertEqual(notices_api.get_evaluation(self.db, "N1")["summary"]["pass_score"], 90)

    def test_corrected_publish_needs_both_versions(self):
        """정정공고 반영: 원문·초안 버전이 둘 다 있고 지금과 같아야 한다. 누가 마지막에 저장했는지로 판단하지 않는다
        (다른 탭에서 'AI 초안 불러오기'로 바뀐 초안을 이전 화면에서 반영하면 안 된다)"""
        user, rule = self.reopen_published_rules()
        old_screen = admin_review.get_review(self.db, user, "rules", "N1")  # 정정 뒤 연 화면
        admin_review.save_draft(self.db, user, "rules", "N1", {
            "items": [{**rule, "item_name": "다른 탭 초안"}], "source_version": old_screen["source_version"]},
                                source="LLM")  # 다른 탭에서 AI 초안 불러오기 (restore 와 같은 저장)
        opened = admin_review.get_review(self.db, user, "rules", "N1")
        for body in (None, {"source_version": opened["source_version"]},  # 버전 누락
                     {"draft_version": opened["draft_version"]},
                     {"source_version": old_screen["source_version"], "draft_version": old_screen["draft_version"]}):
            with self.subTest(body=body), self.assertRaises(admin_review.ReviewError):
                admin_review.publish(self.db, user, "rules", "N1", body)
        self.assert_hidden()
        admin_review.publish(self.db, user, "rules", "N1",
                             {"source_version": opened["source_version"], "draft_version": opened["draft_version"]})
        self.assertEqual(notices_api.get_evaluation(self.db, "N1")["summary"]["pass_score"], 90)

    def test_uncorrected_publish_checks_versions_when_sent(self):
        """정정 아닌 공고도 보낸 초안 버전이 지금과 다르면 반영하지 않는다"""
        user = {"is_admin": True}
        rule = {"category": "PASS_SCORE", "item_name": "기준점수", "rule_type": "THRESHOLD",
                "parameters": {"pass_score": 90}}
        admin_review.save_draft(self.db, user, "rules", "N1", {"items": [rule]})
        opened = admin_review.get_review(self.db, user, "rules", "N1")
        admin_review.save_draft(self.db, user, "rules", "N1", {"items": [{**rule, "item_name": "다른 탭"}]})
        with self.assertRaises(admin_review.ReviewError):
            admin_review.publish(self.db, user, "rules", "N1", {"draft_version": opened["draft_version"]})
        current = admin_review.get_review(self.db, user, "rules", "N1")
        admin_review.publish(self.db, user, "rules", "N1", {"draft_version": current["draft_version"]})

    def test_corrected_notice_without_review_row_needs_source_version(self):
        """정정 전에 검토한 적 없는 공고도 정정됐으면 버전 없는 관리자 저장을 거부"""
        user = {"is_admin": True}
        rule = {"category": "PASS_SCORE", "item_name": "기준점수", "rule_type": "THRESHOLD",
                "parameters": {"pass_score": 90}}
        self.db.execute("UPDATE bid_notice SET source_changed_at='now' WHERE notice_no='N1'")
        with self.assertRaises(admin_review.ReviewError):
            admin_review.save_draft(self.db, user, "rules", "N1", {"items": [rule]})
        version = admin_review.get_review(self.db, user, "rules", "N1")["source_version"]
        admin_review.save_draft(self.db, user, "rules", "N1", {"items": [rule], "source_version": version})

    def test_reopened_notice_that_now_publishes_directly_leaves_review_list(self):
        """정정 뒤 완전 추출이면 '다시 검토'를 지우고, 예전 AI 실행 기록만으로 목록에 남지 않는다"""
        from backend.collector.collect import settle_reopened
        user, _ = self.reopen_published_rules()
        settle_reopened(self.db, "N1")  # 아직 일부 추출 → 그대로 다시 검토
        self.assertEqual(admin_review.list_reviews(self.db, user, "rules", "2000-01-01")["reviews"][0]["status"], "TODO")
        self.complete_rules()
        settle_reopened(self.db, "N1")
        self.assertIsNone(self.db.execute("SELECT 1 FROM admin_review WHERE kind='rules'").fetchone())
        self.assertEqual(self.db.execute("SELECT count(*) FROM admin_review_publish").fetchone()[0], 1)
        self.assertEqual(admin_review.list_reviews(self.db, user, "rules", "2000-01-01")["reviews"], [])
        self.assertEqual(notices_api.get_evaluation(self.db, "N1")["summary"]["pass_score"], 95)
        with patch("backend.document_sets.for_notice", return_value={"mode": "LIST"}):
            self.run_state("documents", "DONE")
            self.assertEqual(admin_review.list_reviews(self.db, user, "documents", "2000-01-01")["reviews"], [])

    def test_reopened_review_cannot_publish_pre_correction_draft(self):
        """정정 전 초안은 반영 거부, 새로 저장하면 반영 가능"""
        user, rule = self.reopen_published_rules()
        with self.assertRaises(admin_review.ReviewError):
            admin_review.publish(self.db, user, "rules", "N1")
        self.assertEqual(notices_api.get_evaluation(self.db, "N1")["review_reason"], "corrected")
        reopened = admin_review.get_review(self.db, user, "rules", "N1")  # 새 탭에서 연다
        self.assertTrue(reopened["draft_outdated"])  # 편집기에 남은 초안은 정정 전 원문으로 쓴 것
        new_version = reopened["source_version"]
        self.assertNotEqual(new_version, self.old_version)
        for body in ({"items": [rule], "source_version": self.old_version},  # 정정 전에 열어 둔 탭에서 저장
                     {"items": [rule]}):  # 버전을 안 보내는 화면 (다시 검토 중인 공고는 거부)
            with self.subTest(body=sorted(body)), self.assertRaises(admin_review.ReviewError):
                admin_review.save_draft(self.db, user, "rules", "N1", body)
        self.assert_hidden()
        admin_review.save_draft(self.db, user, "rules", "N1",
                                {"items": [{**rule, "item_name": "새 기준점수"}], "source_version": new_version})
        opened = admin_review.get_review(self.db, user, "rules", "N1")
        self.assertFalse(opened["draft_outdated"])  # 새 원문으로 다시 저장한 초안
        admin_review.publish(self.db, user, "rules", "N1",
                             {"source_version": opened["source_version"], "draft_version": opened["draft_version"]})
        self.assertEqual(notices_api.get_evaluation(self.db, "N1")["summary"]["pass_score"], 90)

    def test_ai_draft_is_not_saved_when_source_or_admin_changed_during_call(self):
        """AI 를 부르는 동안 정정공고가 들어오거나 관리자가 먼저 저장하면 초안을 넣지 않는다"""
        user, rule = self.reopen_published_rules()
        ai_row = {**rule, "item_name": "AI 기준점수"}

        def correction(db, no):
            db.execute("UPDATE bid_attachment SET sha256='new' WHERE notice_no=?", (no,))
            return {"status": "ready", "rows": [ai_row]}

        def admin_first(db, no):
            version = admin_review.get_review(db, user, "rules", no)["source_version"]
            admin_review.save_draft(db, user, "rules", no, {"items": [{**rule, "item_name": "관리자 편집"}],
                                                            "source_version": version})
            return {"status": "ready", "rows": [ai_row]}

        for drafter, status in ((correction, "source_changed"), (admin_first, "admin_saved")):
            with self.subTest(status=status):
                if status == "admin_saved":
                    self.db.execute("UPDATE admin_review SET reopened_at='now'")
                res = llm_drafts.run(self.db, {"rules": (drafter, "rows")}, now="2000-01-01 00:00:00",
                                     log=lambda *_: None)["rules"]
                self.assertEqual(res["saved"], [])
                last = self.db.execute("SELECT state, ai_status FROM llm_draft_run ORDER BY id DESC LIMIT 1").fetchone()
                self.assertEqual(tuple(last), ("FAILED", status))
                finished = self.db.execute("SELECT finished_at FROM llm_draft_run ORDER BY id DESC LIMIT 1").fetchone()[0]
                today = llm_drafts.datetime.fromisoformat(finished).astimezone(admin_review.KST).strftime("%Y-%m-%d")
                # 원문이 바뀐 실패는 같은 날 새 원문으로 다시 시도, 그 밖의 실패는 다음 날
                self.assertEqual(llm_drafts._failed_today(self.db, "rules", "N1", today), status != "source_changed")
                draft = admin_review.get_review(self.db, user, "rules", "N1")["draft"]
                self.assertNotIn("AI 기준점수", [d["item_name"] for d in draft])
        self.assertEqual(admin_review.get_review(self.db, user, "rules", "N1")["draft"][0]["item_name"], "관리자 편집")

    def test_failure_on_a_replaced_source_does_not_block_todays_retry(self):
        today = llm_drafts.datetime.now(admin_review.KST).strftime("%Y-%m-%d")
        for sha, status in enumerate(("error", "empty", "save_failed", "source_changed")):
            with self.subTest(status=status):
                run_id = llm_drafts._new_run(self.db, "rules", "N1", "RUNNING")
                llm_drafts._update_run(self.db, run_id, "FAILED", ai_status=status)
                if status != "source_changed":  # 원문이 그대로면 다음 날
                    self.assertTrue(llm_drafts._failed_today(self.db, "rules", "N1", today))
                self.db.execute("UPDATE bid_attachment SET sha256=?", (f"new-{sha}",))
                self.assertFalse(llm_drafts._failed_today(self.db, "rules", "N1", today))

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
