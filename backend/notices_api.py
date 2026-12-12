"""한전 입찰 공고 조회 (웹 API용). 수집기가 쓰는 SQLite DB를 읽기 전용으로 연다.

- 목록: 공식 API 기본정보가 저장된 공고는 SRM 상세 수집 전이어도 보여 준다.
- 상세: 면허·적격자격 조건은 SRM 조회가 성공한 경우에만 값을 주고, 조회 전·실패는 '확인 필요'.
- 업체 매칭 결과가 아니다 (company_bid_eligibility 는 읽지 않음).
"""
import hashlib
import json
import sqlite3
import traceback
from datetime import datetime
from pathlib import Path

from backend import admin_review, participation
from backend.db.tx import read_snapshot
from backend.db.init_db import DEFAULT_DB_PATH

SCOPE = """company_id_src = 'COM01' AND purchase_type = 'ConstructionService' AND bid_type = 'QualifiedEval'"""
OPEN = """is_open = 1 AND (attend_req_close_at IS NULL OR attend_req_close_at >= :now)"""
LIST_COLUMNS = ("notice_no", "title", "notice_date", "first_seen_at", "attend_req_begin_at", "attend_req_close_at",
                "bid_begin_at", "bid_end_at", "presumed_price", "item_type")  # item_type: Construction(공사)·Service(용역)
# PQ(사전심사) 공고: 서류 심사 통과 업체만 가격을 내서 적격심사 배점·점수·서류 요약이 맞지 않는다.
# 참가자격 조건·원문은 그대로 주고, 배점·필요서류는 저장된 값이 있어도 안내만 준다
# (공고명의 'PQ' 또는 공고문 첫 줄 공고 종류 칸의 PQ 로 판별, admin_review.PQ_SQL)
PQ_MESSAGE = "PQ 공고건 요약은 아직 준비 중입니다. 공고문과 적격심사기준 원문을 확인해주세요"


def is_pq(db, notice_no):
    row = db.execute(f"SELECT {admin_review.PQ_SQL} FROM bid_notice n WHERE n.notice_no=?", (notice_no,)).fetchone()
    return bool(row and row[0])


CONDITION_CATEGORIES = {"LICENSE": "license", "QUALIFIED": "qualification"}


class DatabaseMissing(Exception):
    pass


def connect(db_path=None):
    path = Path(db_path or DEFAULT_DB_PATH)
    if not path.exists():
        raise DatabaseMissing(f"DB 파일이 없습니다: {path}")
    db = sqlite3.connect(f"{path.resolve().as_uri()}?mode=ro", uri=True, timeout=5)
    db.row_factory = sqlite3.Row
    return db


def _now():
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def _detail_status(db, notice_no):
    """SRM 상세 수집 상태: 완료 / 부분 / 실패 / 미수집 (수집기 is_done 과 같은 기준)."""
    snap = db.execute("SELECT fetch_status FROM bid_restriction_snapshot WHERE notice_no=?", (notice_no,)).fetchone()
    if snap is None:
        return "미수집"
    if snap["fetch_status"] == "SUCCESS":
        row = db.execute("SELECT notice_doc_found, criteria_doc_found, needs_recollect FROM bid_notice "
                         "WHERE notice_no=?", (notice_no,)).fetchone()
        if row["needs_recollect"]:
            return "정정 재수집 대기"
        return "완료" if None not in (row["notice_doc_found"], row["criteria_doc_found"]) else "부분"
    return "부분" if snap["fetch_status"] == "PARTIAL" else "실패"


def list_notices(db, include_closed=False, q="", detail=False):
    """detail=True: 공고마다 상세(get_notice 와 같은 모양)를 "detail" 칸에 붙인다 → 화면이 상세를 공고마다 따로 안 부름.
    마감 공고는 상세 수집이 끝난(완료) 것만 붙이고 나머지·오류 난 공고는 null (그 공고만 '확인 필요')"""
    where = SCOPE if include_closed else f"{SCOPE} AND {OPEN}"
    params = {"now": _now()}
    keyword = q.strip().lower()
    if keyword:
        where += " AND (instr(lower(title), :keyword) > 0 OR instr(lower(notice_no), :keyword) > 0)"
        params["keyword"] = keyword
    rows = db.execute(f"""SELECT {", ".join(LIST_COLUMNS)} FROM bid_notice WHERE {where}
                          ORDER BY attend_req_close_at IS NULL, attend_req_close_at, notice_no""",
                      params).fetchall()
    notices = [{**dict(r), "detail_status": _detail_status(db, r["notice_no"])} for r in rows]
    if detail:
        open_nos = None if not include_closed else {r["notice_no"] for r in db.execute(
            f"SELECT notice_no FROM bid_notice WHERE {SCOPE} AND {OPEN}", params)}
        for n in notices:
            n["detail"] = _safe_notice(db, n["notice_no"]) if (
                open_nos is None or n["notice_no"] in open_nos or n["detail_status"] == "완료") else None
    return {"notices": notices, "count": len(notices), "include_closed": include_closed,
            "last_run": last_run(db)}


