"""관리자 회원관리 — 회원 목록·가입 추이·방문자 수 + 이메일 수정·잠김 풀기·삭제. 관리자만.

    GET    /api/admin/members              회원·업체 목록 + 요약 + 기간별 추이 (?from=&to=, 기본 최근 7일, from=all 은 전체)
    GET    /api/admin/members/page         위 내용을 화면으로 (수정·삭제 버튼, 의존 파일 없음)
    POST   /api/admin/members/login        {"email", "password"} 이 화면에만 관리자 로그인 (본사이트 로그인은 그대로)
    POST   /api/admin/members/logout       이 화면 로그인만 풀기
    PUT    /api/admin/members/<id>         {"email"} 이메일(로그인 아이디) 바꾸기
    PUT    /api/admin/members/companies/<id>  {"company_name"} 업체 이름 바꾸기 (그 업체 회원 모두에게 같이 바뀜)
    POST   /api/admin/members/<id>/unlock  로그인 7번 실패로 잠긴 계정 풀기
    DELETE /api/admin/members/<id>         회원 삭제
    POST   /api/admin/members/<id>/owner   {"company_id"} 이 회원을 그 업체 소유자로 (원래 소유자는 구성원이 된다)

- 로그인: 이 화면 전용 쿠키(COOKIE, 경로 COOKIE_PATH 아래에만 감)가 있으면 그 계정, 없으면 본사이트 쿠키.
  본사이트에 일반 계정으로 로그인한 채로 이 화면에서 관리자로 로그인해도 본사이트 로그인은 안 바뀐다.
- 관리자 계정(.env ADMIN_EMAIL)은 삭제·이메일 수정 불가. 다른 회원을 관리자 이메일로 바꾸는 것도 막는다.
- 업체 소유자는 그 업체에 승인된 구성원이 남아 있으면 삭제 불가. 혼자인 업체는 업체도 같이 지운다.
- 회원에 딸린 업체 소속·알림·관심공고 등은 DB 외래키(ON DELETE CASCADE / SET NULL)로 정리된다.
- 바꾸기 전 회원 정보는 서버 로그(journal)에 한 줄 JSON 으로 남긴다 (event=admin_member_*).
- 방문자: nginx 가 브라우저마다 심는 익명 쿠키 번호(bm_vid, deploy/nginx-bidmate.conf) 기준. 접속 로그에서
  화면 JS(/assets/index-*.js)를 받은 줄만 센다 (봇 제외, 한국 날짜, 팀원 포함).
    방문자 = 그날 온 쿠키 번호 수 / 방문 횟수 = 같은 번호가 30분 넘게 쉬었다 오면 새 방문
    재방문자 = 그날 온 번호 중 그 전 날에도 온 번호 (서버 로그가 남은 14일 안에서만 판단)
  쿠키 적용 전 날짜·로그를 못 읽을 때(권한 없음)는 비워 둔다.
"""
import glob
import gzip
import html
import json
import os
import re
from collections import defaultdict
from datetime import datetime, timedelta

from backend import auth, companies_api

DAYS = 7           # 기본 조회 기간 (최근 7일)
MAX_DAYS = 730     # 한 번에 볼 수 있는 기간 (2년)
ACCESS_LOG = os.environ.get("NGINX_ACCESS_LOG", "/var/log/nginx/access.log*")
LOG_LINE = re.compile(r'^\S+ \S+ \S+ \[(\d{2}/\w{3}/\d{4}:\d{2}:\d{2}:\d{2})[^\]]*\] "GET /assets/index-[^" ]*\.js[^"]*" '
                      r'\d+ \S+ "[^"]*" "([^"]*)" "([^"]*)" "([^"]*)"')
SESSION_GAP = timedelta(minutes=30)  # 이만큼 쉬었다 오면 새 방문
BOT = re.compile(r"bot|crawl|spider|slurp|preview|monitor|curl|python|wget|headless", re.I)


COOKIE = "bidmate_admin_session"   # 이 화면 전용 로그인 쿠키
COOKIE_PATH = "/api/admin/members"  # 본사이트에는 안 보낸다


class MemberError(ValueError):
    """400: 지울 수 없음·잘못된 이메일 등"""


def _require_admin(user):
    if not user or not user.get("is_admin"):
        raise PermissionError("관리자만 볼 수 있습니다.")


def _log(event, **fields):
    print(json.dumps({"event": event, "at": datetime.now().isoformat(timespec="seconds"), **fields},
                     ensure_ascii=False), flush=True)


def _companies(db, user_id):
    return [dict(r) for r in db.execute("""
        SELECT c.company_id, c.company_name, cu.role, cu.membership_status,
               (SELECT count(*) FROM company_user o WHERE o.company_id = c.company_id AND o.user_id <> cu.user_id
                  AND o.membership_status = 'ACTIVE') AS other_members
        FROM company_user cu JOIN company c ON c.company_id = cu.company_id
        WHERE cu.user_id = ? ORDER BY c.company_name""", (user_id,))]


def _delete_check(email, companies):
    """→ (막는 이유 또는 None, 같이 지워질 업체 이름들)"""
    if email.lower() in auth.admin_emails():
        return "관리자 계정은 삭제할 수 없습니다.", []
    owned = [c for c in companies if c["role"] == "OWNER"]
    busy = [c["company_name"] for c in owned if c["other_members"]]
    if busy:
        return f"구성원이 남아 있는 업체의 소유자입니다: {', '.join(busy)}", []
    return None, [c["company_name"] for c in owned]


_parsed = {}  # 로그 파일 → ((수정 시각, 크기), [(쿠키 번호, 시각)]). 지난 로그(.gz)는 안 바뀌어 한 번만 읽는다


def _file_hits(path):
    st = os.stat(path)
    key = (st.st_mtime, st.st_size)
    if path in _parsed and _parsed[path][0] == key:
        return _parsed[path][1]
    found = []
    opener = gzip.open if path.endswith(".gz") else open
    with opener(path, "rt", encoding="utf-8", errors="replace") as f:
        for line in f:
            if "/assets/index-" not in line:  # 정규식 전에 빠르게 거른다 (대부분 API 요청 줄)
                continue
            m = LOG_LINE.match(line)
            if not m or BOT.search(m.group(2)):
                continue
            vid = m.group(3) if m.group(3) != "-" else m.group(4)  # 받은 쿠키, 없으면 이번에 심은 쿠키
            if vid == "-":
                continue
            found.append((vid.split("=", 1)[-1], datetime.strptime(m.group(1), "%d/%b/%Y:%H:%M:%S")))  # 서버 시간 = 한국
    _parsed[path] = (key, found)
    return found


def visitor_stats(pattern=ACCESS_LOG):
    """접속 로그 → {"days": {YYYY-MM-DD: {"visitors", "visits", "returning"}} (쿠키 번호가 있는 날만),
    "total": 로그 전체 기간의 방문자 수} 또는 None (로그를 못 읽음)"""
    hits = defaultdict(list)  # 쿠키 번호 → 화면을 연 시각들
    try:
        files = glob.glob(pattern)
        if not files:
            return None
        for path in set(_parsed) - set(files):  # 회전으로 사라진 파일
            del _parsed[path]
        for path in files:
            for vid, t in _file_hits(path):
                hits[vid].append(t)
    except OSError:
        return None
    days = defaultdict(lambda: {"visitors": 0, "visits": 0, "returning": 0})
    for times in hits.values():
        times.sort()
        first_day, seen, prev = times[0].date(), set(), None
        for t in times:
            d = days[t.strftime("%Y-%m-%d")]
            if t.date() not in seen:
                seen.add(t.date())
                d["visitors"] += 1
                d["returning"] += t.date() > first_day
            if prev is None or t - prev > SESSION_GAP:
                d["visits"] += 1
            prev = t
    return {"days": dict(days), "total": len(hits)}


