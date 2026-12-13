import argparse
import html
import os
import json
import mimetypes
from http.cookies import SimpleCookie
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, quote, unquote, urlsplit

from ai.summary import summarize_notice
from ai import qna
from backend import (admin_members, admin_review, admin_upload, auth, briefing, companies_api, email_code, favorites, feedback, llm_usage_store, notices_api, notifications, retention,
                     schedule, scoring, uploaded_criteria)
from backend.matching import match_notice


ROOT = Path(__file__).resolve().parents[1]
DEMO_DATA = ROOT / "data" / "sample" / "demo.json"
QNA_MAX_BYTES = 64 * 1024  # 챗봇 요청 본문 상한 (질문 1,000자 + 대화 이력)
FEEDBACK_MAX_BYTES = 5 * 1024 * 1024  # 베타 의견 본문 상한 (첨부 이미지 3MB → base64 약 4MB)
DEV_PAGE = Path(__file__).with_name("dev_page.html")  # --dev 일 때만 /dev 로 연다 (API 확인용, 배포 서버에서는 끔)


def build_demo():
    data = json.loads(DEMO_DATA.read_text(encoding="utf-8"))
    profile = data["profile"]
    recommendations = []
    for notice in data["notices"]:
        reasons = match_notice(profile, notice)
        if reasons is None:
            continue
        recommendations.append({
            "id": notice["id"],
            "title": notice["title"],
            "issuer": notice["issuer"],
            "deadline": notice["deadline"],
            "budget": notice["budget"],
            "reasons": reasons,
            **summarize_notice(notice),
        })
    return {"profile": profile, "recommendations": recommendations}


