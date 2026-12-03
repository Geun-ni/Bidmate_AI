"""LLM 사용량 DB (이슈 #56): 이벤트 저장(중복 없음), 날짜·기능별 집계, 예상 비용, 조회 API·화면.

    python -m unittest tests.test_llm_usage_store -v
"""
import json
import sqlite3
import unittest
from datetime import datetime, timezone

from backend import llm_usage_store as store
from backend.db.init_db import init_db


def ev(event, task, at=None, **extra):
    return {"event": event, "task": task, "at": at or datetime.now(timezone.utc).isoformat(), **extra}


class LlmUsageStoreTest(unittest.TestCase):
    def setUp(self):
        self.db = init_db(":memory:")
        self.addCleanup(self.db.close)
        now = datetime.now(timezone.utc).isoformat()
        self.events = [
            ev("llm_api_attempt", "required_documents", now, notice_no="E1", model="gpt-6-luna"),
            ev("llm_api_response", "required_documents", now, notice_no="E1", model="gpt-6-luna", response_id="r1",
               input_tokens=200_000, output_tokens=10_000, total_tokens=210_000),
            ev("llm_saved", "required_documents", now, notice_no="E1", response_id="r1", input_tokens=1, total_tokens=1),
            ev("llm_api_attempt", "notice_qna", now, model="gpt-6-luna"),
            ev("llm_api_response", "notice_qna", now, model="gpt-6-luna", response_id="r2"),   # 토큰 없음
            ev("llm_api_attempt", "evaluation_rules", now, model="other-model"),
            ev("llm_api_response", "evaluation_rules", now, model="other-model", response_id="r3",
               input_tokens=100, output_tokens=10, total_tokens=110),                         # 단가 모름
        ]
        with self.db:
            for e in self.events:
                store.record(self.db, e)

    def test_no_duplicates(self):
        with self.db:
            again = [store.record(self.db, e) for e in self.events]
        self.assertEqual(again, [False] * len(self.events))
        self.assertEqual(self.db.execute("SELECT count(*) FROM llm_usage_event").fetchone()[0], len(self.events))
        self.assertFalse(store.record(self.db, {"event": "other", "task": "x", "at": "t"}))

    def test_summary_tokens_and_cost(self):
        s = store.summary(self.db)
        rows = {r["task"]: r for r in s["rows"]}
        docs, qna, ev_ = rows["required_documents"], rows["notice_qna"], rows["evaluation_rules"]
        self.assertEqual((docs["counts"]["llm_api_attempt"], docs["counts"]["llm_saved"]), (1, 1))
        self.assertEqual((docs["input_tokens"], docs["output_tokens"]), (200_000, 10_000))  # 저장 이벤트 토큰 제외
        self.assertAlmostEqual(docs["cost_usd"], 0.2 * 0.10 + 0.01 * 0.50)                  # 0.025 달러
        self.assertEqual((qna["unknown_usage"], qna["cost_usd"]), (1, 0.0))
        self.assertIsNone(ev_["cost_usd"])                                                  # 단가 없는 모델
        self.assertIsNone(s["total"]["cost_usd"])
        self.assertEqual(s["total"]["counts"]["llm_api_attempt"], 3)

    def test_html_and_record_event_never_raises(self):
        page = store.render_html(store.summary(self.db))
        self.assertIn("입찰메이트 LLM 사용량", page)
        self.assertIn("제출서류", page)
        store.record_event(ev("llm_api_attempt", "notice_qna"), db_path="Z:/없는/경로/db.sqlite3")  # 예외 없이 넘어감

    def test_recent_results_with_reason(self):
        with self.db:
            store.record(self.db, ev("llm_validation_failed", "required_documents", notice_no="E2", response_id="r9",
                                     reason="Conditional or optional wording cannot be saved as unconditional"))
            store.record(self.db, ev("llm_api_error", "notice_qna", http_status=429))
        recent = store.summary(self.db)["recent"]
        self.assertEqual({e["event"] for e in recent},
                         {"llm_saved", "llm_validation_failed", "llm_api_error"})      # 요청·응답 줄은 빠짐
        failed = next(e for e in recent if e["event"] == "llm_validation_failed")
        self.assertEqual((failed["notice_no"], failed["result"], failed["task_name"]), ("E2", "검증 실패", "제출서류"))
        page = store.render_html(store.summary(self.db))
        self.assertIn("Conditional or optional wording", page)
        self.assertIn("HTTP 429", page)
        self.assertIn("r9", page)

    def test_ingest_from_log_lines(self):
        db = init_db(":memory:")
        self.addCleanup(db.close)
        lines = ["Dec 02 bidmate python[1]: " + json.dumps(e, ensure_ascii=False) for e in self.events] + ["잡음"]
        self.assertEqual(store.ingest(db, lines), len(self.events))
        self.assertEqual(store.ingest(db, lines), 0)                                       # 다시 읽어도 중복 없음
