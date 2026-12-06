import json
import unittest
from unittest.mock import patch

from ai import notice_briefing


PARTICIPATION = {
    "id": "S1", "kind": "participation", "label": "입찰참가자격",
    "text": "전기공사업 등록을 필한 업체", "attachment_id": 10, "location": "3. 입찰참가자격",
}
DOCUMENT = {
    "id": "D1", "kind": "document", "label": "특허등록증 사본",
    "text": "가점 신청 시 특허등록증 사본을 제출한다.", "attachment_id": 12, "location": "별표 2",
    "requirement_type": "CONDITIONAL", "condition_note": "가점 신청 시",
}
CHECK = {"text": "전기공사업 등록 여부를 확인하세요.", "evidence_ids": ["S1"]}


def response(checks, document_ids):
    return {"status": "completed", "output": [{"content": [
        {"type": "output_text", "text": json.dumps({"checks": checks, "document_ids": document_ids})},
    ]}]}


class NoticeBriefingTest(unittest.TestCase):
    def setUp(self):
        patches = (
            patch.dict("os.environ", {"OPENAI_API_KEY": "mock-key", "OPENAI_MODEL": "mock-model"}),
            patch.object(notice_briefing, "load_env"),
            patch.object(notice_briefing, "event"),
        )
        for mock_patch in patches:
            mock_patch.start()
            self.addCleanup(mock_patch.stop)

    def test_briefing_preserves_public_citations_and_document_conditions(self):
        candidate = {**PARTICIPATION, "company_name": "내부 업체명"}
        with patch.object(notice_briefing, "call_openai", return_value=response([CHECK], ["D1"])) as caller:
            result = notice_briefing.generate_briefing("N1", [candidate, DOCUMENT])
        self.assertEqual(result, {
            "checks": [CHECK], "document_ids": ["D1"],
            "sources": [PARTICIPATION, {**DOCUMENT, "alternative_group": None}],
        })
        caller.assert_called_once()
        payload = caller.call_args.args[0]
        self.assertEqual(caller.call_args.kwargs["attempts"], 1)
        output_format = payload["text"]["format"]
        self.assertEqual(output_format["name"], "notice_briefing")
        self.assertTrue(output_format["strict"])
        self.assertEqual(payload["max_output_tokens"], 2000)
        properties = output_format["schema"]["properties"]
        self.assertEqual(properties["checks"]["maxItems"], 3)
        self.assertEqual(properties["document_ids"]["maxItems"], 4)
        evidence_ids = properties["checks"]["items"]["properties"]["evidence_ids"]
        self.assertEqual((evidence_ids["minItems"], evidence_ids["maxItems"]), (1, 3))
        self.assertEqual(payload["model"], "mock-model")
        self.assertFalse(payload["store"])
        self.assertNotIn("내부 업체명", payload["input"][0]["content"])

    def test_selected_document_preserves_its_alternative_group(self):
        first = {**DOCUMENT, "alternative_group": "patent-evidence",
                 "text": "가점 신청 시 특허등록증 사본 또는 특허등록원부를 제출한다."}
        second = {**first, "id": "D2", "label": "특허등록원부"}
        with patch.object(notice_briefing, "call_openai", return_value=response([], ["D2"])):
            result = notice_briefing.generate_briefing("N1", [first, second])
        self.assertEqual(result, {"checks": [], "document_ids": ["D2"], "sources": [second]})

    def test_reviewed_sections_still_generate_while_documents_are_pending(self):
        with patch.object(notice_briefing, "call_openai", return_value=response([CHECK], [])) as caller:
            result = notice_briefing.generate_briefing("N1", [PARTICIPATION, DOCUMENT], documents_under_review=True)
        self.assertEqual(result["sources"], [PARTICIPATION])
        request = json.loads(caller.call_args.args[0]["input"][0]["content"])
        self.assertEqual([source["id"] for source in request["evidence"]], ["S1"])

    def test_no_paid_request_without_usable_or_with_oversized_evidence(self):
        with patch.object(notice_briefing, "call_openai") as caller:
            self.assertIsNone(notice_briefing.generate_briefing("N1", []))
            self.assertIsNone(notice_briefing.generate_briefing("N1", [DOCUMENT], documents_under_review=True))
            with self.assertRaisesRegex(ValueError, "input exceeds"):
                notice_briefing.generate_briefing("N1", [
                    {**PARTICIPATION, "text": "가" * notice_briefing.MAX_INPUT_CHARS},
                ])
            caller.assert_not_called()

    def test_invalid_citations_reject_entire_briefing(self):
        invalid_results = [
            response([{**CHECK, "evidence_ids": ["UNKNOWN"]}], []),
            response([{**CHECK, "evidence_ids": ["D1"]}], []),
            response([{**CHECK, "evidence_ids": []}], []),
            response([], ["S1"]),
        ]
        for invalid in invalid_results:
            with (self.subTest(invalid=invalid),
                  patch.object(notice_briefing, "call_openai", return_value=invalid)):
                with self.assertRaises(ValueError):
                    notice_briefing.generate_briefing("N1", [PARTICIPATION, DOCUMENT])

    def test_empty_and_failed_model_responses(self):
        with patch.object(notice_briefing, "call_openai", return_value=response([], [])):
            self.assertIsNone(notice_briefing.generate_briefing("N1", [PARTICIPATION]))
        with patch.object(notice_briefing, "call_openai", side_effect=RuntimeError("OpenAI HTTP 429")) as caller:
            with self.assertRaisesRegex(RuntimeError, "OpenAI HTTP 429"):
                notice_briefing.generate_briefing("N1", [PARTICIPATION])
            caller.assert_called_once()

    def test_output_truncated_at_limit_is_not_returned_or_retried(self):
        incomplete = {
            "status": "incomplete",
            "incomplete_details": {"reason": "max_output_tokens"},
            "usage": {"output_tokens": 2000},
        }
        with patch.object(notice_briefing, "call_openai", return_value=incomplete) as caller:
            with self.assertRaisesRegex(ValueError, "Incomplete"):
                notice_briefing.generate_briefing("N1", [PARTICIPATION])
            caller.assert_called_once()
