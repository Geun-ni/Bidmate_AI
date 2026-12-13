"""수집 중인 공고는 관리자가 고치지 못한다. 공고마다 AI 초안까지 끝나면 풀리고, 수집기가 죽어도 잠겨 남지 않는다.

파일 DB + 수집기 main(). SRM·공식 API·AI 초안 프로세스는 가짜.

    python -m unittest tests.test_collect_guard -v
"""
import contextlib
import io
import os
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from backend import admin_review, admin_upload, collect_lock, llm_drafts, uploaded_criteria
from backend.collector import collect
from backend.db.init_db import init_db
from tests.test_collect_lock import FakeSrm

ADMIN = {"is_admin": True, "user_id": None}
PASS = {"category": "PASS_SCORE", "item_name": "기준점수", "rule_type": "THRESHOLD", "parameters": {"pass_score": 90}}


class CollectGuardTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.path = str(self.root / "t.sqlite3")
        for patcher in (mock.patch.object(collect, "ROOT", self.root),
                        mock.patch.object(admin_upload, "document_problem", lambda *_: None),
                        mock.patch.object(admin_upload, "detect_ext", lambda *_: "hwp")):
            patcher.start()
            self.addCleanup(patcher.stop)
        self.db = init_db(self.path)
        self.db.row_factory = sqlite3.Row
        self.addCleanup(self.db.close)
        self.notice("E1")  # 덜 받음, 진행 중
        self.notice("E2", done=True)
        self.notice("E3", close="2000-01-01 18:00:00")  # 덜 받았지만 마감

    def notice(self, no, done=False, close="2099-01-01 18:00:00"):
        self.db.execute("""INSERT INTO bid_notice (notice_no, title, company_id_src, purchase_type, bid_type,
            notice_date, attend_req_close_at, progress_state, api_raw, first_seen_at, updated_at, notice_doc_found,
            criteria_doc_found) VALUES (?, ?, 'COM01', 'ConstructionService', 'QualifiedEval', '20261201', ?,
            'AttendProgress', '{}', '2026-12-01', '', ?, ?)""", (no, no, close, *((1, 1) if done else (None, None))))
        if done:
            self.db.execute("INSERT INTO bid_restriction_snapshot (notice_no, fetch_status, fetched_at) "
                            "VALUES (?, 'SUCCESS', 'now')", (no,))
        self.db.commit()

    def version(self, no):
        return admin_review.source_fingerprint(self.db, no)

    def save(self, no):
        return admin_review.save_draft(self.db, ADMIN, "rules", no, {"items": [PASS], "source_version": self.version(no)})

    def upload(self, no):
        with contextlib.redirect_stdout(io.StringIO()):
            return admin_upload.upload(self.db, ADMIN, no, "NOTICE", "공고문.hwp", b"data", start_drafts=False)

    def start(self, *nos):
        lock = collect_lock.start(self.db)
        collect_lock.hold(self.db, nos)
        return lock

    def assert_blocked(self, call, error=admin_review.ReviewError):
        with self.assertRaises(error) as caught:
            call()
        self.assertEqual(str(caught.exception), collect_lock.MESSAGE)

    def test_admin_changes_are_refused_only_for_held_notices(self):
        saved = self.save("E1")
        body = {"source_version": saved["source_version"], "draft_version": saved["draft_version"]}
        lock = self.start("E1")
        self.assert_blocked(lambda: self.save("E1"))
        self.assert_blocked(lambda: admin_review.publish(self.db, ADMIN, "rules", "E1", body))
        self.assert_blocked(lambda: admin_review.restore(self.db, ADMIN, "rules", "E1", {"run_id": 1}))
        self.assert_blocked(lambda: self.upload("E1"), uploaded_criteria.UploadError)
        self.assertEqual(self.db.execute("SELECT count(*) FROM bid_attachment").fetchone()[0], 0)
        self.assertTrue(admin_review.get_review(self.db, ADMIN, "rules", "E1")["collecting"])  # 보기는 됨
        draft = self.root / "d.json"
        draft.write_text('{"notice_no": "E1", "source_version": "[]", "items": []}', encoding="utf-8")
        self.assertEqual(admin_review.import_drafts(self.db, "rules", [draft]), ([], [("E1", collect_lock.MESSAGE)]))
        for no in ("E2", "E3"):
            self.assertEqual(self.save(no)["collecting"], False)
        collect_lock.finish(self.db, lock)
        admin_review.publish(self.db, ADMIN, "rules", "E1", body)

    def test_dead_collector_leaves_nothing_locked(self):
        lock = self.start("E1")
        self.assertTrue(collect_lock.held(self.db, "E1"))
        lock.close()  # 프로세스가 죽으면 잠금만 풀리고 번호는 남는다
        self.assertEqual(self.db.execute("SELECT count(*) FROM collect_hold").fetchone()[0], 1)
        self.assertFalse(collect_lock.held(self.db, "E1"))
        self.save("E1")

    def run_collector(self, on_draft=None, srm=None):
        srm = srm or (lambda **_: FakeSrm(self.path))

        def run(command, **kwargs):
            on_draft(command, kwargs) if on_draft else None

        with mock.patch.object(sys, "argv", ["collect", "--db", self.path]), \
                mock.patch.object(collect.clients, "SrmClient", srm), \
                mock.patch.object(collect.clients, "load_api_key", lambda *_: "k"), \
                mock.patch.object(collect, "fetch_list", lambda *_: ([], [])), \
                mock.patch.object(collect.subprocess, "run", run), \
                contextlib.redirect_stdout(io.StringIO()):
            collect.main()

    def test_each_notice_is_released_after_its_ai_draft(self):
        self.notice("E4")
        seen = []

        def on_draft(command, kwargs):
            no = command[-1]
            self.assertEqual(command[command.index("--only") + 1], no)
            self.assertNotIn("HTTPS_PROXY", {k.upper() for k in kwargs["env"]})
            seen.append((no, [n for n in ("E1", "E4") if collect_lock.held(self.db, n)]))

        with mock.patch.dict(os.environ, {"HTTPS_PROXY": "socks5h://127.0.0.1:1080"}):
            self.run_collector(on_draft)
        self.assertEqual(seen, [("E1", ["E1", "E4"]), ("E4", ["E4"])])
        self.assertFalse(collect_lock.running(self.db))
        self.assertEqual(self.db.execute("SELECT count(*) FROM collect_hold").fetchone()[0], 0)

    def test_second_collector_exits_without_srm_requests(self):
        lock = self.start("E1")
        with self.assertRaises(SystemExit):
            self.run_collector(srm=mock.Mock(side_effect=AssertionError("SRM 요청")))
        self.assertTrue(collect_lock.held(self.db, "E1"))  # 먼저 돌던 수집기의 잠금은 그대로
        collect_lock.finish(self.db, lock)

    def test_only_keeps_the_batch_target_rules(self):
        self.db.execute("UPDATE llm_draft_policy SET full_draft_since='2026-12-10T00:00:00+09:00'")
        self.db.commit()

        def targets(**kwargs):
            return [r["notice_no"] for r in llm_drafts.targets(self.db, "documents", "2026-12-13 00:00:00", **kwargs)]

        self.assertEqual(targets(notices={"E1"}), ["E1"])  # --notice 는 기준을 건너뜀
        self.assertEqual(targets(only={"E1"}), [])  # 옛 공고: 일괄 실행에서 대상이 아니면 --only 에서도 아님
        self.db.execute("UPDATE bid_notice SET first_seen_at='2026-12-11T00:00:00+09:00' WHERE notice_no IN ('E1','E2')")
        self.db.commit()
        self.assertEqual(targets(only={"E1"}), ["E1"])


if __name__ == "__main__":
    unittest.main()
