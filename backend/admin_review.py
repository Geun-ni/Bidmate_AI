"""관리자 검토: 규칙으로 못 만든 제출서류·배점을 관리자가 확인하고 반영한다.

- documents: 규칙으로 제출서류 목록을 못 만든 공고 (분석 DONE 인데 서류 0개 = GUIDE)
- rules: 적격심사기준은 있는데 배점(evaluation_rule)을 못 읽은 공고
- 그리고 AI 전체 초안 대상이 된 공고 (규칙 행이 있어도, backend/llm_drafts.py, #140)
초안(LLM 불러오기 또는 관리자 저장)은 admin_review 에만 있고, 반영(publish)해야 사용자 화면에 나간다.
반영한 행은 updated_by='USER' → 규칙 재실행(analyze_documents·extract_evaluation_rules)이 덮어쓰지 않는다.

    python -m backend.admin_review export --kind rules --out dist/review-rules     # 검토 대상 원문 → 공고별 JSON
    python -m backend.admin_review import --kind rules <초안 파일…>                # LLM 초안 → 임시 저장(DRAFT)

초안 파일에는 export 한 JSON 의 source_version 을 그대로 옮긴다. 없거나 그사이 원문이 바뀌었으면 가져오지 않는다.
"""
import argparse
import hashlib
import json
import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path

from backend import collect_lock, criteria_uploads, evaluation_source
from backend.db.init_db import DEFAULT_DB_PATH, init_db
from backend.db.tx import read_snapshot, write_lock

KINDS = ("documents", "rules")
STAGES = ("BASIC", "ELIGIBILITY", "QUALIFICATION", "SUPERVISOR")
DEPARTMENTS = ("CONTRACT_DEPT", "SUPERVISOR_DEPT")
REQUIREMENTS = ("REQUIRED", "CONDITIONAL", "OPTIONAL")
CATEGORIES = ("PRICE", "PERFORMANCE", "MANAGEMENT", "OFFICE", "BONUS", "PENALTY", "PASS_SCORE")
RULE_TYPES = ("GROUP", "FORMULA", "TABLE", "FIXED", "THRESHOLD")
ROUNDING = ("ROUND", "FLOOR", "CEIL")
# 화면이 본 버전(관리자 source_version·draft_version, 점수 rules_version)이 없는 요청도 거부한다.
REQUIRE_VERSIONS = True


class ReviewError(ValueError):
    """잘못된 초안 → 400 (문구 그대로 보여 준다)"""


def _now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _require_admin(user):
    if not user or not user.get("is_admin"):
        raise PermissionError("관리자만 볼 수 있습니다.")


def _kind(kind):
    if kind not in KINDS:
        raise ReviewError("kind 는 documents(제출서류) 또는 rules(배점)입니다.")
    return kind


# ------------------------------------------------------------------ 대상
# 참가신청 마감이 지난 공고는 새로 검토할 필요가 없어 뺀다 (이미 검토를 시작한 공고는 list_reviews 에서 계속 보임).
# 기준 시각 :now 는 한국 시간 'YYYY-MM-DD HH:MM:SS' (자동 초안은 실행 시작 시각을 넘긴다)
KST = timezone(timedelta(hours=9))
_OPEN = "(n.attend_req_close_at IS NULL OR n.attend_req_close_at >= :now)"
# 원문(첨부 본문)을 읽은 공고만. 못 받은 공고는 서류 0개여도 검토 대상·"검토 중"이 아니다
_READ = """EXISTS (SELECT 1 FROM bid_attachment a JOIN bid_document_content d ON d.attachment_id = a.id
                   WHERE a.notice_no = n.notice_no AND d.read_status = 'SUCCESS')"""
# PQ(사전심사) 공고: 공고명에 'PQ' 가 있거나, 공고문 첫 줄 공고 종류 칸에 PQ 가 있음 ('전자공개입찰 공고문[용역, PQ]',
# '용역 전자입찰 공고문[PQ + SOQ]'). 공고명에 PQ 가 빠진 공고가 있다
_FIRST_LINE = "ltrim(c.text, ' ' || char(9) || char(10) || char(13))"
PQ_SQL = f"""(instr(coalesce(n.title, ''), 'PQ') > 0 OR EXISTS (
    SELECT 1 FROM bid_attachment a JOIN bid_document_content c ON c.attachment_id = a.id
    WHERE a.notice_no = n.notice_no AND a.doc_kind = 'NOTICE' AND c.read_status = 'SUCCESS'
      AND substr({_FIRST_LINE}, 1, instr({_FIRST_LINE} || char(10), char(10))) LIKE '%공고문%[%PQ%]%'))"""
_NOT_PQ = f"NOT {PQ_SQL}"  # PQ 공고는 배점·서류 요약을 안 해서 검토·AI 초안 대상이 아니다
TARGETS = {
    "documents": f"""SELECT n.notice_no FROM bid_notice n JOIN notice_analysis_cache c ON c.notice_no = n.notice_no
                    WHERE c.analysis_status = 'DONE'
                      AND NOT EXISTS (SELECT 1 FROM required_document_item i WHERE i.notice_no = n.notice_no)
                      -- 원문을 아직 못 받은 공고(SRM 수집 전·첨부 없음)는 빼고, 받아서 읽었는데도 규칙이 못 채운 것만
                      AND {_READ}
                      AND {_OPEN} AND {_NOT_PQ}""",
    "rules": f"""SELECT n.notice_no FROM bid_notice n
                WHERE EXISTS (SELECT 1 FROM bid_attachment a WHERE a.notice_no = n.notice_no AND a.doc_kind = 'CRITERIA')
                  AND NOT EXISTS (SELECT 1 FROM evaluation_rule e WHERE e.notice_no = n.notice_no)
                  AND {_OPEN} AND {_NOT_PQ}""",
}
LIVE_COUNT = {"documents": "SELECT count(*) FROM required_document_item WHERE notice_no=?",
              "rules": "SELECT count(*) FROM evaluation_rule WHERE notice_no=?"}


def _state(db, row):
    """검토 전(TODO) / 임시 저장(DRAFT) / 반영됨(PUBLISHED). 반영 후 다시 저장하면 DRAFT + published_at 있음.
    정정공고로 다시 검토해야 하는 공고(reopened_at), 승인한 뒤 원문이 바뀐 공고는 검토 전"""
    if row is None or row["reopened_at"] or (row["status"] == "PUBLISHED" and _approval_outdated(db, row)):
        return "TODO"
    return row["status"]


