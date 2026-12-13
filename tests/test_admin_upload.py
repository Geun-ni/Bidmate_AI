"""관리자가 올린 적격심사기준과 SRM 재수집.

파일 DB + 수집기 실제 함수. SRM 응답·문서 읽기·배점 추출 결과만 가짜.

    python -m unittest tests.test_admin_upload -v
"""
import argparse
import contextlib
import io
import sqlite3
import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from unittest import mock

from backend import admin_review, admin_upload, criteria_uploads
from backend.collector import collect
from backend.db import extract_evaluation_rules
from backend.db.init_db import init_db
from backend.uploaded_criteria import UploadError
from tests.test_collect_lock import FakeSrm

ADMIN = {"is_admin": True, "user_id": None}
UPLOADED, OTHER = b"uploaded-criteria", b"srm-criteria-changed"
PASS = {"category": "PASS_SCORE", "item_name": "기준점수", "rule_type": "THRESHOLD", "parameters": {"pass_score": 90}}
COMPLETE = {"rows": [{"verification_status": "UNVERIFIED"}], "issues": [], "rule_extracted": True}
PARTIAL = {"rows": [{"verification_status": "REVIEW"}], "issues": [], "detail_issues": ["산식 못 읽음"],
           "rule_extracted": False}
NOTICE_ONLY = {"A1": "입찰공고문.hwp"}
BOTH = {**NOTICE_ONLY, "A2": "적격심사 세부기준.hwp"}


class Srm(FakeSrm):
    def __init__(self, path, files, criteria=UPLOADED):
        super().__init__(path)
        self.files, self.criteria, self.downloaded = files, criteria, []

    def attachments(self, group_id):
        return [{"id": k, "name": v} for k, v in self.files.items()]

    def download(self, att_id):
        self.downloaded.append(self.files[att_id])
        return b"notice" if att_id == "A1" else self.criteria


class AdminCriteriaUploadTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = str(Path(tmp.name) / "t.sqlite3")
        for patcher in (mock.patch.object(collect, "ROOT", Path(tmp.name)),
                        mock.patch.object(collect, "document_problem", lambda *_: None),
                        mock.patch.object(collect, "read_content",
                                          lambda name, data: ("SUCCESS", data.decode(), "[]", 1, 0, None)),
                        mock.patch.object(admin_upload, "document_problem", lambda *_: None),
                        mock.patch.object(admin_upload, "detect_ext", lambda *_: "hwp")):
            patcher.start()
            self.addCleanup(patcher.stop)
        self.db = init_db(self.path)
        self.addCleanup(self.db.close)
        self.db.execute("""INSERT INTO bid_notice (notice_no, title, company_id_src, purchase_type, bid_type,
            notice_date, attend_req_close_at, progress_state, api_raw, first_seen_at, updated_at)
            VALUES ('E1', 'E1', 'COM01', 'ConstructionService', 'QualifiedEval', '20261201', '2099-01-01 18:00:00',
                    'AttendProgress', '{}', '2026-12-01', '')""")
        self.db.commit()
        self.site = sqlite3.connect(self.path, timeout=5)
        self.site.row_factory = sqlite3.Row
        self.addCleanup(self.site.close)

    def upload(self, judged=COMPLETE, **answers):
        answers = {"same_notice": True, "latest": True, **answers}

        def extract(db, no):
            att, sha = db.execute("""SELECT id, sha256 FROM bid_attachment WHERE notice_no=?
                                    AND doc_kind='CRITERIA' ORDER BY id LIMIT 1""", (no,)).fetchone()
            return {**judged, "notice_no": no, "rows": [
                {**PASS, **row, "attachment_id": att, "source_sha256": sha} for row in judged["rows"]
            ]}

        with mock.patch.object(extract_evaluation_rules, "extract_notice", side_effect=extract), \
                contextlib.redirect_stdout(io.StringIO()):
            return admin_upload.upload(self.site, ADMIN, "E1", "CRITERIA", "올린 기준서.hwp", UPLOADED,
                                       start_drafts=False, **answers)

    def collect(self, files=BOTH, criteria=UPLOADED):
        srm = Srm(self.path, files, criteria)
        with contextlib.redirect_stdout(io.StringIO()):
            collect.process_notice(self.db, srm, {"no": "E1", "noticeDate": "20261201"})
        return srm.downloaded

    def state(self):
        return criteria_uploads.status(self.db, "E1")["state"]

    def targeted(self):
        args = argparse.Namespace(notice=None, include_closed=False, refresh=False)
        return [r["no"] for r in collect.detail_targets(self.db, args)]

    def criteria_rows(self):
        return [tuple(r) for r in self.db.execute("""SELECT a.filename, a.source, c.read_status FROM bid_attachment a
            JOIN bid_document_content c ON c.attachment_id = a.id WHERE a.doc_kind='CRITERIA' ORDER BY a.id""")]

    def approve(self):
        opened = admin_review.get_review(self.site, ADMIN, "rules", "E1")
        saved = admin_review.save_draft(self.site, ADMIN, "rules", "E1",
                                        {"items": [PASS], "source_version": opened["source_version"]})
        admin_review.publish(self.site, ADMIN, "rules", "E1",
                             {"source_version": saved["source_version"], "draft_version": saved["draft_version"]})

    def test_both_answers_are_required(self):
        for answers in ({"same_notice": False}, {"latest": False}, {"same_notice": None, "latest": None}):
            with self.subTest(answers=answers), self.assertRaises(UploadError):
                self.upload(**answers)
        self.assertEqual(self.db.execute("SELECT count(*) FROM bid_attachment").fetchone()[0], 0)
        self.assertIsNone(criteria_uploads.status(self.db, "E1"))

    def test_complete_extraction_skips_only_the_criteria(self):
        got = self.upload()
        self.assertEqual(got["criteria_upload"], {"state": "COMPLETE", "reason": None})
        self.assertEqual(self.collect(), ["입찰공고문.hwp"])
        self.assertNotIn("E1", self.targeted())
        self.assertEqual(self.state(), "COMPLETE")

    def test_rule_refresh_holds_a_write_lock_before_reading_the_source(self):
        extract = extract_evaluation_rules.extract_notice

        def check_lock(db, notice_no):
            try:
                with self.assertRaisesRegex(sqlite3.OperationalError, "locked"):
                    self.db.execute("BEGIN IMMEDIATE")
            finally:
                self.db.rollback()
            return extract(db, notice_no)

        self.db.execute("PRAGMA busy_timeout=0")
        with mock.patch.object(extract_evaluation_rules, "extract_notice", side_effect=check_lock) as checked:
            got = admin_upload.upload(self.site, ADMIN, "E1", "CRITERIA", "올린 기준서.hwp", UPLOADED,
                                      start_drafts=False, same_notice=True, latest=True)
        self.assertEqual(got["rules"], 0)
        checked.assert_called_once_with(self.site, "E1")

    def test_failed_rule_save_requires_admin_reupload(self):
        self.collect(NOTICE_ONLY)
        insert = extract_evaluation_rules.insert

        def fail_after_insert(*args, **kwargs):
            self.assertEqual(insert(*args, **kwargs), 1)
            raise sqlite3.OperationalError("simulated write failure")

        with mock.patch.object(extract_evaluation_rules, "insert", side_effect=fail_after_insert):
            got = self.upload()

        self.assertIsNone(got["rules"])
        self.assertEqual(got["criteria_upload"]["state"], "INCOMPLETE")
        self.assertEqual(self.criteria_rows(), [("올린 기준서.hwp", "ADMIN_UPLOAD", "SUCCESS")])
        self.assertEqual(self.db.execute("SELECT count(*) FROM evaluation_rule").fetchone()[0], 0)
        self.assertTrue(collect.is_done(self.db, "E1"))
        self.assertNotIn("E1", self.targeted())
        review = admin_review.get_review(self.site, ADMIN, "rules", "E1")
        self.assertEqual(review["rule_review_reason"], "save_failed")
        self.assertTrue(review["source"]["can_upload"])

    def test_saved_rules_from_another_attachment_do_not_complete_the_upload(self):
        self.collect(criteria=OTHER)
        got = self.upload()

        self.assertEqual(got["rules"], 1)
        self.assertEqual(got["criteria_upload"]["state"], "INCOMPLETE")
        self.assertIn("E1", self.targeted())

    def test_upload_does_not_replace_the_state_of_a_collected_correction(self):
        save = admin_upload._save

        def save_then_collect(*args):
            out, issues = save(*args)
            collect.save_attachment(self.db, "E1", "CRITERIA", "올린 기준서.hwp", "OPEN_API", OTHER)
            with self.db:
                criteria_uploads.settle(self.db, "E1")
            return out, issues

        with mock.patch.object(admin_upload, "_save", side_effect=save_then_collect):
            got = self.upload()

        self.assertEqual(got["criteria_upload"]["state"], "SRM_RECEIVED")
        self.assertEqual(self.state(), "SRM_RECEIVED")

    def test_correction_is_received_even_after_complete_extraction(self):
        self.upload()
        self.db.execute("UPDATE bid_notice SET needs_recollect=1")
        self.db.commit()
        self.assertIn("적격심사 세부기준.hwp", self.collect(criteria=OTHER))
        self.assertEqual(self.state(), "SRM_RECEIVED")

    def test_no_download_while_extracting_and_timeout_counts_as_failure(self):
        criteria_uploads.begin(self.db, "E1")
        self.assertEqual(self.collect(), ["입찰공고문.hwp"])
        old = (datetime.now().astimezone() - timedelta(minutes=11)).isoformat(timespec="seconds")
        self.db.execute("UPDATE admin_criteria_upload SET uploaded_at=?", (old,))
        self.db.commit()
        self.assertEqual(self.state(), "INCOMPLETE")

    def test_incomplete_is_collected_again_then_once_a_day(self):
        got = self.upload(PARTIAL)
        self.assertEqual(got["criteria_upload"]["state"], "INCOMPLETE")
        self.collect(NOTICE_ONLY)  # SRM 이 기준서를 또 못 줌
        self.assertTrue(collect.is_done(self.db, "E1"))
        self.assertNotIn("E1", self.targeted())  # 오늘은 이미 시도
        self.db.execute("UPDATE admin_criteria_upload SET retried_on='2000-01-01'")
        self.db.commit()
        self.assertIn("E1", self.targeted())  # 다음 날

    def test_incomplete_is_a_target_before_the_first_retry(self):
        self.upload(PARTIAL)
        self.db.execute("INSERT INTO bid_restriction_snapshot (notice_no, fetch_status, fetched_at) "
                        "VALUES ('E1', 'SUCCESS', 'now')")
        self.db.execute("UPDATE bid_notice SET notice_doc_found=1, criteria_doc_found=1")
        self.db.commit()
        self.assertTrue(collect.is_done(self.db, "E1"))
        self.assertIn("E1", self.targeted())

    def test_same_srm_file_replaces_the_upload_and_keeps_the_approval(self):
        self.collect(NOTICE_ONLY)  # 공고문은 받았고 기준서만 못 받은 상태
        self.upload(PARTIAL)
        self.approve()
        self.collect()
        self.assertEqual(self.state(), "SRM_RECEIVED")
        self.assertEqual(self.criteria_rows(), [("적격심사 세부기준.hwp", "SRM_FALLBACK", "SUCCESS")])
        self.assertTrue(admin_review.has_current_approval(self.db, "rules", "E1"))
        self.assertIsNone(self.db.execute("SELECT source_changed_at FROM bid_notice").fetchone()[0])

    def test_different_srm_file_is_a_correction(self):
        self.collect(NOTICE_ONLY)
        self.upload(PARTIAL)
        self.approve()
        self.collect(criteria=OTHER)
        self.assertEqual(self.state(), "SRM_RECEIVED")
        self.assertEqual(self.criteria_rows(), [("올린 기준서.hwp", "ADMIN_UPLOAD", "FAILED"),
                                                ("적격심사 세부기준.hwp", "SRM_FALLBACK", "SUCCESS")])
        self.assertEqual(self.db.execute("SELECT count(*) FROM evaluation_rule WHERE updated_by='USER'").fetchone()[0], 0)
        self.assertIsNotNone(self.db.execute("SELECT source_changed_at FROM bid_notice").fetchone()[0])

    def test_failed_srm_download_of_the_same_name_does_not_mark_the_upload(self):
        self.upload(PARTIAL)
        collect.save_attachment(self.db, "E1", "CRITERIA", "올린 기준서.hwp", "SRM_FALLBACK", error="받기 실패")
        self.assertIsNone(self.db.execute("SELECT refetch_error FROM bid_attachment").fetchone()[0])


if __name__ == "__main__":
    unittest.main()
