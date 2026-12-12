"""공고 AI 브리핑 (#90) — 수집 DB 사본으로 확인한다. LLM 은 가짜 함수로 바꿔서 부르지 않는다.

    python -m unittest tests.test_briefing -v
"""
import json
import os
import shutil
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from functools import partial
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest import mock

from backend import admin_review, auth, briefing, companies_api, notices_api, server
from backend.db.init_db import DEFAULT_DB_PATH, init_db


def fake(calls, delay=0):
    def caller(notice_no, evidence, *, documents_under_review=False):
        calls.append((notice_no, evidence, documents_under_review))
        time.sleep(delay)
        first = next(e for e in evidence if e["kind"] != "document")
        return {"checks": [{"text": "확인", "evidence_ids": [first["id"]]}], "document_ids": [], "sources": [first]}
    return caller


@unittest.skipUnless(DEFAULT_DB_PATH.exists(), "수집 DB 없음")
class BriefingTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.path = Path(self.tmp) / "t.sqlite3"
        shutil.copy(DEFAULT_DB_PATH, self.path)
        init_db(self.path).close()
        self.patches = [mock.patch.object(notices_api, "DEFAULT_DB_PATH", self.path),
                        mock.patch.object(companies_api, "DEFAULT_DB_PATH", self.path),
                        mock.patch.dict(os.environ, {"BRIEFING_DAILY_LLM_LIMIT": ""}),  # 설정 없음 = 제한 없음
                        mock.patch.object(auth, "ENV_PATH", Path(self.tmp) / "없는.env")]
        for p in self.patches:
            p.start()
        self.db = companies_api.connect(self.path)
        self.no = self.db.execute(f"""SELECT e.notice_no FROM evaluation_rule e JOIN bid_notice n USING (notice_no)
            WHERE {notices_api.SCOPE} AND NOT {admin_review.PQ_SQL} GROUP BY e.notice_no ORDER BY e.notice_no LIMIT 1""").fetchone()[0]

    def tearDown(self):
        self.db.close()
        for p in self.patches:
            p.stop()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_get_does_not_call_llm_and_reuses_by_version(self):
        calls = []
        self.assertEqual(briefing.get_briefing(self.db, self.no)["status"], "missing")
        self.assertEqual(briefing.generate(self.db, self.no, fake(calls))["status"], "ready")
        self.assertEqual(briefing.get_briefing(self.db, self.no)["status"], "ready")
        self.assertEqual(briefing.generate(self.db, self.no, fake(calls))["status"], "ready")
        self.assertEqual(len(calls), 1)                                  # 같은 근거면 다시 안 부름
        self.assertIsNone(briefing.get_briefing(self.db, "없는공고"))

    def test_evidence_change_hides_old_briefing(self):
        briefing.generate(self.db, self.no, fake([]))
        with self.db:
            self.db.execute("UPDATE evaluation_rule SET max_score=COALESCE(max_score,0)+1 WHERE notice_no=? "
                            "AND parent_id IS NULL AND category!='PASS_SCORE'", (self.no,))
        self.assertEqual(briefing.get_briefing(self.db, self.no)["status"], "missing")

    def test_failure_clears_generating(self):
        def broken(*a, **k):
            raise RuntimeError("API 오류")
        with self.assertRaises(briefing.BriefingFailed):
            briefing.generate(self.db, self.no, broken)
        self.assertEqual(briefing.get_briefing(self.db, self.no)["status"], "missing")  # 만드는 중 표시는 지운다
        self.assertEqual(briefing.generate(self.db, self.no, fake([]))["status"], "ready")  # 다시 누르면 다시 시도

    def test_no_daily_limit(self):
        """#115: 서로 다른 공고 11건을 같은 날 새로 만들어도 하루 한도에 막히지 않는다 (양수 설정값도 한도 아님)"""
        nos = [r[0] for r in self.db.execute(f"""SELECT e.notice_no FROM evaluation_rule e JOIN bid_notice n USING (notice_no)
            WHERE {notices_api.SCOPE} GROUP BY e.notice_no ORDER BY e.notice_no LIMIT 11""")]
        self.assertEqual(len(nos), 11)
        calls = []
        with mock.patch.dict(os.environ, {"BRIEFING_DAILY_LLM_LIMIT": "10"}):
            for no in nos:
                self.assertEqual(briefing.generate(self.db, no, fake(calls))["status"], "ready")
        self.assertEqual(len(calls), 11)
        for no in nos:  # 다시 조회·생성해도 저장된 결과를 써서 추가 호출 없음
            self.assertEqual(briefing.get_briefing(self.db, no)["status"], "ready")
            briefing.generate(self.db, no, fake(calls))
        self.assertEqual(len(calls), 11)

    def test_blank_setting_means_no_limit(self):
        """.env 에 'BRIEFING_DAILY_LLM_LIMIT=' 처럼 값만 비어 있어도 새로 만들 수 있다 (#115)"""
        env = Path(self.tmp) / ".env"
        for line in ("BRIEFING_DAILY_LLM_LIMIT=", "BRIEFING_DAILY_LLM_LIMIT=  "):
            env.write_text(line, encoding="utf-8")
            with mock.patch.object(auth, "ENV_PATH", env):
                self.assertFalse(briefing._disabled())
        env.write_text("BRIEFING_DAILY_LLM_LIMIT=0", encoding="utf-8")
        with mock.patch.object(auth, "ENV_PATH", env):
            self.assertTrue(briefing._disabled())
        with mock.patch.dict(os.environ, {"BRIEFING_DAILY_LLM_LIMIT": " "}):
            self.assertFalse(briefing._disabled())

    def test_zero_blocks_new_but_keeps_saved(self):
        """BRIEFING_DAILY_LLM_LIMIT=0: 새로 만들기만 막고 저장된 요약은 그대로 보인다"""
        briefing.generate(self.db, self.no, fake([]))
        other = self.db.execute(f"""SELECT e.notice_no FROM evaluation_rule e JOIN bid_notice n USING (notice_no)
            WHERE {notices_api.SCOPE} AND NOT {admin_review.PQ_SQL} AND e.notice_no != ? GROUP BY e.notice_no LIMIT 1""", (self.no,)).fetchone()[0]
        calls = []
        with mock.patch.dict(os.environ, {"BRIEFING_DAILY_LLM_LIMIT": "0"}):
            self.assertEqual(briefing.get_briefing(self.db, self.no)["status"], "ready")
            self.assertEqual(briefing.generate(self.db, self.no, fake(calls))["status"], "ready")
            with self.assertRaises(briefing.LimitReached):
                briefing.generate(self.db, other, fake(calls))
        self.assertEqual(calls, [])

    def test_concurrent_requests_call_once(self):
        calls, results = [], []

        def run():
            db = companies_api.connect(self.path)
            db.execute("PRAGMA busy_timeout=5000")
            results.append(briefing.generate(db, self.no, fake(calls, delay=0.5))["status"])
            db.close()
        threads = [threading.Thread(target=run) for _ in range(3)]
        for t in threads:
            t.start()
            time.sleep(0.05)
        for t in threads:
            t.join()
        self.assertEqual(len(calls), 1)
        self.assertEqual(sorted(results), ["generating", "generating", "ready"])

    def test_documents_left_out_while_under_review(self):
        with mock.patch.object(briefing.admin_review, "documents_under_review", return_value=True):
            found, under_review = briefing.evidence(self.db, self.no)
        self.assertTrue(under_review)
        self.assertFalse([e for e in found if e["kind"] == "document"])

    def test_documents_keep_alternative_group(self):
        with self.db:
            self.db.execute("""INSERT INTO required_document_item(notice_no, stage, position, name, requirement_type,
                alternative_group, source_quote) VALUES (?, 'BASIC', 9001, '특허등록원부', 'CONDITIONAL', 'patent', '원문')""",
                            (self.no,))
        with mock.patch.object(briefing.admin_review, "documents_under_review", return_value=False):
            found, _ = briefing.evidence(self.db, self.no)
        doc = next(e for e in found if e["kind"] == "document" and e["label"] == "특허등록원부")
        self.assertEqual(doc["alternative_group"], "patent")

    def test_api_login_and_status_codes(self):
        _, token = auth.signup(self.db, {"email": "brief@bidmate.test", "password": "password-1"})
        srv = ThreadingHTTPServer(("127.0.0.1", 0), partial(server.DemoHandler, directory=self.tmp))
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        url = f"http://127.0.0.1:{srv.server_port}/api/notices/{self.no}/briefing"

        def call(method, login=True):
            req = urllib.request.Request(url, data=b"{}" if method == "POST" else None, method=method,
                                         headers={"Cookie": f"{auth.COOKIE}={token}"} if login else {})
            try:
                with urllib.request.urlopen(req) as res:
                    return res.status, json.loads(res.read())
            except urllib.error.HTTPError as exc:
                return exc.code, json.loads(exc.read())
        try:
            self.assertEqual(call("GET", login=False)[0], 401)
            self.assertEqual(call("POST", login=False)[0], 401)
            self.assertEqual(call("GET"), (200, {"status": "missing", "briefing": None}))
            with mock.patch("ai.notice_briefing.generate_briefing", fake([])):
                status, body = call("POST")
            self.assertEqual((status, body["status"]), (200, "ready"))
            with mock.patch.dict(os.environ, {"BRIEFING_DAILY_LLM_LIMIT": "0"}):
                with self.db:
                    self.db.execute("DELETE FROM notice_briefing")
                self.assertEqual(call("POST")[0], 429)
        finally:
            srv.shutdown()
            srv.server_close()


if __name__ == "__main__":
    unittest.main()