def _approval_outdated(db, row):
    """승인할 때 본 원문(published_source_sha)이 지금 원문과 다르거나, 그 기록이 없음"""
    return row["published_source_sha"] != source_fingerprint(db, row["notice_no"])


def has_current_approval(db, kind, notice_no):
    """지금 원문에 유효한 승인이 있는지. 있으면 분석기는 그 공고의 결과를 쓰지 않는다 (빈 목록 승인 포함)"""
    r = db.execute("SELECT published_at, published_source_sha FROM admin_review WHERE notice_no=? AND kind=?",
                   (notice_no, kind)).fetchone()
    return r is not None and r[0] is not None and r[1] == source_fingerprint(db, notice_no)


def list_reviews(db, user, kind, now=None):
    """GET /api/admin/reviews?kind= — 검토 대상 공고 (규칙 실패 공고 + 이미 검토를 시작한 공고).
    now: 마감 판단 기준 시각 (한국 시간 문자열, 없으면 지금)"""
    _require_admin(user)
    kind = _kind(kind)
    now = now or datetime.now(KST).strftime("%Y-%m-%d %H:%M:%S")
    nos = {r[0] for r in db.execute(TARGETS[kind], {"now": now})}
    nos |= {r[0] for r in db.execute(f"SELECT r.notice_no FROM admin_review r JOIN bid_notice n USING(notice_no) "
                                     f"WHERE r.kind=? AND {_NOT_PQ}", (kind,))}
    # AI 초안 대상이 된 공고 (규칙 행이 있어도 전체 초안을 만드는 공고, #140).
    # 단 지금은 검토 없이 바로 공개되는 공고(정정 뒤 완전 추출 등)는 예전 실행 기록만으로 보여 주지 않는다
    ran = {r[0] for r in db.execute(f"SELECT DISTINCT r.notice_no FROM llm_draft_run r JOIN bid_notice n "
                                    f"USING(notice_no) WHERE r.kind=:kind AND {_OPEN} AND {_NOT_PQ}",
                                    {"kind": kind, "now": now})}
    nos |= {no for no in ran - nos if not publishes_without_review(db, kind, no)}
    # 상세 수집을 마쳤는데 필요한 원문이 없는 공고 (받기 실패·첨부 없음): 관리자가 파일을 올릴 수 있게 보여 준다 (#181)
    found = " OR ".join(f"n.{FOUND[doc]} = 0" for doc in NEEDS[kind])
    nos |= {r[0] for r in db.execute(f"SELECT n.notice_no FROM bid_notice n WHERE n.last_collected_at IS NOT NULL "
                                     f"AND ({found}) AND {_OPEN} AND {_NOT_PQ}", {"now": now})}
    if kind == "rules":
        nos |= {r[0] for r in db.execute(f"""SELECT n.notice_no FROM bid_notice n
                    JOIN notice_evaluation_source e USING(notice_no)
                    WHERE e.state <> 'ready' AND {_OPEN} AND {_NOT_PQ}""", {"now": now})}
    out = []
    for no in sorted(nos):
        n = db.execute("SELECT title, attend_req_close_at FROM bid_notice WHERE notice_no=?", (no,)).fetchone()
        r = db.execute("SELECT * FROM admin_review WHERE notice_no=? AND kind=?", (no, kind)).fetchone()
        rule_reason = evaluation_source.review_reason(db, no) if kind == "rules" else None
        out.append({"notice_no": no, "title": n["title"], "attend_req_close_at": n["attend_req_close_at"],
                    "status": "TODO" if rule_reason else _state(db, r),
                    "draft_count": len(json.loads(r["draft"])) if r else 0,
                    "live_count": 0 if awaiting_publication(db, kind, no) else
                                  db.execute(LIVE_COUNT[kind], (no,)).fetchone()[0],
                    "updated_at": r["updated_at"] if r else None, "published_at": r["published_at"] if r else None,
                    "llm": llm_state(db, kind, no), "source": source_state(db, kind, no)})
    order = {"TODO": 0, "DRAFT": 1, "PUBLISHED": 2}
    out.sort(key=lambda x: (order[x["status"]], x["attend_req_close_at"] or ""), reverse=False)
    return {"kind": kind, "reviews": out}


def _live(db, kind, notice_no):
    """현재 저장된 결과를 편집 초안 형식으로 (공개 여부는 호출자가 판단)."""
    if kind == "documents":
        return [dict(r) for r in db.execute("""
            SELECT stage, submit_to, name, requirement_type, alternative_group, condition_note, validity_note,
                   source_attachment_id, source_location, source_quote
            FROM required_document_item WHERE notice_no=? ORDER BY stage, position""", (notice_no,))]
    rows = db.execute("SELECT * FROM evaluation_rule WHERE notice_no=? ORDER BY position", (notice_no,)).fetchall()
    pos = {r["id"]: i for i, r in enumerate(rows, 1)}
    return [{"parent_position": pos.get(r["parent_id"]), "category": r["category"], "item_name": r["item_name"],
             "rule_type": r["rule_type"], "max_score": r["max_score"], "formula": r["formula"],
             "parameters": json.loads(r["parameters"]) if r["parameters"] else None, "input_key": r["input_key"],
             "rounding_digits": r["rounding_digits"], "rounding_mode": r["rounding_mode"],
             "attachment_id": r["attachment_id"], "source_location": r["source_location"],
             "source_quote": r["source_quote"]} for r in rows]


NEEDS = {"documents": ("NOTICE", "CRITERIA"), "rules": ("CRITERIA",)}  # AI 초안에 필요한 원문 종류
FOUND = {"NOTICE": "notice_doc_found", "CRITERIA": "criteria_doc_found"}  # 수집기가 남긴 확보 여부 (NULL=미확인)


