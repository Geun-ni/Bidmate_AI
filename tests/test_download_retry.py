"""#181 SRM 목록에는 있는데 받기만 실패한 원문: 다음 수집에서 한 번 더 받고, 또 실패하면 '없음'.
관리자가 올린 파일(ADMIN_UPLOAD)은 다시 수집해도 남고, 원문이 없는 공고는 AI 실패로 남기지 않는다.

    python -m unittest tests.test_download_retry -v
"""
import json
import shutil
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from backend import admin_review, admin_upload, llm_drafts
from backend.collector import collect
from backend.db import init_db as init_db_module
from backend.db.init_db import init_db
from backend.uploaded_criteria import UploadError

ADMIN = {"user_id": None, "is_admin": True}
HTML = b"<html><body>error</body></html>"
PDF = b"%PDF-1.4 test"


class HtmlSrm:
    """첨부 목록은 있는데 내려받으면 HTML 오류 페이지만 주는 가짜 SRM (12-12 E012608725 등)"""
    def __init__(self):
        self.downloads = 0

    def find_bid(self, notice_no):
        return {"id": "B1"}

    def basic_info(self, bid_id):
        return {"attachFileGroupId": "G1"}

    def restriction(self, bid_id, cat):
        return []

    def attachments(self, group_id):
        return [{"id": "A1", "name": "입찰공고문.hwp"}, {"id": "A2", "name": "적격심사 세부기준.hwp"}]

    def download(self, att_id):
        self.downloads += 1
        return HTML


class DownloadRetryTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.path = Path(self.tmp) / "t.sqlite3"
        init_db(self.path).close()
        self.db = sqlite3.connect(self.path)
        self.db.row_factory = sqlite3.Row
        self.db.execute("PRAGMA foreign_keys = ON")
        self.db.execute("""INSERT INTO bid_notice (notice_no, title, purchase_type, bid_type, attend_req_close_at,
            api_raw, first_seen_at, updated_at)
            VALUES ('E1', '감리용역', 'ConstructionService', 'QualifiedEval', '2999-12-31 18:00:00', ?,
                    '2026-12-01', '2026-12-01')""", (json.dumps({"no": "E1"}),))
        self.db.commit()
        patch = mock.patch.object(collect, "ROOT", Path(self.tmp))
        patch.start()
        self.addCleanup(patch.stop)

    def tearDown(self):
        self.db.close()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def collect_once(self):
        collect.process_notice(self.db, HtmlSrm(), {"no": "E1", "noticeDate": "20261201"})
        return tuple(self.db.execute("SELECT notice_doc_found, criteria_doc_found FROM bid_notice "
                                     "WHERE notice_no='E1'").fetchone())

    def test_first_failure_retries_once_then_missing(self):
        self.assertEqual(self.collect_once(), (None, None))  # 첫 실패: 미확인 → 다음 수집에서 다시
        self.assertEqual(self.collect_once(), (0, 0))        # 또 실패: 없음 (더 시도 안 함)

    def test_listed_but_missing_kind_is_not_retried(self):
        """목록에 그 종류 파일이 아예 없으면 지금처럼 바로 '없음'"""
        class NoCriteria(HtmlSrm):
            def attachments(self, group_id):
                return [{"id": "A1", "name": "입찰공고문.hwp"}]
        collect.process_notice(self.db, NoCriteria(), {"no": "E1", "noticeDate": "20261201"})
        self.assertEqual(self.db.execute("SELECT criteria_doc_found FROM bid_notice").fetchone()[0], 0)

    def test_source_missing_is_not_an_ai_failure(self):
        self.collect_once()
        self.collect_once()
        out = llm_drafts.run(self.db, {"documents": (lambda db, no: self.fail("AI 를 부르면 안 됨"), "items"),
                                       "rules": (lambda db, no: self.fail("AI 를 부르면 안 됨"), "rows")},
                             now="2026-12-12 10:00:00", log=lambda s: None)
        self.assertIn("E1", out["rules"]["skipped"])
        self.assertEqual(self.db.execute("SELECT count(*) FROM llm_draft_run").fetchone()[0], 0)
        row = next(r for r in admin_review.list_reviews(self.db, ADMIN, "rules", "2026-12-12 10:00:00")["reviews"]
                   if r["notice_no"] == "E1")
        self.assertIsNone(row["llm"])
        self.assertEqual(row["source"], {"CRITERIA": "DOWNLOAD_FAILED", "can_upload": True})

    def test_old_source_unavailable_run_is_hidden(self):
        with self.db:
            self.db.execute("""INSERT INTO llm_draft_run (notice_no, kind, state, ai_status, reason, queued_at,
                               state_updated_at) VALUES ('E1', 'rules', 'FAILED', 'source_unavailable',
                               '읽은 원문 없음', 'now', 'now')""")
        self.assertIsNone(admin_review.llm_state(self.db, "rules", "E1"))

    def upload(self, **kw):
        def read_ok(filename, data):
            return ("SUCCESS", "적격심사 세부기준 본문", "[]", 1, 0, None)
        with mock.patch.object(collect, "read_content", read_ok):
            return admin_upload.upload(self.db, ADMIN, "E1", "CRITERIA", "기준서.pdf", PDF, start_drafts=False,
                                       same_notice=True, latest=True, **kw)

    def test_admin_upload_survives_recollect(self):
        self.collect_once()
        self.collect_once()
        got = self.upload()
        self.assertEqual((got["doc_kind"], got["read_status"]), ("CRITERIA", "SUCCESS"))
        self.assertEqual(self.db.execute("SELECT criteria_doc_found FROM bid_notice").fetchone()[0], 1)
        self.assertEqual(admin_review.source_state(self.db, "rules", "E1"), {"CRITERIA": "READ", "can_upload": False})
        self.assertEqual(self.collect_once(), (0, 1))  # 다시 수집해도 올린 파일은 남고 '있음'
        self.assertEqual(self.db.execute("SELECT source, download_status FROM bid_attachment WHERE filename='기준서.pdf'")
                         .fetchone()[:], ("ADMIN_UPLOAD", "SUCCESS"))

    def test_admin_upload_checks(self):
        with self.assertRaises(PermissionError):
            admin_upload.upload(self.db, {"user_id": "u", "is_admin": False}, "E1", "CRITERIA", "a.pdf", PDF)
        with self.assertRaises(UploadError):
            admin_upload.upload(self.db, ADMIN, "E1", "OTHER", "a.pdf", PDF)
        with self.assertRaises(UploadError):  # HTML 오류 페이지는 저장 안 함
            admin_upload.upload(self.db, ADMIN, "E1", "CRITERIA", "a.hwp", HTML, same_notice=True, latest=True)
        self.assertIsNone(admin_upload.upload(self.db, ADMIN, "NONE", "CRITERIA", "a.pdf", PDF))
        self.assertEqual(self.db.execute("SELECT count(*) FROM bid_attachment").fetchone()[0], 0)


