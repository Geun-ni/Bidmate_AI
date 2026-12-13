"""수집(원문 교체)과 관리자 저장·반영이 겹치거나 수집이 중간에 실패해도, 승인하지 않은 원문의 결과가 나가지 않는지.

파일 DB + 연결 2개(수집기·사이트) + 수집기 실제 함수. SRM 응답과 문서 읽기만 가짜.

    python -m unittest tests.test_source_race -v
"""
import contextlib
import hashlib
import io
import json
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from ai import llm_evaluation
from backend import admin_review, admin_upload, collect_lock, companies_api, evaluation_source, llm_drafts, notices_api, scoring
from backend.collector import analyze_documents, collect
from backend.db import extract_evaluation_rules
from backend.db.init_db import init_db
from backend.uploaded_criteria import UploadError
from tests.test_collect_lock import FakeSrm

NAME = "적격심사기준.hwp"
ROW = {"no": "E1", "noticeDate": "20261201", "filename1": NAME, "filenlink1": "http://x"}
ADMIN = {"is_admin": True, "user_id": "admin1"}
V1, V2 = b"criteria-v1", b"criteria-v2"
CORRECTION = {**ROW, "filename2": "정정 적격심사기준.hwp", "filenlink2": "new"}
DOC = {"stage": "BASIC", "name": "승인 서류", "requirement_type": "REQUIRED"}
INPUTS = {"bid_price": 90000000, "planned_price": 100000000}
PASS = {"category": "PASS_SCORE", "item_name": "기준점수", "rule_type": "THRESHOLD", "parameters": {"pass_score": 90}}


def content(filename, data):
    return "SUCCESS", data.decode(), "[]", 1, 0, None


class Srm(FakeSrm):
    def __init__(self, path, body, block=False, partial=False, fail_download=False, files=()):
        super().__init__(path)
        self.body, self.block, self.partial, self.fail_download = body, block, partial, fail_download
        self.files = list(files)  # SRM 첨부 목록

    def check(self, name):
        if self.block and name == "find_bid":
            raise collect.clients.SrmBlocked("blocked")
        if self.partial and name.startswith("restriction:"):
            raise RuntimeError("조회 실패")

    def download_link(self, link):
        if self.fail_download:
            raise RuntimeError("다운로드 실패")
        return self.body

    def attachments(self, group_id):
        return self.files

    def download(self, attachment_id):
        return self.download_link(attachment_id)


class CorrectedSrm(Srm):
    def download_link(self, link):
        if link == "new":
            return V2
        return super().download_link(link)


class SourceRaceTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.path = str(self.root / "t.sqlite3")
        for patcher in (mock.patch.object(collect, "ROOT", self.root),
                        mock.patch.object(collect, "document_problem", lambda *_: None),
                        mock.patch.object(collect, "read_content", content)):
            patcher.start()
            self.addCleanup(patcher.stop)
        self.collector = init_db(self.path)
        self.addCleanup(self.collector.close)
        self.collector.execute("""INSERT INTO bid_notice (notice_no, title, company_id_src, purchase_type, bid_type,
            notice_date, attend_req_close_at, progress_state, api_raw, first_seen_at, updated_at)
            VALUES ('E1', '가상', 'COM01', 'ConstructionService', 'QualifiedEval', '20261201', '2099-01-01 18:00:00',
                    'AttendProgress', '{}', '2026-12-01', '')""")
        self.collector.execute("INSERT INTO app_user (user_id, email, created_at, updated_at) "
                               "VALUES ('admin1', 'a@bidmate.test', 'now', 'now')")
        self.collector.commit()
        self.collect(V1)
        self.site = sqlite3.connect(self.path, timeout=5)
        self.site.row_factory = sqlite3.Row
        self.addCleanup(self.site.close)

    # ---------------------------------------------------------------- 도우미
    def collect(self, body, **options):
        with contextlib.redirect_stdout(io.StringIO()):
            collect.process_notice(self.collector, Srm(self.path, body, **options), ROW)

    def review(self):
        return admin_review.get_review(self.site, ADMIN, "rules", "E1")

    def save(self, items=(PASS,)):
        admin_review.save_draft(self.site, ADMIN, "rules", "E1",
                                {"items": list(items), "source_version": self.review()["source_version"]})

    def publish(self):
        opened = self.review()
        admin_review.publish(self.site, ADMIN, "rules", "E1", {
            "source_version": opened["source_version"], "draft_version": opened["draft_version"]})

    def approve(self, items=(PASS,)):
        self.save(items)
        self.publish()

    def public(self):
        return notices_api.get_evaluation(self.site, "E1")

    def assert_public(self, pass_score=90):
        self.assertEqual(self.public()["summary"]["pass_score"], pass_score)

    def assert_hidden(self):
        ev = self.public()
        self.assertEqual(ev["rules"], [])
        self.assertTrue(ev["under_review"])

    def extracted_pass_score(self, db, notice_no):
        attachment_id, sha, _ = evaluation_source.get(db, notice_no)
        matches = db.execute("SELECT 1 FROM bid_attachment WHERE id=? AND sha256=?", (attachment_id, sha)).fetchone()
        score = 96 if sha == hashlib.sha256(V2).hexdigest() else 95
        row = {**PASS, "attachment_id": attachment_id, "source_sha256": sha,
               "verification_status": "VERIFIED", "parameters": {"pass_score": score}}
        return {"notice_no": notice_no, "rows": [row] if matches else [], "issues": [], "rule_extracted": bool(matches)}

    def test_removed_correction_does_not_republish_old_criteria(self):
        with mock.patch.object(extract_evaluation_rules, "extract_notice", side_effect=self.extracted_pass_score), \
                contextlib.redirect_stdout(io.StringIO()):
            collect.process_notice(self.collector, CorrectedSrm(self.path, V1), CORRECTION)
            self.assert_public(96)
            with self.collector:
                self.collector.execute("UPDATE bid_notice SET needs_recollect=1")
            self.collect(V1)
        self.assert_hidden()
        self.assertEqual(self.review()["rule_review_reason"], "source_uncertain")

    def test_upload_started_before_correction_cannot_overwrite_same_filename(self):
        with mock.patch.object(collect, "refresh_evaluation_rules",
                               side_effect=sqlite3.OperationalError("simulated write failure")):
            self.collect(V1)

        def read_after_correction(filename, data):
            if data == V1:
                lock = collect_lock.start(self.collector)
                try:
                    collect_lock.hold(self.collector, ["E1"])
                    with self.collector:
                        self.collector.execute("UPDATE bid_notice SET needs_recollect=1")
                    self.collect(V2)
                    self.assert_public(96)
                finally:
                    collect_lock.finish(self.collector, lock)
            return content(filename, data)

        with mock.patch.object(collect, "read_content", side_effect=read_after_correction), \
                mock.patch.object(extract_evaluation_rules, "extract_notice", side_effect=self.extracted_pass_score), \
                mock.patch.object(admin_upload, "document_problem", return_value=None), \
                mock.patch.object(admin_upload, "detect_ext", return_value="hwp"), \
                contextlib.redirect_stdout(io.StringIO()):
            with self.assertRaisesRegex(UploadError, "첨부 원문이 바뀌었습니다"):
                admin_upload.upload(self.site, ADMIN, "E1", "CRITERIA", NAME, V1, start_drafts=False,
                                    same_notice=True, latest=True)
        self.assertEqual(self.attachment()[0], hashlib.sha256(V2).hexdigest())
        self.assert_public(96)

    def test_same_criteria_reupload_restores_current_approval_without_overwriting_it(self):
        self.approve()
        with mock.patch.object(collect, "refresh_evaluation_rules",
                               side_effect=sqlite3.OperationalError("simulated write failure")):
            self.collect(V1)
        self.assert_hidden()
        with mock.patch.object(extract_evaluation_rules, "extract_notice", side_effect=self.extracted_pass_score), \
                mock.patch.object(admin_upload, "document_problem", return_value=None), \
                mock.patch.object(admin_upload, "detect_ext", return_value="hwp"), \
                contextlib.redirect_stdout(io.StringIO()):
            got = admin_upload.upload(self.site, ADMIN, "E1", "CRITERIA", NAME, V1, start_drafts=False,
                                      same_notice=True, latest=True)
        self.assertEqual(got["rules"], 0)
        self.assertIsNone(self.review()["rule_review_reason"])
        self.assertEqual(got["criteria_upload"]["state"], "COMPLETE")
        self.assert_public(90)  # 파서에서 나온 95점으로 현재 승인본을 바꾸지 않는다.

    def test_correction_is_selected_after_retry_even_if_hashes_do_not_change(self):
        with self.collector:
            self.collector.execute("UPDATE bid_notice SET needs_recollect=1")
        with mock.patch.object(extract_evaluation_rules, "extract_notice", side_effect=self.extracted_pass_score), \
                contextlib.redirect_stdout(io.StringIO()):
            collect.process_notice(self.collector, CorrectedSrm(self.path, V1, fail_download=True), CORRECTION)
            self.assert_hidden()
            self.assertEqual(self.review()["rule_review_reason"], "source_uncertain")
            self.assertFalse(collect.is_done(self.collector, "E1"))
            collect.process_notice(self.collector, CorrectedSrm(self.path, V1), CORRECTION)
        self.assertEqual(evaluation_source.get(self.site, "E1")[1], hashlib.sha256(V2).hexdigest())
        self.assert_public(96)
        self.assertTrue(collect.is_done(self.collector, "E1"))

    def test_failed_first_download_of_correction_is_retried_without_a_refetch_error(self):
        class NewFileFails(CorrectedSrm):
            def download_link(self, link):
                if link == "new":
                    raise OSError("정정 기준서 다운로드 실패")
                return super().download_link(link)

        with self.collector:
            self.collector.execute("UPDATE bid_notice SET needs_recollect=1")
        with mock.patch.object(extract_evaluation_rules, "extract_notice", side_effect=self.extracted_pass_score), \
                contextlib.redirect_stdout(io.StringIO()):
            collect.process_notice(self.collector, NewFileFails(self.path, V1), CORRECTION)
            self.assert_hidden()
            self.assertIsNone(self.collector.execute("SELECT 1 FROM bid_attachment WHERE refetch_error IS NOT NULL").fetchone())
            self.assertFalse(collect.is_done(self.collector, "E1"))
            collect.process_notice(self.collector, CorrectedSrm(self.path, V1), CORRECTION)
        self.assert_public(96)
        self.assertTrue(collect.is_done(self.collector, "E1"))

    def test_rule_save_failure_goes_to_review_with_reupload_enabled(self):
        with mock.patch.object(collect, "refresh_evaluation_rules",
                               side_effect=sqlite3.OperationalError("simulated write failure")):
            self.collect(V2)
        self.assert_hidden()
        self.assertTrue(self.review()["source"]["can_upload"])
        self.assertEqual(self.review()["rule_review_reason"], "save_failed")
        listed = admin_review.list_reviews(self.site, ADMIN, "rules")["reviews"]
        self.assertIn(("E1", "TODO"), [(r["notice_no"], r["status"]) for r in listed])

        def extract_reupload(db, notice_no):
            attachment_id, sha, _ = evaluation_source.get(db, notice_no)
            self.assertEqual(sha, hashlib.sha256(V1).hexdigest())
            row = {**PASS, "attachment_id": attachment_id, "source_sha256": sha,
                   "verification_status": "VERIFIED", "parameters": {"pass_score": 96}}
            return {"notice_no": notice_no, "rows": [row], "issues": [], "rule_extracted": True}

        with mock.patch.object(extract_evaluation_rules, "extract_notice", side_effect=extract_reupload), \
                mock.patch.object(admin_upload, "document_problem", lambda *_: None), \
                mock.patch.object(admin_upload, "detect_ext", lambda *_: "hwp"), \
                contextlib.redirect_stdout(io.StringIO()):
            got = admin_upload.upload(self.site, ADMIN, "E1", "CRITERIA", "재업로드 기준서.hwp", V1, start_drafts=False,
                                      same_notice=True, latest=True)
        self.assertEqual(got["rules"], 1)
        self.assertIsNone(self.review()["rule_review_reason"])
        self.assert_public(96)

    def test_parser_only_reads_new_criteria_when_both_are_listed(self):
        class CorrectedSrm(Srm):
            def download_link(self, link):
                return V2 if link == "new" else V1

        row = {**ROW, "filename2": "정정 적격심사기준.hwp", "filenlink2": "new"}
        checked = []

        def tables(lines, *_):
            checked.extend(lines)
            return []

        with mock.patch.object(extract_evaluation_rules, "top_tables", side_effect=tables), \
                contextlib.redirect_stdout(io.StringIO()):
            collect.process_notice(self.collector, CorrectedSrm(self.path, V2), row)
            with self.collector:
                self.collector.execute("UPDATE bid_notice SET needs_recollect=1")
            collect.process_notice(self.collector, CorrectedSrm(self.path, V2), row)
        self.assertEqual(checked, [V2.decode(), V2.decode()])

    def test_unconfirmed_correction_does_not_parse_previous_criteria(self):
        self.approve()
        with self.collector:
            self.collector.execute("UPDATE bid_notice SET needs_recollect=1")
        with mock.patch.object(extract_evaluation_rules, "top_tables") as parse:
            self.collect(V2, fail_download=True)
        parse.assert_not_called()
        self.assert_hidden()
        self.assertEqual(self.review()["rule_review_reason"], "source_uncertain")

    def test_changed_old_criteria_cannot_replace_a_failed_correction_download(self):
        class PartialCorrection(Srm):
            def download_link(self, link):
                if link == "new":
                    raise OSError("정정 기준서 다운로드 실패")
                return V1 + b"-cover-changed"

        def old_rules(db, notice_no):
            attachment_id, sha, _ = evaluation_source.get(db, notice_no)
            row = {**PASS, "attachment_id": attachment_id, "source_sha256": sha,
                   "verification_status": "VERIFIED", "parameters": {"pass_score": 95}}
            return {"notice_no": notice_no, "rows": [row], "issues": [], "rule_extracted": True}

        with self.collector:
            self.collector.execute("UPDATE bid_notice SET needs_recollect=1")
        row = {**ROW, "filename2": "정정 적격심사기준.hwp", "filenlink2": "new"}
        with mock.patch.object(extract_evaluation_rules, "extract_notice", side_effect=old_rules) as parse, \
                contextlib.redirect_stdout(io.StringIO()):
            collect.process_notice(self.collector, PartialCorrection(self.path, V2), row)
        self.assert_hidden()
        self.assertEqual(self.review()["rule_review_reason"], "source_uncertain")
        parse.assert_not_called()

    def test_correction_checks_srm_for_new_criteria_even_if_api_criteria_has_a_table(self):
        class SrmCorrection(Srm):
            def download_link(self, link):
                return V2 if link == "new" else V1

        with self.collector:
            self.collector.execute("UPDATE bid_notice SET needs_recollect=1")
        srm = SrmCorrection(self.path, V1, files=[{"id": "new", "name": "정정 적격심사기준.hwp"}])
        with mock.patch.object(collect, "criteria_has_score_table", return_value=True), \
                contextlib.redirect_stdout(io.StringIO()):
            collect.process_notice(self.collector, srm, ROW)
        self.assertEqual(evaluation_source.get(self.site, "E1")[1], hashlib.sha256(V2).hexdigest())

    def test_ai_and_admin_cannot_reuse_the_previous_criteria_after_correction(self):
        class CorrectedSrm(Srm):
            def download_link(self, link):
                return V2 if link == "new" else V1

        old_id = self.site.execute("SELECT id FROM bid_attachment WHERE filename=?", (NAME,)).fetchone()[0]
        with self.collector:
            cursor = self.collector.execute("""INSERT INTO bid_attachment
                (notice_no, filename, doc_kind, source, download_status, fetched_at)
                VALUES ('E1','공고문.hwp','NOTICE','ADMIN_UPLOAD','SUCCESS','now')""")
            notice_id = cursor.lastrowid
        row = {**ROW, "filename2": "정정 적격심사기준.hwp", "filenlink2": "new"}
        with contextlib.redirect_stdout(io.StringIO()):
            collect.process_notice(self.collector, CorrectedSrm(self.path, V2), row)

        current_id, _, _ = evaluation_source.get(self.site, "E1")
        previous_rule = {**PASS, "attachment_id": old_id, "parameters": {"pass_score": 95}}
        with self.subTest("AI 원문 목록"):
            sources = llm_evaluation.load_sources(self.site, "E1")
            self.assertEqual({s["attachment_id"] for s in sources}, {current_id, notice_id})
        with self.subTest("관리자 내보내기"):
            dest = self.root / "draft-sources"
            self.assertEqual(admin_review.export(self.site, "rules", dest), 1)
            exported = json.loads((dest / "E1.json").read_text(encoding="utf-8"))
            self.assertEqual({s["attachment_id"] for s in exported["documents"]}, {current_id, notice_id})
        with self.subTest("AI 워커 저장"):
            result = llm_drafts.run(self.site, {"rules": (lambda *_: {"rows": [previous_rule]}, "rows")},
                                    now="2026-12-13", log=lambda _: None, notices={"E1"})["rules"]
            self.assertEqual(result["saved"], [])
            self.assertEqual([no for no, _ in result["failed"]], ["E1"])
        with self.subTest("관리자 초안"):
            with self.assertRaises(admin_review.ReviewError):
                self.save([previous_rule])
        with self.subTest("이미 저장된 옛 초안"):
            self.save([{**PASS, "attachment_id": current_id}])
            with self.site:
                self.site.execute("UPDATE admin_review SET draft=? WHERE notice_no='E1' AND kind='rules'",
                                  (json.dumps([previous_rule]),))
            with self.assertRaises(admin_review.ReviewError):
                self.publish()
            self.assert_hidden()
        with self.subTest("현재 기준서의 초안 반영"):
            self.approve([{**PASS, "attachment_id": current_id}])
            self.assert_public()

    def test_reupload_with_zero_saved_rules_stays_in_review(self):
        self.approve()
        with mock.patch.object(collect, "refresh_evaluation_rules",
                               side_effect=sqlite3.OperationalError("simulated write failure")):
            self.collect(V1)

        def extract_reupload(db, notice_no):
            attachment_id, sha, _ = evaluation_source.get(db, notice_no)
            row = {**PASS, "attachment_id": attachment_id, "source_sha256": sha,
                   "verification_status": "VERIFIED"}
            return {"notice_no": notice_no, "rows": [row], "issues": [], "rule_extracted": True}

        def upload():
            return admin_upload.upload(self.site, ADMIN, "E1", "CRITERIA", "재업로드 기준서.hwp", V2, start_drafts=False,
                                       same_notice=True, latest=True)

        empty = {"notice_no": "E1", "rows": [], "issues": [], "rule_extracted": False}
        with mock.patch.object(admin_upload, "document_problem", lambda *_: None), \
                mock.patch.object(admin_upload, "detect_ext", lambda *_: "hwp"), \
                contextlib.redirect_stdout(io.StringIO()):
            with mock.patch.object(extract_evaluation_rules, "extract_notice", return_value=empty) as parse:
                self.assertEqual(upload()["rules"], 0)
            parse.assert_called_once()
            self.assert_hidden()
            self.assertEqual(self.review()["rule_review_reason"], "save_failed")
            self.assertTrue(self.review()["source"]["can_upload"])
            self.assertEqual(self.site.execute("SELECT updated_by FROM evaluation_rule").fetchone()[0], "USER")

            with mock.patch.object(extract_evaluation_rules, "extract_notice", side_effect=extract_reupload):
                self.assertEqual(upload()["rules"], 1)
        self.assertIsNone(self.review()["rule_review_reason"])
        self.assert_hidden()  # 이전 승인이 지금 원문에 그대로 적용되지 않는다.
        self.approve([{**PASS, "attachment_id": evaluation_source.get(self.site, "E1")[0]}])
        self.assert_public()

    def test_interrupted_extraction_allows_admin_reupload(self):
        self.approve()
        lock = collect_lock.start(self.collector)
        try:
            collect_lock.hold(self.collector, ["E1"])
            with mock.patch.object(collect, "refresh_evaluation_rules", side_effect=KeyboardInterrupt):
                with self.assertRaises(KeyboardInterrupt):
                    self.collect(V2)
            self.assertTrue(self.review()["collecting"])
            self.assertEqual(self.review()["rule_review_reason"], "pending")
        finally:
            lock.close()  # 프로세스 종료를 모사한다. collect_hold에는 공고가 남아 있다.
        self.assertEqual(evaluation_source.get(self.site, "E1")[2], "pending")
        self.assert_hidden()
        self.assertFalse(self.review()["collecting"])
        self.assertEqual(self.review()["rule_review_reason"], "save_failed")
        self.assertTrue(self.review()["source"]["can_upload"])
        with mock.patch.object(admin_upload, "document_problem", lambda *_: None), \
                mock.patch.object(admin_upload, "detect_ext", lambda *_: "hwp"), \
                contextlib.redirect_stdout(io.StringIO()):
            got = admin_upload.upload(self.site, ADMIN, "E1", "CRITERIA", "다시 올린 기준서.hwp", V2, start_drafts=False,
                                      same_notice=True, latest=True)
        self.assertEqual(got["rules"], 0)
        self.assertEqual(self.review()["rule_review_reason"], "save_failed")
        self.assert_hidden()

    def test_save_failure_is_todo_even_with_an_existing_approval(self):
        self.approve()
        with mock.patch.object(collect, "refresh_evaluation_rules",
                               side_effect=sqlite3.OperationalError("simulated write failure")):
            self.collect(V1)
        self.assert_hidden()
        self.assertEqual(self.review()["status"], "TODO")
        self.assertEqual(self.review()["rule_review_reason"], "save_failed")
        self.assertFalse(self.review()["has_current_approval"])

    def attachment(self):
        return self.collector.execute("SELECT sha256, local_path, download_status, refetch_error FROM bid_attachment "
                                      "WHERE notice_no='E1'").fetchone()

    def during_check(self, action):
        """버전 확인과 내용 검사를 통과한 직후, 쓰기 전에 action"""
        original, done = admin_review.CHECK["rules"], []

        def hook(db, no, items):
            out = original(db, no, items)
            if not done:
                done.append(True)
                action()
            return out
        return mock.patch.dict(admin_review.CHECK, {"rules": hook})

    def collector_cannot_write(self):
        self.collector.execute("PRAGMA busy_timeout = 0")
        try:
            with self.assertRaises(sqlite3.OperationalError):
                collect.save_attachment(self.collector, "E1", "CRITERIA", NAME, "OPEN_API", V2)
        finally:
            self.collector.rollback()
            self.collector.execute("PRAGMA busy_timeout = 5000")

    # ---------------------------------------------------------------- A~F
    def test_a_source_cannot_change_between_save_check_and_write(self):
        opened = self.review()["source_version"]
        with self.during_check(self.collector_cannot_write):
            admin_review.save_draft(self.site, ADMIN, "rules", "E1", {"items": [PASS], "source_version": opened})
        self.collect(V2)  # 저장이 끝난 뒤의 정정
        self.assertEqual(self.review()["status"], "TODO")
        self.assertTrue(self.review()["draft_outdated"])

    def test_b_source_cannot_change_between_publish_check_and_write(self):
        self.save()
        with self.during_check(self.collector_cannot_write):
            self.publish()
        self.collect(V2)
        self.assert_hidden()

    def test_c_replaced_file_hides_approval_before_collector_revokes_it(self):
        self.approve()
        collect.save_attachment(self.collector, "E1", "CRITERIA", NAME, "OPEN_API", V2)
        self.assert_hidden()
        self.assertEqual(self.review()["status"], "TODO")
        self.assertEqual(self.review()["live"], [])

    def test_d_blocked_collection_is_picked_up_by_next_one(self):
        self.approve()
        with self.assertRaises(collect.clients.SrmBlocked):
            self.collect(V2, block=True)
        self.assert_hidden()
        self.collect(V2)
        self.assert_hidden()
        self.assertEqual(self.public()["review_reason"], "corrected")
        self.assertIsNotNone(self.collector.execute("SELECT reopened_at FROM admin_review").fetchone()[0])
        self.approve()  # 새 원문으로 다시 승인하면 공개
        self.assert_public()

    def test_e_partial_collection_is_picked_up_by_next_one(self):
        self.approve()
        self.collect(V2, partial=True)
        self.assert_hidden()
        self.collect(V2)
        self.assert_hidden()
        self.assertEqual(self.public()["review_reason"], "corrected")

    def test_f_failed_redownload_of_same_file_keeps_approval_and_retries(self):
        self.approve()
        before = self.attachment()
        self.collect(V1, fail_download=True)
        sha, path, status, error = self.attachment()
        self.assertEqual((sha, path, status), before[:3])
        self.assertIsNotNone(error)
        self.assert_public()
        self.assertIsNone(self.collector.execute("SELECT source_changed_at FROM bid_notice").fetchone()[0])
        self.assertFalse(collect.is_done(self.collector, "E1"))  # 다음 수집에서 다시 받는다
        self.collect(V1)
        self.assertIsNone(self.attachment()[3])
        self.assertTrue(collect.is_done(self.collector, "E1"))
        self.assert_public()

    def test_admin_upload_after_approval_hides_until_published_again(self):
        self.approve()
        with mock.patch.object(admin_upload, "document_problem", lambda *_: None), \
                mock.patch.object(admin_upload, "detect_ext", lambda *_: "hwp"), \
                contextlib.redirect_stdout(io.StringIO()):
            admin_upload.upload(self.site, ADMIN, "E1", "CRITERIA", "추가.hwp", V2, start_drafts=False,
                                same_notice=True, latest=True)
        self.assert_hidden()
        self.assertIsNone(self.public()["review_reason"])  # 업로드는 정정공고가 아님
        self.approve()
        self.assert_public()

    # ---------------------------------------------------------------- 파일 저장 직후 DB 갱신 실패
    def assert_disk_matches_db(self):
        sha, path = self.attachment()[:2]
        self.assertEqual(hashlib.sha256((self.root / path).read_bytes()).hexdigest(), sha)

    def test_db_failure_after_file_write_keeps_disk_and_hash_together(self):
        self.approve()
        for failing in ("save_content", "now"):  # 행을 쓴 뒤 / 쓰기 직전
            with self.subTest(failing=failing):
                with mock.patch.object(collect, failing, side_effect=sqlite3.OperationalError("database is locked")):
                    with self.assertRaises(sqlite3.OperationalError):
                        collect.save_attachment(self.collector, "E1", "CRITERIA", NAME, "OPEN_API", V2)
                self.assert_disk_matches_db()
                self.assertEqual(self.attachment()[0], hashlib.sha256(V1).hexdigest())
                self.assert_public()

    def test_db_failure_inside_collection_then_success(self):
        self.approve()
        real = collect.save_content
        with mock.patch.object(collect, "save_content", side_effect=sqlite3.OperationalError("database is locked")):
            self.collect(V2)
        self.assert_disk_matches_db()
        self.assertEqual(self.attachment()[0], hashlib.sha256(V1).hexdigest())  # 반만 쓴 행이 남지 않음
        self.assertIs(collect.save_content, real)
        self.assertFalse(collect.is_done(self.collector, "E1"))
        self.collect(V2)
        self.assert_disk_matches_db()
        self.assertEqual(self.attachment()[0], hashlib.sha256(V2).hexdigest())
        self.assert_hidden()

    # ---------------------------------------------------------------- A값만 변경
    def price_rules(self):
        self.collector.execute("UPDATE bid_notice SET a_amount=10000000")
        self.collector.execute("""INSERT INTO evaluation_rule (notice_no, position, category, item_name, rule_type,
            max_score, formula, parameters, rounding_digits, rounding_mode, verification_status, updated_by,
            attachment_id, source_sha256, extracted_at, updated_at)
            SELECT 'E1', 1, 'PRICE', '입찰가격', 'FORMULA', 70, '70 - 2*|...|',
                   '{"vars": {"계수": 2, "기준율": 88}, "subtract_a": true}', 4, 'ROUND', 'VERIFIED', 'USER',
                   id, sha256, 'now', 'now' FROM bid_attachment""")
        self.collector.execute("""INSERT INTO admin_review (notice_no, kind, status, draft, draft_source, updated_at,
            published_at, published_source_sha) VALUES ('E1', 'rules', 'PUBLISHED', '[]', 'ADMIN', 'now', 'now', ?)""",
            (admin_review.source_fingerprint(self.collector, "E1"),))
        self.collector.commit()
        fixture = sqlite3.connect(self.path)  # 지역 기준정보 없이 업체만 넣는다 (외래키 검사 끔)
        fixture.execute("INSERT INTO company (company_id, company_name, head_office_address, area_limit, sub_area_code, "
                        "created_at, updated_at) VALUES ('c1', '가상전기', '주소', 'A', 'B', 'now', 'now')")
        fixture.commit()
        fixture.close()

    def test_a_amount_change_recalculates_without_asking_again(self):
        self.price_rules()
        inputs = {"bid_price": 90000000, "planned_price": 100000000}
        version = self.public()["rules_version"]
        first = companies_api.save_evaluation(self.site, "c1", "E1", inputs, ADMIN, rules_version=version)
        self.collector.execute("UPDATE bid_notice SET a_amount=20000000")  # 산식은 그대로, A값만
        self.collector.commit()
        self.assertEqual(self.public()["rules_version"], version)
        live = scoring.calculate(self.site, "E1", inputs, rules_version=version)
        loaded = companies_api.get_evaluation_draft(self.site, "c1", "E1", ADMIN)
        self.assertFalse(loaded["rules_changed"])
        self.assertEqual(loaded["inputs"], inputs)
        self.assertEqual(loaded["total_score"], live["total"])
        self.assertNotEqual(loaded["total_score"], first["total"])
        self.assertEqual(loaded["item_scores"][0]["a_amount"], 20000000)
        stored = self.collector.execute("SELECT total_score FROM company_evaluation_draft").fetchone()[0]
        self.assertEqual(stored, first["total"])  # 저장 행은 다시 저장할 때까지 옛 점수 (조회는 항상 다시 계산)

    # ---------------------------------------------------------------- 점수 저장
    def stored_score(self):
        return tuple(self.collector.execute("SELECT * FROM company_evaluation_draft").fetchone())

    def test_score_save_without_version_is_refused_even_when_rules_are_hidden(self):
        self.price_rules()
        companies_api.save_evaluation(self.site, "c1", "E1", INPUTS, ADMIN, rules_version=self.public()["rules_version"])
        before = self.stored_score()
        collect.save_attachment(self.collector, "E1", "CRITERIA", NAME, "OPEN_API", V2)
        self.assert_hidden()
        with self.assertRaises(scoring.RulesChanged):
            companies_api.save_evaluation(self.site, "c1", "E1", {"bid_price": 1}, ADMIN)
        self.assertEqual(self.stored_score(), before)

    def test_rules_cannot_change_between_score_calculation_and_save(self):
        self.price_rules()
        real = scoring.calculate

        def calculate(*args, **kwargs):
            out = real(*args, **kwargs)
            self.collector.execute("PRAGMA busy_timeout = 0")
            try:
                with self.assertRaises(sqlite3.OperationalError):
                    self.collector.execute("UPDATE evaluation_rule SET max_score=60")
            finally:
                self.collector.rollback()
                self.collector.execute("PRAGMA busy_timeout = 5000")
            return out

        with mock.patch.object(scoring, "calculate", calculate):
            companies_api.save_evaluation(self.site, "c1", "E1", INPUTS, ADMIN,
                                          rules_version=self.public()["rules_version"])

    # ---------------------------------------------------------------- 승인본과 분석기
    def approve_documents(self, items):
        opened = admin_review.get_review(self.site, ADMIN, "documents", "E1")
        saved = admin_review.save_draft(self.site, ADMIN, "documents", "E1",
                                        {"items": items, "source_version": opened["source_version"]})
        admin_review.publish(self.site, ADMIN, "documents", "E1",
                             {"source_version": saved["source_version"], "draft_version": saved["draft_version"]})

    def analyze(self, during=None):
        """규칙 분석기를 다시 돌린다 (파서가 미승인 서류 1건을 만든다고 가정)"""
        row = {**{f: None for f in analyze_documents.FIELDS}, "notice_no": "E1", "stage": "BASIC", "position": 1,
               "name": "규칙 후보", "requirement_type": "REQUIRED", "updated_by": "PARSER",
               "verification_status": "REVIEW", "submit_to": "CONTRACT_DEPT"}

        def to_rows(*_):
            if during:
                during()
            return [row]

        self.collector.execute("UPDATE notice_analysis_cache SET document_version='old'")
        self.collector.commit()
        factory, self.collector.row_factory = self.collector.row_factory, sqlite3.Row
        try:
            with mock.patch.object(analyze_documents, "to_rows", to_rows):
                return analyze_documents.analyze_notice(self.collector, "E1")
        finally:
            self.collector.row_factory = factory

    def public_documents(self):
        return [i["name"] for i in notices_api._required_documents(self.site, "E1")["items"]]

    def test_analyzer_does_not_touch_an_approved_document_list(self):
        for items, names in (([], []), ([DOC], ["승인 서류"])):
            with self.subTest(items=names):
                self.approve_documents(items)
                self.assertEqual(self.analyze()["status"], "kept")
                self.assertEqual(self.public_documents(), names)

    def test_admin_cannot_publish_between_analyzer_check_and_write(self):
        def publish():
            self.site.execute("PRAGMA busy_timeout = 0")
            try:
                with self.assertRaises(sqlite3.OperationalError):
                    self.approve_documents([DOC])
            finally:
                self.site.execute("PRAGMA busy_timeout = 5000")
        self.assertEqual(self.analyze(during=publish)["status"], "done")

    def test_rule_parser_does_not_fill_an_approved_empty_list(self):
        self.approve([])
        sha = self.attachment()[0]
        row = {"category": "PASS_SCORE", "item_name": "파서", "rule_type": "THRESHOLD",
               "parameters": {"pass_score": 55}, "attachment_id": None, "source_sha256": sha,
               "verification_status": "REVIEW"}
        extract_evaluation_rules.insert(self.collector, [{"notice_no": "E1", "rows": [row]}], "now", only_these=True)
        self.collector.commit()
        self.assertEqual(self.public()["rules"], [])
        self.assertEqual(self.collector.execute("SELECT count(*) FROM evaluation_rule").fetchone()[0], 0)

    # ---------------------------------------------------------------- 업로드 뒤 목록 상태·안내값
    def test_saving_again_after_the_source_changed_shows_a_draft(self):
        self.approve()
        self.assertTrue(self.review()["has_current_approval"])
        collect.save_attachment(self.collector, "E1", "CRITERIA", "추가.hwp", "ADMIN_UPLOAD", V2)
        self.assertEqual((self.review()["status"], self.review()["has_current_approval"]), ("TODO", False))
        self.save()
        self.assertEqual((self.review()["status"], self.review()["has_current_approval"]), ("DRAFT", False))
        self.publish()
        self.assertEqual((self.review()["status"], self.review()["has_current_approval"]), ("PUBLISHED", True))

    # ---------------------------------------------------------------- 초안 가져오기
    def draft_file(self, name, item_name, version):
        record = {"notice_no": "E1", "items": [{**PASS, "item_name": item_name}]}
        if version is not None:
            record["source_version"] = version
        path = self.root / name
        path.write_text(json.dumps(record, ensure_ascii=False), encoding="utf-8")
        return path

    def test_import_needs_the_source_version_of_the_exported_text(self):
        admin_review.export(self.site, "rules", self.root / "export")
        version = json.loads((self.root / "export" / "E1.json").read_text(encoding="utf-8"))["source_version"]
        done, failed = admin_review.import_drafts(self.site, "rules", [self.draft_file("a.json", "현재 원문", version)])
        self.assertEqual((done, failed), (["E1"], []))
        collect.save_attachment(self.collector, "E1", "CRITERIA", NAME, "OPEN_API", V2)
        for path, why in ((self.draft_file("b.json", "정정 전 파일", version), "첨부 원문이 바뀌었습니다"),
                          (self.draft_file("c.json", "버전 없는 파일", None), "source_version")):
            done, failed = admin_review.import_drafts(self.site, "rules", [path])
            self.assertEqual(done, [])
            self.assertIn(why, failed[0][1])
        self.assertEqual(self.review()["draft"][0]["item_name"], "현재 원문")

    # ---------------------------------------------------------------- 버전 누락·불일치
    def test_missing_and_wrong_versions_once_required(self):
        self.price_rules()
        inputs = {"bid_price": 90000000, "planned_price": 100000000}
        version = self.public()["rules_version"]
        self.save()
        opened = self.review()
        good = {"source_version": opened["source_version"], "draft_version": opened["draft_version"]}
        with mock.patch.object(admin_review, "REQUIRE_VERSIONS", True):
            for body in ({"items": [PASS]}, {"items": [PASS], "source_version": "old"}):
                with self.assertRaises(admin_review.ReviewError):
                    admin_review.save_draft(self.site, ADMIN, "rules", "E1", body)
            for body in ({}, {"source_version": good["source_version"]}, {**good, "source_version": "old"},
                         {**good, "draft_version": "old"}):
                with self.assertRaises(admin_review.ReviewError):
                    admin_review.publish(self.site, ADMIN, "rules", "E1", body)
            for sent in (None, "old"):
                with self.assertRaises(scoring.RulesChanged):
                    scoring.calculate(self.site, "E1", inputs, rules_version=sent)
                with self.assertRaises(scoring.RulesChanged):
                    companies_api.save_evaluation(self.site, "c1", "E1", inputs, ADMIN, rules_version=sent)
            self.assertIsNone(self.collector.execute("SELECT 1 FROM company_evaluation_draft").fetchone())
            companies_api.save_evaluation(self.site, "c1", "E1", inputs, ADMIN, rules_version=version)
            self.assertFalse(companies_api.get_evaluation_draft(self.site, "c1", "E1", ADMIN)["rules_changed"])
            admin_review.publish(self.site, ADMIN, "rules", "E1", good)
        self.assert_public()

    def test_old_screen_without_versions_is_rejected(self):
        self.price_rules()
        with self.assertRaises(admin_review.ReviewError):
            admin_review.save_draft(self.site, ADMIN, "rules", "E1", {"items": [PASS]})
        self.save()
        with self.assertRaises(admin_review.ReviewError):
            admin_review.publish(self.site, ADMIN, "rules", "E1")
        with self.assertRaises(scoring.RulesChanged):
            scoring.calculate(self.site, "E1", {})


