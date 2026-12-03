"""LLM 호출·사용량 기록 (이슈 #56) — llm_usage_event 테이블에 쌓고, 날짜·기능별로 집계해 예상 비용을 낸다.

기록 경로 두 가지 (같은 이벤트는 한 번만 들어간다):
- record_event(record): AI 모듈 사용량 이벤트(ai/llm_usage.py 의 record dict)를 바로 DB 에 넣는다.
- 로그 다시 읽기: 서버 로그(journal)에 남은 이벤트를 넣는다 (예전 기록 채우기·빠진 기록 보충).
    journalctl -u bidmate-backend -u bidmate-daily --since "2026-12-01" -o cat | python -m backend.llm_usage_store

조회: GET /api/llm-usage (JSON), GET /api/llm-usage/page (표 화면). 로그인 없이 누구나 (공고·질문 내용은 없음).
"""
import argparse
import fileinput
import os
import sqlite3
from datetime import datetime, timedelta, timezone

from backend.db.init_db import DEFAULT_DB_PATH
from backend.llm_usage_report import COUNTS, TASKS, day_of, parse

# 모델별 단가 (USD / 100만 토큰). 코드 기본 모델 gpt-6-luna (ai/llm_documents.py DEFAULT_MODEL, .env OPENAI_MODEL 로 바꿈)
# 출처: OpenAI 모델 페이지 (2026-11 확인). 단가가 바뀌면 여기만 고친다. 표에 없는 모델은 비용 '미확인'
MODEL_PRICES = {"gpt-6-luna": {"input": 0.10, "output": 0.50}}
USD_KRW = float(os.environ.get("LLM_USD_KRW", "1400"))  # 원화 환산 (대략)
FIELDS = ("at", "event", "task", "notice_no", "model", "response_id", "provider_status", "http_status", "error_type",
          "input_tokens", "output_tokens", "total_tokens", "reason")
# 최근 기록 표에 보일 결과 이벤트 (요청·응답 줄은 빼고 결과만)
RESULTS = {"llm_api_error": "오류", "llm_validation_failed": "검증 실패", "llm_save_failed": "저장 실패",
           "llm_saved": "저장", "llm_answered": "답변"}
KST = timezone(timedelta(hours=9))


def _int(value):
    return value if type(value) is int else None


def record(db, rec):
    """이벤트 1건 저장 (이미 있으면 무시) → 새로 넣었으면 True"""
    if not str(rec.get("event", "")).startswith("llm_") or not rec.get("task") or not rec.get("at"):
        return False
    row = {k: rec.get(k) for k in FIELDS}
    for k in ("http_status", "input_tokens", "output_tokens", "total_tokens"):
        row[k] = _int(row[k])
    row["reason"] = str(row["reason"])[:300] if row["reason"] else None
    row["day"] = day_of(rec)
    cur = db.execute(f"INSERT OR IGNORE INTO llm_usage_event ({', '.join(row)}) VALUES ({', '.join('?' * len(row))})",
                     tuple(row.values()))
    return cur.rowcount == 1


def record_event(rec, db_path=None):
    """AI 모듈에서 부르는 진입점: 실패해도 서비스(수집·챗봇)를 멈추지 않는다"""
    try:
        db = sqlite3.connect(db_path or DEFAULT_DB_PATH, timeout=5)
        try:
            with db:
                record(db, rec)
        finally:
            db.close()
    except (sqlite3.Error, OSError):
        pass


def ingest(db, lines):
    """로그 줄들 → 새로 넣은 이벤트 수"""
    added = 0
    with db:
        for rec in parse(lines):
            added += record(db, rec)
    return added


def cost_usd(model, input_tokens, output_tokens):
    price = MODEL_PRICES.get(model or "")
    if price is None:
        return None
    return (input_tokens or 0) / 1e6 * price["input"] + (output_tokens or 0) / 1e6 * price["output"]


