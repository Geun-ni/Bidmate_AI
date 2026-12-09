"""POST /api/qna·/api/feedback·로그인 확인 연결 테스트 — 수집 DB 사본(임시 폴더)으로 서버를 띄워 확인한다. LLM 은 부르지 않는다 (한도 0).

    python -m unittest tests.test_qna_api -v
"""
import http.client
import json
import os
import re
import shutil
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from functools import partial
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest import mock

from backend import auth, companies_api, email_code, notices_api, server
from backend.db.init_db import DEFAULT_DB_PATH, init_db


@unittest.skipUnless(DEFAULT_DB_PATH.exists(), "수집 DB 없음")
class QnaApiTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.mkdtemp()
        path = Path(cls.tmp) / "t.sqlite3"
        shutil.copy(DEFAULT_DB_PATH, path)
        init_db(path).close()  # beta_feedback 등 새 테이블
        cls.patches = [mock.patch.object(notices_api, "DEFAULT_DB_PATH", path),
                       mock.patch.object(companies_api, "DEFAULT_DB_PATH", path),
                       mock.patch.dict(os.environ, {"QNA_DAILY_LLM_LIMIT": "0"})]
        for p in cls.patches:
            p.start()
        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), partial(server.DemoHandler, directory=cls.tmp))
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()
        cls.url = f"http://127.0.0.1:{cls.server.server_port}/api/qna"
        db = notices_api.connect(path)
        cls.notice = db.execute("SELECT notice_no FROM bid_notice ORDER BY notice_no DESC LIMIT 1").fetchone()[0]
        db.close()
        db = companies_api.connect(path)
        _, token = auth.signup(db, {"email": "qna@bidmate.test", "password": "password-1"})
        db.close()
        cls.cookie = f"{auth.COOKIE}={token}"

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()
        for p in cls.patches:
            p.stop()
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def post(self, data, url=None, login=True):
        headers = {"Content-Type": "application/json", **({"Cookie": self.cookie} if login else {})}
        req = urllib.request.Request(url or self.url, data=data, method="POST", headers=headers)
        try:
            with urllib.request.urlopen(req) as res:
                return res.status, json.loads(res.read())
        except urllib.error.HTTPError as exc:
            return exc.code, json.loads(exc.read())

    def test_email_code_routes_without_login(self):
        base = self.url.replace("/api/qna", "/api/auth/")
        sent = []
        with mock.patch.object(email_code, "send_mail", lambda to, subject, text, html: sent.append(text)):
            status, body = self.post(json.dumps({"email": "nobody@bidmate.test", "purpose": "reset"}).encode(),
                                     base + "email-code", login=False)
            self.assertEqual((status, body["error"]), (404, email_code.NOT_REGISTERED))
            status, body = self.post(json.dumps({"email": "new@bidmate.test", "purpose": "signup"}).encode(),
                                     base + "email-code", login=False)
            self.assertEqual(status, 200)
        code = re.search(r"^    (\d{6})$", sent[0], re.M).group(1)
        signup = {"email": "new@bidmate.test", "password": "password-1"}
        status, body = self.post(json.dumps({**signup, "code": "000000" if code != "000000" else "111111"}).encode(),
                                 base + "signup", login=False)
        self.assertEqual(status, 400)                                   # 틀린 번호로는 가입 안 됨
        req = urllib.request.Request(base + "signup", data=json.dumps({**signup, "code": code}).encode(), method="POST",
                                     headers={"Content-Type": "application/json"})
        with urllib.request.urlopen(req) as res:
            status, body, cookie = res.status, json.loads(res.read()), res.headers.get("Set-Cookie")
        self.assertEqual((status, body["user"]["email"]), (201, "new@bidmate.test"))
        self.assertIsNone(cookie)                                       # 가입해도 로그인 안 됨 → 로그인 화면에서 로그인
        with mock.patch.object(email_code, "send_mail", mock.Mock(side_effect=OSError("down"))),                 mock.patch("sys.stderr"):
            status, body = self.post(json.dumps({"email": "qna@bidmate.test", "purpose": "reset"}).encode(),
                                     base + "email-code", login=False)
        self.assertEqual(status, 503)                                   # 메일 실패는 알려 준다

    def get_status(self, path, login):
        req = urllib.request.Request(self.url.replace("/api/qna", path),
                                     headers={"Cookie": self.cookie} if login else {})
        try:
            with urllib.request.urlopen(req) as res:
                return res.status
        except urllib.error.HTTPError as exc:
            exc.close()
            return exc.code

    def oversized(self, path, length):
        """본문 없이 Content-Length 만 크게 보낸다 (서버가 본문을 읽기 전에 거절하는지 확인. 실제로 큰 본문을
        보내면 서버가 안 읽고 닫아 Windows 에서 연결 리셋이 날 수 있다)"""
        conn = http.client.HTTPConnection("127.0.0.1", self.server.server_port, timeout=10)
        conn.putrequest("POST", path)
        conn.putheader("Content-Type", "application/json")
        conn.putheader("Content-Length", str(length))
        conn.endheaders()
        res = conn.getresponse()
        out = res.status, json.loads(res.read())
        conn.close()
        return out

    def ask(self, body):
        return self.post(json.dumps(body, ensure_ascii=False).encode("utf-8"))

    def test_general_question_delegates_to_screen(self):
        self.assertEqual(self.ask({"question": "오늘 참가 가능한 공고 알려줘"}), (200, {"delegate": "local"}))

    def test_notice_question_answers_with_sources(self):
        status, body = self.ask({"question": "면허 조건 알려줘", "notice_no": self.notice})
        self.assertEqual(status, 200)
        self.assertIn("answer", body)
        self.assertIsInstance(body["sources"], list)

    def test_bad_input_is_400(self):
        self.assertEqual(self.ask({"question": ""})[0], 400)
        self.assertEqual(self.ask({"question": "x" * 1001})[0], 400)
        self.assertEqual(self.post(b"{not json")[0], 400)

    def test_too_large_request_is_400(self):
        status, body = self.oversized("/api/qna", server.QNA_MAX_BYTES + 1)
        self.assertEqual((status, body["error"]), (400, "질문 요청이 너무 큽니다."))

    def test_feedback_saved_and_size_limited(self):
        url = self.url.replace("/qna", "/feedback")
        body = {"kind": "general", "category": "IDEA", "message": "구글 캘린더 한 번에", "context": {"page": "/"}}
        status, res = self.post(json.dumps(body, ensure_ascii=False).encode("utf-8"), url)
        self.assertEqual((status, res["ok"]), (200, True))
        self.assertEqual(self.post(json.dumps({"kind": "general"}).encode(), url)[0], 400)
        self.assertEqual(self.oversized("/api/feedback", server.FEEDBACK_MAX_BYTES + 1)[0], 400)

    def test_admin_feedback_needs_login(self):
        url = self.url.replace("/qna", "/admin/feedback")
        try:
            urllib.request.urlopen(url)
            code = 200
        except urllib.error.HTTPError as exc:
            code = exc.code
            exc.close()
        self.assertEqual(code, 401)

    def test_llm_usage_admin_only(self):
        base = self.url.replace("/qna", "/llm-usage")
        self.assertEqual(self.get_status("/api/llm-usage", login=False), 401)
        self.assertEqual(self.get_status("/api/llm-usage/page", login=False), 401)
        self.assertEqual(self.get_status("/api/llm-usage", login=True), 403)        # 관리자 아님
        with mock.patch.dict(os.environ, {"ADMIN_EMAIL": "qna@bidmate.test"}):
            req = urllib.request.Request(base, headers={"Cookie": self.cookie})
            with urllib.request.urlopen(req) as res:
                data = json.loads(res.read())
            self.assertTrue({"rows", "total", "model_prices_usd_per_1m"} <= data.keys())
            req = urllib.request.Request(base + "/page", headers={"Cookie": self.cookie})
            with urllib.request.urlopen(req) as res:
                self.assertIn("text/html", res.headers["Content-Type"])
                self.assertIn("LLM 사용량", res.read().decode("utf-8"))

    def test_llm_failures_need_login(self):
        try:
            urllib.request.urlopen(self.url.replace("/qna", "/admin/llm-failures"))
            code = 200
        except urllib.error.HTTPError as exc:
            code = exc.code
            exc.close()
        self.assertEqual(code, 401)

    def test_notice_data_needs_login(self):
        """공고 목록·상세·배점·일정은 로그인 전에도 보인다 (#107). 브리핑·전체 일정·챗봇·점수는 로그인 필요 (#70)"""
        for path in ("/api/notices", "/api/notices?include_closed=1", f"/api/notices/{self.notice}",
                     f"/api/notices/{self.notice}/evaluation", f"/api/notices/{self.notice}/schedule"):
            with self.subTest(path=path):
                self.assertEqual(self.get_status(path, login=False), 200)
        self.assertNotEqual(self.get_status("/api/attachments/1", login=False), 401)  # 파일 없으면 404
        for path in (f"/api/notices/{self.notice}/briefing", "/api/schedule"):
            with self.subTest(path=path):
                self.assertEqual(self.get_status(path, login=False), 401)
        self.assertEqual(self.get_status("/api/notices", login=True), 200)
        self.assertEqual(self.get_status(f"/api/notices/{self.notice}", login=True), 200)
        body = json.dumps({"question": "면허 조건 알려줘", "notice_no": self.notice}, ensure_ascii=False).encode()
        self.assertEqual(self.post(body, login=False)[0], 401)
        self.assertEqual(self.post(json.dumps({"inputs": {}}).encode(),
                                   self.url.replace("/qna", f"/notices/{self.notice}/score"), login=False)[0], 401)

    def test_cookie_secure_behind_https(self):
        def login_cookie(headers):
            conn = http.client.HTTPConnection("127.0.0.1", self.server.server_port, timeout=10)
            conn.request("POST", "/api/auth/login", json.dumps({"email": "qna@bidmate.test", "password": "password-1"}),
                         {"Content-Type": "application/json", **headers})
            res = conn.getresponse()
            res.read()
            conn.close()
            return res.getheader("Set-Cookie")
        self.assertIn("; Secure", login_cookie({"X-Forwarded-Proto": "https"}))
        self.assertNotIn("Secure", login_cookie({}))

    def test_extraction_reaction_needs_login(self):
        url = self.url.replace("/qna", "/feedback")
        body = json.dumps({"kind": "reaction", "target": "documents", "ref_id": 1, "value": "up"}).encode()
        self.assertEqual(self.post(body, url, login=False)[0], 401)
        self.assertEqual(self.post(body, url)[0], 200)

    def test_remember_login(self):
        """로그인 유지 체크: 7일 쿠키 / 안 하면 브라우저 닫으면 지워지는 쿠키 + 12시간 토큰"""
        import time

        def login_cookie(extra):
            conn = http.client.HTTPConnection("127.0.0.1", self.server.server_port, timeout=10)
            conn.request("POST", "/api/auth/login", json.dumps({"email": "qna@bidmate.test", "password": "password-1",
                                                                **extra}), {"Content-Type": "application/json"})
            res = conn.getresponse()
            res.read()
            conn.close()
            cookie = res.getheader("Set-Cookie")
            expires = int(cookie.split(";")[0].split("=", 1)[1].split(".")[1])
            return cookie, expires - time.time()

        kept, kept_left = login_cookie({"remember": True})
        short, short_left = login_cookie({})
        self.assertIn(f"Max-Age={auth.SESSION_SECONDS}", kept)
        self.assertNotIn("Max-Age", short)
        self.assertAlmostEqual(kept_left, auth.SESSION_SECONDS, delta=60)
        self.assertAlmostEqual(short_left, auth.SHORT_SESSION_SECONDS, delta=60)
        self.assertNotIn("Max-Age", login_cookie({"remember": "yes"})[0])        # true 일 때만 유지