def _safe_notice(db, notice_no):
    try:
        return get_notice(db, notice_no)
    except Exception:  # 공고 하나 때문에 목록 전체가 실패하지 않게
        traceback.print_exc()
        return None


def _conditions(db, notice_no, category):
    """→ {"status": "수집됨"|"제한 없음"|"확인 필요", "items": [...], "auto_eval": ...}"""
    cat = db.execute("SELECT fetch_status, item_count, error FROM bid_restriction_category "
                     "WHERE notice_no=? AND category=?", (notice_no, category)).fetchone()
    if cat is None or cat["fetch_status"] != "SUCCESS":
        reason = "아직 조회하지 않음" if cat is None else f"조회 실패: {cat['error'] or ''}".strip()
        return {"status": "확인 필요", "reason": reason, "items": []}
    items = [dict(r) for r in db.execute("SELECT code, name, area_code, sub_area_code, sub_area_name FROM bid_restriction_item "
                                         "WHERE notice_no=? AND category=? ORDER BY id", (notice_no, category))]
    if cat["item_count"] != len(items):  # 건수는 있는데 행이 없으면 저장이 어긋난 것
        return {"status": "확인 필요", "reason": "조회 건수와 저장 행이 다름", "items": []}
    return {"status": "수집됨" if items else "제한 없음", "items": items}


def get_notice(db, notice_no):
    columns = {r["name"] for r in db.execute("PRAGMA table_info(bid_notice)")}
    extra = [c for c in ("place_name", "progress_state", "estimated_price_basic_amount",
                         "approximate_amount", "a_amount", "overhead_cost_amount", "open_bid_at",
                         "notice_doc_found", "criteria_doc_found", "last_collected_at", "srm_revision") if c in columns]
    row = db.execute(f"SELECT {', '.join(LIST_COLUMNS + tuple(extra))} FROM bid_notice WHERE notice_no=? AND {SCOPE}",
                     (notice_no,)).fetchone()
    if row is None:
        return None
    notice = dict(row)
    # 정정 여부: SRM 정정 차수가 1이면 원공고, 2 이상이면 정정 공고. SRM 상세를 아직 못 받았으면 null
    revision = notice.pop("srm_revision", None)
    notice["revision"] = int(revision) if revision and str(revision).isdigit() else None
    notice["corrected"] = notice["revision"] > 1 if notice["revision"] is not None else None
    notice["detail_status"] = _detail_status(db, notice_no)
    notice["is_pq"] = is_pq(db, notice_no)
    snap = db.execute("SELECT license_auto_eval_method, qualified_auto_eval_method FROM bid_restriction_snapshot "
                      "WHERE notice_no=?", (notice_no,)).fetchone()
    for category, key in CONDITION_CATEGORIES.items():
        notice[key] = _conditions(db, notice_no, category)
        if snap is not None and notice[key]["status"] != "확인 필요":
            notice[key]["auto_eval"] = snap[f"{'license' if category == 'LICENSE' else 'qualified'}_auto_eval_method"]
    notice["region"] = _conditions(db, notice_no, "REGION")
    notice["license_main"] = _conditions(db, notice_no, "LICENSE_MAIN")
    notice["attachments"] = [dict(attachment) for attachment in db.execute("""
        SELECT id, doc_kind, filename, file_ext, source, download_status, size_bytes, fetched_at,
               error LIKE '문서보안(DRM)%' AS drm
        FROM bid_attachment WHERE notice_no=? ORDER BY doc_kind, filename
    """, (notice_no,))]
    notice["required_documents"] = _required_documents(db, notice_no)
    notice["participation"] = participation.for_notice(db, notice_no)  # 공고문 입찰참가자격 조항 원문
    return notice


def _required_documents(db, notice_no):
    with read_snapshot(db):  # 공개 여부 확인과 목록 조회를 같은 시점에
        return _documents(db, notice_no)