def source_state(db, kind, notice_no):
    """AI 초안에 필요한 원문 상태 (#181). AI 실패와 따로 본다.
    종류별: READ(읽음) / UNREADABLE(받았는데 못 읽음·깨진 파일) / DOWNLOAD_FAILED(목록에 있는데 받기 실패)
            / MISSING(첨부 없음) / PENDING(아직 미확인, 다음 수집에서 다시 받음)
    can_upload: 받기 실패·첨부 없음이 있으면 관리자가 파일을 올릴 수 있다 (깨진 파일은 공고 담당자 문의)"""
    n = db.execute("SELECT notice_doc_found, criteria_doc_found FROM bid_notice WHERE notice_no=?",
                   (notice_no,)).fetchone()
    out = {}
    for doc in NEEDS[kind]:
        rows = db.execute("""SELECT a.download_status, d.read_status, trim(coalesce(d.text, '')) <> '' AS has_text
            FROM bid_attachment a LEFT JOIN bid_document_content d ON d.attachment_id = a.id
            WHERE a.notice_no=? AND a.doc_kind=?""", (notice_no, doc)).fetchall()
        if any(r["read_status"] == "SUCCESS" and r["has_text"] for r in rows):
            out[doc] = "READ"
        elif any(r["download_status"] == "SUCCESS" for r in rows):
            out[doc] = "UNREADABLE"
        elif n is None or n[FOUND[doc]] is None:
            out[doc] = "PENDING"
        else:
            out[doc] = "DOWNLOAD_FAILED" if rows else "MISSING"
    source = evaluation_source.get(db, notice_no) if kind == "rules" else None
    upload = criteria_uploads.status(db, notice_no) if source and source[2] == "pending" else None
    reupload = kind == "rules" and (
        evaluation_source.review_reason(db, notice_no) in ("save_failed", "source_uncertain")
        or (source is not None and source[2] == "pending" and (upload is None or upload["state"] != "EXTRACTING")))
    return {**out, "can_upload": reupload or any(v in ("DOWNLOAD_FAILED", "MISSING") for v in out.values())}


def llm_state(db, kind, notice_no, detail=False):
    """가장 최근 AI 초안 실행 상태 (#140). 관리자 검토 상태(TODO/DRAFT/PUBLISHED)와 따로 본다.
    state: QUEUED(초안 대기) / RUNNING(생성 중) / DONE(생성 완료) / FAILED(사유 ai_status·reason). 실행 없으면 None
    예전에 '원문 없음(source_unavailable)'으로 남긴 실행은 AI 실패가 아니라 빼고 본다 (#181, 원문 상태는 source_state)"""
    r = db.execute("""SELECT * FROM llm_draft_run WHERE notice_no=? AND kind=?
                      AND coalesce(ai_status, '') <> 'source_unavailable' ORDER BY id DESC LIMIT 1""",
                   (notice_no, kind)).fetchone()
    if r is None:
        return None
    out = {"run_id": r["id"], "state": r["state"], "ai_status": r["ai_status"], "reason": r["reason"],
           "updated_at": r["state_updated_at"]}
    if detail:
        out.update(issues=json.loads(r["issues"]) if r["issues"] else [],
                   validation_errors=json.loads(r["validation_errors"]) if r["validation_errors"] else [])
    return out


def get_review(db, user, kind, notice_no):
    """GET /api/admin/reviews/<kind>/<공고번호> — 공고 정보·첨부·초안(없으면 지금 반영된 내용)"""
    _require_admin(user)
    kind = _kind(kind)
    with read_snapshot(db):  # 초안·원문 버전·공개본이 서로 다른 시점이 되지 않게
        return _review(db, kind, notice_no)


def _review(db, kind, notice_no):
    n = db.execute("SELECT notice_no, title, presumed_price, attend_req_close_at FROM bid_notice WHERE notice_no=?",
                   (notice_no,)).fetchone()
    if n is None:
        return None
    r = db.execute("SELECT * FROM admin_review WHERE notice_no=? AND kind=?", (notice_no, kind)).fetchone()
    current = _live(db, kind, notice_no)
    under_review = awaiting_publication(db, kind, notice_no)
    live = [] if under_review else current
    upload = criteria_uploads.status(db, notice_no)  # 관리자가 올린 기준서의 추출 결과·재수집 여부
    rule_reason = evaluation_source.review_reason(db, notice_no) if kind == "rules" else None
    collecting = collect_lock.held(db, notice_no)
    source = evaluation_source.get(db, notice_no) if rule_reason == "pending" else None
    if (source and source[2] == "pending" and not collecting
            and (upload is None or upload["state"] != "EXTRACTING")):
        rule_reason = "save_failed"  # 수집기나 업로드 작업이 종료됐지만 배점 처리를 마치지 못했다.
    return {"kind": kind, **dict(n), "status": "TODO" if rule_reason else _state(db, r),
            "draft": json.loads(r["draft"]) if r else current, "draft_source": r["draft_source"] if r else None,
            "live": live, "updated_at": r["updated_at"] if r else None,
            "published_at": r["published_at"] if r else None,
            "has_current_approval": not under_review and has_current_approval(db, kind, notice_no),
            "rule_review_reason": rule_reason,
            "collecting": collecting,  # 수집 중이면 화면이 버튼을 끈다
            "criteria_upload": upload and {"state": upload["state"], "reason": upload["reason"]},
            # 화면이 저장할 때 그대로 돌려보낸다 (save_draft). 그사이 정정공고로 원문이 바뀌면 저장을 거부
            "source_version": source_fingerprint(db, notice_no),
            "draft_version": _draft_version(r),
            # 편집기의 초안이 지금 원문보다 먼저(정정 전 원문으로) 작성됐는지. 정정 뒤에도 예전 초안이 편집기에 남는다
            "draft_outdated": bool(r is not None and (r["reopened_at"] or (
                r["draft_source_sha"] and r["draft_source_sha"] != source_fingerprint(db, notice_no)))),
            "llm": llm_state(db, kind, notice_no, detail=True), "source": source_state(db, kind, notice_no),
            "attachments": [{**dict(a), "url": f"/api/attachments/{a['id']}"} for a in db.execute(
                """SELECT id, filename, doc_kind, source FROM bid_attachment WHERE notice_no=? AND download_status='SUCCESS'
                   ORDER BY id""", (notice_no,))]}


# ------------------------------------------------------------------ 초안 검사
def _text(v, field, required=False):
    if v is None or (isinstance(v, str) and not v.strip()):
        if required:
            raise ReviewError(f"{field} 를 입력하세요.")
        return None
    if not isinstance(v, str):
        raise ReviewError(f"{field} 는 글자여야 합니다.")
    return v.strip()


def _attachment(db, notice_no, v, field):
    if v is None:
        return None
    if type(v) is not int or not db.execute("SELECT 1 FROM bid_attachment WHERE id=? AND notice_no=?",
                                             (v, notice_no)).fetchone():
        raise ReviewError(f"{field} 가 이 공고의 첨부파일이 아닙니다: {v}")
    return v


