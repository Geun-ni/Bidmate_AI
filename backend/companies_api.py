"""업체정보 API (FUNC-001~004) + 점수 계산 저장 (company_evaluation_draft).

- 1차 자격 판정(company_bid_eligibility)은 AI 파트(LLM)가 한다. 여기서는 판정 없이 업체 정보만 저장·제공한다.
- 업체는 가상 데이터만 쓴다 (스키마 02_company.sql 규칙).
- 로그인 필요. 업체 목록은 누구나 company_user ACTIVE 소속 업체만. 관리자는 업체 ID 로 모든 업체를 조회·수정 (backend/auth.py).
  권한 없는 업체는 있는지 여부도 알리지 않게 '없음'(404)과 같게 처리한다.
- 업체정보 수정은 소유자·관리자만 (구성원은 보기만).
- 사업자등록번호 1개 = 업체 1개. 이미 등록된 번호면 409 (합류 안내). 새 번호는 국세청 상태조회로 계속사업자인지 확인 (backend/nts.py).
"""
import json
import re
import sqlite3
import uuid
from datetime import datetime
from pathlib import Path

from backend import admin_review, auth, notices_api, nts, scoring
from backend.db.init_db import DEFAULT_DB_PATH
from backend.db.tx import write_lock


class InputError(ValueError):
    pass


class DuplicateCompany(InputError):
    """같은 사업자등록번호 업체가 이미 있음 → 409 + 그 업체(이름·번호·지역)로 합류 요청 안내"""
    def __init__(self, company):
        super().__init__("이미 등록된 업체입니다.")
        self.company = company


def connect(db_path=None):
    path = Path(db_path or DEFAULT_DB_PATH)
    if not path.exists():
        raise notices_api.DatabaseMissing(f"DB 파일이 없습니다: {path}")
    db = sqlite3.connect(path, timeout=5)
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA foreign_keys = ON")
    return db


def _now():
    return datetime.now().isoformat(timespec="seconds")


# ------------------------------------------------------------------ 기준정보 (선택 목록)
def regions(db):
    """광역(area_limit) → 시군구 목록. 업체 본점 소재지 선택용"""
    groups = [dict(r) for r in db.execute(
        "SELECT area_limit, area_limit_name FROM srm_region_group_master WHERE is_active=1 ORDER BY area_limit")]
    for g in groups:
        g["districts"] = [dict(r) for r in db.execute(
            "SELECT region_code, region_name, si_name, gun_name, gu_name FROM srm_region_district_master "
            "WHERE area_limit=? ORDER BY region_name", (g["area_limit"],))]
    return {"regions": groups}


# 행안부 도로명주소 팝업 결과의 시도명(siNm) → SRM 광역(area_limit). 광주·전남은 SRM 에서 '전남광주' 하나
SIDO_TO_AREA = {"서울특별시": "S", "부산광역시": "B", "대구광역시": "T", "인천광역시": "H", "광주광역시": "I",
                "대전광역시": "D", "울산광역시": "Z", "세종특별자치시": "L", "경기도": "G", "강원특별자치도": "F",
                "강원도": "F", "충청북도": "C", "충청남도": "R", "전북특별자치도": "J", "전라북도": "J",
                "전라남도": "I", "전남광주통합특별시": "I", "경상북도": "K", "경상남도": "M", "제주특별자치도": "E"}
# 행안부 시군구명 → SRM 목록 이름이 다른 경우 (SRM 이 옛 이름을 씀)
SGG_ALIAS = {("H", "미추홀구"): "남구"}  # 인천 남구 → 2018 미추홀구


def match_region(db, si_nm, sgg_nm):
    """도로명주소 시도·시군구 이름 → SRM (area_limit, region_code) 또는 None(못 맞춤 → REVIEW).
    시군구는 이름이 같으면 그대로, 'X시 Y구'인데 SRM 에 'X시'만 있으면 'X시', 세종(시군구 없음)은 SRM 의 하나뿐인 시군구."""
    area = SIDO_TO_AREA.get((si_nm or "").strip())
    if not area:
        return None
    names = {r["region_name"]: r["region_code"] for r in db.execute(
        "SELECT region_name, region_code FROM srm_region_district_master WHERE area_limit=?", (area,))}
    sgg = re.sub(r"\s+", " ", (sgg_nm or "").strip())
    sgg = SGG_ALIAS.get((area, sgg), sgg)
    if sgg in names:
        return area, names[sgg]
    if sgg and sgg.split(" ")[0] in names:
        return area, names[sgg.split(" ")[0]]
    if not sgg and len(names) == 1:
        return area, next(iter(names.values()))
    return None


