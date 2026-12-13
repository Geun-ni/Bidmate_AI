"""AI 초안 함수 호출 → 관리자 검토 임시 저장(DRAFT, 출처 LLM). 실행마다 이력(llm_draft_run)을 남긴다 (#140).

수집 실행이 끝날 때마다 돈다 (서버 수집 반복 /root/collect_loop.sh, deploy/bidmate-daily.service).
- 대상: 관리자 검토에서 아직 손대지 않은(TODO) 공고, 마감 안 지난 것만, 마감 빠른 순.
  · 규칙으로 하나도 못 만든 공고 (예전부터 대상)
  · 제출서류는 규칙 행이 있어도 전체 초안 적용(llm_draft_policy) 이후 처음 본 공고면 자동.
    그 전 서류 공고는 --all (호출량 확인 후) 또는 --notice 로 직접.
  · 배점은 완전 추출된 파서 결과를 바로 공개하고, 나머지만 시각 제한 없이 초안 대상으로 삼는다.
  · 제출서류는 등록 유형(15개) 목록이 나가는 공고를 뺀다 (정해 둔 목록이 정답). 유형이어도 그 추정가격 구간에
    목록이 없거나 추정가격이 없어 목록을 못 고른 공고는 대상
- 본문이 안 읽힌 공고는 AI 를 안 부르고 실행 기록 없이 넘긴다 (AI 실패가 아니라 원문이 없는 것, #181).
  첨부가 아직 미확인(당일 공고·SRM 중단·받기 첫 실패)이면 다음 수집 뒤 같은 날에도 다시 본다.
  관리자가 파일을 올리면(admin_upload) 그 공고만 바로 돈다.
- 실패한 공고는 다음 날 다시 (같은 날 반복 호출 안 함).
- 최초 AI 응답(original_result)과 검증 통과 목록을 이력에 그대로 남긴다. 관리자가 고쳐도 이력은 안 바뀐다.
- 실제 표(required_document_item·evaluation_rule)에는 안 넣는다. 관리자가 반영해야 사용자에게 보인다.
  그때까지 미승인 규칙 결과도 숨긴다. 완전 추출 산식·이미 승인한 공개본·등록 유형 서류 목록은 유지한다.

    python -m backend.llm_drafts                      # 자동 대상
    python -m backend.llm_drafts --notice E012608553  # 이 공고만 (오늘 실패했어도)
    python -m backend.llm_drafts --all                # 마감 안 지난 공고 전체 (호출량 많음)
"""
import argparse
import json
import sqlite3
import sys
from datetime import datetime

from backend import admin_review, document_sets, evaluation_source, notifications
from backend.db.init_db import DEFAULT_DB_PATH, init_db
from backend.db.tx import write_lock

SYSTEM = {"is_admin": True, "user_id": None}
NEEDS = {"documents": {"NOTICE", "CRITERIA"}, "rules": {"CRITERIA"}}  # 본문이 읽혀 있어야 하는 첨부 종류
SAVED = ("ready", "needs_review")  # 이 결과만 관리자 초안으로 저장


def _drafters():
    from functools import partial
    from ai import llm_documents, llm_evaluation  # AI 쪽 의존성은 실제로 돌릴 때만 불러온다
    return {"documents": (partial(llm_documents.draft_documents, full_draft=True), "items"),
            "rules": (partial(llm_evaluation.draft_evaluation, full_draft=True), "rows")}


def readable(db, kind, notice_no):
    kinds = {r[0] for r in db.execute("""
        SELECT a.doc_kind FROM bid_attachment a JOIN bid_document_content c ON c.attachment_id = a.id
        WHERE a.notice_no = ? AND c.read_status = 'SUCCESS' AND trim(coalesce(c.text, '')) <> ''""", (notice_no,))}
    return NEEDS[kind] <= kinds


FOUND = {"NOTICE": "notice_doc_found", "CRITERIA": "criteria_doc_found"}  # 첨부 확보 여부 칸 (NULL=미확인)


def pending(db, kind, notice_no):
    """원문이 부족한데 필요한 첨부가 아직 미확인(NULL)인가. 당일 공고·SRM 중단 공고는 다음 수집에서 받을 수 있어 실패가 아니다"""
    row = db.execute(f"SELECT {', '.join(FOUND[k] for k in sorted(NEEDS[kind]))} FROM bid_notice WHERE notice_no=?",
                     (notice_no,)).fetchone()
    return bool(row) and None in tuple(row)


def keeps_list(db, kind, notice_no):
    if kind != "documents":
        return False
    return document_sets.for_notice(db, notice_no)["mode"] == "LIST"  # 등록 유형 목록이 나감 → AI 초안 안 만듦


