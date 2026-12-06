"""이메일 인증번호 (backend/email_code.py). 메일은 실제로 보내지 않고 가짜 발송 함수로 확인한다.

    python -m unittest tests.test_email_code -v
"""
import os
import sqlite3
import time
import unittest
from unittest.mock import patch

from backend import auth, email_code
from backend.companies_api import InputError
from backend.db.init_db import init_db


class EmailCodeTest(unittest.TestCase):
    def setUp(self):
        self.db = init_db(":memory:")
        self.db.row_factory = sqlite3.Row
        self.addCleanup(self.db.close)
        env = patch.dict(os.environ, {"SESSION_SECRET": "s"})
        env.start()
        self.addCleanup(env.stop)
        self.user, self.session = auth.signup(self.db, {"email": "a@b.com", "password": "old-pass-1"})
        self.sent = []

    def send(self, to, subject, text):
        self.sent.append((to, subject, text))

    def code(self, email, purpose):
        email_code.request_code(self.db, {"email": email, "purpose": purpose}, send=self.send)
        return self.sent[-1][2].split("인증번호: ")[1][:6]

    def wrong(self, code):
        return "000000" if code != "000000" else "111111"

    def age(self, seconds):  # 보낸 시각·만료를 과거로 돌린다
        self.db.execute("UPDATE email_code SET sent_at=sent_at-?, expires_at=expires_at-?", (seconds, seconds))
        self.db.commit()

    # 비밀번호 찾기
    def test_reset_unknown_email_not_registered(self):
        with self.assertRaises(email_code.NotRegistered):
            email_code.request_code(self.db, {"email": "nobody@b.com", "purpose": "reset"}, send=self.send)
        self.assertEqual(self.sent, [])

    def test_reset_then_login(self):
        code = self.code("A@b.com", "reset")
        self.assertEqual(self.sent[0][0], "a@b.com")
        email_code.reset_password(self.db, {"email": "a@b.com", "code": code, "password": "new-pass-1"})
        self.assertEqual(auth.login(self.db, {"email": "a@b.com", "password": "new-pass-1"})[0]["email"], "a@b.com")
        with self.assertRaises(auth.AuthError):
            auth.login(self.db, {"email": "a@b.com", "password": "old-pass-1"})
        self.assertIsNone(auth.user_from_token(self.db, self.session))       # 기존 로그인도 풀림
        with self.assertRaises(InputError):                                    # 같은 번호 재사용 안 됨
            email_code.reset_password(self.db, {"email": "a@b.com", "code": code, "password": "new-pass-2"})

    def test_short_password(self):
        code = self.code("a@b.com", "reset")
        with self.assertRaises(InputError):
            email_code.reset_password(self.db, {"email": "a@b.com", "code": code, "password": "short"})

    # 회원가입
    def test_signup_code_for_registered_email_refused(self):
        with self.assertRaises(InputError):
            email_code.request_code(self.db, {"email": "a@b.com", "purpose": "signup"}, send=self.send)

    def test_signup_code_check_and_discard(self):
        code = self.code("new@b.com", "signup")
        email_code.check(self.db, "new@b.com", "SIGNUP", code)
        email_code.discard(self.db, "new@b.com", "SIGNUP")
        with self.assertRaises(InputError):
            email_code.check(self.db, "new@b.com", "SIGNUP", code)

    def test_purpose_not_mixed(self):
        code = self.code("new@b.com", "signup")
        with self.assertRaises(InputError):
            email_code.check(self.db, "new@b.com", "RESET", code)

    # 공통 제한
    def test_wrong_code_limited(self):
        code = self.code("new@b.com", "signup")
        for left in (4, 3, 2, 1):
            with self.assertRaisesRegex(InputError, f"남은 횟수 {left}번"):
                email_code.check(self.db, "new@b.com", "SIGNUP", self.wrong(code))
        with self.assertRaisesRegex(InputError, "다시 받아"):
            email_code.check(self.db, "new@b.com", "SIGNUP", self.wrong(code))
        with self.assertRaisesRegex(InputError, "다시 받아"):                 # 5번 틀린 뒤엔 맞는 번호도 안 됨
            email_code.check(self.db, "new@b.com", "SIGNUP", code)

    def test_expired(self):
        code = self.code("new@b.com", "signup")
        self.age(email_code.CODE_SECONDS + 1)
        with self.assertRaises(InputError):
            email_code.check(self.db, "new@b.com", "SIGNUP", code)

    def test_resend_wait_then_new_code(self):
        first = self.code("new@b.com", "signup")
        with self.assertRaisesRegex(InputError, "초 뒤에"):
            self.code("new@b.com", "signup")
        self.age(email_code.RESEND_SECONDS)
        second = self.code("new@b.com", "signup")
        if first != second:
            with self.assertRaises(InputError):                                # 새로 받으면 옛 번호는 무효
                email_code.check(self.db, "new@b.com", "SIGNUP", first)
        email_code.check(self.db, "new@b.com", "SIGNUP", second)

    def test_bad_input(self):
        for body in ({"email": "a@b.com", "purpose": "x"}, {"email": "not-mail", "purpose": "signup"}):
            with self.assertRaises(InputError):
                email_code.request_code(self.db, body, send=self.send)

    def test_mail_failure(self):
        def down(to, subject, text):
            raise OSError("smtp down")
        with patch("sys.stderr"), self.assertRaises(email_code.MailError):
            email_code.request_code(self.db, {"email": "new@b.com", "purpose": "signup"}, send=down)
        self.assertIsNone(self.db.execute("SELECT 1 FROM email_code").fetchone())  # 실패하면 바로 다시 받을 수 있음


if __name__ == "__main__":
    unittest.main()