def _choice(v, allowed, field, default=None):
    v = default if v is None else v
    if v not in allowed:
        raise ReviewError(f"{field} 는 {', '.join(allowed)} 중 하나입니다.")
    return v


def check_documents(db, notice_no, items):
    out = []
    for i, it in enumerate(items, 1):
        if not isinstance(it, dict):
            raise ReviewError(f"{i}번째 서류 형식이 잘못됐습니다.")
        out.append({"stage": _choice(it.get("stage"), STAGES, "stage"),
                    "submit_to": _choice(it.get("submit_to"), DEPARTMENTS, "submit_to", "CONTRACT_DEPT"),
                    "name": _text(it.get("name"), "서류 이름", required=True),
                    "requirement_type": _choice(it.get("requirement_type"), REQUIREMENTS, "requirement_type"),
                    **{k: _text(it.get(k), k) for k in ("alternative_group", "condition_note", "validity_note",
                                                        "source_location", "source_quote")},
                    "source_attachment_id": _attachment(db, notice_no, it.get("source_attachment_id"),
                                                        "source_attachment_id")})
    return out


def check_rules(db, notice_no, rows):
    source = evaluation_source.get(db, notice_no)
    rejected_ids = set()
    if source:
        rejected_ids = {attachment_id for attachment_id, kind, sha in db.execute(
            "SELECT id, doc_kind, sha256 FROM bid_attachment WHERE notice_no=? AND doc_kind='CRITERIA'", (notice_no,))
            if not evaluation_source.accepts_attachment(source, attachment_id, kind, sha)}
    out = []
    for i, r in enumerate(rows, 1):
        if not isinstance(r, dict):
            raise ReviewError(f"{i}번째 배점 행 형식이 잘못됐습니다.")
        parent = r.get("parent_position")
        if parent is not None and (type(parent) is not int or not 1 <= parent < i):
            raise ReviewError(f"{i}번째 행의 parent_position 은 앞 행 번호(1~{i - 1})여야 합니다.")
        if parent is not None and out[parent - 1]["rule_type"] != "GROUP":
            raise ReviewError(f"{i}번째 행의 상위 행({parent})이 GROUP 이 아닙니다.")
        score = r.get("max_score")
        if score is not None and (isinstance(score, bool) or not isinstance(score, (int, float))):
            raise ReviewError(f"{i}번째 행의 max_score 는 숫자입니다.")
        params = r.get("parameters")
        if isinstance(params, str):
            try:
                params = json.loads(params) if params.strip() else None
            except ValueError:
                raise ReviewError(f"{i}번째 행의 parameters 가 JSON 이 아닙니다.") from None
        if params is not None and not isinstance(params, dict):
            raise ReviewError(f"{i}번째 행의 parameters 는 JSON 객체입니다.")
        digits = r.get("rounding_digits")
        if digits is not None and type(digits) is not int:
            raise ReviewError(f"{i}번째 행의 rounding_digits 는 정수입니다.")
        attachment_id = _attachment(db, notice_no, r.get("attachment_id"), "attachment_id")
        if attachment_id in rejected_ids:
            raise ReviewError(f"{i}번째 행이 이전 기준서를 참조합니다. 현재 적용 기준서를 사용해 주세요.")
        out.append({"parent_position": parent,
                    "category": _choice(r.get("category"), CATEGORIES, "category"),
                    "item_name": _text(r.get("item_name"), "항목 이름", required=True),
                    "rule_type": _choice(r.get("rule_type"), RULE_TYPES, "rule_type"),
                    "max_score": score, "formula": _text(r.get("formula"), "formula"), "parameters": params,
                    "input_key": _text(r.get("input_key"), "input_key"), "rounding_digits": digits,
                    "rounding_mode": None if r.get("rounding_mode") is None else
                    _choice(r.get("rounding_mode"), ROUNDING, "rounding_mode"),
                    "attachment_id": attachment_id,
                    "source_location": _text(r.get("source_location"), "source_location"),
                    "source_quote": _text(r.get("source_quote"), "source_quote")})
    return out


CHECK = {"documents": check_documents, "rules": check_rules}


# ------------------------------------------------------------------ 저장·반영
def _check_not_collecting(db, notice_no):
    """수집 중인 공고는 고치지 않는다. 쓰기 잠금 안에서 확인한다"""
    if collect_lock.held(db, notice_no):
        raise ReviewError(collect_lock.MESSAGE)


def _check_source_version(db, notice_no, version):
    """관리자 화면이 연 때의 원문 버전(get_review 의 source_version)과 지금 원문이 같은지.
    정정 전에 열어 둔 화면(다른 탭 포함)에서 저장하면 옛 산식·서류가 새 원문 이름으로 다시 반영될 수 있다.
    화면이 버전을 보내면 항상 비교한다. 없으면 정정된 공고이거나 REQUIRE_VERSIONS 일 때 거부"""
    if version is not None:
        if version != source_fingerprint(db, notice_no):
            raise ReviewError("검토 화면을 연 뒤 첨부 원문이 바뀌었습니다(정정공고). 화면을 새로고침해 새 원문으로 다시 작성하세요.")
        return
    if REQUIRE_VERSIONS or _corrected(db, notice_no):
        raise ReviewError("검토 화면이 보고 있는 원문 버전이 있어야 저장할 수 있습니다. 화면을 새로고침한 뒤 저장하세요.")


def _draft_version(r):
    """저장된 초안의 지문 (내용·저장 시각·저장한 사람). 초 단위 시각만으로는 같은 초에 바뀐 걸 못 가린다"""
    if r is None:
        return None
    raw = json.dumps([r["draft"], r["updated_at"], r["updated_by"], r["draft_source"]], ensure_ascii=False)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]


def _corrected(db, notice_no):
    """정정으로 첨부 원문이 바뀐 적 있는 공고. 수집기가 아직 재검토 전환을 끝내지 못한 것(받은 원문 ≠ 처리한 원문)도 포함"""
    row = db.execute("SELECT source_changed_at, processed_source_sha FROM bid_notice WHERE notice_no=?",
                     (notice_no,)).fetchone()
    if not row:
        return False
    return bool(row[0]) or (row[1] is not None and row[1] != attachment_version(db, notice_no))


