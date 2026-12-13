"""제출서류 규칙 저장 — 공사 종류별 목록·배점표 근거 규칙(backend/document_sets.py)으로 공고의 제출서류를 정해
required_document_item 에 저장한다. LLM 호출 없음. 원문은 DB 에 있는 것을 읽는다 (Open API·SRM 요청 없음).

    python -m backend.collector.analyze_documents                 # 진행 중 공고
    python -m backend.collector.analyze_documents --all           # 첨부가 있는 모든 공고
    python -m backend.collector.analyze_documents --notice E012608259

- LIST(기획 검수 목록)는 VERIFIED, EVALUATION(배점표 근거)은 원문 문장을 붙여 REVIEW, GUIDE 는 항목 없음. 모두 DONE.
  세부 서류(details)는 따로 한 줄씩 넣는다. 조건이 있으면 CONDITIONAL(해당 시).
- 규칙으로 넣은 줄(updated_by=PARSER)만 갈아 끼운다. LLM·사람이 넣은 줄이 있는 공고는 건드리지 않는다.
- 원문과 규칙 버전(document_sets.RULES_VERSION)이 같으면 다시 돌지 않는다.
"""
import argparse
import collections
import hashlib
import json
import sqlite3
from datetime import datetime, timezone

from backend import admin_review, document_sets
from backend.db.init_db import DEFAULT_DB_PATH, init_db
from backend.db.tx import write_lock

FIELDS = ("notice_no", "stage", "submit_to", "position", "name", "requirement_type", "alternative_group",
          "condition_note", "validity_note", "source_attachment_id", "source_location", "verification_status",
          "source_quote", "source_sha256", "updated_by")
STAGE = {document_sets.BASIC: "BASIC", document_sets.QUALIFY: "QUALIFICATION", "제출서류": "QUALIFICATION",
         document_sets.ELIGIBLE: "ELIGIBILITY", document_sets.SUPERVISOR: "SUPERVISOR"}


def load_sources(db, notice):
    return [dict(row) for row in db.execute("""
        SELECT a.id AS attachment_id, a.filename, a.doc_kind, a.sha256, c.read_status, c.text AS content
        FROM bid_attachment a LEFT JOIN bid_document_content c ON c.attachment_id = a.id
        WHERE a.notice_no = ? ORDER BY a.id""", (notice,))]


def document_version(sources):
    """원문과 규칙 버전 → 둘 중 하나가 바뀌면 다시 분석한다"""
    data = {"rules": document_sets.RULES_VERSION, "sources": sources}
    return hashlib.sha256(json.dumps(data, ensure_ascii=False, sort_keys=True).encode("utf-8")).hexdigest()


def to_rows(notice, result, sha):
    """document_sets.for_notice 결과 → required_document_item 행"""
    rows, positions = [], collections.Counter()
    status = "VERIFIED" if result["mode"] == "LIST" else "REVIEW"

    def add(stage, name, requirement, condition, evidence):
        positions[stage] += 1
        rows.append({"notice_no": notice, "stage": stage, "position": positions[stage],
                     "submit_to": "SUPERVISOR_DEPT" if stage == "SUPERVISOR" else "CONTRACT_DEPT",
                     "name": name, "requirement_type": requirement, "alternative_group": None,
                     "condition_note": condition, "validity_note": None,
                     "source_attachment_id": evidence["attachment_id"] if evidence else None,
                     "source_location": evidence["location"] if evidence else None,
                     "verification_status": status, "source_quote": evidence["quote"] if evidence else None,
                     "source_sha256": sha.get(evidence["attachment_id"]) if evidence else None,
                     "updated_by": "PARSER"})

    for item in result["items"]:
        stage = STAGE[item["group"]]
        requirement = "CONDITIONAL" if item["condition"] else "REQUIRED"
        add(stage, item["name"], requirement, item["condition"], item.get("evidence"))
        for detail in item.get("details", ()):
            add(stage, detail, requirement, f"{item['name']} 세부 서류", None)
    return rows


