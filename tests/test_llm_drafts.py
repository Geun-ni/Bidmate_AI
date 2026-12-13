"""매일 수집 끝 AI 초안 → 관리자 검토 임시 저장 (backend/llm_drafts.py). AI 함수는 가짜로 바꿔 끼운다.

    python -m unittest tests.test_llm_drafts -v
"""
import json
import shutil
import sqlite3
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from unittest import mock

from backend import admin_review, llm_drafts, notices_api
from backend.db.init_db import DEFAULT_DB_PATH, init_db

READABLE = f"""SELECT a.notice_no FROM bid_attachment a JOIN bid_document_content c ON c.attachment_id = a.id
              WHERE c.read_status = 'SUCCESS' AND trim(coalesce(c.text, '')) <> '' AND a.doc_kind IN ('NOTICE', 'CRITERIA')
                AND a.notice_no NOT IN (SELECT n.notice_no FROM bid_notice n WHERE {admin_review.PQ_SQL})  -- PQ 는 검토·초안 대상이 아니다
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
                self.db.execute("UPDATE bid_notice SET notice_doc_found=1, criteria_doc_found=1 WHERE notice_no=?", (no,))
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

    def runs(self, no):
        return [tuple(r) for r in self.db.execute("SELECT kind, state FROM llm_draft_run WHERE notice_no=? ORDER BY id",
                                                  (no,))]

    def drafts_ok(self):
        doc = {"stage": "BASIC", "name": "사업자등록증 사본", "requirement_type": "REQUIRED"}
        row = {"category": "PASS_SCORE", "item_name": "기준점수", "rule_type": "THRESHOLD",
               "parameters": {"pass_score": 95}}
        return self.drafters(lambda no: {"items": [doc], "issues": []}, lambda no: {"rows": [row], "issues": []})

    def test_pending_attachment_waits_then_drafts_same_day(self):  # 12-11 PR #164: 당일 공고는 첨부 미확인(NULL)
        with self.db:  # 투찰제한 조회는 성공(수집 시각 있음), 기준서는 아직 못 받음
            self.db.execute("""UPDATE bid_notice SET last_collected_at='2000-01-01T09:00:00+09:00',
                               notice_doc_found=1, criteria_doc_found=NULL WHERE notice_no=?""", (self.empty,))
        out = llm_drafts.run(self.db, self.drafts_ok(), now="2000-01-01 10:00:00", log=lambda s: None)
        self.assertIn(self.empty, out["documents"]["pending"])
        self.assertIn(self.empty, out["rules"]["pending"])
        self.assertNotIn(self.empty, out["documents"]["skipped"])
        self.assertEqual(self.runs(self.empty), [])  # 실패 기록 없음
        self.assertNotIn(("documents", self.empty), self.calls)
        with self.db:  # 같은 날 2차 수집: 원문이 들어오고 확보 여부가 1
            self.db.execute("""UPDATE bid_document_content SET text='본문' WHERE attachment_id IN
                               (SELECT id FROM bid_attachment WHERE notice_no=?)""", (self.empty,))
            self.db.execute("UPDATE bid_notice SET criteria_doc_found=1 WHERE notice_no=?", (self.empty,))
        out = llm_drafts.run(self.db, self.drafts_ok(), now="2000-01-01 14:00:00", log=lambda s: None)
        self.assertIn(self.empty, out["documents"]["saved"])
        self.assertIn(self.empty, out["rules"]["saved"])
        self.assertEqual(sorted(self.runs(self.empty)), [("documents", "DONE"), ("rules", "DONE")])
        self.assertEqual(admin_review.get_review(self.db, llm_drafts.SYSTEM, "documents", self.empty)["status"], "DRAFT")

    def test_readable_without_collected_at_still_drafts(self):  # 공식 API 로 원문을 받은 뒤 SRM 이 중단된 공고
        with self.db:
            self.db.execute("""UPDATE bid_notice SET last_collected_at=NULL, notice_doc_found=NULL,
                               criteria_doc_found=NULL WHERE notice_no=?""", (self.ok,))
        out = llm_drafts.run(self.db, self.drafts_ok(), now="2000-01-01", log=lambda s: None)
        self.assertIn(self.ok, out["documents"]["saved"])
        self.assertIn(self.ok, out["rules"]["saved"])

    def test_confirmed_missing_is_not_ai_failure(self):  # 확보 여부가 확인됐는데(0·1) 원문이 없어도 AI 실패로 안 남김 (#181)
        with self.db:
            self.db.execute("UPDATE bid_notice SET notice_doc_found=1, criteria_doc_found=0 WHERE notice_no=?",
                            (self.empty,))
        out = llm_drafts.run(self.db, self.drafts_ok(), now="2000-01-01", log=lambda s: None)
        self.assertIn(self.empty, out["documents"]["skipped"])
        self.assertEqual(self.runs(self.empty), [])
        self.assertNotIn(("documents", self.empty), self.calls)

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


@unittest.skipUnless(DEFAULT_DB_PATH.exists(), "수집 DB 없음")
class FullDraftTest(unittest.TestCase):
    """#140: 규칙 행이 있어도 전체 초안, 실행 이력(최초 응답)·진행 상태, 반영 기록"""

    def setUp(self):
        # 여기서는 AI 초안·이력 흐름만 본다. 버전 없는 요청 거부는 tests/test_source_race.py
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
        # 규칙으로 서류·배점을 이미 만든 공고 두 건 (예전 기준이면 AI 대상이 아님)
        nos = [r[0] for r in self.db.execute(READABLE.replace("GROUP BY", """AND EXISTS (SELECT 1 FROM evaluation_rule e
                   WHERE e.notice_no=a.notice_no) GROUP BY""") + " LIMIT 2")]
        self.new, self.old = nos
        with self.db:
            for no in nos:  # 규칙이 만든 제출서류 1개
                self.db.execute("DELETE FROM required_document_item WHERE notice_no=?", (no,))
                self.db.execute("""INSERT INTO required_document_item (notice_no, stage, position, name, requirement_type,
                                   updated_by) VALUES (?, 'BASIC', 1, '입찰참가신청서', 'REQUIRED', 'PARSER')""", (no,))
            self.db.execute("DELETE FROM admin_review WHERE notice_no IN (?, ?)", nos)
            self.db.execute("UPDATE llm_draft_policy SET full_draft_since='2026-12-10T15:00:00+09:00'")
            self.db.execute("UPDATE bid_notice SET attend_req_close_at='2001-01-01 18:00:00', first_seen_at=? "
                            "WHERE notice_no=?", ("2026-12-10T16:00:00+09:00", self.new))  # 적용 뒤 처음 본 공고
            self.db.execute("UPDATE bid_notice SET attend_req_close_at='2001-01-01 18:00:00', first_seen_at=? "
                            "WHERE notice_no=?", ("2026-12-01T09:00:00+09:00", self.old))  # 적용 전 공고
        self.att = self.db.execute("SELECT id FROM bid_attachment WHERE notice_no=? AND doc_kind='NOTICE'",
                                   (self.new,)).fetchone()[0]
        self.parser_docs = admin_review._live(self.db, "documents", self.new)
        self.calls = []

    def tearDown(self):
        self.db.close()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def doc(self, name="사업자등록증 사본"):
        return {"stage": "BASIC", "name": name, "requirement_type": "REQUIRED", "source_attachment_id": self.att}

    def full(self, no, items, status="ready", key="items"):
        return {"notice_no": no, "status": status, key: items, "original_result": {key: items + [{"name": "버린 항목"}]},
                "issues": ["확인 필요"], "validation_errors": ["버린 항목: 근거 없음"], "reason": None,
                "model": "m", "response_id": "resp-1", "prompt_version": "p1", "document_version": "d1",
                "attachment_ids": [self.att]}

    def run_docs(self, fn, **kw):
        def call(db, no):
            self.calls.append(no)
            return fn(db, no)
        return llm_drafts.run(self.db, {"documents": (call, "items")}, now="2000-01-01", log=lambda s: None, **kw)

    def runs(self, no):
        return self.db.execute("SELECT * FROM llm_draft_run WHERE notice_no=? AND kind='documents' ORDER BY id",
                               (no,)).fetchall()

    def test_targets_new_notices_only_unless_all(self):
        self.run_docs(lambda db, no: None)
        self.assertIn(self.new, self.calls)        # 규칙 행이 있어도 전체 초안 대상
        self.assertNotIn(self.old, self.calls)     # 적용 전 공고는 자동으로 안 돈다
        self.calls.clear()
        self.run_docs(lambda db, no: None, all_notices=True)
        self.assertIn(self.old, self.calls)

    def test_fixed_list_types_are_not_document_targets(self):
        from unittest import mock
        with mock.patch.object(llm_drafts.document_sets, "for_notice", return_value={"mode": "LIST"}):
            self.run_docs(lambda db, no: None, all_notices=True)
            self.assertEqual(self.calls, [])                                   # 등록 유형 목록이 나가면 AI 초안 안 만듦
            self.assertFalse(llm_drafts.keeps_list(self.db, "rules", self.new))  # 배점은 그대로 대상

    def test_type_without_list_is_document_target(self):
        """등록 유형이어도 그 구간에 목록이 없으면(배전공사 50억 이상 등) 대상으로 남는다"""
        from unittest import mock
        for mode in ("EVALUATION", "GUIDE"):
            self.calls.clear()
            with mock.patch.object(llm_drafts.document_sets, "for_notice", return_value={"mode": mode}):
                self.run_docs(lambda db, no: None, all_notices=True)
            self.assertIn(self.new, self.calls, mode)

    def test_states_and_original_result(self):
        seen = {}

        def draft(db, no):
            seen["running"] = admin_review.llm_state(db, "documents", no)["state"]
            return self.full(no, [self.doc()])
        out = self.run_docs(draft, notices={self.new})
        self.assertEqual(out["documents"]["saved"], [self.new])
        self.assertEqual(seen["running"], "RUNNING")
        (run,) = self.runs(self.new)
        self.assertEqual((run["state"], run["ai_status"], run["response_id"]), ("DONE", "ready", "resp-1"))
        self.assertEqual(len(json.loads(run["original_result"])["items"]), 2)  # 검증 전 응답 그대로
        self.assertEqual(json.loads(run["items"])[0]["name"], "사업자등록증 사본")
        review = admin_review.get_review(self.db, llm_drafts.SYSTEM, "documents", self.new)
        self.assertEqual((review["status"], review["llm"]["state"], review["llm"]["validation_errors"]),
                         ("DRAFT", "DONE", ["버린 항목: 근거 없음"]))
        listed = {r["notice_no"]: r for r in admin_review.list_reviews(
            self.db, llm_drafts.SYSTEM, "documents", "2000-01-01")["reviews"]}
        self.assertEqual(listed[self.new]["llm"]["state"], "DONE")
        # 미승인 파서 결과는 관리자에게만 남고 공개 목록에서는 숨긴다 (#140).
        self.assertEqual([d["name"] for d in self.parser_docs], ["입찰참가신청서"])
        self.assertEqual(notices_api._required_documents(self.db, self.new)["items"], [])
        self.assertTrue(notices_api._required_documents(self.db, self.new)["under_review"])

    def test_empty_and_failures_are_not_done(self):
        out = self.run_docs(lambda db, no: self.full(no, [], status="empty") | {"reason": "Model returned no items"},
                            notices={self.new})
        self.assertEqual(out["documents"]["saved"], [])
        self.run_docs(lambda db, no: self.full(no, []), notices={self.new})                 # ready 인데 0개
        self.run_docs(lambda db, no: self.full(no, [{"name": "x"}]), notices={self.new})    # 저장 검사 거절
        self.assertEqual([(r["state"], r["ai_status"]) for r in self.runs(self.new)],
                         [("FAILED", "empty"), ("FAILED", "empty"), ("FAILED", "save_failed")])
        self.assertEqual(admin_review.get_review(self.db, llm_drafts.SYSTEM, "documents", self.new)["status"], "TODO")
        self.assertEqual(self.runs(self.new)[0]["original_result"] is not None, True)

    def test_failed_today_waits_until_next_day(self):
        today = datetime.now(admin_review.KST).strftime("%Y-%m-%d")
        with self.db:
            self.db.execute("UPDATE bid_notice SET attend_req_close_at='9999-01-01 18:00:00' WHERE notice_no=?",
                            (self.new,))
        run = lambda **kw: llm_drafts.run(self.db, {"documents": (lambda db, no: self.calls.append(no), "items")},
                                         now=today + " 09:00:00", log=lambda s: None, **kw)
        run()
        self.assertIn(self.new, self.calls)
        self.calls.clear()
        run()                                     # 같은 날: 다시 안 부름
        self.assertNotIn(self.new, self.calls)
        run(notices={self.new})                   # 직접 지정하면 부름
        self.assertIn(self.new, self.calls)

    def test_publish_history_keeps_llm_run(self):
        self.run_docs(lambda db, no: self.full(no, [self.doc()]), notices={self.new})
        run_id = self.runs(self.new)[0]["id"]
        admin = {"is_admin": True, "user_id": None}
        admin_review.save_draft(self.db, admin, "documents", self.new,
                                {"items": [self.doc(), self.doc("법인등기부등본")]})  # 관리자가 1개 추가
        admin_review.publish(self.db, admin, "documents", self.new)
        admin_review.save_draft(self.db, admin, "documents", self.new, {"items": [self.doc()]})
        admin_review.publish(self.db, admin, "documents", self.new)
        pubs = self.db.execute("SELECT llm_run_id, items FROM admin_review_publish WHERE notice_no=? ORDER BY id",
                               (self.new,)).fetchall()
        self.assertEqual([(p["llm_run_id"], len(json.loads(p["items"]))) for p in pubs], [(run_id, 2), (run_id, 1)])
        self.assertEqual(len(json.loads(self.runs(self.new)[0]["items"])), 1)  # 최초 AI 결과는 그대로

    # 2차: 비교·불러오기
    def published_names(self):
        return [d["name"] for d in notices_api._required_documents(self.db, self.new)["items"]]

    def test_history_compare_and_restore(self):
        admin = {"is_admin": True, "user_id": None}
        self.run_docs(lambda db, no: self.full(no, [self.doc(), self.doc("법인등기부등본")]), notices={self.new})
        run_id = self.runs(self.new)[0]["id"]
        admin_review.save_draft(self.db, admin, "documents", self.new, {"items": [
            self.doc(), {**self.doc("법인등기부등본"), "condition_note": "법인만"}, self.doc("인감증명서")]})
        admin_review.publish(self.db, admin, "documents", self.new)  # 최초 2개 → 최종 3개 (1개 추가, 1개 수정)
        h = admin_review.history(self.db, admin, "documents", self.new)
        c = h["compare"]
        self.assertEqual((c["run_id"], len(c["original"]), len(c["final"])), (run_id, 2, 3))
        self.assertEqual([i["name"] for i in c["added"]], ["인감증명서"])
        self.assertEqual(c["removed"], [])
        self.assertEqual([(x["after"]["name"], x["fields"]) for x in c["changed"]], [("법인등기부등본", ["condition_note"])])
        self.assertEqual(len(c["original_result"]["items"]), 3)  # 검증에서 빠진 항목까지
        self.assertEqual((h["runs"][0]["restorable"], h["runs"][0]["source_changed"]), (True, False))
        self.assertEqual(len(h["publishes"]), 1)

        out = admin_review.restore(self.db, admin, "documents", self.new, {"run_id": run_id})
        self.assertEqual((out["status"], len(out["draft"])), ("DRAFT", 2))   # 편집본만 2개로
        self.assertEqual(len(self.published_names()), 3)                     # 공개 목록은 그대로 3개
        self.assertEqual(self.db.execute("SELECT llm_run_id FROM admin_review_restore WHERE notice_no=?",
                                         (self.new,)).fetchone()[0], run_id)
        admin_review.publish(self.db, admin, "documents", self.new)          # 다시 반영하면 바뀜
        self.assertEqual(self.published_names(), ["사업자등록증 사본", "법인등기부등본"])

    def test_restore_refused(self):
        admin = {"is_admin": True, "user_id": None}
        self.run_docs(lambda db, no: self.full(no, [], status="empty"), notices={self.new})  # 실패한 실행
        failed = self.runs(self.new)[0]["id"]
        self.run_docs(lambda db, no: self.full(no, [self.doc()]), notices={self.new})
        good = self.runs(self.new)[-1]["id"]
        self.run_docs(lambda db, no: self.full(no, [self.doc()]), notices={self.old})
        other = self.runs(self.old)[0]["id"]
        for run_id, why in ((failed, "검증을 통과한"), (other, "이 공고의"), (good + 9999, "이 공고의"), ("1", "이 공고의")):
            with self.assertRaisesRegex(admin_review.ReviewError, why):
                admin_review.restore(self.db, admin, "documents", self.new, {"run_id": run_id})
        with self.assertRaisesRegex(admin_review.ReviewError, "이 공고의"):          # 배점 쪽 실행이 아님
            admin_review.restore(self.db, admin, "rules", self.new, {"run_id": good})
        with self.assertRaises(PermissionError):
            admin_review.restore(self.db, {"is_admin": False}, "documents", self.new, {"run_id": good})
        with self.db:  # 정정공고: 첨부가 바뀜
            self.db.execute("UPDATE bid_attachment SET sha256='changed' WHERE id=?", (self.att,))
        with self.assertRaisesRegex(admin_review.ReviewError, "정정공고"):
            admin_review.restore(self.db, admin, "documents", self.new, {"run_id": good})
        h = admin_review.history(self.db, admin, "documents", self.new)
        self.assertEqual(next((r["source_changed"], r["restorable"]) for r in h["runs"] if r["run_id"] == good),
                         (True, False))
        self.assertEqual(admin_review.get_review(self.db, admin, "documents", self.new)["status"], "DRAFT")  # 편집본 유지

    def test_run_detail_shows_failed_responses(self):  # #177 실패한 실행의 원래 응답·검증 실패 이유
        admin = {"is_admin": True, "user_id": None}
        base = {k: v for k, v in self.full(self.new, []).items() if k not in ("items", "original_result")}
        cases = [  # (AI 결과, 기대 분류, 원래 항목 수). 성공하면 다시 안 돌아서 성공은 마지막
            ({**base, "status": "api_failed", "items": [], "original_result": None}, "none", None),
            ({**base, "status": "empty", "items": [], "original_result": {"items": []}}, "empty", 0),
            ({**base, "status": "validation_failed", "items": [], "reason": "근거 없음",
              "original_result": {"items": [self.doc("가"), self.doc("나")]}}, "all_rejected", 2),
            ({**base, "status": "validation_failed", "items": [], "original_result": {"뭔가": 1}}, "unknown", None),
            ({**self.full(self.new, [self.doc()])}, "ok", 2),                  # 성공 (2개 중 1개 탈락)
        ]
        for result, _, _ in cases:
            self.run_docs(lambda db, no, r=result: r, notices={self.new})
        ids = [r["id"] for r in self.runs(self.new)]
        for run_id, (result, response, count) in zip(ids, cases):
            d = admin_review.run_detail(self.db, admin, "documents", self.new, str(run_id))
            self.assertEqual((d["response"], d["original_count"]), (response, count), result["status"])
            self.assertEqual(d["original_result"], result["original_result"])
        self.assertEqual(len(ids), len(cases))
        failed = admin_review.run_detail(self.db, admin, "documents", self.new, ids[2])
        self.assertEqual((failed["state"], failed["items"], failed["reason"]), ("FAILED", [], "근거 없음"))
        self.assertEqual(failed["validation_errors"], ["버린 항목: 근거 없음"])
        self.assertFalse(failed["restorable"])
        h = admin_review.history(self.db, admin, "documents", self.new)  # 목록에는 분류·개수만, 비교는 성공한 실행 기준
        self.assertEqual([r["response"] for r in h["runs"]], ["ok", "unknown", "all_rejected", "empty", "none"])
        self.assertNotIn("original_result", h["runs"][0])
        self.assertEqual(h["compare"]["run_id"], ids[-1])
        with self.db:  # 성공한 뒤에 실패한 실행 (다시 돌린 경우): 그 실행 ID로 조회되고 비교 기준은 성공한 실행 그대로
            cols = [r[1] for r in self.db.execute("PRAGMA table_info(llm_draft_run)") if r[1] != "id"]
            later = self.db.execute(f"INSERT INTO llm_draft_run ({', '.join(cols)}) SELECT {', '.join(cols)} "
                                    "FROM llm_draft_run WHERE id=?", (ids[2],)).lastrowid
        self.assertEqual(admin_review.run_detail(self.db, admin, "documents", self.new, later)["response"], "all_rejected")
        self.assertEqual(admin_review.history(self.db, admin, "documents", self.new)["compare"]["run_id"], ids[-1])
        with self.db:  # 아직 안 끝난 실행
            self.db.execute("UPDATE llm_draft_run SET state='RUNNING' WHERE id=?", (ids[0],))
        self.assertEqual(admin_review.run_detail(self.db, admin, "documents", self.new, ids[0])["response"], "pending")
        self.run_docs(lambda db, no: self.full(no, [self.doc()]), notices={self.old})
        other = self.runs(self.old)[0]["id"]
        for kind, no, run_id in (("documents", self.new, other), ("rules", self.new, ids[-1]),  # 다른 공고·종류
                                 ("documents", self.new, "abc"), ("documents", self.new, ids[-1] + 999)):
            self.assertIsNone(admin_review.run_detail(self.db, admin, kind, no, run_id))
        with self.assertRaises(PermissionError):
            admin_review.run_detail(self.db, {"is_admin": False}, "documents", self.new, ids[-1])
        with self.assertRaises(admin_review.ReviewError):  # 실패한 실행은 계속 불러오기 불가
            admin_review.restore(self.db, admin, "documents", self.new, {"run_id": ids[2]})
        self.assertEqual(admin_review.restore(self.db, admin, "documents", self.new,
                                              {"run_id": ids[-1]})["status"], "DRAFT")  # 성공한 실행은 그대로 됨


if __name__ == "__main__":
    unittest.main()
