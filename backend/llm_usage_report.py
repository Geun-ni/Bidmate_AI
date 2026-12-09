"""LLM 호출·토큰 사용량 집계 (이슈 #56) — AI 모듈이 표준 오류에 남기는 JSON 한 줄 로그(ai/llm_usage.py)를 센다.

수집기(bidmate-daily)와 웹 서버(bidmate-backend)의 로그는 systemd journal 에 쌓인다. 서버에서:

    journalctl -u bidmate-backend -u bidmate-daily --since "2026-12-01" -o cat | python -m backend.llm_usage_report
    ... | python -m backend.llm_usage_report --by-day        # 날짜(한국 시간)별
    python -m backend.llm_usage_report 로그파일 ...            # 파일로 받아 둔 로그

기능: evaluation_rules(산식) · required_documents(제출서류) · notice_qna(챗봇) · notice_briefing(브리핑)
- 시도: llm_api_attempt (재시도 포함 실제 HTTP 요청 수)  · 오류: llm_api_error
- 응답 검증 실패 llm_validation_failed · 저장 실패 llm_save_failed · 저장 llm_saved · 답변 llm_answered
- 토큰은 llm_api_response 의 값만 더한다 (같은 호출을 두 번 세지 않게). 토큰이 없는 응답은 '사용량 미확인'으로 따로 센다.
"""
import argparse
import collections
import fileinput
import json
from datetime import datetime, timedelta, timezone

KST = timezone(timedelta(hours=9))
TASKS = {"evaluation_rules": "산식", "required_documents": "제출서류", "notice_qna": "챗봇", "notice_briefing": "브리핑"}
COUNTS = (("llm_api_attempt", "시도"), ("llm_api_response", "응답"), ("llm_api_error", "오류"),
          ("llm_validation_failed", "검증 실패"), ("llm_save_failed", "저장 실패"), ("llm_saved", "저장"),
          ("llm_answered", "답변"))
TOKENS = ("input_tokens", "output_tokens", "total_tokens")


def parse(lines):
    """로그 줄 → LLM 이벤트 dict 들 (다른 줄은 건너뜀). journal 앞머리가 붙어 있어도 첫 '{' 부터 읽는다"""
    for line in lines:
        start = line.find("{")
        if start < 0:
            continue
        try:
            record = json.loads(line[start:])
        except ValueError:
            continue
        if isinstance(record, dict) and str(record.get("event", "")).startswith("llm_"):
            yield record


def day_of(record):
    try:
        return datetime.fromisoformat(record["at"]).astimezone(KST).date().isoformat()
    except (KeyError, TypeError, ValueError):
        return "날짜 없음"


def aggregate(records, by_day=False):
    """→ {(날짜 또는 '전체', task): {이벤트 수…, 토큰 합…, 'unknown_usage': 토큰 없는 응답 수}}"""
    out = collections.defaultdict(collections.Counter)
    for r in records:
        bucket = out[(day_of(r) if by_day else "전체", r.get("task") or "알 수 없음")]
        bucket[r["event"]] += 1
        if r["event"] == "llm_api_response":
            if all(type(r.get(k)) is int for k in TOKENS):
                for k in TOKENS:
                    bucket[k] += r[k]
            else:
                bucket["unknown_usage"] += 1
    return out


def render(table):
    head = ["날짜", "기능"] + [label for _, label in COUNTS] + ["입력 토큰", "출력 토큰", "전체 토큰", "사용량 미확인"]
    rows = [head]
    for (day, task), c in sorted(table.items()):
        rows.append([day, TASKS.get(task, task)] + [str(c[e]) for e, _ in COUNTS]
                    + [f"{c[k]:,}" for k in TOKENS] + [str(c["unknown_usage"])])
    widths = [max(len(r[i]) for r in rows) for i in range(len(head))]
    return "\n".join("  ".join(cell.rjust(w) if i > 1 else cell.ljust(w) for i, (cell, w) in enumerate(zip(r, widths)))
                     for r in rows) if len(rows) > 1 else "LLM 로그 없음"


def main():
    ap = argparse.ArgumentParser(description="LLM 호출·토큰 사용량 집계")
    ap.add_argument("files", nargs="*", help="로그 파일 (없으면 표준 입력)")
    ap.add_argument("--by-day", action="store_true", help="날짜(한국 시간)별로 나눠 센다")
    ap.add_argument("--json", action="store_true", help="JSON 으로 출력")
    args = ap.parse_args()
    with fileinput.input(args.files, encoding="utf-8", errors="replace") as lines:
        table = aggregate(parse(lines), by_day=args.by_day)
    if args.json:
        print(json.dumps([{"day": d, "task": t, **c} for (d, t), c in sorted(table.items())], ensure_ascii=False))
    else:
        print(render(table))


if __name__ == "__main__":
    main()