class DemoHandler(SimpleHTTPRequestHandler):
    extensions_map = {
        **SimpleHTTPRequestHandler.extensions_map,
        ".html": "text/html; charset=utf-8",
        ".css": "text/css; charset=utf-8",
        ".js": "text/javascript; charset=utf-8",
    }

    def send_json(self, status, payload, cookie=None, keep=True, cookie_name=None, cookie_path="/"):
        response = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        if cookie is not None:  # 빈 문자열이면 쿠키 삭제 (로그아웃)
            secure = "; Secure" if self.headers.get("X-Forwarded-Proto") == "https" else ""  # nginx 뒤 https 배포
            # 로그인 유지(keep) 안 했으면 Max-Age 없음 → 브라우저를 닫으면 지워진다
            age = f"; Max-Age={auth.SESSION_SECONDS}" if cookie and keep else "" if cookie else "; Max-Age=0"
            self.send_header("Set-Cookie", f"{cookie_name or auth.COOKIE}={cookie}; Path={cookie_path}; HttpOnly; "
                                           f"SameSite=Lax{age}{secure}")
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(response)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(response)

    def send_html(self, body):
        body = body.encode("utf-8") if isinstance(body, str) else body
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def juso_popup(self, method):
        """/dev 의 주소검색 팝업 중계 (행안부 도로명주소 팝업 API, 키: .env ADRRESS_API_KEY).
        GET → 행안부 주소검색 창으로 넘김, POST ← 행안부가 고른 주소를 돌려줌 → 부모 창 jusoCallBack 호출"""
        if method == "GET":
            key = auth._env("ADRRESS_API_KEY")
            if not key:
                self.send_html("<p>.env 에 ADRRESS_API_KEY 가 없습니다.</p>")
                return
            return_url = f"http://{self.headers.get('Host')}/dev/juso-popup"
            self.send_html(f"""<!doctype html><meta charset="utf-8"><title>주소 검색</title>
<form id="f" method="post" action="https://business.juso.go.kr/addrlink/addrLinkUrl.do">
<input type="hidden" name="confmKey" value="{html.escape(key)}">
<input type="hidden" name="returnUrl" value="{html.escape(return_url)}">
<input type="hidden" name="resultType" value="4"></form>
<script>document.getElementById('f').submit();</script>""")
            return
        length = int(self.headers.get("Content-Length") or 0)
        data = {k: v[0] for k, v in parse_qs(self.rfile.read(length).decode("utf-8")).items()}
        payload = json.dumps(data, ensure_ascii=True).replace("</", "<\\/")
        self.send_html(f"""<!doctype html><meta charset="utf-8"><script>
if (window.opener && window.opener.jusoCallBack) window.opener.jusoCallBack({payload});
window.close();</script>""")

    def do_GET(self):
        url = urlsplit(self.path)
        dev = getattr(self.server, "dev_page", False)
        if url.path == "/dev" and dev:
            self.send_html(DEV_PAGE.read_bytes())
        elif url.path == "/dev/juso-popup" and dev:
            self.juso_popup("GET")
        elif url.path == "/api/demo":  # 가상 데이터 데모 (기본 화면 frontend/ 가 사용)
            self.send_json(200, build_demo())
        elif url.path == "/api/notices" or (url.path.startswith("/api/notices/") and len(url.path.split("/")) <= 5):
            self.handle_notices(url)
        elif url.path.startswith("/api/attachments/") and len(url.path.split("/")) == 4:
            self.handle_attachment(url.path.split("/")[3])
        elif url.path.startswith("/api/"):
            self.handle_api("GET", url)
        else:
            super().do_GET()

    def do_POST(self):
        url = urlsplit(self.path)
        if url.path == "/dev/juso-popup" and getattr(self.server, "dev_page", False):
            self.juso_popup("POST")
        else:
            self.handle_api("POST", url)

    def do_PUT(self):
        self.handle_api("PUT", urlsplit(self.path))

    def do_DELETE(self):
        self.handle_api("DELETE", urlsplit(self.path))

    def read_json(self):
        length = int(self.headers.get("Content-Length") or 0)
        return json.loads(self.rfile.read(length) or b"{}") if length else {}

    def session_user(self, db, admin_page=False):
        """admin_page(회원관리 화면·API)면 그 화면 전용 관리자 쿠키를 먼저 보고, 없거나 풀렸으면 본사이트 쿠키"""
        cookie = SimpleCookie(self.headers.get("Cookie") or "")
        if admin_page and admin_members.COOKIE in cookie:
            user = auth.user_from_token(db, cookie[admin_members.COOKIE].value)
            if user and user["is_admin"]:
                return {**user, "admin_cookie": True}  # 화면이 로그아웃 버튼을 보여 줄지 정한다
        return auth.user_from_token(db, cookie[auth.COOKIE].value) if auth.COOKIE in cookie else None

    def handle_admin_login(self, action, db, body):
        """POST /api/admin/members/login · logout — 회원관리 화면 전용 쿠키만 주고 지운다 (본사이트 로그인은 그대로).
        로그인은 본사이트와 같은 검사(7번 틀리면 잠김)를 거치고, 관리자 계정만 받는다. 로그인 유지 없음 (12시간)"""
        cookie = {"cookie_name": admin_members.COOKIE, "cookie_path": admin_members.COOKIE_PATH}
        if action == "logout":
            self.send_json(200, {"user": None}, cookie="", **cookie)
            return
        try:
            user, token = auth.login(db, {"email": body.get("email"), "password": body.get("password")})
        except auth.AuthError as exc:
            self.send_json(401, {"error": str(exc)})
            return
        if not user["is_admin"]:
            self.send_json(403, {"error": "관리자 계정이 아닙니다."})
            return
        self.send_json(200, {"user": user}, cookie=token, keep=False, **cookie)

    def route(self, method, parts, query, user):
        """→ (함수, 로그인 필요 여부) 또는 None. 함수(db, body) → 결과(None 이면 404). GET 은 읽기 전용 DB"""
        q = lambda k: query.get(k, [""])[0]
        match (method, parts):
            case ("POST", ["api", "notices", no, "briefing"]):       # AI 브리핑 만들기 (하루 한도, 만드는 중이면 202)
                return (lambda db, b: briefing.generate(db, unquote(no))), True
            case ("GET", ["api", "notifications"]):                  # 내 알림 목록 + 안 읽은 개수 (?limit=)
                return (lambda db, b: notifications.list_notifications(db, user, q("limit") or None)), True
            case ("GET", ["api", "notifications", "email-prefs"]):   # 메일로 받을 알림 종류 + 고를 수 있는 종류
                return (lambda db, b: notifications.email_prefs(db, user)), True
            case ("PUT", ["api", "notifications", "email-prefs"]):   # {"email_prefs": [...]} 화면 알림은 항상, 메일만 선택
                return (lambda db, b: notifications.set_email_prefs(db, user, b)), True
            case ("POST", ["api", "notifications", "read"]):          # 읽음 {"id": n} (없으면 전부)
                return (lambda db, b: notifications.mark_read(db, user, b)), True
            case ("POST", ["api", "qna"]):                            # 챗봇 답변 (하루 LLM 한도는 AI 모듈이 확인)
                return (lambda db, b: qna.answer(db, b, user)), True
            case ("POST", ["api", "auth", "email-code"]):             # 인증번호 메일 {email, purpose: signup|reset}
                return (lambda db, b: email_code.request_code(db, b)), False
            case ("POST", ["api", "auth", "email-code", "check"]):    # 인증번호만 확인 {email, purpose, code} → {ok}
                return (lambda db, b: email_code.check_code(db, b)), False
            case ("POST", ["api", "auth", "password", "reset"]):      # 비밀번호 찾기 {email, code, password}
                return (lambda db, b: email_code.reset_password(db, b)), False
            case ("POST", ["api", "feedback"]):                       # 베타 의견 저장 (로그인 없이도 가능)
                return (lambda db, b: feedback.save(db, b, user)), False
            case ("GET", ["api", "admin", "feedback"]):               # 베타 의견 목록 (관리자만, ?kind=&limit=&offset=)
                return (lambda db, b: feedback.list_feedback(
                    db, user, {k: q(k) for k in feedback.LIST_FILTERS}, q("limit") or 50, q("offset") or 0)), True
            case ("GET", ["api", "admin", "feedback", "export"]):     # 의견 CSV 내려받기 (목록과 같은 필터)
                return (lambda db, b: feedback.export_csv(db, user, {k: q(k) for k in feedback.LIST_FILTERS})), True
            case ("GET", ["api", "admin", "feedback", fid]):          # 의견 1건 + 첨부 이미지 (관리자만)
                return (lambda db, b: feedback.get_feedback(db, user, fid)), True
            case ("PUT", ["api", "admin", "feedback", fid]):          # 처리 상태 {"status": NEW|CHECKED|DONE}
                return (lambda db, b: feedback.set_status(db, user, fid, b)), True
            case ("GET", ["api", "admin", "companies"]):              # 전체 업체 목록 (관리자만, ?q=&limit=&offset=)
                return (lambda db, b: companies_api.admin_companies(db, user, q("q"), q("limit") or 50, q("offset") or 0)), True
            case ("GET", ["api", "admin", "members"]):                # 회원관리: 회원 목록·요약·기간별 추이 (관리자만, ?from=&to=)
                return (lambda db, b: admin_members.list_members(db, user, q("from"), q("to"))), True
            case ("GET", ["api", "admin", "members", "page"]):        # 회원관리 화면 (수정·삭제 버튼)
                return (lambda db, b: admin_members.render_page(user)), False  # 로그인 안 했으면 안내 화면
            case ("PUT", ["api", "admin", "members", uid]):           # 이메일 바꾸기 {"email"}
                return (lambda db, b: admin_members.update_email(db, user, uid, b)), True
            case ("PUT", ["api", "admin", "members", "companies", cid]):  # 업체 이름 바꾸기 {"company_name"}
                return (lambda db, b: admin_members.rename_company(db, user, cid, b)), True
            case ("POST", ["api", "admin", "members", uid, "unlock"]):  # 로그인 잠김 풀기
                return (lambda db, b: admin_members.unlock(db, user, uid)), True
            case ("POST", ["api", "admin", "members", uid, "owner"]):   # 업체 소유자로 지정 {"company_id"} (원래 소유자는 구성원)
                return (lambda db, b: admin_members.make_owner(db, user, uid, b)), True
            case ("DELETE", ["api", "admin", "members", uid]):        # 회원 탈퇴 처리 (720시간 뒤 삭제. 관리자·구성원·합류 요청 있는 업체 소유자는 불가)
                return (lambda db, b: admin_members.delete(db, user, uid)), True
            case ("GET", ["api", "admin", "reviews"]):               # 검토 대상 공고 (관리자만, ?kind=documents|rules)
                return (lambda db, b: admin_review.list_reviews(db, user, q("kind"))), True
            case ("GET", ["api", "admin", "reviews", kind, no]):     # 공고 1건: 첨부·초안·반영된 내용
                return (lambda db, b: admin_review.get_review(db, user, kind, no)), True
            case ("GET", ["api", "admin", "reviews", kind, no, "history"]):  # AI 실행·반영 기록, 최초 초안 ↔ 최종 비교 (#140)
                return (lambda db, b: admin_review.history(db, user, kind, no)), True
            case ("GET", ["api", "admin", "reviews", kind, no, "runs", rid]):  # AI 실행 1건: 원래 응답·검증 실패 이유 (#177)
                return (lambda db, b: admin_review.run_detail(db, user, kind, no, rid)), True
            case ("PUT", ["api", "admin", "reviews", kind, no]):     # 임시 저장 {"items": [...]} (사용자에게 안 보임)
                return (lambda db, b: admin_review.save_draft(db, user, kind, no, b)), True
            case ("POST", ["api", "admin", "reviews", kind, no, "publish"]):  # 서버 반영 (검토 완료)
                return (lambda db, b: admin_review.publish(db, user, kind, no, b)), True
            case ("POST", ["api", "admin", "reviews", kind, no, "restore"]):  # AI 초안 불러오기 {"run_id"} → 편집본만 (#140)
                return (lambda db, b: admin_review.restore(db, user, kind, no, b)), True
            case ("PUT", ["api", "admin", "notices", no, "attachments"]):  # 원문 파일 올리기 (본문=파일, ?kind=&filename=) → AI 초안 (#181)
                return (lambda db, b: admin_upload.upload(db, user, no, q("kind"), q("filename"), b,
                                                          same_notice=q("same_notice") == "yes",
                                                          latest=q("latest") == "yes")), True
            case ("GET", ["api", "admin", "llm-failures"]):           # LLM 실패 사례 목록·유형별 건수 (관리자만, ?days=&task=&limit=)
                return (lambda db, b: llm_usage_store.list_failures(
                    db, user, q("days") or 30, q("task") or None, q("limit") or 100)), True
            case ("GET", ["api", "admin", "llm-failures", fid]):      # 실패 1건 + 응답 본문 (관리자만)
                return (lambda db, b: llm_usage_store.get_failure(db, user, fid)), True
            case ("GET", ["api", "llm-usage"]):                       # LLM 호출·토큰·예상 비용 (관리자만, ?days=30)
                return (lambda db, b: llm_usage_store.admin_summary(db, user, int(q("days") or 30))), True
            case ("GET", ["api", "llm-usage", "page"]):               # 위 내용을 표 화면으로
                return (lambda db, b: llm_usage_store.render_html(
                    llm_usage_store.admin_summary(db, user, int(q("days") or 30)))), True
            case ("GET", ["api", "auth", "me"]):                     # 로그인 안 했으면 {"user": null}
                return (lambda db, b: {"user": user}), False
            case ("POST", ["api", "notices", no, "score"]):          # 예상 점수 계산 (저장 안 함)
                # company_id 를 주면 공용 배점이 없을 때 그 업체가 올린 기준서로 계산 (소속 업체만)
                return (lambda db, b: scoring.calculate(
                    db, no, b.get("inputs") or {},
                    company_id=b.get("company_id") if b.get("company_id") and user and
                    auth.can_access_company(db, user, b.get("company_id")) else None,
                    rules_version=b.get("rules_version"))), True  # 화면이 그린 산식 버전 (다르면 400)
            case ("PUT", ["api", "companies", cid, "uploaded-criteria", no]):  # 기준서 직접 올리기 (본문=파일)
                return (lambda db, b: uploaded_criteria.upload(db, cid, no, q("filename"), b, user)), True
            case ("GET", ["api", "companies", cid, "uploaded-criteria", no]):
                return (lambda db, b: uploaded_criteria.get(db, cid, no, user)), True
            case ("DELETE", ["api", "companies", cid, "uploaded-criteria", no]):
                return (lambda db, b: uploaded_criteria.remove(db, cid, no, user)), True
            case ("GET", ["api", "schedule"]) if q("favorites") in ("1", "true"):  # 내 관심공고 일정만 (로그인)
                return (lambda db, b: schedule.list_events(db, q("from") or None, q("to") or None,
                                                           user_id=user["user_id"])), True
            case ("GET", ["api", "schedule"]):                       # 달력: ?from=YYYY-MM-DD&to=YYYY-MM-DD
                return (lambda db, b: schedule.list_events(db, q("from") or None, q("to") or None)), True
            case ("GET", ["api", "favorites"]):                      # 내 관심공고 목록
                return (lambda db, b: favorites.list_favorites(db, user)), True
            case ("PUT", ["api", "favorites", no]):                  # 별표 켜기
                return (lambda db, b: favorites.add(db, user, no)), True
            case ("DELETE", ["api", "favorites", no]):               # 별표 끄기
                return (lambda db, b: favorites.remove(db, user, no)), True
            case ("GET", ["api", "reference", "regions"]):
                return (lambda db, b: companies_api.regions(db)), False
            case ("GET", ["api", "reference", "region-match"]):     # 주소 팝업 결과 → SRM 광역·시군구
                return (lambda db, b: companies_api.region_match(db, q("si"), q("sgg"))), False
            case ("GET", ["api", "reference", "licenses"]):
                return (lambda db, b: companies_api.licenses(db, q("q"))), False
            case ("GET", ["api", "reference", "qualifications"]):
                return (lambda db, b: companies_api.qualifications(db)), False
            case ("GET", ["api", "companies"]):                      # 내 업체 목록 (관리자는 전체)
                return (lambda db, b: companies_api.list_companies(db, user)), True
            case ("GET", ["api", "companies", "lookup"]):            # 가입 화면: 사업자번호로 합류할 업체 찾기
                return (lambda db, b: companies_api.lookup_by_brn(db, q("brn"))), False
            case ("GET", ["api", "companies", cid, "members"]):       # 소속·합류 요청 목록 (소유자·관리자)
                return (lambda db, b: companies_api.members(db, cid, user)), True
            case ("PUT", ["api", "companies", cid, "members", uid]):  # 합류 승인·거절 {"status": "ACTIVE"|"REJECTED"}
                return (lambda db, b: companies_api.set_member_status(db, cid, uid, b.get("status"), user)), True
            case ("POST", ["api", "companies", cid, "join-requests"]):  # 가입 후 기존 업체 합류 요청
                return (lambda db, b: companies_api.request_join(db, cid, user)), True
            case ("DELETE", ["api", "companies", cid, "members", "me"]):  # 구성원 나가기·합류 요청 취소
                return (lambda db, b: companies_api.leave_company(db, cid, user)), True
            case ("DELETE", ["api", "companies", cid]):  # 업체 삭제 (소유자 혼자일 때만)
                return (lambda db, b: companies_api.delete_company(db, cid, user)), True
            case ("PUT", ["api", "companies", cid, "owner"]):  # 소유자 넘기기 {"user_id"} (소유자·관리자)
                return (lambda db, b: companies_api.transfer_owner(db, cid, b.get("user_id"), user)), True
            case ("POST", ["api", "companies"]):  # 같은 사업자번호 업체가 있으면 409 + company
                return (lambda db, b: companies_api.create_company(db, b, user)), True
            case ("GET", ["api", "companies", cid]):
                return (lambda db, b: companies_api.get_company(db, cid, user)), True
            case ("PUT", ["api", "companies", cid]):
                return (lambda db, b: companies_api.update_company(db, cid, b, user)), True
            case ("PUT", ["api", "companies", cid, "evaluation-drafts", no]):  # 계산 + 저장
                return (lambda db, b: companies_api.save_evaluation(db, cid, no, b.get("inputs") or {}, user,
                                                                       b.get("rules_version"))), True
            case ("GET", ["api", "companies", cid, "evaluation-drafts", no]):
                return (lambda db, b: companies_api.get_evaluation_draft(db, cid, no, user)), True
        return None

    def handle_auth(self, action, db, body):
        """POST /api/auth/signup · login · logout. login 은 쿠키를 함께 보낸다 ({"remember": true} 면 로그인 유지 7일).
        signup 은 이메일 인증번호(code, POST /api/auth/email-code 로 받음)가 맞아야 하고, 쿠키를 안 준다 (가입 후 로그인 화면에서 로그인)"""
        if action == "logout":
            self.send_json(200, {"user": None}, cookie="")
            return
        try:
            if action == "signup":
                email_code.check(db, body.get("email"), "SIGNUP", body.get("code"))
                user, token = auth.signup(db, body)
                email_code.discard(db, body.get("email"), "SIGNUP")
            else:
                user, token = auth.login(db, body)
        except auth.AuthError as exc:
            self.send_json(401, {"error": str(exc)})
            return
        except ValueError as exc:
            self.send_json(400, {"error": str(exc)})
            return
        if action == "signup":
            self.send_json(201, {"user": user})
            return
        self.send_json(200, {"user": user}, cookie=token, keep=auth.remember(body))

    def handle_withdraw(self, db, body):
        """DELETE /api/auth/me {password} → 200 {message} + 로그인 쿠키 삭제 / 400 {error} (비밀번호·막힘) / 401 (로그인 안 됨)"""
        user = self.session_user(db)
        if user is None:
            self.send_json(401, {"error": "로그인이 필요합니다."})
            return
        try:
            result = auth.withdraw(db, user, body)
        except retention.WithdrawError as exc:
            self.send_json(400, {"error": str(exc)})
            return
        self.send_json(200, result, cookie="")

    def handle_api(self, method, url):
        parts = [unquote(p) for p in url.path.strip("/").split("/")]
        raw = method == "PUT" and len(parts) == 5 and (parts[3] == "uploaded-criteria" or  # 파일 그대로 받음
                                                       parts[1:3] == ["admin", "notices"] and parts[4] == "attachments")
        try:
            if method == "POST" and parts == ["api", "qna"]:
                length = int(self.headers.get("Content-Length") or 0)
                if not 0 <= length <= QNA_MAX_BYTES:
                    self.send_json(400, {"error": "질문 요청이 너무 큽니다."})
                    return
            if method == "POST" and parts == ["api", "feedback"]:
                length = int(self.headers.get("Content-Length") or 0)
                if not 0 <= length <= FEEDBACK_MAX_BYTES:
                    self.send_json(400, {"error": "첨부파일 크기를 확인해주세요. (최대 3MB)"})
                    return
            if raw:
                length = int(self.headers.get("Content-Length") or 0)
                if length > uploaded_criteria.MAX_BYTES:
                    self.send_json(400, {"error": "첨부파일 크기를 확인해주세요. (최대 20MB)"})
                    return
                body = self.rfile.read(length)
            else:
                body = self.read_json() if method in ("POST", "PUT") or parts == ["api", "auth", "me"] else {}
        except ValueError:
            self.send_json(400, {"error": "JSON 형식이 아닙니다."})
            return
        is_auth = method == "POST" and len(parts) == 3 and parts[:2] == ["api", "auth"] and \
            parts[2] in ("signup", "login", "logout")
        withdraw = method == "DELETE" and parts == ["api", "auth", "me"]  # 회원 탈퇴 {password} (#173)
        admin_login = method == "POST" and len(parts) == 4 and parts[:3] == ["api", "admin", "members"] and \
            parts[3] in ("login", "logout")
        try:
            db = companies_api.connect() if is_auth or admin_login or method != "GET" else notices_api.connect()
        except notices_api.DatabaseMissing as exc:
            self.send_json(503, {"error": str(exc)})
            return
        try:
            if is_auth:
                self.handle_auth(parts[2], db, body)
                return
            if admin_login:
                self.handle_admin_login(parts[3], db, body)
                return
            if withdraw:
                self.handle_withdraw(db, body)
                return
            user = self.session_user(db, admin_page=parts[:3] == ["api", "admin", "members"])
            found = self.route(method, parts, parse_qs(url.query), user)
            if found is None:
                self.send_json(404, {"error": "없는 경로입니다."})
                return
            func, need_login = found
            if need_login and user is None:
                self.send_json(401, {"error": "로그인이 필요합니다."})
                return
            result = func(db, body)
            if result is None:
                self.send_json(404, {"error": "찾을 수 없습니다."})
            elif isinstance(result, str):  # HTML 화면 (LLM 사용량 표)
                self.send_html(result)
            elif isinstance(result, tuple):  # (파일 이름, CSV 바이트) → 내려받기 (의견 CSV)
                filename, data = result
                self.send_response(200)
                self.send_header("Content-Type", "text/csv; charset=utf-8")
                self.send_header("Content-Disposition", f"attachment; filename*=UTF-8''{quote(filename)}")
                self.send_header("Content-Length", str(len(data)))
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                self.wfile.write(data)
            else:
                status = 202 if isinstance(result, dict) and result.get("status") == "generating" else 200
                self.send_json(201 if method == "POST" and parts[1] == "companies" else status, result)
        except auth.AuthError as exc:  # 로그인 필요 (추출 결과·챗봇 반응)
            self.send_json(401, {"error": str(exc)})
        except PermissionError as exc:  # 관리자 전용 (feedback 조회), 업체정보 수정은 소유자만
            self.send_json(403, {"error": str(exc)})
        except companies_api.DuplicateCompany as exc:  # 이미 등록된 사업자번호 → 그 업체로 합류 안내
            self.send_json(409, {"error": str(exc), "company": exc.company})
        except (companies_api.InputError, uploaded_criteria.UploadError, admin_review.ReviewError, scoring.RulesChanged,
                admin_members.MemberError, retention.WithdrawError) as exc:
            self.send_json(400, {"error": str(exc)})
        except (TypeError, ValueError, IndexError, KeyError) as exc:  # 입력값 형식 오류
            self.send_json(400, {"error": f"입력값을 확인하세요: {exc}"})
        except briefing.LimitReached as exc:  # AI 브리핑 새로 만들기 꺼 둠 (BRIEFING_DAILY_LLM_LIMIT=0)
            self.send_json(429, {"error": str(exc)})
        except briefing.BriefingFailed as exc:  # AI 호출·검증 실패
            self.send_json(502, {"error": str(exc)})
        except email_code.NotRegistered as exc:  # 비밀번호 찾기: 가입 안 된 이메일
            self.send_json(404, {"error": str(exc)})
        except email_code.MailError as exc:  # 인증 메일 발송 실패
            self.send_json(503, {"error": str(exc)})
        except Exception as exc:
            self.send_json(500, {"error": f"{type(exc).__name__}: {exc}"})
        finally:
            db.close()

    def handle_attachment(self, attachment_id):
        """GET /api/attachments/<첨부 id> — 수집기가 받아 둔 원본 파일 (공고 상세 attachments[].id)"""
        if not attachment_id.isdigit():
            self.send_json(404, {"error": "첨부를 찾을 수 없습니다."})
            return
        try:
            db = notices_api.connect()
        except notices_api.DatabaseMissing as exc:
            self.send_json(503, {"error": str(exc)})
            return
        try:  # 원본 파일은 로그인 전에도 받을 수 있다 (#107)
            found = notices_api.attachment_file(db, int(attachment_id))
        finally:
            db.close()
        if found is None:
            self.send_json(404, {"error": "서버에 저장된 파일이 없습니다."})
            return
        filename, data = found
        self.send_response(200)
        self.send_header("Content-Type", mimetypes.guess_type(filename)[0] or "application/octet-stream")
        self.send_header("Content-Disposition", f"attachment; filename*=UTF-8''{quote(filename)}")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def handle_notices(self, url):
        """GET /api/notices[?include_closed=1][&detail=1] · GET /api/notices/<공고번호>[/evaluation] — 수집기 DB 조회."""
        try:
            db = notices_api.connect()
        except notices_api.DatabaseMissing as exc:
            self.send_json(503, {"error": str(exc)})
            return
        try:
            # 목록·상세·배점·일정은 로그인 전에도 보여 준다. AI 브리핑만 로그인 필요 (#107)
            if url.path.endswith("/briefing") and self.session_user(db) is None:
                self.send_json(401, {"error": "로그인이 필요합니다."})
                return
            if url.path == "/api/notices":
                query = parse_qs(url.query)
                include_closed = query.get("include_closed", ["0"])[0] in ("1", "true")
                keyword = query.get("q", [""])[0]
                detail = query.get("detail", ["0"])[0] in ("1", "true")  # 공고마다 상세를 붙여서 (화면 1번 요청)
                self.send_json(200, notices_api.list_notices(db, include_closed, q=keyword, detail=detail))
                return
            parts = url.path.strip("/").split("/")  # ['api', 'notices', 공고번호(, 'evaluation')]
            if len(parts) == 4 and parts[3] == "evaluation":
                notice = notices_api.get_evaluation(db, unquote(parts[2]))
            elif len(parts) == 4 and parts[3] == "briefing":  # 저장된 AI 브리핑 (LLM 안 부름)
                notice = briefing.get_briefing(db, unquote(parts[2]))
            elif len(parts) == 4 and parts[3] == "schedule":  # 공고 1건 일정 (날짜 없는 서류 제출기한 포함)
                notice = schedule.list_events(db, notice_no=unquote(parts[2]))
            elif len(parts) == 3:
                notice = notices_api.get_notice(db, unquote(parts[2]))
            else:
                self.send_json(404, {"error": "없는 경로입니다."})
                return
            if notice is None:
                self.send_json(404, {"error": "공고를 찾을 수 없습니다."})
            else:
                self.send_json(200, notice)
        except Exception as exc:  # DB 잠김 등: 화면에서 원인을 보여 줄 수 있게 JSON으로 응답
            self.send_json(500, {"error": f"{type(exc).__name__}: {exc}"})
        finally:
            db.close()


def main():
    parser = argparse.ArgumentParser(description="입찰메이트 로컬 서버 (데모 화면 + 공고 조회 API)")
    parser.add_argument("--port", type=int, default=8000)
    parser.add_argument("--dev", action="store_true", help="API 확인 페이지 /dev 열기 (로컬 개발용)")
    args = parser.parse_args()
    handler = partial(DemoHandler, directory=str(ROOT / "frontend"))

    # Windows 는 SO_REUSEADDR 이면 같은 포트에 서버가 여러 개 떠도 에러가 안 나서 옛 서버가 응답한다 → 막는다
    ThreadingHTTPServer.allow_reuse_address = os.name != "nt"
    with ThreadingHTTPServer(("127.0.0.1", args.port), handler) as server:
        server.dev_page = args.dev
        print(f"입찰메이트 http://127.0.0.1:{server.server_port}  (DB: {notices_api.DEFAULT_DB_PATH})", flush=True)
        if args.dev:
            print(f"API 확인 페이지 http://127.0.0.1:{server.server_port}/dev", flush=True)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass


if __name__ == "__main__":
    main()