def _documents(db, notice_no):
    """제출서류 (required_document_item, 규칙은 analyze_documents 가 저장) → 상세 응답 required_documents.
    status: 분석 상태 (notice_analysis_cache: PENDING·DONE·FAILED·INVALIDATED, 아직 안 했으면 null).
    band: 추정가격 구간마다 목록이 다를 때 구간 이름 (예: 추정가격 50억 이상), note: 목록 참고 문구. 없으면 null.
    under_review: 규칙으로 목록을 못 만들어 관리자가 검토 중 (반영되면 false + 검토된 목록)"""
    cache = db.execute("SELECT analysis_status, analyzed_at, document_band, document_note FROM notice_analysis_cache "
                       "WHERE notice_no=?", (notice_no,)).fetchone()
    if is_pq(db, notice_no):
        return {"status": cache["analysis_status"] if cache else None,
                "analyzed_at": cache["analyzed_at"] if cache else None,
                "band": None, "note": PQ_MESSAGE, "items": [], "under_review": False, "pq": True}
    items = [dict(r) for r in db.execute("""
        SELECT stage, submit_to, position, name, requirement_type, alternative_group, condition_note, validity_note,
               source_attachment_id, source_location, source_quote, verification_status, updated_by
        FROM required_document_item WHERE notice_no=? ORDER BY stage, position""", (notice_no,))]
    under_review = admin_review.documents_under_review(db, notice_no, items,
                                                      cache["analysis_status"] if cache else None)
    return {"status": cache["analysis_status"] if cache else None,
            "analyzed_at": cache["analyzed_at"] if cache else None,
            "band": cache["document_band"] if cache and not under_review else None,
            "note": cache["document_note"] if cache and not under_review else None,
            "items": [] if under_review else items, "under_review": under_review,
            # 검토 이유: corrected = 공고가 정정되어 다시 확인 중 (화면 안내 문구용), 그 밖에는 null
            "review_reason": admin_review.review_reason(db, "documents", notice_no) if under_review else None}


FILES_ROOT = Path(__file__).resolve().parents[1]  # 수집기가 local_path 를 이 폴더 기준 상대경로로 저장


def attachment_file(db, attachment_id, root=FILES_ROOT):
    """GET /api/attachments/<id>: 수집기가 받아 둔 원본 → (파일명, 바이트). 없는 id·다운로드 실패·파일 없음 → None"""
    row = db.execute("SELECT filename, local_path FROM bid_attachment WHERE id=? AND download_status='SUCCESS'",
                     (attachment_id,)).fetchone()
    if row is None or not row["local_path"]:
        return None
    base = (root / "downloads").resolve()
    path = (root / row["local_path"].replace("\\", "/")).resolve()  # Windows 에서 수집한 경로도 서버(리눅스)에서 열리게
    if base not in path.parents or not path.is_file():
        return None
    return row["filename"], path.read_bytes()


def _rule_node(row):
    params = row["parameters"]
    return {
        "id": row["id"], "key": str(row["position"]),  # key: 점수 계산 입력 키 (재추출해도 문서가 같으면 그대로)
        "category": row["category"], "name": row["item_name"], "rule_type": row["rule_type"],
        "max_score": row["max_score"], "formula": row["formula"], "formula_source": row["formula_source"],
        "parameters": json.loads(params) if params else None, "input_key": row["input_key"],
        "rounding": {"digits": row["rounding_digits"], "mode": row["rounding_mode"]}
        if row["rounding_digits"] is not None else None,
        "verification_status": row["verification_status"], "updated_by": row["updated_by"],
        "source_file": row["filename"],  # 출처 기준서 파일 (근거 문장은 내보내지 않음)
        "children": [],
    }


def get_evaluation(db, notice_no):
    """_evaluation 을 한 시점의 데이터로 (공개 여부 확인과 산식 조회 사이에 원문이 바뀌지 않게)"""
    with read_snapshot(db):
        return _evaluation(db, notice_no)


