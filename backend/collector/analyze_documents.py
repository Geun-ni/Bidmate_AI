"""제출서류 규칙 추출 일괄 실행 — 이미 수집한 공고의 적격심사기준 원문에서 제출서류를 뽑아 required_document_item 에 저장한다.

규칙(backend/document_rules.py)만 쓴다. LLM 호출 없음. 원문은 DB 에 있는 것을 읽는다 (Open API·SRM 요청 없음).

    python -m backend.collector.analyze_documents                 # 진행 중 공고 중 분석 안 끝난 것
    python -m backend.collector.analyze_documents --notice E012608259

해석이 필요한 후보(조건·대체·여러 서류가 한 줄에 묶인 것)는 저장하지 않는다. 사람이 고친 행(updated_by 가 PARSER·LLM 이 아님)은
덮어쓰지 않는다. 같은 원문 버전으로 이미 끝난 공고(DONE)는 건너뛴다.
"""
import argparse
import collections
import hashlib
import json
import re
import sqlite3
from datetime import datetime, timezone

from backend import document_rules
from backend.db.init_db import DEFAULT_DB_PATH, init_db

MULTIPLE = re.compile(r"또는|및|[;,·]|등(?:\s|$)")  # 이름에 서류가 둘 이상
CONDITION = re.compile(r"제외|생략|면제|갈음|경우|해당|필요\s*시|예시|별도")
SINGLE_DOC = re.compile(r"자기평가\s*및\s*심사표")  # 한 서류 이름 안의 "및"
FIELDS = ("notice_no", "stage", "submit_to", "position", "name", "requirement_type", "alternative_group",
          "condition_note", "validity_note", "source_attachment_id", "source_location", "verification_status",
          "source_quote", "source_sha256", "updated_by")


def load_sources(db, notice):
    return [dict(row) for row in db.execute("""
        SELECT a.id AS attachment_id, a.filename, a.doc_kind, a.sha256, c.read_status, c.text AS content
        FROM bid_attachment a LEFT JOIN bid_document_content c ON c.attachment_id = a.id
        WHERE a.notice_no = ? ORDER BY a.id""", (notice,))]


def document_version(sources):
    return hashlib.sha256(json.dumps(sources, ensure_ascii=False, sort_keys=True).encode("utf-8")).hexdigest()


def normalize_name(name):
    return re.sub(r"[\s·ㆍ]", "", name).casefold()


def certain_items(sources):
    """해석 없이 쓸 수 있는 규칙 후보만"""
    candidates = document_rules.extract_items(s for s in sources if s["doc_kind"] == "CRITERIA")
    return [item for item in candidates
            if not (item["condition_note"]
                    or CONDITION.search(document_rules.SUBMIT_REQUIREMENT.sub("", item["source_quote"]))
                    or MULTIPLE.search(SINGLE_DOC.sub("", item["name"]))
                    or not (document_rules.LIST_ITEM.match(item["source_quote"])
                            or item["source_quote"] == item["name"]))]


def upsert_items(db, notice, sources, items):
    """같은 서류는 행 id·위치를 유지하고, 사람이 고친 행은 그대로 둔다 → 저장·변경한 행 수"""
    sha = {s["attachment_id"]: s["sha256"] for s in sources}
    saved = 0
    for item in items:
        values = {**item, "notice_no": notice, "source_sha256": sha[item["source_attachment_id"]],
                  "updated_by": "PARSER"}
        rows = db.execute("SELECT * FROM required_document_item WHERE notice_no=? AND stage=? ORDER BY position",
                          (notice, item["stage"])).fetchall()
        same = [r for r in rows if normalize_name(r["name"]) == normalize_name(item["name"])
                and ((r["condition_note"], r["validity_note"], r["alternative_group"]) ==
                     (item["condition_note"], item["validity_note"], item["alternative_group"])
                     or (r["source_attachment_id"] == item["source_attachment_id"]
                         and r["source_quote"] == item["source_quote"]))]
        if len(same) > 1:
            raise ValueError("같은 결과에 맞는 기존 서류 행이 여러 개")
        if same:
            if same[0]["updated_by"] not in ("PARSER", "LLM"):
                continue
            values["position"] = same[0]["position"]
            if all(same[0][f] == values[f] for f in FIELDS):
                continue
        else:
            values["position"] = max((r["position"] for r in rows), default=0) + 1
        updates = ",".join(f"{f}=excluded.{f}" for f in FIELDS if f not in ("notice_no", "stage", "position"))
        db.execute(f"""INSERT INTO required_document_item ({",".join(FIELDS)}) VALUES ({",".join("?" * len(FIELDS))})
            ON CONFLICT(notice_no, stage, position) DO UPDATE SET {updates}""", [values[f] for f in FIELDS])
        saved += 1
    return saved


def analyze_notice(db, notice):
    """공고 1건 규칙 추출·저장 → {"status": "done"|"already_processed", "saved": n}"""
    sources = load_sources(db, notice)
    version = document_version(sources)
    if db.execute("SELECT 1 FROM notice_analysis_cache WHERE notice_no=? AND document_version=? "
                  "AND analysis_status='DONE'", (notice, version)).fetchone():
        return {"status": "already_processed"}
    readable = [s for s in sources if s["read_status"] == "SUCCESS" and (s["content"] or "").strip()]
    with db:
        saved = upsert_items(db, notice, readable, certain_items(readable))
        db.execute("""INSERT INTO notice_analysis_cache (notice_no, document_version, analysis_status, analyzed_at)
            VALUES (?, ?, 'DONE', ?) ON CONFLICT(notice_no) DO UPDATE SET document_version=excluded.document_version,
            analysis_status='DONE', analyzed_at=excluded.analyzed_at, invalidated_at=NULL""",
                   (notice, version, datetime.now(timezone.utc).isoformat()))
    return {"status": "done", "saved": saved}


def targets(db, notices=None):
    if notices:
        return notices
    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    return [r[0] for r in db.execute("""
        SELECT n.notice_no FROM bid_notice n LEFT JOIN notice_analysis_cache c ON c.notice_no = n.notice_no
        WHERE n.attend_req_close_at >= ? AND (c.analysis_status IS NULL OR c.analysis_status != 'DONE')
        ORDER BY n.attend_req_close_at, n.notice_no""", (now,))]


def main():
    ap = argparse.ArgumentParser(description="제출서류 규칙 추출 일괄 실행")
    ap.add_argument("--db", default=str(DEFAULT_DB_PATH))
    ap.add_argument("--notice", nargs="*", help="이 공고들만 (없으면 진행 중 공고 중 분석 안 끝난 것)")
    ap.add_argument("--limit", type=int, default=0, help="최대 처리 건수 (0 이면 전부)")
    args = ap.parse_args()
    db = init_db(args.db)
    db.row_factory = sqlite3.Row
    nos = targets(db, args.notice)
    if args.limit:
        nos = nos[:args.limit]
    stat = collections.Counter()
    for no in nos:
        try:
            result = analyze_notice(db, no)
        except (ValueError, sqlite3.Error) as error:
            result = {"status": "failed", "error": str(error)}
        stat[result["status"]] += 1
        print(f"  {no} {result['status']} {result.get('saved', '')} {result.get('error', '')[:60]}".rstrip())
    items = db.execute("SELECT count(*), count(DISTINCT notice_no) FROM required_document_item").fetchone()
    print(f"처리 {len(nos)}건 {dict(stat)} → 제출서류 {items[0]}개 (공고 {items[1]}건)")
    db.close()


if __name__ == "__main__":
    main()