def _failed_today(db, kind, notice_no, today):
    r = db.execute("SELECT state, finished_at, source_sha FROM llm_draft_run WHERE notice_no=? AND kind=? "
                   "ORDER BY id DESC LIMIT 1", (notice_no, kind)).fetchone()
    if not r or r[0] != "FAILED" or not r[1]:
        return False
    if r[2] != admin_review.source_fingerprint(db, notice_no):  # 옛 원문의 실패는 새 원문으로 같은 날 다시 만든다
        return False
    return datetime.fromisoformat(r[1]).astimezone(admin_review.KST).strftime("%Y-%m-%d") == today


def targets(db, kind, now, all_notices=False, notices=None, only=None):
    """→ [{notice_no, attend_req_close_at}] 마감 빠른 순. notices 를 주면 그 공고만 (오늘 실패했어도).
    only 는 일괄 실행과 같은 대상 기준에서 그 공고만 거른다 (수집기가 공고 1건을 받은 뒤)"""
    legacy = {r[0] for r in db.execute(admin_review.TARGETS[kind], {"now": now})}  # 규칙으로 하나도 못 만든 공고
    since = db.execute("SELECT full_draft_since FROM llm_draft_policy WHERE id=1").fetchone()
    since = since[0] if since else "9999"
    # 정정으로 다시 검토해야 하는 공고 (collect.reopen_review): 검토 기록이 있어도 처음 본 시각과 상관없이 대상
    reopened = {r[0] for r in db.execute("SELECT notice_no FROM admin_review WHERE kind=? AND reopened_at IS NOT NULL",
                                         (kind,))}
    rows = db.execute(f"""
        SELECT n.notice_no, n.attend_req_close_at, n.first_seen_at FROM bid_notice n
        WHERE coalesce(n.attend_req_close_at, '') > :now AND {admin_review._NOT_PQ}
          AND NOT EXISTS (SELECT 1 FROM admin_review r WHERE r.notice_no = n.notice_no AND r.kind = :kind
                           AND r.reopened_at IS NULL)
        ORDER BY n.attend_req_close_at, n.notice_no""", {"now": now, "kind": kind}).fetchall()
    out = []
    for no, close, first_seen in rows:
        if only is not None and no not in only:
            continue
        if notices is not None:
            if no not in notices:
                continue
        elif kind != "rules" and not (no in legacy or no in reopened or all_notices or (first_seen or "") >= since):
            continue
        elif _failed_today(db, kind, no, now[:10]):
            continue
        if keeps_list(db, kind, no):
            continue
        if kind == "rules" and (evaluation_source.review_reason(db, no) or admin_review.rules_complete(db, no)):
            continue
        out.append({"notice_no": no, "attend_req_close_at": close})
    return out


def _stale(db, kind, notice_no, run_id):
    """저장 직전 확인 → (ai_status, 이유) 또는 None.
    AI 호출은 오래 걸려 그사이 원문이 바뀌거나(정정공고) 관리자가 초안을 저장했을 수 있다.
    저장하면 옛 원문 초안이 올라가거나 관리자 편집본을 덮어쓴다"""
    if kind == "rules" and evaluation_source.review_reason(db, notice_no):
        return "source_changed", "배점을 다시 추출할 기준서 확인이 필요합니다."
    run = db.execute("SELECT source_sha FROM llm_draft_run WHERE id=?", (run_id,)).fetchone()
    if run and run[0] != admin_review.source_fingerprint(db, notice_no):
        return "source_changed", "AI 초안을 만드는 동안 첨부 원문이 바뀜 (정정공고). 다음 실행에서 새 원문으로 다시 만든다"
    review = db.execute("SELECT reopened_at FROM admin_review WHERE notice_no=? AND kind=?", (notice_no, kind)).fetchone()
    if review and not review[0]:
        return "admin_saved", "AI 초안을 만드는 동안 관리자가 먼저 저장함"
    return None


def _js(v):
    return None if v is None else json.dumps(v, ensure_ascii=False)


def _new_run(db, kind, notice_no, state, **cols):
    now = admin_review._now()
    cols = {"notice_no": notice_no, "kind": kind, "state": state, "queued_at": now, "state_updated_at": now,
            "source_sha": admin_review.source_fingerprint(db, notice_no), **cols}  # 정정공고 확인용 원문 버전
    with db:
        return db.execute(f"INSERT INTO llm_draft_run ({', '.join(cols)}) VALUES ({', '.join('?' * len(cols))})",
                          tuple(cols.values())).lastrowid


def _update_run(db, run_id, state, **cols):
    now = admin_review._now()
    cols = {"state": state, "state_updated_at": now, **cols}
    if state in ("DONE", "FAILED"):
        cols["finished_at"] = now
    with db:
        db.execute(f"UPDATE llm_draft_run SET {', '.join(f'{k}=?' for k in cols)} WHERE id=?",
                   (*cols.values(), run_id))


def _result_columns(result, key):
    """AI 함수 결과 → 이력 칸 (#142 full_draft 반환값. 예전 함수는 목록·issues 만 있음)"""
    return {"original_result": _js(result.get("original_result")), "items": _js(result.get(key)),
            "issues": _js(result.get("issues")), "validation_errors": _js(result.get("validation_errors")),
            "model": result.get("model"), "response_id": result.get("response_id"),
            "prompt_version": result.get("prompt_version"), "document_version": result.get("document_version"),
            "attachment_ids": _js(result.get("attachment_ids")), "presumed_price": result.get("presumed_price_krw")}