def _evaluation(db, notice_no):
    """적격심사 배점·산식 (evaluation_rule) → 계층 구조. 공고가 범위 밖이면 None.
    배점이 없으면 이유(기준서 없음 / 파서가 못 읽어 AI 분석 대기)를 준다."""
    notice = db.execute(f"SELECT notice_no, criteria_doc_found FROM bid_notice WHERE notice_no=? AND {SCOPE}",
                        (notice_no,)).fetchone()
    if notice is None:
        return None
    if is_pq(db, notice_no):
        return {"notice_no": notice_no, "status": "확인 필요", "reason": PQ_MESSAGE, "summary": None, "rules": [],
                "pq": True}
    if admin_review.awaiting_publication(db, "rules", notice_no):
        return {"notice_no": notice_no, "status": "확인 필요", "reason": "관리자 검토 중",
                "summary": None, "rules": [], "under_review": True,
                "review_reason": admin_review.review_reason(db, "rules", notice_no)}
    rows = db.execute("""SELECT e.*, a.filename FROM evaluation_rule e LEFT JOIN bid_attachment a ON a.id = e.attachment_id
                         WHERE e.notice_no=? ORDER BY e.position""", (notice_no,)).fetchall()
    if not rows:
        has_doc = db.execute("SELECT 1 FROM bid_attachment WHERE notice_no=? AND doc_kind='CRITERIA' "
                             "AND download_status='SUCCESS'", (notice_no,)).fetchone()
        drm = db.execute("SELECT 1 FROM bid_attachment WHERE notice_no=? AND doc_kind='CRITERIA' "
                         "AND error LIKE '문서보안(DRM)%'", (notice_no,)).fetchone()
        reason = ("기준서를 자동으로 읽지 못함 — AI 분석 대기" if has_doc else
                  "기준서에 문서보안(DRM)이 걸려 자동으로 못 읽음 — SRM에서 직접 받아 업로드해 주세요" if drm else
                  "적격심사기준을 아직 받지 못함" if notice["criteria_doc_found"] is None else "적격심사기준 없음")
        return {"notice_no": notice_no, "status": "확인 필요", "reason": reason, "summary": None, "rules": []}
    return build_evaluation(notice_no, rows)


def build_evaluation(notice_no, rows, source="수집 기준서"):
    """evaluation_rule 행(또는 같은 모양의 dict) 목록 → 배점·산식 계층 구조"""
    nodes = {r["id"]: _rule_node(r) for r in rows}
    tree = []
    for r in rows:
        parent = nodes.get(r["parent_id"]) if r["parent_id"] else None
        (parent["children"] if parent else tree).append(nodes[r["id"]])
    top = {n["category"]: n for n in tree}
    review = sum(1 for r in rows if r["verification_status"] == "REVIEW")
    summary = {
        "pass_score": top["PASS_SCORE"]["parameters"]["pass_score"] if "PASS_SCORE" in top else None,
        "price_max": top["PRICE"]["max_score"] if "PRICE" in top else None,
        "performance_max": sum(n["max_score"] or 0 for n in tree if n["rule_type"] == "GROUP") or None,
        "review_count": review,
        "source_file": rows[0]["filename"],
        "source": source,  # 수집 기준서 / 업체 업로드
        "extracted_at": max(r["updated_at"] for r in rows),
    }
    return {"notice_no": notice_no, "status": "확인 필요" if review else "추출됨",
            "reason": f"원문 확인이 필요한 항목 {review}개" if review else None, "summary": summary, "rules": tree,
            "rules_version": rules_version(tree)}


_VERSION_FIELDS = ("key", "category", "name", "rule_type", "max_score", "formula", "parameters", "input_key",
                   "rounding")


def rules_version(rules):
    """산식 지문. 점수 입력은 항목 순번·선택지 순서로 저장되므로, 이 값이 다르면 그 입력을 이 산식에 쓰면 안 된다.
    점수 화면은 배점 응답의 이 값을 저장할 때 그대로 돌려보낸다 (companies_api.save_evaluation)"""
    def strip(node):
        return {**{f: node.get(f) for f in _VERSION_FIELDS}, "children": [strip(c) for c in node.get("children") or []]}
    raw = json.dumps([strip(n) for n in rules], ensure_ascii=False, sort_keys=True)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]


def last_run(db):
    columns = {r["name"] for r in db.execute("PRAGMA table_info(collect_run)")}
    wanted = [c for c in ("id", "started_at", "finished_at", "target_count", "processed_count", "stopped_reason",
                          "new_notice_count", "completed_count", "deferred_count", "failed_count", "mode",
                          "updated_count", "corrected_count") if c in columns]
    row = db.execute(f"SELECT {', '.join(wanted)} FROM collect_run WHERE stopped_reason IS NOT 'dry-run' "
                     "ORDER BY id DESC LIMIT 1").fetchone()
    return dict(row) if row else None