def _day(value, name):
    try:
        return datetime.strptime(value, "%Y-%m-%d")
    except (TypeError, ValueError):
        raise MemberError(f"{name} 날짜는 YYYY-MM-DD 로 넣으세요.") from None


def list_members(db, user, start="", end="", today=None):
    """GET /api/admin/members?from=YYYY-MM-DD&to=YYYY-MM-DD (기본 최근 7일, from=all 이면 첫 가입일부터)"""
    _require_admin(user)
    today = today or datetime.now().strftime("%Y-%m-%d")
    admins = auth.admin_emails()
    members = []
    for r in db.execute("SELECT user_id, email, display_name, created_at, failed_logins, locked_at "
                        "FROM app_user ORDER BY created_at DESC"):
        companies = _companies(db, r["user_id"])
        blocked, also = _delete_check(r["email"], companies)
        members.append({**dict(r), "is_admin": r["email"].lower() in admins, "companies": companies,
                        "delete_blocked": blocked, "delete_companies": also})
    signups = defaultdict(int)
    for m in members:
        signups[(m["created_at"] or "")[:10]] += 1
    company_days = defaultdict(int)
    for (created,) in db.execute("SELECT created_at FROM company"):
        company_days[(created or "")[:10]] += 1
    last = _day(end or today, "끝")
    if start == "all":
        first = min([d for d in [*signups, *company_days] if d] or [today])
        first = _day(first, "시작")
    else:
        first = _day(start, "시작") if start else last - timedelta(days=DAYS - 1)
    if first > last:
        raise MemberError("시작 날짜가 끝 날짜보다 늦습니다.")
    if (last - first).days > MAX_DAYS:
        raise MemberError(f"조회 기간은 {MAX_DAYS + 1}일까지입니다.")
    days = [(first + timedelta(days=i)).strftime("%Y-%m-%d") for i in range((last - first).days + 1)]
    stats = visitor_stats()
    visits = stats["days"] if stats else {}
    since = min(visits) if visits else None  # 쿠키 집계가 시작된 날
    def counted(d):
        return since is not None and d >= since
    empty = {"visitors": 0, "visits": 0, "returning": 0}
    trend = [{"day": d, "signups": signups.get(d, 0), "companies": company_days.get(d, 0),
              **(visits.get(d, empty) if counted(d) else {"visitors": None, "visits": None, "returning": None})}
             for d in days]
    company_list = [dict(r) for r in db.execute("""
        SELECT c.company_id, c.company_name, c.business_registration_no, c.representative_name, c.created_at,
               (SELECT u.email FROM company_user o JOIN app_user u ON u.user_id = o.user_id
                 WHERE o.company_id = c.company_id AND o.role = 'OWNER' LIMIT 1) AS owner_email,
               (SELECT count(*) FROM company_user o WHERE o.company_id = c.company_id
                 AND o.membership_status = 'ACTIVE') AS members,
               (SELECT count(*) FROM company_user o WHERE o.company_id = c.company_id
                 AND o.membership_status = 'PENDING') AS pending
        FROM company c ORDER BY c.created_at DESC""")]
    people = defaultdict(list)  # 업체 탭 소유자 드롭다운: 승인된 구성원 중에서 고른다
    for r in db.execute("""SELECT o.company_id, o.user_id, u.email, o.role FROM company_user o
                           JOIN app_user u ON u.user_id = o.user_id WHERE o.membership_status = 'ACTIVE'
                           ORDER BY o.role = 'OWNER' DESC, u.email"""):
        people[r["company_id"]].append({"user_id": r["user_id"], "email": r["email"], "role": r["role"]})
    for c in company_list:
        c["people"] = people[c["company_id"]]
    return {"me": user["email"], "today": today, "from": days[0], "to": days[-1], "members": members, "company_list": company_list, "trend": trend,
            "visitors_available": stats is not None, "visitors_since": since,
            "summary": {"members": len(members), "companies": len(company_list),
                        "visitors": stats["total"] if since else None}}  # 총 방문자: 서버 로그가 남은 기간 전체


def _target(db, user_id):
    row = db.execute("SELECT user_id, email, display_name, created_at, failed_logins, locked_at FROM app_user "
                     "WHERE user_id=?", (user_id,)).fetchone()
    return dict(row) if row else None


def update_email(db, user, user_id, body):
    """PUT /api/admin/members/<id> {"email"}"""
    _require_admin(user)
    target = _target(db, user_id)
    if not target:
        return None
    email = (body.get("email") or "").strip().lower()
    if not auth.EMAIL_RE.fullmatch(email):
        raise MemberError("이메일 형식을 확인하세요.")
    admins = auth.admin_emails()
    if target["email"].lower() in admins:
        raise MemberError("관리자 계정의 이메일은 바꿀 수 없습니다 (.env ADMIN_EMAIL 로 관리).")
    if email in admins:
        raise MemberError("관리자 이메일로는 바꿀 수 없습니다.")
    if email == target["email"]:
        return _target(db, user_id)
    if db.execute("SELECT 1 FROM app_user WHERE email=? AND user_id<>?", (email, user_id)).fetchone():
        raise MemberError("이미 가입된 이메일입니다.")
    _log("admin_member_email", by=user["email"], before=target, email=email)
    with db:
        db.execute("UPDATE app_user SET email=?, updated_at=? WHERE user_id=?", (email, auth._now(), user_id))
    return _target(db, user_id)


def rename_company(db, user, company_id, body):
    """PUT /api/admin/members/companies/<id> {"company_name"} — 업체정보 수정과 같은 검사 (빈 이름 막음)"""
    _require_admin(user)
    row = db.execute("SELECT company_name FROM company WHERE company_id=?", (company_id,)).fetchone()
    if not row:
        return None
    _log("admin_company_name", by=user["email"], company_id=company_id, before=row["company_name"],
         company_name=(body.get("company_name") or "").strip())
    out = companies_api.update_company(db, company_id, {"company_name": body.get("company_name")}, user)
    return {"company_id": company_id, "company_name": out["company_name"]}


def unlock(db, user, user_id):
    """POST /api/admin/members/<id>/unlock"""
    _require_admin(user)
    target = _target(db, user_id)
    if not target:
        return None
    _log("admin_member_unlock", by=user["email"], before=target)
    with db:
        db.execute("UPDATE app_user SET failed_logins=0, locked_at=NULL, updated_at=? WHERE user_id=?",
                   (auth._now(), user_id))
    return _target(db, user_id)


def make_owner(db, user, user_id, body):
    """POST /api/admin/members/<id>/owner {"company_id"} — 업체 소유자 바꾸기 (한 업체에 소유자는 1명)"""
    _require_admin(user)
    target = _target(db, user_id)
    company_id = (body.get("company_id") or "").strip()
    row = db.execute("SELECT role, membership_status FROM company_user WHERE company_id=? AND user_id=?",
                     (company_id, user_id)).fetchone()
    if not target or not row:
        return None
    if row["membership_status"] != "ACTIVE":
        raise MemberError("승인된 구성원만 소유자로 바꿀 수 있습니다.")
    _log("admin_member_owner", by=user["email"], before=target, company_id=company_id)
    companies_api.transfer_owner(db, company_id, user_id, user)
    return {"company_id": company_id, "owner": target["email"]}