def save_draft(db, user, kind, notice_no, body, source="ADMIN", llm_run_id=None):
    """PUT /api/admin/reviews/<kind>/<공고번호> {"items": [...]} — 임시 저장 (사용자에게 안 보임)"""
    _require_admin(user)
    kind = _kind(kind)
    with write_lock(db):
        if not db.execute("SELECT 1 FROM bid_notice WHERE notice_no=?", (notice_no,)).fetchone():
            return None
        _check_not_collecting(db, notice_no)
        items = (body or {}).get("items")
        if not isinstance(items, list):
            raise ReviewError("items 는 목록이어야 합니다.")
        _check_source_version(db, notice_no, (body or {}).get("source_version"))
        store_draft(db, user, kind, notice_no, items, source, llm_run_id)
    return get_review(db, user, kind, notice_no)


def store_draft(db, user, kind, notice_no, items, source, llm_run_id=None):
    """초안 검사 후 저장. write_lock 안에서만 부른다 (commit 하지 않는다)"""
    draft = CHECK[kind](db, notice_no, items)
    db.execute("""INSERT INTO admin_review (notice_no, kind, status, draft, draft_source, updated_at, updated_by,
                  llm_run_id, draft_source_sha) VALUES (?,?,'DRAFT',?,?,?,?,?,?) ON CONFLICT(notice_no, kind) DO UPDATE SET
                  status='DRAFT', draft=excluded.draft, draft_source=excluded.draft_source,
                  updated_at=excluded.updated_at, updated_by=excluded.updated_by, reopened_at=NULL,
                  draft_source_sha=excluded.draft_source_sha,
                  llm_run_id=coalesce(excluded.llm_run_id, admin_review.llm_run_id)""",
               (notice_no, kind, json.dumps(draft, ensure_ascii=False), source, _now(), user.get("user_id"),
                llm_run_id, source_fingerprint(db, notice_no)))


def _sha(db, attachment_id):
    if attachment_id is None:
        return None
    return db.execute("SELECT sha256 FROM bid_attachment WHERE id=?", (attachment_id,)).fetchone()[0]


def _publish_documents(db, notice_no, items, now):
    db.execute("DELETE FROM required_document_item WHERE notice_no=?", (notice_no,))
    pos = {}
    for it in items:
        pos[it["stage"]] = pos.get(it["stage"], 0) + 1
        db.execute("""INSERT INTO required_document_item (notice_no, stage, submit_to, position, name, requirement_type,
                      alternative_group, condition_note, validity_note, source_attachment_id, source_location,
                      source_quote, source_sha256, updated_by, verification_status)
                      VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,'USER','VERIFIED')""",
                   (notice_no, it["stage"], it["submit_to"], pos[it["stage"]], it["name"], it["requirement_type"],
                    it["alternative_group"], it["condition_note"], it["validity_note"], it["source_attachment_id"],
                    it["source_location"], it["source_quote"], _sha(db, it["source_attachment_id"])))
    db.execute("""INSERT INTO notice_analysis_cache (notice_no, analysis_status, analyzed_at) VALUES (?, 'DONE', ?)
                  ON CONFLICT(notice_no) DO UPDATE SET analysis_status='DONE', invalidated_at=NULL""", (notice_no, now))


def _publish_rules(db, notice_no, rows, now):
    db.execute("DELETE FROM evaluation_rule WHERE notice_no=?", (notice_no,))
    ids = []
    for pos, r in enumerate(rows, 1):
        cur = db.execute("""INSERT INTO evaluation_rule (notice_no, parent_id, position, category, item_name, rule_type,
                            max_score, formula, parameters, input_key, rounding_digits, rounding_mode, attachment_id,
                            source_sha256, source_location, source_quote, verification_status, updated_by,
                            extracted_at, updated_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,'VERIFIED','USER',?,?)""",
                         (notice_no, ids[r["parent_position"] - 1] if r["parent_position"] else None, pos,
                          r["category"], r["item_name"], r["rule_type"], r["max_score"], r["formula"],
                          json.dumps(r["parameters"], ensure_ascii=False) if r["parameters"] is not None else None,
                          r["input_key"], r["rounding_digits"], r["rounding_mode"], r["attachment_id"],
                          _sha(db, r["attachment_id"]), r["source_location"], r["source_quote"], now, now))
        ids.append(cur.lastrowid)


def publish(db, user, kind, notice_no, body=None):
    """POST /api/admin/reviews/<kind>/<공고번호>/publish — 임시 저장한 초안을 사용자 화면에 반영.
    body {"source_version", "draft_version"}: 화면이 연 원문·초안 (get_review). 보내면 지금과 같아야 반영한다"""
    _require_admin(user)
    kind = _kind(kind)
    with write_lock(db):  # 버전 확인부터 공개까지 그사이 원문·초안이 바뀌지 않게
        _check_not_collecting(db, notice_no)
        if not _publish(db, user, kind, notice_no, body):
            return None
    return get_review(db, user, kind, notice_no)


def _publish(db, user, kind, notice_no, body):
    if kind == "rules" and evaluation_source.review_reason(db, notice_no):
        raise ReviewError("배점에 적용할 기준서를 확인한 뒤 다시 업로드해 주세요.")
    r = db.execute("SELECT * FROM admin_review WHERE notice_no=? AND kind=?", (notice_no, kind)).fetchone()
    if r is None:
        if not db.execute("SELECT 1 FROM bid_notice WHERE notice_no=?", (notice_no,)).fetchone():
            return False
        raise ReviewError("저장한 초안이 없습니다. 먼저 저장하세요.")
    stale = ReviewError("정정공고로 첨부 원문이 바뀌었습니다. 새 원문으로 초안을 다시 저장한 뒤 반영하세요.")
    if r["reopened_at"]:  # 정정 전에 열어 둔 화면에서 옛 초안을 반영하는 것을 막는다
        raise stale
    if r["draft_source_sha"] and r["draft_source_sha"] != source_fingerprint(db, notice_no):
        raise stale  # 옛 원문으로 저장한 초안
    body = body or {}
    source_version, draft_version = body.get("source_version"), body.get("draft_version")
    if (REQUIRE_VERSIONS or _corrected(db, notice_no)) and (source_version is None or draft_version is None):
        # 화면이 본 원문·초안을 알려 줘야 반영한다 (다른 탭에서 바뀐 초안, 정정 전 화면 등)
        raise ReviewError("검토 화면이 보고 있는 원문·초안 버전이 있어야 반영할 수 있습니다. 화면을 새로고침한 뒤 반영하세요.")
    if source_version is not None:
        _check_source_version(db, notice_no, source_version)
    if draft_version is not None and draft_version != _draft_version(r):
        raise ReviewError("화면을 연 뒤 초안이 바뀌었습니다(AI 초안·다른 탭 저장 등). 화면을 새로고침해 확인한 뒤 반영하세요.")
    draft = CHECK[kind](db, notice_no, json.loads(r["draft"]))  # 저장 뒤 첨부가 바뀌었을 수도 있어 다시 검사
    now = _now()
    (_publish_documents if kind == "documents" else _publish_rules)(db, notice_no, draft, now)
    db.execute("""UPDATE admin_review SET status='PUBLISHED', published_at=?, published_by=?, published_source_sha=?
                  WHERE notice_no=? AND kind=?""",
               (now, user.get("user_id"), source_fingerprint(db, notice_no), notice_no, kind))
    db.execute("""INSERT INTO admin_review_publish (notice_no, kind, llm_run_id, items, published_at, published_by)
                  VALUES (?,?,?,?,?,?)""",  # 반영할 때마다 남긴다 → 최초 AI 초안과 비교 (#140)
               (notice_no, kind, r["llm_run_id"], json.dumps(draft, ensure_ascii=False), now, user.get("user_id")))
    return True