def summary(db, days=30):
    """최근 days 일 (한국 날짜) → 날짜·기능별 이벤트 수, 토큰, 예상 비용 + 전체 합계"""
    since = (datetime.now(timezone(timedelta(hours=9))).date() - timedelta(days=days - 1)).isoformat()
    events = [e for e, _ in COUNTS]
    rows = db.execute(f"""
        SELECT day, task, {', '.join(f"sum(event = '{e}')" for e in events)},
               sum(CASE WHEN event = 'llm_api_response' THEN input_tokens END),
               sum(CASE WHEN event = 'llm_api_response' THEN output_tokens END),
               sum(CASE WHEN event = 'llm_api_response' THEN total_tokens END),
               sum(event = 'llm_api_response' AND total_tokens IS NULL)
        FROM llm_usage_event WHERE day >= ? GROUP BY day, task ORDER BY day DESC, task""", (since,)).fetchall()
    costs = {}  # (day, task) → 비용 (모델별로 계산해 더함, 단가 없는 모델이 섞이면 None)
    for day, task, model, inp, out in db.execute("""
            SELECT day, task, model, sum(input_tokens), sum(output_tokens) FROM llm_usage_event
            WHERE day >= ? AND event = 'llm_api_response' AND total_tokens IS NOT NULL
            GROUP BY day, task, model""", (since,)):
        c = cost_usd(model, inp, out)
        prev = costs.get((day, task), 0.0)
        costs[(day, task)] = None if c is None or prev is None else prev + c
    out, total = [], {"counts": dict.fromkeys(events, 0), "input_tokens": 0, "output_tokens": 0, "total_tokens": 0,
                      "unknown_usage": 0, "cost_usd": 0.0}
    for r in rows:
        day, task, *rest = r
        counts = dict(zip(events, (int(v or 0) for v in rest[:len(events)])))
        inp, outp, tot, unknown = (int(v or 0) for v in rest[len(events):])
        cost = costs.get((day, task), 0.0)
        out.append({"day": day, "task": task, "task_name": TASKS.get(task, task), "counts": counts,
                    "input_tokens": inp, "output_tokens": outp, "total_tokens": tot, "unknown_usage": unknown,
                    "cost_usd": None if cost is None else round(cost, 6)})
        for e in events:
            total["counts"][e] += counts[e]
        total["input_tokens"] += inp
        total["output_tokens"] += outp
        total["total_tokens"] += tot
        total["unknown_usage"] += unknown
        total["cost_usd"] = None if cost is None or total["cost_usd"] is None else total["cost_usd"] + cost
    if total["cost_usd"] is not None:
        total["cost_usd"] = round(total["cost_usd"], 6)
    last = db.execute("SELECT max(at) FROM llm_usage_event").fetchone()[0]
    return {"days": days, "since": since, "rows": out, "total": total, "last_event_at": last,
            "recent": recent(db), "model_prices_usd_per_1m": MODEL_PRICES, "usd_krw": USD_KRW}


def recent(db, limit=50):
    """최근 결과 이벤트 (실패 이유·공고번호·response_id) — 새것부터"""
    keys = ("at", "event", "task", "notice_no", "response_id", "http_status", "error_type", "reason")
    rows = db.execute(f"""SELECT {', '.join(keys)} FROM llm_usage_event
        WHERE event IN ({', '.join('?' * len(RESULTS))}) ORDER BY at DESC, id DESC LIMIT ?""",
                      (*RESULTS, limit)).fetchall()
    out = []
    for r in rows:
        e = dict(zip(keys, r))
        try:
            e["at_kst"] = datetime.fromisoformat(e["at"]).astimezone(KST).strftime("%Y-%m-%d %H:%M:%S")
        except (TypeError, ValueError):
            e["at_kst"] = e["at"]
        e["task_name"], e["result"] = TASKS.get(e["task"], e["task"]), RESULTS[e["event"]]
        out.append(e)
    return out


def _money(usd, rate):
    return "미확인" if usd is None else f"${usd:,.4f} (약 {usd * rate:,.0f}원)"