def delete(db, user, user_id):
    """DELETE /api/admin/members/<id> → {"deleted", "deleted_companies"}"""
    _require_admin(user)
    with db:  # 확인부터 업체·회원 삭제까지 한 트랜잭션: 중간에 실패하면 전부 되돌린다
        db.execute("BEGIN IMMEDIATE")  # 확인과 삭제 사이에 다른 요청이 구성원을 바꾸지 못하게
        target = _target(db, user_id)
        if not target:
            return None
        companies = _companies(db, user_id)
        blocked, _ = _delete_check(target["email"], companies)
        if blocked:
            raise MemberError(blocked)
        owned = [c for c in companies if c["role"] == "OWNER"]
        for c in owned:  # 혼자인 업체: 업체 데이터까지 지운다 (구성원 남은 업체는 위에서 막음, 하위 데이터는 FK CASCADE)
            db.execute("DELETE FROM company WHERE company_id=?", (c["company_id"],))
        db.execute("DELETE FROM app_user WHERE user_id=?", (user_id,))
    _log("admin_member_delete", by=user["email"], before=target, companies=companies)
    return {"deleted": target["email"], "deleted_companies": [c["company_name"] for c in owned]}


def render_page(user):
    """GET /api/admin/members/page — 데이터는 화면이 위 API 로 불러온다.
    관리자로 로그인 안 돼 있으면 이 화면 전용 로그인 (본사이트에 일반 계정으로 로그인돼 있어도 그대로 둔다)"""
    if user and user.get("is_admin"):
        if user.get("admin_cookie"):  # 이 화면에서 로그인: 로그아웃 버튼으로 이 화면 로그인만 푼다
            return PAGE
        # 본사이트 관리자 로그인으로 들어옴: 여기서 로그아웃해도 본사이트 쿠키로 다시 열리므로 버튼 대신 안내
        return PAGE.replace(LOGOUT_BUTTON, SITE_LOGIN_NOTE)
    message = "회원관리 화면은 관리자만 볼 수 있어요. 관리자 계정으로 로그인해 주세요."
    if user:
        message = (f"본사이트는 지금 {html.escape(user['email'])} 계정 그대로 두고, "
                   "이 화면에만 관리자 계정으로 로그인해요.")
    return _gate("관리자 로그인", message, LOGIN_FORM)


LOGOUT_BUTTON = '<button class="btn btn-sm" onclick="adminLogout()">로그아웃</button>'
SITE_LOGIN_NOTE = '<span class="stamp" id="site-login">본사이트 관리자 로그인으로 접속 중 · 로그아웃은 본사이트에서</span>'


LOGIN_FORM = """<form id="login" class="gate-form">
<input class="input" type="email" name="email" placeholder="이메일" autocomplete="username" required>
<input class="input" type="password" name="password" placeholder="비밀번호" autocomplete="current-password" required>
<p class="gate-err" id="err" role="alert"></p>
<button class="btn btn-primary">로그인</button></form>
<script>
document.getElementById("login").onsubmit = async e => {
  e.preventDefault();
  const f = e.target, btn = f.querySelector("button"), err = document.getElementById("err");
  btn.disabled = true; err.textContent = "";
  try {
    const r = await fetch("/api/admin/members/login", {method: "POST", headers: {"Content-Type": "application/json"},
      body: JSON.stringify({email: f.email.value, password: f.password.value})});
    if (r.ok) return location.reload();  // 이 화면 전용 쿠키가 생겨 회원관리 화면이 열린다
    err.textContent = (await r.json().catch(() => ({}))).error || "로그인하지 못했어요.";
  } catch { err.textContent = "서버에 연결하지 못했어요."; }
  btn.disabled = false;
};
</script>"""


def _gate(title, message, body):
    style = PAGE.split("</style>", 1)[0]  # 화면과 같은 글꼴·색
    return (style + ".gate{min-height:100vh;display:grid;place-items:center;padding:24px}"
            ".gate-card{width:min(400px,100%);display:grid;gap:14px;padding:32px 28px;border:1px solid var(--border);"
            "border-radius:var(--radius);background:var(--surface)}"
            ".gate-card h1{margin:0;font-size:1.3rem;letter-spacing:-.03em}.gate-card>p{margin:0;color:var(--text-2)}"
            ".gate-form{display:grid;gap:10px}.gate-form .input{width:100%;height:44px}.gate-card .btn{height:44px;text-decoration:none}"
            ".gate-err{margin:0;color:var(--danger);font-size:.86rem}.gate-err:empty{display:none}</style></head><body>"
            f'<main class="gate"><section class="gate-card"><h1>{title}</h1><p>{message}</p>{body}</section></main></body></html>')