class WidenAttachmentSourcesTest(unittest.TestCase):
    """운영 DB: 옛 CHECK 의 bid_attachment 를 옮겨도 원문(bid_document_content)이 남는다"""
    def test_migration_keeps_children(self):
        tmp = tempfile.mkdtemp()
        try:
            path = Path(tmp) / "t.sqlite3"
            init_db(path).close()
            db = sqlite3.connect(path)
            db.execute("PRAGMA foreign_keys = ON")
            sql = db.execute("SELECT sql FROM sqlite_master WHERE name='bid_attachment'").fetchone()[0]
            db.executescript(f"""PRAGMA foreign_keys = OFF; DROP TABLE bid_attachment;
                {sql.replace(init_db_module.ATTACHMENT_SOURCES_NEW, init_db_module.ATTACHMENT_SOURCES_OLD)};
                PRAGMA foreign_keys = ON;""")
            db.execute("INSERT INTO bid_notice (notice_no, title, api_raw, first_seen_at, updated_at) VALUES ('E1', 't', '{}', 'now', 'now')")
            db.execute("""INSERT INTO bid_attachment (id, notice_no, doc_kind, filename, source, download_status, fetched_at)
                          VALUES (7, 'E1', 'CRITERIA', 'a.hwp', 'OPEN_API', 'SUCCESS', 'now')""")
            db.execute("""INSERT INTO bid_document_content (attachment_id, read_status, text, read_at)
                          VALUES (7, 'SUCCESS', '본문', 'now')""")
            db.commit()
            self.assertTrue(init_db_module.widen_attachment_sources(db))
            self.assertFalse(init_db_module.widen_attachment_sources(db))  # 두 번째는 할 일 없음
            self.assertEqual(db.execute("SELECT text FROM bid_document_content WHERE attachment_id=7").fetchone()[0], "본문")
            db.execute("""INSERT INTO bid_attachment (notice_no, doc_kind, filename, source, download_status, fetched_at)
                          VALUES ('E1', 'CRITERIA', 'b.pdf', 'ADMIN_UPLOAD', 'SUCCESS', 'now')""")
            db.execute("DELETE FROM bid_attachment WHERE id=7")  # 참조가 새 표를 따라가는지 (CASCADE)
            self.assertEqual(db.execute("SELECT count(*) FROM bid_document_content").fetchone()[0], 0)
            self.assertEqual(db.execute("PRAGMA foreign_keys").fetchone()[0], 1)
            db.close()
        finally:
            shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    unittest.main()