def render_html(s):
    """GET /api/llm-usage/page — 의존 파일 없는 표 한 장"""
    import html
    labels = [label for _, label in COUNTS]
    head = "".join(f"<th>{h}</th>" for h in ["날짜", "기능", *labels, "입력 토큰", "출력 토큰", "사용량 미확인", "예상 비용"])
    body = "".join(
        "<tr>" + "".join(f"<td>{html.escape(str(v))}</td>" for v in [
            r["day"], r["task_name"], *(r["counts"][e] for e, _ in COUNTS), f"{r['input_tokens']:,}",
            f"{r['output_tokens']:,}", r["unknown_usage"], _money(r["cost_usd"], s["usd_krw"])]) + "</tr>"
        for r in s["rows"]) or f"<tr><td colspan='{len(labels) + 6}'>기록 없음</td></tr>"
    def why(e):  # 오류는 HTTP 코드·종류, 실패는 AI 모듈이 남긴 이유
        return e["reason"] or (f"HTTP {e['http_status']}" if e["http_status"] else e["error_type"]) or ""
    recent_rows = "".join(
        "<tr>" + "".join(f"<td>{html.escape(str(v or ''))}</td>" for v in [
            e["at_kst"], e["task_name"], e["result"], e["notice_no"], why(e), e["response_id"]]) + "</tr>"
        for e in s["recent"]) or "<tr><td colspan='6'>기록 없음</td></tr>"
    t = s["total"]
    prices = ", ".join(f"{m}: 입력 ${p['input']}/출력 ${p['output']} (100만 토큰당)"
                       for m, p in s["model_prices_usd_per_1m"].items())
    return f"""<!doctype html><html lang="ko"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1"><title>입찰메이트 LLM 사용량</title>
<style>body{{font:14px/1.5 system-ui,sans-serif;margin:16px;color:#1a1a1a}}table{{border-collapse:collapse;width:100%}}
th,td{{border:1px solid #ddd;padding:6px 8px;text-align:right;white-space:nowrap}}th{{background:#f5f5f5}}
td:nth-child(-n+2),th:nth-child(-n+2){{text-align:left}}.wrap{{overflow-x:auto}}.recent td{{text-align:left}}.recent td:nth-child(5){{white-space:normal;min-width:240px}}.muted{{color:#666;font-size:12px}}</style>
</head><body><h1>입찰메이트 LLM 사용량</h1>
<p>최근 {s['days']}일 ({html.escape(s['since'])}~, 한국 날짜) · 마지막 기록 {html.escape(str(s['last_event_at'] or '없음'))}</p>
<p><b>합계</b>: 시도 {t['counts']['llm_api_attempt']}회 · 오류 {t['counts']['llm_api_error']}회 ·
검증 실패 {t['counts']['llm_validation_failed']}회 · 토큰 {t['total_tokens']:,} · 예상 비용 {_money(t['cost_usd'], s['usd_krw'])}</p>
<div class="wrap"><table><thead><tr>{head}</tr></thead><tbody>{body}</tbody></table></div>
<h2>최근 LLM 기록</h2>
<p class="muted">결과만 최근 {len(s['recent'])}건 (한국 시간). 응답 내용은 response_id 로 OpenAI 대시보드 로그에서 찾습니다.</p>
<div class="wrap"><table class="recent"><thead><tr><th>시각</th><th>기능</th><th>결과</th><th>공고번호</th><th>이유</th>
<th>response_id</th></tr></thead><tbody>{recent_rows}</tbody></table></div>
<p class="muted">시도 = 실제 API 요청(재시도 포함). 토큰·비용은 응답에 사용량이 있는 호출만 합산, 없으면 '사용량 미확인'.
단가: {html.escape(prices)} · 환율 {s['usd_krw']:,.0f}원/$ 기준 대략. 질문·공고 본문은 저장하지 않습니다.
JSON: <a href="/api/llm-usage">/api/llm-usage</a></p></body></html>"""


def main():
    ap = argparse.ArgumentParser(description="로그의 LLM 사용량 이벤트를 DB 에 넣는다")
    ap.add_argument("files", nargs="*", help="로그 파일 (없으면 표준 입력)")
    ap.add_argument("--db", default=str(DEFAULT_DB_PATH))
    args = ap.parse_args()
    db = sqlite3.connect(args.db)
    with fileinput.input(args.files, encoding="utf-8", errors="replace") as lines:
        print(f"새로 넣은 이벤트 {ingest(db, lines)}건")
    db.close()


if __name__ == "__main__":
    main()