def region_match(db, si_nm, sgg_nm):
    """GET /api/reference/region-match — 주소 팝업에서 고른 주소로 광역·시군구 선택값 채우기"""
    found = match_region(db, si_nm, sgg_nm)
    if not found:
        return {"matched": False, "area_limit": None, "sub_area_code": None}
    return {"matched": True, "area_limit": found[0], "sub_area_code": found[1]}


def licenses(db, q="", limit=50):
    rows = db.execute("SELECT license_code, license_name FROM license_master WHERE is_active=1 "
                      "AND (license_name LIKE ? OR license_code = ?) ORDER BY license_name LIMIT ?",
                      (f"%{q.strip()}%", q.strip(), limit))
    return {"licenses": [dict(r) for r in rows]}


def qualifications(db):
    rows = db.execute("SELECT qualification_code, qualification_name FROM restricted_qualification_master "
                      "WHERE is_active=1 ORDER BY qualification_code")
    return {"qualifications": [dict(r) for r in rows]}


# ------------------------------------------------------------------ 업체
def list_companies(db, user):
    """내 업체 목록 — 관리자도 자기가 소속된 업체만 (12-09: 관리자 홈·업체정보에 남의 업체가 떠서 헷갈림).
    관리자는 업체 ID 로 여는 조회·수정 권한은 그대로다"""
    rows = db.execute("""SELECT c.company_id, c.company_name, c.updated_at, u.role FROM company c
                         JOIN company_user u ON u.company_id = c.company_id
                         WHERE u.user_id=? AND u.membership_status='ACTIVE' ORDER BY c.updated_at DESC""",
                      (user["user_id"],))
    requests = db.execute("""SELECT c.company_id, c.company_name, u.membership_status FROM company c
                             JOIN company_user u ON u.company_id = c.company_id
                             WHERE u.user_id=? AND u.membership_status IN ('PENDING', 'REJECTED')""",
                          (user["user_id"],))
    return {"companies": [dict(r) for r in rows], "join_requests": [dict(r) for r in requests]}


def admin_companies(db, user, q="", limit=50, offset=0):
    """GET /api/admin/companies — 관리자 업체 목록 (전체, 최근 수정순). q: 업체명 일부 또는 사업자번호.
    수정은 업체 ID 로 기존 업체 API(GET·PUT /api/companies/<id>)를 쓴다 (관리자는 소유자처럼 통과)"""
    if not user or not user.get("is_admin"):
        raise PermissionError("관리자만 볼 수 있습니다.")
    limit, offset = int(limit or 50), int(offset or 0)
    if not 1 <= limit <= 200 or offset < 0:
        raise ValueError("limit 은 1~200, offset 은 0 이상이어야 합니다.")
    q = (q or "").strip()
    cond, args = "", []
    if q:
        cond = "WHERE c.company_name LIKE ? OR c.business_registration_no = ?"
        args = [f"%{q}%", re.sub(r"\D", "", q) or q]
    total = db.execute(f"SELECT count(*) FROM company c {cond}", args).fetchone()[0]
    rows = db.execute(f"""
        SELECT c.company_id, c.company_name, c.business_registration_no, c.head_office_address,
               g.area_limit_name, d.region_name, c.created_at, c.updated_at,
               (SELECT a.email FROM company_user m JOIN app_user a ON a.user_id = m.user_id
                 WHERE m.company_id = c.company_id AND m.role = 'OWNER' AND m.membership_status = 'ACTIVE' LIMIT 1) AS owner_email,
               (SELECT count(*) FROM company_user m WHERE m.company_id = c.company_id
                 AND m.membership_status = 'ACTIVE') AS member_count,
               (SELECT count(*) FROM company_user m WHERE m.company_id = c.company_id
                 AND m.membership_status = 'PENDING') AS pending_count,
               (SELECT count(*) FROM company_license l WHERE l.company_id = c.company_id) AS license_count
        FROM company c
        LEFT JOIN srm_region_group_master g ON g.area_limit = c.area_limit
        LEFT JOIN srm_region_district_master d ON d.area_limit = c.area_limit AND d.region_code = c.sub_area_code
        {cond} ORDER BY c.updated_at DESC LIMIT ? OFFSET ?""", (*args, limit, offset))
    return {"total": total, "companies": [dict(r) for r in rows]}