PAGE = """<!doctype html><html lang="ko"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1"><title>회원관리 · 입찰메이트</title>
<link rel="stylesheet" href="https://cdn.jsdelivr.net/gh/orioncactus/pretendard@v1.3.9/dist/web/variable/pretendardvariable.min.css">
<style>
/* 본사이트(frontend-react/src/styles/global.css) 토큰: 화이트·블랙 + 포인트 주황 */
:root{--font:"Pretendard Variable",Pretendard,"Noto Sans KR","Malgun Gothic",system-ui,sans-serif;--bg:#fafafa;--surface:#fff;--surface-2:#f5f5f5;
--border:#eaeaea;--border-strong:#d4d4d4;--text:#0a0a0a;--text-2:#5c5c5c;--text-3:#8a8a8a;--ink:#0a0a0a;--ink-text:#fff;--soft:#f2f2f2;
--accent:#ff5a1f;--accent-soft:#fff0e8;--ok:#0e8a5f;--ok-soft:#e7f6ef;--warn:#a35f00;--warn-soft:#fff4de;--danger:#d93025;--danger-soft:#fdecea;
--radius:16px;--radius-sm:10px;--pill:8px;--focus:0 0 0 3px rgb(10 10 10 / .18);--ease:cubic-bezier(.16,1,.3,1)}
*{box-sizing:border-box}body{margin:0;font-family:var(--font);font-size:15px;line-height:1.5;color:var(--text);background:var(--bg);-webkit-font-smoothing:antialiased}
.wrap{width:min(1240px,100% - 32px);margin-inline:auto}
.topbar{position:sticky;top:0;z-index:30;background:color-mix(in srgb,#fff 86%,transparent);backdrop-filter:saturate(1.6) blur(12px);border-bottom:1px solid var(--border)}
.topbar-inner{display:flex;align-items:center;gap:14px;min-height:64px}
.brand{display:flex;align-items:center;gap:9px;font-weight:800;font-size:1.08rem;letter-spacing:-.03em;color:var(--text);text-decoration:none}.logo{width:30px;height:30px}
.tag-admin{font-size:.72rem;font-weight:600;padding:3px 10px;border-radius:var(--pill);border:1px solid var(--border);color:var(--text-2)}
.tag-admin{overflow:hidden;text-overflow:ellipsis;min-width:0}
.tools{margin-left:auto;display:flex;align-items:center;gap:8px}.stamp{color:var(--text-3);font-size:.82rem}
.page{padding-block:28px 56px;display:grid;grid-template-columns:minmax(0,1fr);gap:16px}
.page-title{margin:0;font-size:clamp(1.6rem,3.4vw,2.2rem);letter-spacing:-.04em;font-weight:800;line-height:1.15}.page-sub{color:var(--text-2);margin:6px 0 0}
.stats{display:grid;grid-template-columns:repeat(3,minmax(0,1fr));gap:10px;margin:0}
.stat{display:grid;gap:4px;padding:14px 16px;border:1px solid var(--border);border-radius:var(--radius);background:var(--surface)}
.stat dt{font-size:.82rem;font-weight:650;color:var(--text-2)}.stat dd{margin:0;font-size:1.5rem;font-weight:800;letter-spacing:-.03em}
.stat dd small,.totals small{font-size:.6em;font-weight:700;margin-left:2px;color:var(--text-2)}
.card{background:var(--surface);border:1px solid var(--border);border-radius:var(--radius);padding:20px 22px}
.card-head{display:flex;align-items:center;justify-content:space-between;gap:12px;flex-wrap:wrap;margin-bottom:14px}
.card-title{margin:0;font-size:1.05rem;font-weight:800;letter-spacing:-.02em}.hint{color:var(--text-3);font-size:.8rem}
.btn{display:inline-flex;align-items:center;justify-content:center;gap:6px;height:40px;padding:0 18px;border-radius:var(--pill);border:1px solid var(--border-strong);background:var(--surface);color:var(--text);cursor:pointer;font:inherit;font-weight:700;font-size:.88rem;white-space:nowrap;transition:transform .2s var(--ease),background .2s}
.btn:hover{transform:translateY(-1px);background:var(--surface-2)}.btn:active{transform:none}
.btn-primary{background:var(--ink);border-color:var(--ink);color:var(--ink-text)}.btn-primary:hover{background:var(--ink);opacity:.88}
.btn-danger{color:var(--danger)}.btn-danger.solid{background:var(--danger);border-color:var(--danger);color:#fff}
.btn-sm{height:32px;padding:0 12px;font-size:.8rem}.btn:disabled{opacity:.4;cursor:not-allowed;transform:none;background:var(--surface)}
.btn-primary:disabled{background:var(--ink)}
.input{height:40px;padding:0 12px;border:1px solid var(--border-strong);border-radius:var(--radius-sm);background:var(--surface);font:inherit;font-size:.9rem;color:var(--text)}
.input:focus{outline:none;border-color:var(--text);box-shadow:var(--focus)}
.range{display:flex;align-items:center;gap:8px;flex-wrap:wrap}.range label{font-size:.82rem;font-weight:700;color:var(--text-2);margin-right:2px}
.seg{display:inline-flex;gap:2px;padding:3px;border-radius:var(--pill);background:var(--soft)}
.seg button{font:inherit;font-weight:650;font-size:.84rem;height:32px;padding:0 12px;border:0;border-radius:var(--pill);background:transparent;color:var(--text-2);cursor:pointer;white-space:nowrap;transition:background .25s var(--ease),color .2s}
.seg button[aria-pressed=true]{background:var(--ink);color:var(--ink-text)}
.totals{display:flex;gap:20px;flex-wrap:wrap;margin:0 0 12px;font-size:.86rem;color:var(--text-2)}.totals b{color:var(--text);font-size:1.05rem;margin-left:6px}
.table-wrap{overflow-x:auto;border:1px solid var(--border);border-radius:var(--radius-sm)}
table{width:100%;border-collapse:collapse;font-size:.86rem}
th{text-align:left;font-size:.76rem;font-weight:700;color:var(--text-3);padding:10px 12px;border-bottom:1px solid var(--border);background:var(--surface-2);white-space:nowrap}
td{padding:10px 12px;border-bottom:1px solid var(--border);vertical-align:middle}tbody tr:last-child td{border-bottom:0}tbody tr:hover td{background:#fcfcfc}
.num{text-align:right;font-variant-numeric:tabular-nums;white-space:nowrap}.nowrap{white-space:nowrap}.dim{color:var(--text-3)}
.chart-top{display:flex;align-items:center;justify-content:space-between;gap:8px;flex-wrap:wrap;margin-bottom:8px}
.chart{display:flex;align-items:flex-end;gap:6px;height:190px;padding:24px 4px 0;border-bottom:1px solid var(--border-strong);margin-bottom:6px;position:relative}
.col{flex:1;min-width:0;height:100%;display:flex;flex-direction:column;justify-content:flex-end;align-items:center;position:relative;z-index:1}
.col i{display:block;width:100%;max-width:40px;background:linear-gradient(180deg,#ffb08a,#ffd9c6);border-radius:6px 6px 2px 2px;min-height:3px;transition:filter .2s,transform .2s var(--ease);transform-origin:bottom}
.col i.top{background:linear-gradient(180deg,var(--accent),#ff8a5c)}.col i.none{background:transparent;min-height:0}
.col:hover i{filter:brightness(.92);transform:scaleY(1.02)}.col b{position:absolute;font-size:.72rem;font-weight:700;color:var(--text-2);white-space:nowrap}.col b.top{color:var(--accent)}
.avg{position:absolute;z-index:2;left:0;right:0;border-top:1.5px dashed var(--text-3);pointer-events:none}
.avg span{position:absolute;left:calc(100% + 6px);top:-9px;font-size:.72rem;font-weight:700;color:var(--text-2);white-space:nowrap}
.chart,.axis{margin-right:36px;margin-left:30px}
.tick{position:absolute;left:0;right:0;border-top:1px solid var(--border);pointer-events:none}
.tick span{position:absolute;right:calc(100% + 8px);top:-8px;font-size:.7rem;color:var(--text-3);font-variant-numeric:tabular-nums}
.axis{display:flex;gap:3px;padding:0 4px;margin-bottom:16px}.axis span{flex:1;min-width:0;text-align:center;font-size:.7rem;color:var(--text-3);white-space:nowrap;overflow:hidden}
.weekend{color:var(--text-3)}
.badge{display:inline-flex;align-items:center;height:22px;padding:0 9px;border-radius:var(--pill);font-size:.74rem;font-weight:700;white-space:nowrap;margin-right:4px}
.b-ok{color:var(--ok);background:var(--ok-soft)}.b-warn{color:var(--warn);background:var(--warn-soft)}.b-danger{color:var(--danger);background:var(--danger-soft)}
.b-muted{color:var(--text-2);background:var(--soft)}
[data-tab=dashboard] :is(th,td){text-align:center}@media (min-width:721px){#members :is(th,td),#companies :is(th,td){text-align:center}#members :is(.co,.st,.acts){justify-content:center}table.fixed{table-layout:fixed}table.fixed td{overflow-wrap:anywhere}table.fixed .cell-input,table.fixed .pick{min-width:0;max-width:100%}}.t-admin{font-weight:700}.t-lock{color:var(--danger);font-weight:700}.t-member{color:var(--text-2)}.t-wait{color:var(--warn);font-weight:600}
.co,.st{display:flex;align-items:center;gap:6px;flex-wrap:wrap;min-height:34px}
.pick{height:32px;padding:0 8px;border:1px solid var(--border-strong);border-radius:var(--pill);background:var(--surface);font:inherit;font-size:.8rem;font-weight:650;color:var(--text);cursor:pointer}
.cell-input{height:32px;width:100%;min-width:150px;padding:0 8px;border:1px solid var(--border-strong);border-radius:var(--pill);background:var(--surface);font:inherit;font-size:.84rem;color:var(--text);text-align:center}
.cell-input:disabled{background:var(--surface-2);cursor:not-allowed}.cell-input.changed{border-color:var(--ink);box-shadow:var(--focus)}
.link{border:0;background:none;padding:0 4px;font:inherit;font-size:.84rem;color:var(--text-2);text-decoration:underline;text-underline-offset:3px;cursor:pointer;white-space:nowrap}
.link:disabled{color:var(--text-3);cursor:not-allowed}
.pick:disabled{color:var(--text);opacity:1;background:var(--surface-2);cursor:not-allowed}.pick.changed{border-color:var(--ink);box-shadow:var(--focus)}.acts{display:flex;gap:6px;justify-content:flex-end}
.search{width:280px}
.tabs{display:flex;gap:2px;padding:4px;border-radius:var(--pill);background:var(--soft);width:max-content;max-width:100%}
.tabs button{height:38px;padding:0 20px;border:0;border-radius:var(--pill);background:transparent;font:inherit;font-size:.92rem;font-weight:650;color:var(--text-2);cursor:pointer;white-space:nowrap;transition:background .25s var(--ease),color .2s}
.tabs button:hover{color:var(--text)}.tabs button[aria-selected=true]{background:var(--ink);color:var(--ink-text)}
.tab{display:grid;grid-template-columns:minmax(0,1fr);gap:16px}.tab[hidden]{display:none}
.pager{display:flex;justify-content:center;gap:4px;margin-top:14px;flex-wrap:wrap}.pager:empty{display:none}
.pager button{min-width:34px;height:34px;padding:0 8px;border:1px solid var(--border-strong);border-radius:var(--pill);background:var(--surface);font:inherit;font-size:.84rem;font-weight:650;color:var(--text-2);cursor:pointer}
.pager button[aria-current=true]{background:var(--ink);border-color:var(--ink);color:var(--ink-text)}.pager button:disabled{opacity:.4;cursor:not-allowed}
dialog{border:1px solid var(--border);border-radius:var(--radius);padding:24px;width:min(440px,92vw);font-family:var(--font);color:var(--text);box-shadow:0 24px 64px rgb(0 0 0 / .16)}
dialog::backdrop{background:rgb(10 10 10 / .32)}dialog h3{margin:0 0 6px;font-size:1.1rem;font-weight:800;letter-spacing:-.02em}
dialog p{margin:4px 0 0;color:var(--text-2);white-space:pre-line;font-size:.9rem}dialog .input{width:100%;margin-top:14px}
dialog .row{display:flex;justify-content:flex-end;gap:8px;margin-top:20px}
#toast{position:fixed;left:50%;bottom:28px;transform:translate(-50%,8px);background:var(--ink);color:var(--ink-text);padding:11px 18px;border-radius:var(--pill);font-weight:650;font-size:.88rem;opacity:0;transition:all .25s var(--ease);pointer-events:none;max-width:90vw}
#toast.show{opacity:1;transform:translate(-50%,0)}#toast.err{background:var(--danger)}
.brand,.tag-admin,.stamp{white-space:nowrap}
/* 휴대폰: 회원 표 대신 카드, 기간 입력은 한 줄 꽉 차게 */
@media (max-width:720px){
.wrap{width:calc(100% - 24px)}.page{padding-block:20px 40px;gap:12px}.stamp{display:none}
.stats{gap:8px}.tabs{width:100%}.tabs button{flex:1;padding:0 8px}.stat{padding:12px 14px}.stat dd{font-size:1.3rem}
.card{padding:16px}.card-head{align-items:stretch;flex-direction:column}
.range{width:100%}.range .input[type=date]{flex:1;min-width:0;padding:0 8px}.range .btn-primary{flex:1 0 100%;height:38px}.range label{width:100%}.search{width:100%}
.seg{width:100%;overflow-x:auto}.seg button{flex:1}
.chart{height:130px}th,td{padding:9px 8px}
#members table,#members tbody,#members tr,#members td,#companies table,#companies tbody,#companies tr,#companies td{display:block}#members thead,#companies thead{display:none}
#companies .table-wrap{border:0;border-radius:0;overflow:visible}
#companies tr{border:1px solid var(--border);border-radius:var(--radius-sm);padding:12px 14px;margin-bottom:10px;background:var(--surface)}
#companies tbody tr:hover td{background:none}#companies td{border:0;padding:3px 0;text-align:left;white-space:normal;overflow-wrap:anywhere}
#companies td[data-l]::before{content:attr(data-l);display:inline-block;width:64px;color:var(--text-3);font-size:.76rem;font-weight:700}
#companies td.cname{font-weight:700;font-size:.95rem}
#members .table-wrap{border:0;border-radius:0;overflow:visible}
#members tr{border:1px solid var(--border);border-radius:var(--radius-sm);padding:12px 14px;margin-bottom:10px;background:var(--surface)}
#members tbody tr:hover td{background:none}#members td{border:0;padding:3px 0;white-space:normal;overflow-wrap:anywhere}
#members td[data-l]::before{content:attr(data-l);display:inline-block;width:52px;color:var(--text-3);font-size:.76rem;font-weight:700}
#members td.email{font-weight:700;font-size:.95rem}#members .co{display:inline-flex}
#members .acts{justify-content:flex-start;flex-wrap:wrap;margin-top:8px}#members .acts .btn{flex:1;height:36px}
}
</style></head><body>
<header class="topbar"><div class="wrap topbar-inner"><a class="brand" href="https://bidmate.kro.kr/"><svg class="logo" viewBox="0 0 100 100" aria-hidden="true"><defs><clipPath id="t"><rect x="5" y="5" width="90" height="90" rx="19"/></clipPath></defs><g clip-path="url(#t)"><rect width="100" height="100" fill="#101010"/><g transform="rotate(-35 50 50)"><rect x="23" y="24" width="54" height="27" rx="4" fill="#fff"/><rect x="44" y="48" width="12" height="33" rx="2" fill="#fff"/></g><path d="M93 -5 L26 53 L50 53 L5 105 L77 42 L55 42 Z" fill="#FF6B16" stroke="#101010" stroke-width="3"/></g></svg>입찰메이트</a><span class="tag-admin" id="me">관리자</span>
<div class="tools"><span class="stamp" id="loaded"></span><button class="btn btn-sm" onclick="load()">새로고침</button><button class="btn btn-sm" onclick="adminLogout()">로그아웃</button></div></div></header>
<main class="wrap page">
<h1 class="page-title">회원관리</h1>
<nav class="tabs" id="tabs" role="tablist"><button role="tab" data-t="dashboard">대시보드</button><button role="tab" data-t="members">회원</button><button role="tab" data-t="companies">업체</button></nav>
<div class="tab" data-tab="dashboard">
<dl class="stats" id="cards"></dl>
<section class="card"><div class="card-head"><h2 class="card-title">기간별 추이</h2>
<div class="range"><label for="from">조회기간</label><input class="input" type="date" id="from"><span class="dim">~</span><input class="input" type="date" id="to">
<button class="btn btn-primary btn-sm" onclick="load()">조회</button></div></div>
<p class="totals" id="totals"></p>
<div class="chart-top"><span class="hint" id="chartnote"></span><div class="seg" id="metric"><button data-m="visitors" aria-pressed="true">방문자</button><button data-m="visits">방문 횟수</button><button data-m="signups">가입</button><button data-m="companies">업체 등록</button></div></div>
<div class="chart" id="chart"></div><div class="axis" id="axis"></div>
<div class="table-wrap"><table><thead><tr><th>날짜</th><th class="num">방문자</th><th class="num">방문 횟수</th><th class="num">재방문자</th><th class="num">재방문율</th><th class="num">가입</th><th class="num">업체 등록</th></tr></thead><tbody id="trend"></tbody></table></div>
<p class="hint" id="vnote"></p></section>
</div>
<section class="card tab" data-tab="members" id="members"><div class="card-head"><h2 class="card-title">회원</h2>
<div class="range"><input class="input search" type="search" id="q" placeholder="이메일·이름·업체 검색">
<div class="seg" id="filters"><button data-f="all" aria-pressed="true">전체</button><button data-f="locked">잠긴 계정</button><button data-f="nocomp">업체 없음</button><button data-f="admin">관리자</button></div><button class="btn btn-sm" id="edit-members" onclick="toggleEdit('members')">수정</button><button class="btn btn-sm btn-primary" id="save-members" onclick="saveEdits('members')" disabled>저장</button></div></div>
<div class="table-wrap"><table class="fixed"><colgroup><col style="width:16%"><col style="width:29%"><col style="width:10%"><col style="width:26%"><col style="width:19%"></colgroup><thead><tr><th>가입일</th><th>이메일</th><th>이름</th><th>업체</th><th>상태</th></tr></thead><tbody id="rows"></tbody></table></div><div class="pager" id="pg-members"></div></section>
<section class="card tab" data-tab="companies" id="companies"><div class="card-head"><h2 class="card-title">업체</h2>
<div class="range"><input class="input search" type="search" id="cq" placeholder="업체명·사업자번호·소유자 검색"><button class="btn btn-sm" id="edit-companies" onclick="toggleEdit('companies')">수정</button><button class="btn btn-sm btn-primary" id="save-companies" onclick="saveEdits('companies')" disabled>저장</button></div></div>
<div class="table-wrap"><table class="fixed"><colgroup><col style="width:15%"><col style="width:22%"><col style="width:15%"><col style="width:11%"><col style="width:25%"><col style="width:12%"></colgroup><thead><tr><th>등록일</th><th>업체명</th><th>사업자번호</th><th>대표자</th><th>소유자</th><th class="num">구성원</th></tr></thead><tbody id="crows"></tbody></table></div><div class="pager" id="pg-companies"></div></section>
</main>
<dialog id="dlg"><h3 id="dt"></h3><p id="dm"></p><input class="input" id="di" type="email" autocomplete="off"><div class="row"><button class="btn" id="dno" onclick="dlg.close('')">취소</button><button class="btn btn-primary" id="dok">확인</button></div></dialog>
<div id="toast"></div>
<script>
const API = "/api/admin/members";
let data = null, mode = "all", metric = "visitors";
const $ = id => document.getElementById(id), dlg = $("dlg");
const esc = s => String(s ?? "").replace(/[&<>"']/g, c => ({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}[c]));
const dt = s => (s || "").slice(0, 16).replace("T", " ");
function toast(t, err) { const e = $("toast"); e.textContent = t; e.className = "show" + (err ? " err" : ""); clearTimeout(e._t); e._t = setTimeout(() => e.className = err ? "err" : "", 3200); }
async function call(method, path, body) {
  const r = await fetch(API + path, {method, credentials: "same-origin",
    headers: body ? {"Content-Type": "application/json"} : {}, body: body ? JSON.stringify(body) : undefined});
  const j = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(j.error || ("HTTP " + r.status));
  return j;
}
function ask(title, message, {input, ok = "확인", no = "취소", danger} = {}) {
  $("dno").textContent = no;
  $("dt").textContent = title; $("dm").textContent = message || "";
  $("di").style.display = input === undefined ? "none" : ""; $("di").value = input ?? "";
  $("dok").textContent = ok; $("dok").className = danger ? "btn btn-danger solid" : "btn btn-primary";
  $("dok").onclick = () => dlg.close(input === undefined ? "ok" : "ok:" + $("di").value);
  dlg.returnValue = ""; dlg.showModal(); if (input !== undefined) $("di").select();
  return new Promise(res => dlg.addEventListener("close", () => {
    const v = dlg.returnValue; res(!v ? null : input === undefined ? true : v.slice(3)); }, {once: true}));
}
async function adminLogout() {  // 이 화면 로그인만 푼다 (본사이트 로그인은 그대로)
  await fetch("/api/admin/members/logout", {method: "POST", credentials: "same-origin"});
  location.reload();
}

async function load() {
  try {
    data = await call("GET", "?" + new URLSearchParams({from: $("from").value, to: $("to").value}));
    pending.members = {}; pending.companies = {}; editing.members = editing.companies = false;  // 새로 불러오면 저장 안 한 변경은 버린다
    saveButtons();
    $("me").textContent = `관리자 (${data.me})`;
    $("from").value = data.from; $("to").value = data.to; $("to").max = $("from").max = data.today; render();
    $("loaded").textContent = new Date().toLocaleTimeString("ko-KR", {hour: "2-digit", minute: "2-digit"}) + " 기준";
  } catch (e) { toast("불러오기 실패: " + e.message, true); }
}
const STATUS = {PENDING: "승인 대기", REJECTED: "거절됨"};
// 드롭다운으로 바꾼 것은 저장을 눌러야 서버에 반영된다. 회원 탭: "회원|업체" → OWNER, 업체 탭: 업체 → 새 소유자 회원
// 수정을 눌러야 입력칸·드롭다운. 회원 탭 키: "email|회원", "cname|업체", "role|회원|업체" / 업체 탭 키: "cname|업체", 업체 → 새 소유자
const pending = {members: {}, companies: {}}, editing = {members: false, companies: false};
const ROLE_TEXT = {OWNER: "<span>소유자</span>", MEMBER: '<span class="t-member">구성원</span>'};
function toggleEdit(tab) {  // 수정 ↔ 취소. 취소하면 저장 안 한 변경은 버린다
  editing[tab] = !editing[tab]; if (!editing[tab]) pending[tab] = {};
  tab === "members" ? renderMembers() : renderCompanies(); saveButtons();
}
function roleSelect(m, c) {  // 소유자는 못 내린다 (업체에 소유자가 없어짐) → 다른 구성원을 소유자로 고르면 자동으로 구성원
  if (!editing.members) return ROLE_TEXT[c.role];
  const key = `role|${m.user_id}|${c.company_id}`, v = pending.members[key] || c.role;
  return `<select class="pick${pending.members[key] ? " changed" : ""}" aria-label="${esc(c.company_name)} 역할" ` +
    `data-key="${key}" data-orig="${c.role}" onchange="pick('members',this)" ${c.role === "OWNER" ? "disabled title='다른 구성원을 소유자로 고르면 구성원이 돼요'" : ""}>` +
    `<option value="OWNER" ${v === "OWNER" ? "selected" : ""}>소유자</option><option value="MEMBER" ${v === "MEMBER" ? "selected" : ""}>구성원</option></select>`;
}
function ownerSelect(c) {
  const cur = (c.people.find(p => p.role === "OWNER") || {}).user_id || "", v = pending.companies[c.company_id] || cur;
  if (!c.people.length) return '<span class="dim">없음</span>';
  if (!editing.companies) return esc(c.owner_email) || '<span class="dim">없음</span>';
  return `<select class="pick${pending.companies[c.company_id] ? " changed" : ""}" aria-label="${esc(c.company_name)} 소유자" ` +
    `data-key="${c.company_id}" data-orig="${cur}" onchange="pick('companies',this)">` + (cur ? "" : '<option value="" selected disabled>없음</option>') +
    c.people.map(p => `<option value="${p.user_id}" ${p.user_id === v ? "selected" : ""}>${esc(p.email)}</option>`).join("") + "</select>";
}
function emailInput(m) {
  const key = "email|" + m.user_id, v = pending.members[key] ?? m.email;
  if (!editing.members) return esc(m.email);
  return `<input class="cell-input${pending.members[key] ? " changed" : ""}" type="email" aria-label="이메일" value="${esc(v)}" ` +
    `data-key="${key}" data-orig="${esc(m.email)}" onchange="pick('members',this)" ` +
    (m.is_admin ? "disabled title='관리자 이메일은 서버 설정(.env)으로 관리해요'" : "title='이메일(로그인 아이디)'") + ">";
}
function companyInput(c, tab = "members") {  // 업체 이름: 같은 업체는 모든 회원에게 같이 바뀐다
  const key = "cname|" + c.company_id, v = pending[tab][key] ?? c.company_name;
  if (!editing[tab]) return esc(c.company_name);
  return `<input class="cell-input${pending[tab][key] ? " changed" : ""}" aria-label="업체 이름" value="${esc(v)}" ` +
    `data-key="${key}" data-orig="${esc(c.company_name)}" onchange="pick('${tab}',this)">`;
}
function pick(tab, el) {
  const key = el.dataset.key, original = el.dataset.orig, v = el.tagName === "INPUT" ? el.value.trim() : el.value;
  if (v === original) delete pending[tab][key]; else pending[tab][key] = v;
  document.querySelectorAll(`[data-key="${key}"]`).forEach(x => {  // 같은 업체가 여러 줄이면 같이 맞춤
    if (x !== el) x.value = el.value; x.classList.toggle("changed", v !== original); });
  saveButtons();
}
function saveButtons() {
  for (const tab of ["members", "companies"]) {
    const n = Object.keys(pending[tab]).length;
    $("save-" + tab).disabled = !n; $("save-" + tab).textContent = n ? `저장 (${n})` : "저장";
    $("edit-" + tab).textContent = editing[tab] ? "취소" : "수정";
  }
}
async function saveEdits(tab) {
  const name = cid => (data.company_list.find(c => c.company_id === cid) || {}).company_name || cid;
  const email = uid => (byId(uid) || {}).email || uid;
  const all = Object.entries(pending[tab]).map(([k, v]) => k.startsWith("cname|") ? ["cname", k.slice(6), null, v]
    : tab === "companies" ? ["role", v, k, v] : k.startsWith("role|") ? ["role", k.split("|")[1], k.split("|")[2], v] : [k.split("|")[0], k.split("|")[1], null, v]);
  const roles = all.filter(x => x[0] === "role"), names = all.filter(x => x[0] === "cname"), emails = all.filter(x => x[0] === "email");
  if (names.some(x => !x[3])) return toast("업체 이름을 비울 수 없어요.", true);
  const twice = roles.map(x => x[2]).filter((cid, i, l) => l.indexOf(cid) !== i);
  if (twice.length) return toast(`${name(twice[0])}: 소유자는 한 명만 고를 수 있어요.`, true);
  const lines = [...names.map(x => `· 업체 이름: ${name(x[1])} → ${x[3]}`),
    ...emails.map(x => `· 이메일: ${email(x[1])} → ${x[3].toLowerCase()}`),
    ...roles.map(x => `· ${name(x[2])}: ${email(x[1])} → 소유자`)];
  const notes = [emails.length ? "이메일은 로그인 아이디라 본인에게 꼭 알려 주세요." : "",
    roles.length ? "지금 소유자는 구성원이 돼요." : ""].filter(Boolean).join(`\n`);
  if (!await ask("수정 내용 저장", `${lines.join(`\n`)}${notes ? `\n\n${notes}` : ""}`, {ok: "저장"})) return;
  let done = 0;
  try {
    for (const x of names) { await call("PUT", "/companies/" + x[1], {company_name: x[3]}); done++; }
    for (const x of emails) { await call("PUT", "/" + x[1], {email: x[3]}); done++; }
    for (const x of roles) { await call("POST", "/" + x[1] + "/owner", {company_id: x[2]}); done++; }
    toast(`${done}건을 저장했어요.`);
  } catch (e) { toast(`${done}건 저장 후 실패: ${e.message}`, true); }
  await load();
}
function render() {
  const s = data.summary;
  $("cards").innerHTML = [["전체 회원", s.members, "명"], ["업체", s.companies, "곳"], ["총 방문자", s.visitors, "명"]]
    .map(([k, n, u]) => `<div class="stat"><dt>${k}</dt><dd>${n === null ? "–" : n + `<small>${u}</small>`}</dd></div>`).join("");
  const tr = data.trend, sum = k => tr.reduce((a, r) => a + (r[k] || 0), 0), on = data.visitors_since !== null;
  const rate = (ret, vis) => vis ? Math.round(ret / vis * 100) + "%" : "–";
  const u = (n, unit) => `${n}<small>${unit}</small>`;
  $("totals").innerHTML = `<span>${tr.length}일 합계</span><span>방문자<b>${on ? u(sum("visitors"), "명") : "–"}</b></span>` +
    `<span>방문 횟수<b>${on ? u(sum("visits"), "회") : "–"}</b></span><span>재방문율<b>${on ? rate(sum("returning"), sum("visitors")) : "–"}</b></span>` +
    `<span>가입<b>${u(sum("signups"), "건")}</b></span><span>업체 등록<b>${u(sum("companies"), "건")}</b></span>`;
  $("vnote").textContent = !data.visitors_available ? "방문자는 서버 접속 기록을 읽을 수 없어 비워 뒀어요."
    : !on ? "방문자는 방문자 쿠키를 적용한 날부터 집계돼요."
    : `방문자는 브라우저마다 붙는 익명 번호로 세요 (같은 와이파이여도 따로, 폰·PC는 2명, 봇 제외, 팀원 포함). ` +
      `방문 횟수는 30분 넘게 쉬었다 오면 새로 세요. 재방문자는 그 전 날에도 온 사람이고, 서버 기록이 남은 ${data.visitors_since}부터 판단해요.`;
  const wd = "일월화수목금토", z = (n, unit) => n ? n + unit : `<span class="dim">0${unit}</span>`, dash = (n, unit) => n === null ? '<span class="dim">–</span>' : z(n, unit);
  $("trend").innerHTML = tr.slice().reverse().map(r => {
    const d = new Date(r.day + "T00:00"), we = d.getDay() % 6 === 0;
    return `<tr><td class="nowrap${we ? " weekend" : ""}">${r.day} (${wd[d.getDay()]})</td><td class="num">${dash(r.visitors, "명")}</td>` +
      `<td class="num">${dash(r.visits, "회")}</td><td class="num">${dash(r.returning, "명")}</td>` +
      `<td class="num">${r.visitors === null ? '<span class="dim">–</span>' : rate(r.returning, r.visitors)}</td>` +
      `<td class="num">${z(r.signups, "건")}</td><td class="num">${z(r.companies, "건")}</td></tr>`;
  }).join("");
  renderChart(); renderCompanies();
  renderMembers();
}
const UNIT = {visitors: "명", visits: "회", signups: "건", companies: "건"};
function renderChart() {
  const tr = data.trend, vals = tr.map(r => r[metric]), peak = Math.max(1, ...vals.map(v => v || 0));
  // 눈금: 5·10·20·50… 단위 중 4칸 안팎이 되는 간격, 꼭대기 = 가장 큰 값을 덮는 눈금
  const unit = [5, 10, 20, 25, 50, 100, 200, 250, 500, 1000].find(u => Math.ceil(peak / u) <= 5) || 1000;
  const max = Math.ceil(peak / unit) * unit, area = r => `calc((100% - 24px) * ${r})`;
  const step = Math.ceil(tr.length / (innerWidth < 720 ? 4 : 10)), many = tr.length > 31;  // 날짜 글자는 10개(폰 4개) 안팎만
  const have = vals.filter(v => v !== null), avg = have.length ? have.reduce((a, v) => a + v, 0) / have.length : 0;
  $("chart").innerHTML = tr.map((r, i) => {
    const v = vals[i], h = v === null ? 0 : v / max * 100, top = v && v === peak ? " top" : "";
    return `<div class="col" title="${r.day} · ${v === null ? "–" : v + UNIT[metric]}"><i class="${v ? top : "none"}" style="height:${h}%"></i>` +
      (!many && v ? `<b class="${top}" style="bottom:calc(${h}% + 3px)">${v}${UNIT[metric]}</b>` : "") + `</div>`;
  }).join("") + Array.from({length: max / unit + 1}, (_, k) => k * unit)
      .map(t => `<div class="tick" style="bottom:${area(t / max)}"><span>${t}</span></div>`).join("")
    + (avg ? `<div class="avg" style="bottom:${area(avg / max)}"><span title="평균">${Math.round(avg)}${UNIT[metric]}</span></div>` : "");
  $("axis").innerHTML = tr.map((r, i) => `<span>${i % step === 0 || i === tr.length - 1 ? r.day.slice(5).replace("-", "/") : ""}</span>`).join("");
  const label = $("metric").querySelector(`[data-m=${metric}]`).textContent;
  $("chartnote").textContent = `날짜별 ${label}` + (many ? " · 막대에 마우스를 올리면 숫자가 보여요" : "");
}
$("metric").addEventListener("click", e => {
  const b = e.target.closest("button"); if (!b) return; metric = b.dataset.m;
  $("metric").querySelectorAll("button").forEach(x => x.setAttribute("aria-pressed", x === b)); renderChart();
});
$("filters").addEventListener("click", e => {
  const b = e.target.closest("button"); if (!b) return; mode = b.dataset.f; pages.members = 1;
  $("filters").querySelectorAll("button").forEach(x => x.setAttribute("aria-pressed", x === b)); renderMembers();
});
function renderMembers() {
  const q = $("q").value.trim().toLowerCase();
  const rows = data.members.filter(m =>
    (mode === "all" || (mode === "locked" && m.locked_at) || (mode === "nocomp" && !m.companies.length) || (mode === "admin" && m.is_admin)) &&
    (!q || [m.email, m.display_name, ...m.companies.map(c => c.company_name)].some(x => (x || "").toLowerCase().includes(q))));
  const shown = paged(rows, "members", renderMembers);
  $("rows").innerHTML = shown.map(m => {
    const comp = m.companies.map(c => `<div class="co">${companyInput(c)}</div>`).join("") || '<span class="dim">–</span>';
    const extra = (m.is_admin ? '<span class="t-admin">관리자</span>' : "") +
      (m.locked_at ? `<span class="t-lock" title="${esc(dt(m.locked_at))}">잠김</span>` : "") +
      (m.locked_at && editing.members ? `<button class="link" onclick="unlockUser('${m.user_id}')">잠김 풀기</button>` : "");
    const roles = m.companies.map(c => c.membership_status === "ACTIVE" ? roleSelect(m, c)  // 업체 칸 줄과 같은 순서
      : `<span class="t-wait">${STATUS[c.membership_status] || ""}</span>`);
    const state = !extra && !roles.join("") ? '<span class="dim">–</span>'
      : (roles.length ? roles : [""]).map((r, i) => `<div class="st">${i ? "" : extra}${r}</div>`).join("");
    return `<tr><td class="nowrap dim" data-l="가입일">${esc(dt(m.created_at))}</td><td class="nowrap email">${emailInput(m)}</td>` +
      `<td data-l="이름">${esc(m.display_name) || '<span class="dim">–</span>'}</td>` +
      `<td data-l="업체">${comp}</td><td class="nowrap" data-l="상태">${state}</td></tr>`;
  }).join("") || '<tr><td colspan=5 class="dim" style="text-align:center;padding:32px">해당하는 회원이 없어요.</td></tr>';
}
const brn = n => n && n.length === 10 ? `${n.slice(0, 3)}-${n.slice(3, 5)}-${n.slice(5)}` : (n || "");
function renderCompanies() {
  const q = $("cq").value.trim().toLowerCase().replace(/-/g, ""), all = data.company_list;
  const rows = all.filter(c => !q || [c.company_name, c.business_registration_no, c.owner_email, c.representative_name]
    .some(x => (x || "").toLowerCase().replace(/-/g, "").includes(q)));
  const shown = paged(rows, "companies", renderCompanies);
  $("crows").innerHTML = shown.map(c => `<tr><td class="nowrap dim" data-l="등록일">${esc(dt(c.created_at))}</td>` +
    `<td class="cname">${companyInput(c, "companies")}</td><td class="nowrap" data-l="사업자번호">${esc(brn(c.business_registration_no)) || '<span class="dim">–</span>'}</td>` +
    `<td class="nowrap" data-l="대표자">${esc(c.representative_name) || '<span class="dim">–</span>'}</td>` +
    `<td class="nowrap" data-l="소유자">${ownerSelect(c)}</td>` +
    `<td class="num" data-l="구성원">${c.members}명${c.pending ? ` <span class="badge b-warn">승인 대기 ${c.pending}</span>` : ""}</td></tr>`).join("")
    || '<tr><td colspan=6 class="dim" style="text-align:center;padding:32px">해당하는 업체가 없어요.</td></tr>';
}
$("cq").addEventListener("input", () => { pages.companies = 1; data && renderCompanies(); });
const PAGE_SIZE = 10, pages = {members: 1, companies: 1};
function paged(rows, key, rerender) {  // 10개씩 끊고 아래에 페이지 번호
  const last = Math.max(1, Math.ceil(rows.length / PAGE_SIZE));
  pages[key] = Math.min(pages[key], last);
  const cur = pages[key], el = $("pg-" + key);
  el.innerHTML = last === 1 ? "" : `<button ${cur === 1 ? "disabled" : ""} data-p="${cur - 1}" aria-label="이전">‹</button>` +
    Array.from({length: last}, (_, i) => `<button data-p="${i + 1}" aria-current="${i + 1 === cur}">${i + 1}</button>`).join("") +
    `<button ${cur === last ? "disabled" : ""} data-p="${cur + 1}" aria-label="다음">›</button>`;
  el.onclick = e => { const b = e.target.closest("button[data-p]"); if (b && !b.disabled) { pages[key] = +b.dataset.p; rerender(); } };
  return rows.slice((cur - 1) * PAGE_SIZE, cur * PAGE_SIZE);
}
const byId = id => data.members.find(m => m.user_id === id);
async function act(fn, done) {  // 수정 모드 중 잠김 풀기: 다시 불러와도 수정 모드와 저장 안 한 변경은 그대로
  const keep = {editing: {...editing}, pending: JSON.parse(JSON.stringify(pending))};
  try { await fn(); await load(); toast(done); } catch (e) { toast(e.message, true); }
  const users = new Set(data.members.map(m => m.user_id)), firms = new Set(data.company_list.map(c => c.company_id));
  for (const tab of ["members", "companies"]) {  // 지워진 회원·업체에 걸린 변경은 버린다
    editing[tab] = keep.editing[tab];
    pending[tab] = Object.fromEntries(Object.entries(keep.pending[tab]).filter(([k, v]) =>
      (k.includes("|") ? k.split("|").slice(1) : [k]).every(id => users.has(id) || firms.has(id)) &&
      (tab !== "companies" || k.includes("|") || users.has(v))));
  }
  renderMembers(); renderCompanies(); saveButtons();
}
async function unlockUser(id) {
  const m = byId(id);
  if (await ask("잠김 풀기", `${m.email}\n로그인 7번 실패로 잠긴 계정을 풀어요.`, {ok: "풀기"}))
    act(() => call("POST", "/" + id + "/unlock"), `${m.email} 잠김을 풀었어요.`);
}
$("q").addEventListener("input", () => { pages.members = 1; data && renderMembers(); });
["from", "to"].forEach(k => $(k).addEventListener("keydown", e => e.key === "Enter" && load()));
function showTab(t) {  // 탭: 주소 뒤 #members 처럼 남겨서 새로고침해도 그 탭
  if (!document.querySelector(`[data-tab="${t}"]`)) t = "dashboard";
  document.querySelectorAll("[data-tab]").forEach(el => el.hidden = el.dataset.tab !== t);
  $("tabs").querySelectorAll("button").forEach(b => b.setAttribute("aria-selected", b.dataset.t === t));
  history.replaceState(null, "", t === "dashboard" ? location.pathname : "#" + t);
}
$("tabs").addEventListener("click", e => { const b = e.target.closest("button"); if (b) showTab(b.dataset.t); });
showTab(location.hash.slice(1));
load();
</script></body></html>"""
