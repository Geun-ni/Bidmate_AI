import io
import json
import unittest
from contextlib import redirect_stderr
from unittest.mock import patch
from urllib.error import HTTPError

from ai.llm_documents import call_openai
from ai.qna import interpretation_evidence


class UsageAndEvidenceTest(unittest.TestCase):
    def test_usage_reports_each_http_attempt_and_only_returned_tokens(self):
        busy = HTTPError("https://api.openai.com/v1/responses", 429, "busy", None, None)
        raw = {"id": "mock-id", "status": "completed", "usage": {"input_tokens": 7, "output_tokens": 3}}
        payload = {"model": "gpt-6-luna", "text": {"format": {"name": "required_documents"}},
                   "input": "not for logs"}
        log = io.StringIO()
        with patch("ai.llm_documents.urlopen", side_effect=[busy, io.BytesIO(json.dumps(raw).encode())]) as send, \
                patch("backend.llm_usage_store.record_event"), \
                patch("ai.llm_documents.time.sleep"), redirect_stderr(log):
            self.assertEqual(call_openai(payload, "fixture-key"), raw)
        for request in send.call_args_list:
            self.assertEqual(json.loads(request.args[0].data)["reasoning"], {"effort": "low"})
        self.assertNotIn("reasoning", payload)
        events = [json.loads(line) for line in log.getvalue().splitlines()]
        self.assertEqual([e["event"] for e in events],
                         ["llm_api_attempt", "llm_api_error", "llm_api_attempt", "llm_api_response"])
        self.assertNotIn("input_tokens", events[1])
        self.assertEqual(events[-1]["input_tokens"], 7)
        self.assertNotIn("not for logs", log.getvalue())
        self.assertNotIn("fixture-key", log.getvalue())

    def test_related_keywords_do_not_make_an_unrelated_clause_evidence(self):
        ref = {"field": "document"}
        question = "실적증명서를 다시 내야 해?"
        unrelated = (ref, "실적증명서를 제출한다.\n기제출 보안서약서는 재제출하지 않는다.")
        valid = (ref, "사업수행능력 평가 때 제출된 서류는 추가로 제출하지 아니한다.")
        self.assertEqual(interpretation_evidence(question, question, [unrelated, valid]), [valid])

        question = "실적증명서 대신 계약서를 내도 돼?"
        unrelated = (ref, "실적증명서와 계약서를 내야 한다.\n사업자등록증 또는 등본")
        valid = (ref, "실적증명서 또는 계약서를 제출한다.")
        self.assertEqual(interpretation_evidence(question, question, [unrelated, valid]), [valid])