# ------------------------------------------------------------------ 업체 합류 (가입 때 요청 → 소유자 승인)
def lookup_by_brn(db, brn):
    """가입 화면에서 합류할 업체 찾기: 사업자등록번호 10자리가 정확히 같은 업체의 이름·지역만 준다.
    찾았다고 바로 소속되지 않고, 합류 요청(PENDING)을 업체 소유자가 승인해야 업체 정보를 볼 수 있다."""
    no = re.sub(r"\D", "", brn or "")
    if len(no) != 10:
        raise InputError("사업자등록번호는 숫자 10자리입니다.")
    rows = db.execute("""SELECT c.company_id, c.company_name, c.business_registration_no, g.area_limit_name,
                                d.region_name FROM company c
                         JOIN srm_region_group_master g ON g.area_limit = c.area_limit
                         JOIN srm_region_district_master d ON d.area_limit = c.area_limit AND d.region_code = c.sub_area_code
                         WHERE c.business_registration_no=? ORDER BY c.created_at""", (no,))
    return {"companies": [dict(r) for r in rows]}


def _is_owner(db, user, company_id):
    return user["is_admin"] or db.execute(
        "SELECT 1 FROM company_user WHERE company_id=? AND user_id=? AND role='OWNER' AND membership_status='ACTIVE'",
        (company_id, user["user_id"])).fetchone() is not None


def members(db, company_id, user):
    """업체 소속 사용자·합류 요청 목록 (소유자·관리자만. 아니면 None → 404)"""
    if not _is_owner(db, user, company_id):
        return None
    rows = db.execute("""SELECT a.user_id, a.email, u.role, u.membership_status, u.created_at FROM company_user u
                         JOIN app_user a ON a.user_id = u.user_id WHERE u.company_id=?
                         ORDER BY u.membership_status='PENDING' DESC, u.created_at""", (company_id,))
    return {"company_id": company_id, "members": [dict(r) for r in rows]}


def set_member_status(db, company_id, member_id, status, user):
    """합류 요청 승인(ACTIVE)·거절(REJECTED). 소유자 자신은 바꿀 수 없다"""
    if not _is_owner(db, user, company_id):
        return None
    if status not in ("ACTIVE", "REJECTED"):
        raise InputError("status 는 ACTIVE(승인) 또는 REJECTED(거절)입니다.")
    row = db.execute("SELECT role, membership_status FROM company_user WHERE company_id=? AND user_id=?",
                     (company_id, member_id)).fetchone()
    if row is None:
        return None
    if row["role"] == "OWNER":
        raise InputError("소유자의 소속 상태는 바꿀 수 없습니다.")
    with db:
        db.execute("UPDATE company_user SET membership_status=? WHERE company_id=? AND user_id=?",
                   (status, company_id, member_id))
    if status == "ACTIVE" and row["membership_status"] != "ACTIVE":
        from backend import notifications
        notifications.join_approved(db, company_id, member_id)
    return members(db, company_id, user)


def request_join(db, company_id, user):
    """가입 후 기존 업체 합류 요청 (PENDING → 소유자 승인). 거절됐던 업체는 다시 요청할 수 있다"""
    if not db.execute("SELECT 1 FROM company WHERE company_id=?", (company_id,)).fetchone():
        return None
    row = db.execute("SELECT membership_status FROM company_user WHERE company_id=? AND user_id=?",
                     (company_id, user["user_id"])).fetchone()
    if row and row["membership_status"] == "ACTIVE":
        raise InputError("이미 소속된 업체입니다.")
    if row and row["membership_status"] == "PENDING":
        raise InputError("이미 합류 요청을 보냈습니다. 소유자 승인을 기다려 주세요.")
    with db:
        if row:
            db.execute("UPDATE company_user SET membership_status='PENDING', created_at=? WHERE company_id=? AND user_id=?",
                       (_now(), company_id, user["user_id"]))
        else:
            db.execute("""INSERT INTO company_user (company_id, user_id, role, membership_status, created_at)
                          VALUES (?,?,'MEMBER','PENDING',?)""", (company_id, user["user_id"], _now()))
    from backend import notifications
    notifications.join_requested(db, company_id, user)
    return list_companies(db, user)