class ApprovalMigrationTest(unittest.TestCase):
    """기존 승인에 승인 원문 채우기: 근거 있는 것만, 몇 번 돌려도 같음"""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = str(Path(tmp.name) / "t.sqlite3")
        db = init_db(self.path)
        published = "2026-12-05T03:00:00+00:00"  # KST 12:00
        cases = [(f"R{i}", "rules") for i in range(35)] + [(f"D{i}", "documents") for i in range(20)]
        for i, (no, kind) in enumerate(cases):
            db.execute("""INSERT INTO bid_notice (notice_no, title, company_id_src, purchase_type, bid_type, api_raw,
                first_seen_at, updated_at, last_collected_at) VALUES (?, ?, 'COM01', 'ConstructionService',
                'QualifiedEval', '{}', '2026-12-10T16:00:00+09:00', '', '2026-12-05T11:00:00+09:00')""", (no, no))
            # 4건은 근거 없음: 첨부 없음 2건, 승인 뒤 다시 받음 2건 (KST 12:30 = 승인 30분 뒤)
            if i not in (0, 35):
                fetched = "2026-12-05T12:30:00+09:00" if i in (1, 36) else "2026-12-05T11:00:00+09:00"
                db.execute("""INSERT INTO bid_attachment (notice_no, doc_kind, filename, source, download_status,
                    sha256, fetched_at) VALUES (?, 'CRITERIA', 'a.hwp', 'OPEN_API', 'SUCCESS', ?, ?)""",
                           (no, no, fetched))
            db.execute("""INSERT INTO admin_review (notice_no, kind, status, draft, draft_source, updated_at,
                published_at) VALUES (?, ?, 'PUBLISHED', '[]', 'ADMIN', ?, ?)""", (no, kind, published, published))
        db.execute("ALTER TABLE admin_review DROP COLUMN published_source_sha")  # 배포 전 DB
        db.commit()
        db.close()

    def state(self):
        db = init_db(self.path)
        db.row_factory = sqlite3.Row
        self.addCleanup(db.close)
        rows = db.execute("SELECT notice_no, kind, published_source_sha FROM admin_review ORDER BY notice_no").fetchall()
        hidden = [r["notice_no"] for r in rows if admin_review.awaiting_publication(db, r["kind"], r["notice_no"])]
        return [tuple(r) for r in rows], hidden

    def migrate(self):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            state = self.state()
        return state, out.getvalue()

    def test_running_migration_again_changes_nothing(self):
        (rows, hidden), first_log = self.migrate()
        self.assertEqual(len(rows), 55)
        self.assertEqual(sorted(hidden), ["D0", "D1", "R0", "R1"])
        self.assertEqual(sum(sha is not None for *_, sha in rows), 51)
        self.assertIn("55건 중 51건 확인", first_log)
        (again, hidden_again), second_log = self.migrate()
        self.assertEqual((again, hidden_again), (rows, hidden))
        self.assertEqual(second_log, "")

    def test_second_run_does_not_bless_a_source_changed_after_the_first(self):
        (rows, _), _ = self.migrate()
        db = sqlite3.connect(self.path)
        db.execute("UPDATE bid_attachment SET sha256='changed' WHERE notice_no='R2'")
        db.execute("UPDATE bid_attachment SET fetched_at='2026-12-05T11:00:00+09:00' WHERE notice_no='R1'")
        db.commit()
        db.close()
        (again, hidden), _ = self.migrate()
        self.assertEqual(again, rows)
        self.assertEqual(sorted(hidden), ["D0", "D1", "R0", "R1", "R2"])


if __name__ == "__main__":
    unittest.main()