def analyze_notice(db, notice):
    """공고 1건 규칙 저장 → {"status": "done"|"already_processed"|"kept", "saved": n, "mode": ...}"""
    with write_lock(db):  # 승인 확인과 쓰기 사이에 관리자가 반영하지 못하게
        return _analyze(db, notice)


def _analyze(db, notice):
    sources = load_sources(db, notice)
    version = document_version(sources)
    if db.execute("SELECT 1 FROM notice_analysis_cache WHERE notice_no=? AND document_version=? "
                  "AND analysis_status='DONE'", (notice, version)).fetchone():
        return {"status": "already_processed"}
    if db.execute("SELECT 1 FROM required_document_item WHERE notice_no=? AND coalesce(updated_by, '') != 'PARSER'",
                  (notice,)).fetchone() or admin_review.has_current_approval(db, "documents", notice):
        return {"status": "kept"}  # LLM·사람이 넣은 목록, 승인한 빈 목록은 규칙으로 덮지 않는다
    result = document_sets.for_notice(db, notice)
    rows = to_rows(notice, result, {s["attachment_id"]: s["sha256"] for s in sources})
    db.execute("DELETE FROM required_document_item WHERE notice_no=?", (notice,))
    db.executemany(f"INSERT INTO required_document_item ({','.join(FIELDS)}) VALUES ({','.join('?' * len(FIELDS))})",
                   [[r[f] for f in FIELDS] for r in rows])
    db.execute("""INSERT INTO notice_analysis_cache (notice_no, document_version, analysis_status, analyzed_at,
        document_band, document_note) VALUES (?, ?, 'DONE', ?, ?, ?)
        ON CONFLICT(notice_no) DO UPDATE SET document_version=excluded.document_version, analysis_status='DONE',
        analyzed_at=excluded.analyzed_at, invalidated_at=NULL, document_band=excluded.document_band,
        document_note=excluded.document_note""",
               (notice, version, datetime.now(timezone.utc).isoformat(), result["band"], result["note"]))
    return {"status": "done", "saved": len(rows), "mode": result["mode"]}


def targets(db, notices=None, all_notices=False):
    if notices:
        return notices
    if all_notices:
        return [r[0] for r in db.execute("SELECT DISTINCT notice_no FROM bid_attachment ORDER BY notice_no")]
    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    return [r[0] for r in db.execute("SELECT notice_no FROM bid_notice WHERE attend_req_close_at >= ? "
                                     "ORDER BY attend_req_close_at, notice_no", (now,))]


def main():
    ap = argparse.ArgumentParser(description="제출서류 규칙 저장 일괄 실행")
    ap.add_argument("--db", default=str(DEFAULT_DB_PATH))
    ap.add_argument("--notice", nargs="*", help="이 공고들만 (없으면 진행 중 공고)")
    ap.add_argument("--all", action="store_true", help="첨부가 있는 모든 공고")
    ap.add_argument("--limit", type=int, default=0, help="최대 처리 건수 (0 이면 전부)")
    args = ap.parse_args()
    db = init_db(args.db)
    db.row_factory = sqlite3.Row
    nos = targets(db, args.notice, args.all)
    if args.limit:
        nos = nos[:args.limit]
    stat = collections.Counter()
    for no in nos:
        try:
            result = analyze_notice(db, no)
        except (ValueError, KeyError, sqlite3.Error) as error:
            result = {"status": "failed", "error": str(error)}
        stat[result.get("mode") or result["status"]] += 1
        print(f"  {no} {result['status']} {result.get('mode', '')} {result.get('saved', '')} "
              f"{result.get('error', '')[:60]}".rstrip())
    items = db.execute("SELECT count(*), count(DISTINCT notice_no) FROM required_document_item").fetchone()
    print(f"처리 {len(nos)}건 {dict(stat)} → 제출서류 {items[0]}개 (공고 {items[1]}건)")
    db.close()


if __name__ == "__main__":
    main()