def leave_company(db, company_id, user):
    """구성원 나가기 (합류 요청 취소 포함). 소유자는 못 나간다 → 소유자를 넘기거나 업체 삭제"""
    row = db.execute("SELECT role FROM company_user WHERE company_id=? AND user_id=?",
                     (company_id, user["user_id"])).fetchone()
    if row is None:
        return None
    if row["role"] == "OWNER":
        raise InputError("소유자는 나갈 수 없습니다. 소유자를 넘기거나 업체를 삭제하세요.")
    with db:
        db.execute("DELETE FROM company_user WHERE company_id=? AND user_id=?", (company_id, user["user_id"]))
    return list_companies(db, user)


def delete_company(db, company_id, user):
    """업체 삭제 (소유자·관리자). 다른 승인된 구성원이 있으면 못 지운다.
    업체와 업체 데이터(면허·점수 초안 등)가 모두 지워진다"""
    if not _is_owner(db, user, company_id) or \
            not db.execute("SELECT 1 FROM company WHERE company_id=?", (company_id,)).fetchone():
        return None
    others = db.execute("""SELECT count(*) FROM company_user WHERE company_id=? AND role<>'OWNER'
                           AND membership_status='ACTIVE'""", (company_id,)).fetchone()[0]
    if others:
        raise InputError("다른 구성원이 있어 삭제할 수 없습니다. 구성원이 모두 나간 뒤 삭제하세요.")
    with db:
        db.execute("DELETE FROM company WHERE company_id=?", (company_id,))
    return list_companies(db, user)


def transfer_owner(db, company_id, new_owner_id, user):
    """소유자 넘기기. 소유자는 승인된 구성원에게만, 관리자는 아무 사용자에게나 (남의 번호 선점 신고 처리).
    원래 소유자는 구성원으로 남는다"""
    if not _is_owner(db, user, company_id) or \
            not db.execute("SELECT 1 FROM company WHERE company_id=?", (company_id,)).fetchone():
        return None
    row = db.execute("SELECT role, membership_status FROM company_user WHERE company_id=? AND user_id=?",
                     (company_id, new_owner_id)).fetchone()
    if row and row["role"] == "OWNER":
        raise InputError("이미 이 업체의 소유자입니다.")
    if not user["is_admin"] and not (row and row["membership_status"] == "ACTIVE"):
        raise InputError("승인된 구성원에게만 넘길 수 있습니다.")
    if not db.execute("SELECT 1 FROM app_user WHERE user_id=? AND withdrawn_at IS NULL", (new_owner_id,)).fetchone():
        raise InputError("없는 사용자입니다.")  # 탈퇴한 회원 포함 (#173)
    with db:
        db.execute("UPDATE company_user SET role='MEMBER' WHERE company_id=? AND role='OWNER'", (company_id,))
        db.execute("""INSERT INTO company_user (company_id, user_id, role, membership_status, created_at)
                      VALUES (?,?,'OWNER','ACTIVE',?) ON CONFLICT(company_id, user_id)
                      DO UPDATE SET role='OWNER', membership_status='ACTIVE'""", (company_id, new_owner_id, _now()))
    return {"company_id": company_id, "owner_user_id": new_owner_id}  # 넘긴 사람은 이제 구성원이라 목록은 못 봄


