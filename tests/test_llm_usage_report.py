"""LLM 사용량 집계 (이슈 #56): 기능별 시도 수, 토큰은 llm_api_response 만, 토큰 없는 응답은 사용량 미확인.

    python -m unittest tests.test_llm_usage_report -v
"""
import json
import unittest

from backend.llm_usage_report import aggregate, parse, render


def line(event, task, at="2026-12-02T03:00:00+00:00", prefix="Dec 02 12:00:01 bidmate python[1]: ", **extra):
    return prefix + json.dumps({"event": event, "task": task, "at": at, **extra}, ensure_ascii=False)


class LlmUsageReportTest(unittest.TestCase):
    def setUp(self):
        tok = {"input_tokens": 1000, "output_tokens": 200, "total_tokens": 1200}
        self.lines = [
            "그냥 수집 로그 줄",
            line("llm_api_attempt", "required_documents"),
            line("llm_api_error", "required_documents", error_type="connection"),     # 재시도 1
            line("llm_api_attempt", "required_documents"),
            line("llm_api_response", "required_documents", **tok),
            line("llm_saved", "required_documents", **tok),                            # 저장 이벤트 토큰은 더하지 않음
            line("llm_api_attempt", "notice_qna", at="2026-12-02T16:00:00+00:00"),     # 한국 12/3 01시
            line("llm_api_response", "notice_qna", at="2026-12-02T16:00:00+00:00"),    # 토큰 없음
            line("llm_answered", "notice_qna", at="2026-12-02T16:00:00+00:00"),
            line("llm_api_attempt", "evaluation_rules", prefix=""),
            line("llm_validation_failed", "evaluation_rules", prefix=""),
            '{"event": "other", "task": "x"}', "{깨진 json",
        ]

    def test_counts_and_tokens(self):
        table = aggregate(parse(self.lines))
        docs, qna, ev = (table[("전체", t)] for t in ("required_documents", "notice_qna", "evaluation_rules"))
        self.assertEqual((docs["llm_api_attempt"], docs["llm_api_error"], docs["llm_saved"]), (2, 1, 1))
        self.assertEqual((docs["input_tokens"], docs["output_tokens"], docs["total_tokens"]), (1000, 200, 1200))
        self.assertEqual((qna["llm_api_attempt"], qna["llm_answered"], qna["total_tokens"], qna["unknown_usage"]),
                         (1, 1, 0, 1))
        self.assertEqual((ev["llm_api_attempt"], ev["llm_validation_failed"]), (1, 1))
        self.assertEqual(len(table), 3)

    def test_by_day_in_kst(self):
        table = aggregate(parse(self.lines), by_day=True)
        self.assertIn(("2026-12-02", "required_documents"), table)
        self.assertIn(("2026-12-03", "notice_qna"), table)                             # UTC 16시 = 한국 다음 날

    def test_render(self):
        text = render(aggregate(parse(self.lines)))
        self.assertIn("제출서류", text)
        self.assertIn("1,200", text)
        self.assertEqual(render({}), "LLM 로그 없음")