# ------------------------------------------------------------------ AI 초안 이력: 비교·불러오기 (#140 2차)
def attachment_version(db, notice_no):
    """정정 감지용 첨부 내용 버전: 성공한 첨부의 sha256 을 정렬해 이은 값."""
    shas = [r[0] for r in db.execute("SELECT sha256 FROM bid_attachment WHERE notice_no=? AND sha256 IS NOT NULL "
                                     "ORDER BY sha256", (notice_no,))]
    return ",".join(shas)


def source_fingerprint(db, notice_no):
    """받은 첨부 [[id, sha256], …] (JSON). 정정공고로 첨부가 바뀌면 달라진다"""
    return json.dumps([list(r) for r in db.execute(
        "SELECT id, sha256 FROM bid_attachment WHERE notice_no=? AND download_status='SUCCESS' ORDER BY id",
        (notice_no,))])


def _normalize(db, kind, notice_no, items):
    try:  # 반영본과 같은 모양으로 맞춘다. 그 뒤 첨부가 바뀌어 검사에 걸리면 받은 그대로
        return CHECK[kind](db, notice_no, items)
    except ReviewError:
        return items


def _keyed(kind, items):
    """비교용 짝: 제출서류 (단계, 이름), 배점 (분류, 항목 이름). 같은 이름이 여럿이면 나온 순서로"""
    out, seen = {}, {}
    for it in items:
        key = (it.get("stage"), it.get("name")) if kind == "documents" else (it.get("category"), it.get("item_name"))
        seen[key] = seen.get(key, 0) + 1
        out[(*key, seen[key])] = it
    return out


def diff(kind, before, after):
    """→ {added, removed, changed: [{before, after, fields}]}. 배점 parent_position 은 행이 늘면 같이 밀려서 안 본다"""
    a, b = _keyed(kind, before), _keyed(kind, after)
    changed = []
    for k in a.keys() & b.keys():
        fields = sorted(f for f in set(a[k]) | set(b[k]) if f != "parent_position" and a[k].get(f) != b[k].get(f))
        if fields:
            changed.append({"before": a[k], "after": b[k], "fields": fields})
    return {"added": [b[k] for k in b if k not in a], "removed": [a[k] for k in a if k not in b], "changed": changed}


def history(db, user, kind, notice_no):
    """GET /api/admin/reviews/<kind>/<공고번호>/history — AI 실행·반영 기록, 최초 AI 초안과 최종 반영본 비교"""
    _require_admin(user)
    kind = _kind(kind)
    if not db.execute("SELECT 1 FROM bid_notice WHERE notice_no=?", (notice_no,)).fetchone():
        return None
    current = source_fingerprint(db, notice_no)
    runs = db.execute("SELECT * FROM llm_draft_run WHERE notice_no=? AND kind=? ORDER BY id DESC",
                      (notice_no, kind)).fetchall()
    pubs = db.execute("SELECT * FROM admin_review_publish WHERE notice_no=? AND kind=? ORDER BY id DESC",
                      (notice_no, kind)).fetchall()
    review = db.execute("SELECT llm_run_id FROM admin_review WHERE notice_no=? AND kind=?", (notice_no, kind)).fetchone()
    base = next((r for r in runs if review and r["id"] == review["llm_run_id"]), None) or \
        next((r for r in runs if r["state"] == "DONE"), None)
    compare = None
    if base:
        original = _normalize(db, kind, notice_no, json.loads(base["items"] or "[]"))
        final = json.loads(pubs[0]["items"]) if pubs else None
        compare = {"run_id": base["id"], "original": original,
                   "original_result": json.loads(base["original_result"]) if base["original_result"] else None,
                   "final": final, "final_publish_id": pubs[0]["id"] if pubs else None,
                   **(diff(kind, original, final) if final is not None else {"added": [], "removed": [], "changed": []})}
    return {"kind": kind, "notice_no": notice_no, "compare": compare,
            "runs": [_run_summary(kind, r, current) for r in runs],
            "publishes": [{"id": p["id"], "llm_run_id": p["llm_run_id"], "published_at": p["published_at"],
                           "published_by": p["published_by"], "item_count": len(json.loads(p["items"]))} for p in pubs]}


# AI 원래 응답에서 항목 목록이 든 키 (ai/llm_documents.py 제출서류 {"items"}, 배점 {"rows"})
ORIGINAL_KEYS = {"documents": "items", "rules": "rows"}


def _loads(text):
    try:
        return json.loads(text) if text else None
    except ValueError:  # 깨진 기록이어도 이력 화면은 열리게
        return None


def response_kind(kind, run):
    """실행의 AI 응답 분류 → (분류, 원래 항목 수). 성공·실패는 state 로 따로 본다 (저장 단계 실패도 있음)
    pending 아직 안 끝남 / none 응답 못 받음(API 실패·첨부 없음·오늘 한도 등, reason 참고) / empty 빈 목록 /
    all_rejected 항목은 왔지만 전부 검증 탈락 / ok 1개 이상 통과 (탈락 수는 original_count - item_count) /
    unknown 응답 모양을 못 알아봄"""
    if run["state"] in ("QUEUED", "RUNNING"):
        return "pending", None
    original = _loads(run["original_result"])
    if original is None:
        return "none", None
    rows = original.get(ORIGINAL_KEYS[kind]) if isinstance(original, dict) else None
    if not isinstance(rows, list):
        return "unknown", None
    if not rows:
        return "empty", 0
    if not _loads(run["items"]):
        return "all_rejected", len(rows)
    return "ok", len(rows)