def get_company(db, company_id, user=None):
    if user is not None and not auth.can_access_company(db, user, company_id):
        return None
    row = db.execute("SELECT * FROM company WHERE company_id=?", (company_id,)).fetchone()
    if row is None:
        return None
    company = dict(row)
    region = db.execute("""SELECT g.area_limit_name, d.region_name FROM srm_region_group_master g
                           JOIN srm_region_district_master d ON d.area_limit = g.area_limit
                           WHERE g.area_limit=? AND d.region_code=?""",
                        (row["area_limit"], row["sub_area_code"])).fetchone()
    company["region"] = dict(region) if region else None
    company["licenses"] = [dict(r) for r in db.execute(
        """SELECT l.license_code, m.license_name, l.license_registration_no, l.license_registration_date
           FROM company_license l JOIN license_master m ON m.license_code = l.license_code
           WHERE l.company_id=? ORDER BY m.license_name""", (company_id,))]
    company["qualifications"] = [dict(r) for r in db.execute(
        """SELECT q.qualification_code, m.qualification_name FROM company_restricted_qualification q
           JOIN restricted_qualification_master m ON m.qualification_code = q.qualification_code
           WHERE q.company_id=? ORDER BY q.qualification_code""", (company_id,))]
    return company


def _check(db, body, partial=False):
    """입력 검증 → 저장할 값. 잘못되면 InputError(사용자에게 보여 줄 문장)"""
    out = {}
    if not partial or "company_name" in body:
        name = (body.get("company_name") or "").strip()
        if not name:
            raise InputError("업체명을 입력하세요.")
        out["company_name"] = name
    if "business_registration_no" in body:
        no = re.sub(r"\D", "", body.get("business_registration_no") or "") or None
        if no and len(no) != 10:
            raise InputError("사업자등록번호는 숫자 10자리입니다.")
        out["business_registration_no"] = no
    if "representative_name" in body:
        out["representative_name"] = (body.get("representative_name") or "").strip() or None
    if "opening_date" in body:
        opened = (body.get("opening_date") or "").strip() or None
        if opened and not re.fullmatch(r"\d{4}-\d{2}-\d{2}", opened):
            raise InputError("개업일자는 YYYY-MM-DD 형식입니다.")
        out["opening_date"] = opened
    # 본점 소재지는 행안부 도로명주소 팝업에서 고른 주소만 받는다 (직접 입력·지역 직접 선택 없음).
    # 광역·시군구는 팝업 결과의 시도·시군구(juso.siNm, sggNm)로 서버가 정한다 → address_validation_status=MATCH
    juso = body.get("juso")
    if not partial or "juso" in body or "head_office_address" in body:
        if not isinstance(juso, dict) or not (juso.get("siNm") or "").strip():
            raise InputError("본점 소재지는 주소 검색으로 선택하세요.")
        mapped = match_region(db, juso.get("siNm"), juso.get("sggNm"))
        if not mapped:
            raise InputError(f"SRM 지역 기준정보에 없는 시군구입니다: {juso.get('siNm')} {juso.get('sggNm') or ''}".strip())
        addr = (body.get("head_office_address") or "").strip()
        if not addr:
            raise InputError("본점 소재지 주소를 입력하세요.")
        out["head_office_address"] = addr
        out["area_limit"], out["sub_area_code"] = mapped
        out["address_validation_status"] = "MATCH"
    licenses_in = body.get("licenses")
    if licenses_in is not None:
        for lic in licenses_in:
            if not db.execute("SELECT 1 FROM license_master WHERE license_code=?", (lic.get("license_code"),)).fetchone():
                raise InputError(f"없는 면허 코드입니다: {lic.get('license_code')}")
            if not (lic.get("license_registration_no") or "").strip():
                raise InputError("면허 등록번호를 입력하세요.")
            if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", lic.get("license_registration_date") or ""):
                raise InputError("면허 등록일은 YYYY-MM-DD 형식입니다.")
        if len({lic["license_code"] for lic in licenses_in}) != len(licenses_in):
            raise InputError("같은 면허가 두 번 들어 있습니다.")
    quals = body.get("qualifications")
    if quals is not None:
        for code in quals:
            if not db.execute("SELECT 1 FROM restricted_qualification_master WHERE qualification_code=?",
                              (code,)).fetchone():
                raise InputError(f"없는 제한경쟁입찰자격 코드입니다: {code}")
    return out, licenses_in, quals


