"""제출서류 분석 일괄 실행 — 이미 수집한 공고에 AI 파트의 process_notice_extraction 을 돌린다.

수집 때(--with-llm) 새 공고만 분석하므로, 그 전에 들어온 공고를 채울 때 쓴다. 공고문·기준서 원문은 DB 에 있는 것을 읽는다
(Open API·SRM 요청 없음). 기본은 규칙(PARSER)만: LLM 단계는 부르지 않고 건너뛴다 (키가 있어도 유료 호출 없음).

    python -m backend.collector.analyze_documents                 # 진행 중 공고 중 분석 안 끝난 것, 규칙만
    python -m backend.collector.analyze_documents --notice E012608259
    python -m backend.collector.analyze_documents --llm           # LLM 보완까지 1건만 (유료, .env OPENAI_API_KEY 필요)
    python -m backend.collector.analyze_documents --llm --llm-limit 3   # LLM 보완 최대 3건

--llm 이어도 산식 LLM 은 부르지 않고(skip_evaluation), 제출서류 LLM 은 --llm-limit 번까지만 시도한다
(실패해도 한 번으로 센다. 나머지는 규칙만, PENDING).
"""
import argparse
import collections
import sqlite3
from datetime import datetime

from ai.notice_extraction import process_notice_extraction
from backend.collector.collect import LlmBudget
from backend.db.init_db import DEFAULT_DB_PATH, init_db


def rule_only(payload, key):
    """LLM 대신 넣는 호출기: 부르면 실패시켜 규칙 결과만 저장되게 한다"""
    raise RuntimeError("LLM 단계 건너뜀 (규칙만 실행)")


def targets(db, notices=None):
    if notices:
        return notices
    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    return [r[0] for r in db.execute("""
        SELECT n.notice_no FROM bid_notice n LEFT JOIN notice_analysis_cache c ON c.notice_no = n.notice_no
        WHERE n.attend_req_close_at >= ? AND (c.analysis_status IS NULL OR c.analysis_status != 'DONE')
        ORDER BY n.attend_req_close_at, n.notice_no""", (now,))]


def main():
    ap = argparse.ArgumentParser(description="제출서류 분석 일괄 실행")
    ap.add_argument("--db", default=str(DEFAULT_DB_PATH))
    ap.add_argument("--notice", nargs="*", help="이 공고들만 (없으면 진행 중 공고 중 분석 안 끝난 것)")
    ap.add_argument("--llm", action="store_true", help="제출서류 LLM 보완까지 (유료). 없으면 규칙만")
    ap.add_argument("--llm-limit", type=int, default=1, help="--llm 일 때 LLM 보완 최대 건수 (기본 1)")
    ap.add_argument("--limit", type=int, default=0, help="최대 처리 건수 (0 이면 전부)")
    args = ap.parse_args()
    db = init_db(args.db)
    db.row_factory = sqlite3.Row
    nos = targets(db, args.notice)
    if args.limit:
        nos = nos[:args.limit]
    kwargs = ({"reserve_document_llm": LlmBudget(args.llm_limit).reserve, "skip_evaluation": True} if args.llm
              else {"caller": rule_only})
    stat = collections.Counter()
    for no in nos:
        result = process_notice_extraction(db, no, **kwargs)
        docs = result["documents"]
        status = docs["status"]
        if status == "failed" and not args.llm and "건너뜀" in docs.get("error", ""):
            status = "rule_saved"  # 규칙 결과는 저장됨, LLM 보완만 안 함
        stat[status] += 1
        print(f"  {no} {status} {docs.get('rule_saved', '')} {docs.get('error', '')[:60]}".rstrip())
    items = db.execute("SELECT count(*), count(DISTINCT notice_no) FROM required_document_item").fetchone()
    print(f"처리 {len(nos)}건 {dict(stat)} → 제출서류 {items[0]}개 (공고 {items[1]}건)")
    db.close()


if __name__ == "__main__":
    main()