def run(db, drafters=None, now=None, log=print, all_notices=False, notices=None, only=None):
    """→ {kind: {"saved": [...], "skipped": [...], "failed": [(공고번호, 이유)], "waiting": n, "pending": [...]}}"""
    drafters = drafters or _drafters()
    now = now or datetime.now(admin_review.KST).strftime("%Y-%m-%d %H:%M:%S")  # 검토 목록과 같은 기준 시각
    out = {}
    for kind, (draft, key) in drafters.items():
        res = out[kind] = {"saved": [], "skipped": [], "failed": [], "waiting": 0, "pending": []}
        queued = []
        for r in targets(db, kind, now, all_notices, notices, only):
            no = r["notice_no"]
            if not readable(db, kind, no):
                if pending(db, kind, no):  # 첨부 미확인: 기록 없이 넘기고 원문을 받은 뒤(같은 날이어도) 대상이 된다
                    res["pending"].append(no)
                    continue
                # 원문이 없으면 AI 실패가 아니다: 실행 기록 없이 넘긴다. 관리자 검토 목록은 원문 상태(source)로 보여 준다 (#181)
                res["skipped"].append(no)
                continue
            queued.append((no, _new_run(db, kind, no, "QUEUED")))  # 초안 대기
        for no, run_id in queued:
            _update_run(db, run_id, "RUNNING", started_at=admin_review._now())  # 생성 중
            try:
                result = draft(db, no)
            except Exception as exc:  # API·검증 실패: 이 공고만 다음 날 다시
                why = f"{type(exc).__name__}: {exc}"
                _update_run(db, run_id, "FAILED", ai_status="error", reason=why)
                res["failed"].append((no, why))
                continue
            if result is None:
                res["waiting"] += 1  # 오늘 한도 → 다음 날
                _update_run(db, run_id, "FAILED", ai_status="waiting", reason="오늘 호출 한도")
                continue
            status = result.get("status", "ready")
            cols = {**_result_columns(result, key), "ai_status": status, "reason": result.get("reason")}
            items = result.get(key) or []
            if status not in SAVED or not items:  # 빈 결과·실패는 완료가 아니다
                why = result.get("reason") or ("빈 결과" if status in SAVED else status)
                _update_run(db, run_id, "FAILED", **{**cols, "ai_status": status if status not in SAVED else "empty",
                                                     "reason": why})
                res["failed"].append((no, f"{status}: {why}"))
                continue
            try:  # 확인과 저장을 한 쓰기 트랜잭션으로 (AI 호출은 이미 끝난 뒤)
                with write_lock(db):
                    stale = _stale(db, kind, no, run_id)
                    if not stale:
                        admin_review.store_draft(db, SYSTEM, kind, no, items, "LLM", run_id)
            except admin_review.ReviewError as exc:  # 관리자 저장 검사에서 거절
                _update_run(db, run_id, "FAILED", **{**cols, "ai_status": "save_failed", "reason": str(exc)})
                res["failed"].append((no, f"save_failed: {exc}"))
                continue
            if stale:  # AI 를 부르는 동안 정정공고가 들어왔거나 관리자가 먼저 저장함 → 초안을 넣지 않는다
                _update_run(db, run_id, "FAILED", **{**cols, "ai_status": stale[0], "reason": stale[1]})
                res["failed"].append((no, f"{stale[0]}: {stale[1]}"))
                continue
            _update_run(db, run_id, "DONE", **cols)  # 생성 완료 = 관리자 초안 준비됨
            res["saved"].append(no)
        log(f"{kind}: 임시 저장 {len(res['saved'])}건 {res['saved']}, 다음에 {res['waiting']}건, "
            f"본문 없음 {len(res['skipped'])}건, 첨부 미확인 {len(res['pending'])}건, 실패 {len(res['failed'])}건")
        for no, why in res["failed"]:
            log(f"  {no}: {why}")
    return out


def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--db", default=str(DEFAULT_DB_PATH))
    ap.add_argument("--all", action="store_true", help="마감 안 지난 공고 전체 (전체 초안 적용 전 공고 포함)")
    ap.add_argument("--notice", nargs="+", help="이 공고만")
    ap.add_argument("--only", nargs="+", help="일괄 실행 대상 중 이 공고만 (수집기가 공고별로 부른다)")
    args = ap.parse_args()
    db = init_db(args.db)
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA foreign_keys = ON")
    try:
        out = run(db, log=lambda s: print(s, flush=True), all_notices=args.all,
                  notices=set(args.notice) if args.notice else None,
                  only=set(args.only) if args.only else None)
        notifications.drafts_done(db, out)  # 관리자: 저장된 초안·실패
    finally:
        db.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