def _replace_children(db, company_id, licenses_in, quals, now):
    if licenses_in is not None:
        db.execute("DELETE FROM company_license WHERE company_id=?", (company_id,))
        for lic in licenses_in:
            db.execute("""INSERT INTO company_license (company_license_id, company_id, license_code,
                          license_registration_no, license_registration_date, created_at, updated_at)
                          VALUES (?,?,?,?,?,?,?)""",
                       (str(uuid.uuid4()), company_id, lic["license_code"], lic["license_registration_no"].strip(),
                        lic["license_registration_date"], now, now))
    if quals is not None:
        db.execute("DELETE FROM company_restricted_qualification WHERE company_id=?", (company_id,))
        for code in quals:
            db.execute("""INSERT INTO company_restricted_qualification (company_qualification_id, company_id,
                          qualification_code, created_at, updated_at) VALUES (?,?,?,?,?)""",
                       (str(uuid.uuid4()), company_id, code, now, now))


def _verify_identity(db, values, current=None):
    """사업자등록번호를 정하거나 바꿀 때: 같은 번호 업체가 이미 있으면 DuplicateCompany (409 → 합류 안내),
    없으면 국세청 상태조회로 실제 계속사업자 번호인지 확인 (번호만 보냄). 번호가 그대로면 아무것도 안 한다"""
    current = current or {}
    brn = values.get("business_registration_no", current.get("business_registration_no"))
    if current and brn == current.get("business_registration_no"):
        return
    if not brn:
        raise InputError("사업자등록번호를 입력하세요.")
    dup = db.execute("SELECT company_id FROM company WHERE business_registration_no=? AND company_id IS NOT ?",
                     (brn, current.get("company_id"))).fetchone()
    if dup:
        raise DuplicateCompany(lookup_by_brn(db, brn)["companies"][0])
    try:
        nts.check(brn)
    except nts.NtsError as exc:
        raise InputError(str(exc)) from exc


def create_company(db, body, user):
    values, licenses_in, quals = _check(db, body)
    _verify_identity(db, values)
    company_id, now = str(uuid.uuid4()), _now()
    with db:
        db.execute("""INSERT INTO company (company_id, company_name, business_registration_no, representative_name,
                      opening_date, head_office_address, area_limit, sub_area_code,
                      address_validation_status, created_at, updated_at)
                      VALUES (?,?,?,?,?,?,?,?,?,?,?)""",
                   (company_id, values["company_name"], values["business_registration_no"],
                    values.get("representative_name"), values.get("opening_date"),
                    values["head_office_address"], values["area_limit"], values["sub_area_code"],
                    values["address_validation_status"], now, now))
        _replace_children(db, company_id, licenses_in, quals, now)
        db.execute("""INSERT INTO company_user (company_id, user_id, role, membership_status, created_at)
                      VALUES (?,?,'OWNER','ACTIVE',?)""", (company_id, user["user_id"], now))  # 만든 사람 = 소유자
    from backend import notifications  # email_code 가 이 모듈을 가져와서 여기서 가져온다
    notifications.company_created(db, values, user)
    return get_company(db, company_id)


def update_company(db, company_id, body, user):
    current = get_company(db, company_id, user)
    if current is None:
        return None
    if not _is_owner(db, user, company_id):
        raise PermissionError("업체정보는 소유자만 수정할 수 있습니다.")
    values, licenses_in, quals = _check(db, body, partial=True)
    _verify_identity(db, values, current)
    now = _now()
    with db:
        if values:
            sets = ", ".join(f"{k}=?" for k in values)
            db.execute(f"UPDATE company SET {sets}, updated_at=? WHERE company_id=?",
                       (*values.values(), now, company_id))
        _replace_children(db, company_id, licenses_in, quals, now)
    return get_company(db, company_id)


