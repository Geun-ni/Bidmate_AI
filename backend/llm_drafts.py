"""규칙으로 못 만든 제출서류·배점 → AI 초안 함수 호출 → 관리자 검토 임시 저장(DRAFT, 출처 LLM).

수집 실행이 끝날 때마다 돈다 (서버 수집 반복 /root/collect_loop.sh, deploy/bidmate-daily.service).
- 대상: 관리자 검토에서 아직 손대지 않은(TODO) 공고, 마감 안 지난 것만, 마감 빠른 순.
- 본문이 안 읽힌 공고는 건너뛴다 (LLM 을 불러도 실패만 하고 그날 한도를 써 버림).
- 대상마다 AI 를 한 번씩 부른다 (#121 로 실행당 1건 제한 없앰). 실패하면 다음 실행에서 다시 대상.
- 실제 표(required_document_item·evaluation_rule)에는 안 넣는다. 관리자가 반영해야 사용자에게 보인다.

    python -m backend.llm_drafts
"""
import argparse
import sqlite3
import sys
from datetime import datetime

from backend import admin_review, notifications
from backend.db.init_db import DEFAULT_DB_PATH, init_db

SYSTEM = {"is_admin": True, "user_id": None}
NEEDS = {"documents": {"NOTICE", "CRITERIA"}, "rules": {"CRITERIA"}}  # 본문이 읽혀 있어야 하는 첨부 종류


def _drafters():
    from ai import llm_documents, llm_evaluation  # AI 쪽 의존성은 실제로 돌릴 때만 불러온다
    return {"documents": (llm_documents.draft_documents, "items"),
            "rules": (llm_evaluation.draft_evaluation, "rows")}


def readable(db, kind, notice_no):
    kinds = {r[0] for r in db.execute("""
        SELECT a.doc_kind FROM bid_attachment a JOIN bid_document_content c ON c.attachment_id = a.id
        WHERE a.notice_no = ? AND c.read_status = 'SUCCESS' AND trim(coalesce(c.text, '')) <> ''""", (notice_no,))}
    return NEEDS[kind] <= kinds


def targets(db, kind, now):
    rows = [r for r in admin_review.list_reviews(db, SYSTEM, kind, now)["reviews"]
            if r["status"] == "TODO" and (r["attend_req_close_at"] or "") > now]
    return sorted(rows, key=lambda r: r["attend_req_close_at"])


def run(db, drafters=None, now=None, log=print):
    """→ {kind: {"saved": [...], "skipped": [...], "failed": [(공고번호, 이유)], "waiting": n}}"""
    drafters = drafters or _drafters()
    now = now or datetime.now(admin_review.KST).strftime("%Y-%m-%d %H:%M:%S")  # 검토 목록과 같은 기준 시각
    out = {}
    for kind, (draft, key) in drafters.items():
        res = out[kind] = {"saved": [], "skipped": [], "failed": [], "waiting": 0}
        for r in targets(db, kind, now):
            no = r["notice_no"]
            if not readable(db, kind, no):
                res["skipped"].append(no)
                continue
            try:
                result = draft(db, no)
                if result is None:
                    res["waiting"] += 1  # 오늘 한도 → 다음 날
                    continue
                admin_review.save_draft(db, SYSTEM, kind, no, {"items": result[key]}, source="LLM")
                res["saved"].append(no)
            except Exception as exc:  # API·검증 실패: 이 공고만 다음 날 다시
                res["failed"].append((no, f"{type(exc).__name__}: {exc}"))
        log(f"{kind}: 임시 저장 {len(res['saved'])}건 {res['saved']}, 다음에 {res['waiting']}건, "
            f"본문 없음 {len(res['skipped'])}건, 실패 {len(res['failed'])}건")
        for no, why in res["failed"]:
            log(f"  {no}: {why}")
    return out


def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--db", default=str(DEFAULT_DB_PATH))
    args = ap.parse_args()
    db = init_db(args.db)
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA foreign_keys = ON")
    try:
        out = run(db, log=lambda s: print(s, flush=True))
        notifications.drafts_done(db, out)  # 관리자: 저장된 초안·실패
    finally:
        db.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