def _run_summary(kind, r, current):
    """이력 목록의 실행 1줄 (원래 응답 본문은 빼고 분류·개수만)"""
    items = _loads(r["items"]) or []
    response, count = response_kind(kind, r)
    return {"run_id": r["id"], "state": r["state"], "ai_status": r["ai_status"], "reason": r["reason"],
            "model": r["model"], "response_id": r["response_id"], "queued_at": r["queued_at"],
            "finished_at": r["finished_at"], "item_count": len(items), "response": response, "original_count": count,
            "source_changed": None if r["source_sha"] is None else r["source_sha"] != current,
            "restorable": r["state"] == "DONE" and bool(items) and r["source_sha"] == current}


def run_detail(db, user, kind, notice_no, run_id):
    """GET /api/admin/reviews/<kind>/<공고번호>/runs/<run_id> — 실행 1건: 검증 전 원래 응답·검증 실패 이유 (#177).
    실패한 실행도 볼 수 있다 (불러오기는 여전히 성공한 실행만). 다른 공고·종류의 실행이면 None → 404"""
    _require_admin(user)
    kind = _kind(kind)
    try:
        run_id = int(run_id)
    except (TypeError, ValueError):
        return None
    r = db.execute("SELECT * FROM llm_draft_run WHERE id=? AND notice_no=? AND kind=?", (run_id, notice_no, kind)).fetchone()
    if r is None:
        return None
    return {"kind": kind, "notice_no": notice_no, **_run_summary(kind, r, source_fingerprint(db, notice_no)),
            "original_result": _loads(r["original_result"]), "items": _loads(r["items"]) or [],
            "issues": _loads(r["issues"]) or [], "validation_errors": _loads(r["validation_errors"]) or [],
            "prompt_version": r["prompt_version"], "document_version": r["document_version"],
            "attachment_ids": _loads(r["attachment_ids"]) or [], "started_at": r["started_at"]}


def restore(db, user, kind, notice_no, body):
    """POST /api/admin/reviews/<kind>/<공고번호>/restore {"run_id"} — 저장된 AI 초안으로 관리자 편집본(DRAFT)을 되돌린다.
    AI 를 다시 부르지 않고, 공개 목록은 관리자가 다시 반영할 때까지 그대로"""
    _require_admin(user)
    kind = _kind(kind)
    with write_lock(db):
        if not db.execute("SELECT 1 FROM bid_notice WHERE notice_no=?", (notice_no,)).fetchone():
            return None
        _check_not_collecting(db, notice_no)
        run_id = (body or {}).get("run_id")
        run = db.execute("SELECT * FROM llm_draft_run WHERE id=?", (run_id,)).fetchone() if type(run_id) is int else None
        if run is None or run["notice_no"] != notice_no or run["kind"] != kind:
            raise ReviewError("이 공고의 AI 초안 실행이 아닙니다.")
        items = json.loads(run["items"] or "[]")
        if run["state"] != "DONE" or not items:
            raise ReviewError("검증을 통과한 AI 초안이 없는 실행입니다.")
        if run["source_sha"] is None:
            raise ReviewError("원문 버전 기록이 없는 실행이라 불러올 수 없습니다.")
        if run["source_sha"] != source_fingerprint(db, notice_no):
            raise ReviewError("AI 초안을 만든 뒤 첨부 원문이 바뀌었습니다(정정공고). 새 원문으로 초안을 다시 만들어야 합니다.")
        store_draft(db, user, kind, notice_no, items, "LLM", run_id)
        db.execute("INSERT INTO admin_review_restore (notice_no, kind, llm_run_id, restored_at, restored_by) "
                   "VALUES (?,?,?,?,?)", (notice_no, kind, run_id, _now(), user.get("user_id")))
    return get_review(db, user, kind, notice_no)


def publishes_without_review(db, kind, notice_no):
    """검토 없이 바로 공개되는 결과: 완전 추출 산식, 등록 유형 서류 목록 (db.row_factory 는 sqlite3.Row)"""
    if kind == "rules":
        return rules_complete(db, notice_no)
    from backend import document_sets
    return document_sets.for_notice(db, notice_no)["mode"] == "LIST"


def rules_complete(db, notice_no):
    """현재 원문에서 완전 추출한 파서 산식만 바로 공개한다.

    일부 행이 있다는 사실이나 VERIFIED 표시만으로 완전 추출로 보지 않는다.
    """
    if evaluation_source.review_reason(db, notice_no):
        return False
    source = evaluation_source.get(db, notice_no)
    if source and db.execute("""SELECT 1 FROM evaluation_rule WHERE notice_no=?
        AND (attachment_id IS NOT ? OR source_sha256 IS NOT ?) LIMIT 1""",
        (notice_no, *source[:2])).fetchone():
        return False
    rows = db.execute("""SELECT count(*) AS total,
        sum(CASE WHEN e.updated_by='PARSER' AND e.verification_status <> 'REVIEW'
                  AND a.notice_no=e.notice_no AND a.doc_kind='CRITERIA'
                  AND a.download_status='SUCCESS' AND c.read_status='SUCCESS' AND c.rule_extracted=1
                  AND (e.source_sha256 IS NULL OR e.source_sha256=a.sha256)
                 THEN 1 ELSE 0 END) AS complete
        FROM evaluation_rule e LEFT JOIN bid_attachment a ON a.id=e.attachment_id
        LEFT JOIN bid_document_content c ON c.attachment_id=a.id WHERE e.notice_no=?""", (notice_no,)).fetchone()
    return rows["total"] > 0 and rows["complete"] == rows["total"]