# ------------------------------------------------------------------ 점수 계산 저장 (업체·공고당 직전 1건)
def save_evaluation(db, company_id, notice_no, inputs, user, rules_version=None):
    """rules_version: 화면이 입력을 받을 때 그린 산식의 버전 (배점 응답의 rules_version). 지금 산식과 같아야 저장한다.
    입력은 항목 순번·선택지 순서라 다른 산식에 저장하면 엉뚱한 항목·등급으로 남는다"""
    if get_company(db, company_id, user) is None:
        return None
    # 산식이 없거나 검토 중이면 calculate 는 버전 없이도 보류를 돌려주므로, 저장은 여기서 먼저 막는다 (기존 입력 보존)
    if rules_version is None and admin_review.REQUIRE_VERSIONS:
        raise scoring.RulesChanged(scoring.NO_VERSION)
    with write_lock(db):  # 버전 확인·계산·저장 사이에 산식이 바뀌거나 다른 저장이 끼어들지 않게
        # 확인과 계산은 같은 산식으로 (scoring.calculate). 저장하는 버전도 그 산식의 버전 → 그 뒤 산식이 바뀌면 다음 조회에서 빈칸
        result = scoring.calculate(db, notice_no, inputs, company_id=company_id, rules_version=rules_version)
        if result is None:
            return None
        status = {"CALCULATED": "CALCULATED", "IN_PROGRESS": "IN_PROGRESS"}.get(result["status"], "ON_HOLD")
        db.execute("""INSERT INTO company_evaluation_draft (company_id, notice_no, inputs, item_scores, total_score,
                      calculation_status, rules_version, updated_at, updated_by) VALUES (?,?,?,?,?,?,?,?,?)
                      ON CONFLICT(company_id, notice_no) DO UPDATE SET inputs=excluded.inputs,
                      item_scores=excluded.item_scores, total_score=excluded.total_score,
                      calculation_status=excluded.calculation_status, rules_version=excluded.rules_version,
                      updated_at=excluded.updated_at, updated_by=excluded.updated_by""",
                   (company_id, notice_no, json.dumps(inputs, ensure_ascii=False),
                    json.dumps(result["items"], ensure_ascii=False), result["total"], status,
                    result.get("rules_version"), _now(), user["user_id"]))
    return result


def get_evaluation_draft(db, company_id, notice_no, user):
    """저장 초안 조회. 재사용을 확인한 입력에만 산식 버전(rules_version)을 붙인다."""
    if not auth.can_access_company(db, user, company_id):
        return None
    row = db.execute("SELECT * FROM company_evaluation_draft WHERE company_id=? AND notice_no=?",
                     (company_id, notice_no)).fetchone()
    if row is None:
        return None
    draft = dict(row)
    draft["inputs"] = json.loads(draft["inputs"])
    draft["item_scores"] = json.loads(draft["item_scores"])
    # 입력은 항목 순번·선택지 순서로 저장돼 있어, 저장할 때와 지금 산식 버전이 다르면 다른 항목·등급에 들어간다.
    # → 입력을 계산에 넣기 전에 버전부터 비교한다 (형식이 달라지면 계산 자체가 실패). 다르면 빈 입력과 '산식 바뀜'.
    #   버전 기록 전에 저장한 입력(rules_version 없음)도 같은 산식이라는 기록이 없으니 다시 입력받는다.
    #   저장한 입력은 DB 에 그대로 두고 참고로 따로 준다. 같으면 지금 산식으로 다시 계산 (검토 중이면 보류)
    saved = draft["rules_version"]
    ev = scoring.current_rules(db, notice_no, company_id)
    if ev is None or not ev["rules"]:  # 지금 보여 줄 산식이 없음 (검토 중 등) → 입력은 그대로, 계산 보류
        draft.update(item_scores=[], total_score=None, calculation_status="ON_HOLD",
                     rules_changed=False, rules_version=None)
        return draft
    try:  # 저장 버전과 같은 산식일 때만 그 산식으로 계산 (버전 기록이 없으면 다시 입력)
        if saved is None:
            raise scoring.RulesChanged("버전 기록 없음")
        result = scoring.calculate(db, notice_no, draft["inputs"], company_id=company_id, rules_version=saved)
    except scoring.RulesChanged:
        draft.update(inputs={}, previous_inputs=draft["inputs"], item_scores=[], total_score=None,
                     calculation_status="ON_HOLD", rules_changed=True, rules_version=None)
        return draft
    status = {"CALCULATED": "CALCULATED", "IN_PROGRESS": "IN_PROGRESS"}.get((result or {}).get("status"), "ON_HOLD")
    draft.update(item_scores=result["items"] if result else [], total_score=result["total"] if result else None,
                 calculation_status=status, rules_changed=False,
                 rules_version=result.get("rules_version") if result else None)
    return draft