def awaiting_publication(db, kind, notice_no):
    """LLM 검토 대상의 미승인 파서 결과는 공개하지 않는다 (#140).

    이미 승인한 공개본은 재편집 중에도 유지하되, 승인할 때 본 원문이 지금 원문과 같을 때만이다
    (수집기의 승인 해제가 늦거나 실패해도 옛 승인본이 나가지 않게). 완전 추출 산식과 등록 유형
    서류 목록은 바로 공개한다. 과거 서류 공고에는 기존 적용 시각을 유지한다.
    """
    if kind == "rules" and evaluation_source.review_reason(db, notice_no):
        return True
    review = db.execute("SELECT notice_no, published_at, published_source_sha FROM admin_review "
                        "WHERE notice_no=? AND kind=?", (notice_no, kind)).fetchone()
    if review and review["published_at"]:
        return _approval_outdated(db, review)
    if kind == "rules":
        if rules_complete(db, notice_no):
            return False
        if db.execute(LIVE_COUNT[kind], (notice_no,)).fetchone()[0]:
            return True
    if kind == "documents":
        from backend import document_sets
        if document_sets.for_notice(db, notice_no)["mode"] == "LIST":
            return False
    if review or db.execute("SELECT 1 FROM llm_draft_run WHERE notice_no=? AND kind=? LIMIT 1",
                            (notice_no, kind)).fetchone():
        return True
    # 워커가 수집 종료 후 실행되기 전에도 새 정책 대상의 파서 결과를 숨긴다.
    row = db.execute("SELECT first_seen_at FROM bid_notice WHERE notice_no=?", (notice_no,)).fetchone()
    policy = db.execute("SELECT full_draft_since FROM llm_draft_policy WHERE id=1").fetchone()
    if not row or not row[0] or not policy:
        return False
    try:
        first, since = (datetime.fromisoformat(value) for value in (row[0], policy[0]))
        first = first.replace(tzinfo=KST) if first.tzinfo is None else first
        since = since.replace(tzinfo=KST) if since.tzinfo is None else since
        return first >= since and db.execute(LIVE_COUNT[kind], (notice_no,)).fetchone()[0] > 0
    except ValueError:
        return False


def review_reason(db, kind, notice_no):
    """검토 중인 이유 → "corrected"(수집기가 정정으로 첨부 원문이 바뀐 것을 기록한 공고) 또는 None"""
    return "corrected" if _corrected(db, notice_no) else None


def documents_under_review(db, notice_no, items, status):
    """미승인 전체 초안 대상 또는 원문은 읽었지만 규칙 목록이 없는 공고의 검토 안내."""
    if awaiting_publication(db, "documents", notice_no):
        return True
    if items or status != "DONE":
        return False
    if not db.execute(f"SELECT 1 FROM bid_notice n WHERE n.notice_no=? AND {_READ}", (notice_no,)).fetchone():
        return False
    return not db.execute("SELECT 1 FROM admin_review WHERE notice_no=? AND kind='documents' AND status='PUBLISHED'",
                          (notice_no,)).fetchone()


# ------------------------------------------------------------------ 명령 (서버에서 실행)
def export(db, kind, out_dir):
    """검토 전(TODO) 공고의 원문 → 공고별 JSON (LLM 초안 만들 때 쓰는 원본 데이터)"""
    out_dir.mkdir(parents=True, exist_ok=True)
    admin = {"is_admin": True}
    n = 0
    for rv in list_reviews(db, admin, kind)["reviews"]:
        if rv["status"] != "TODO":
            continue
        no = rv["notice_no"]
        with read_snapshot(db):  # 원문과 그 버전이 같은 시점이 되게
            notice = dict(db.execute("""SELECT notice_no, title, purchase_type, item_type, presumed_price, notice_date,
                                        attend_req_close_at FROM bid_notice WHERE notice_no=?""", (no,)).fetchone())
            source = evaluation_source.get(db, no) if kind == "rules" else None
            notice["documents"] = [dict(d) for d in db.execute("""
                SELECT a.id AS attachment_id, a.filename, a.doc_kind, a.sha256, c.read_status, c.text
                FROM bid_attachment a LEFT JOIN bid_document_content c ON c.attachment_id = a.id
                WHERE a.notice_no=? AND a.download_status='SUCCESS' ORDER BY a.id""", (no,))
                if evaluation_source.accepts_attachment(source, d["attachment_id"], d["doc_kind"], d["sha256"])]
            notice["source_version"] = source_fingerprint(db, no)
        (out_dir / f"{no}.json").write_text(json.dumps(notice, ensure_ascii=False, indent=2), encoding="utf-8")
        n += 1
    return n


def _draft_records(path):
    """초안 파일: JSON 1개 또는 JSONL. {"notice_no", "items"} / {"notice_no", "rows"} / {"notice_no", "result": {...}}"""
    text = Path(path).read_text(encoding="utf-8").strip()
    records = [json.loads(line) for line in text.splitlines() if line.strip()] if path.suffix == ".jsonl" \
        else [json.loads(text)]
    for rec in records:
        body = rec.get("result") or rec
        yield rec["notice_no"], body.get("items", body.get("rows")), rec.get("source_version")


def import_drafts(db, kind, paths):
    admin = {"is_admin": True, "user_id": None}
    done, failed = [], []
    for path in paths:
        for no, items, version in _draft_records(Path(path)):
            try:
                if version is None:
                    raise ReviewError("source_version 이 없는 파일입니다. export 를 다시 해서 만든 초안만 가져올 수 있습니다.")
                body = {"items": items, "source_version": version}
                if save_draft(db, admin, kind, no, body, source="LLM") is None:
                    raise ReviewError("없는 공고")
                done.append(no)
            except ReviewError as exc:
                failed.append((no, str(exc)))
    return done, failed


def main():
    ap = argparse.ArgumentParser(description="관리자 검토 원문 내보내기·초안 불러오기")
    ap.add_argument("action", choices=("export", "import"))
    ap.add_argument("--kind", choices=KINDS, required=True)
    ap.add_argument("--db", default=str(DEFAULT_DB_PATH))
    ap.add_argument("--out", type=Path, help="export: 저장 폴더 (기본 dist/review-<kind>)")
    ap.add_argument("files", nargs="*", help="import: 초안 파일 (.json / .jsonl)")
    args = ap.parse_args()
    db = init_db(args.db)
    db.row_factory = sqlite3.Row
    if args.action == "export":
        out = args.out or Path("dist") / f"review-{args.kind}"
        print(f"검토 전 공고 {export(db, args.kind, out)}건 → {out}")
    else:
        done, failed = import_drafts(db, args.kind, args.files)
        print(f"임시 저장 {len(done)}건, 실패 {len(failed)}건")
        for no, why in failed:
            print(f"  {no}: {why}")


if __name__ == "__main__":
    main()
