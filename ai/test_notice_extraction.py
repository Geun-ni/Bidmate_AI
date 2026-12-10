import json
import sqlite3
import unittest
from unittest.mock import patch

from ai import llm_documents, llm_evaluation
from ai.notice_extraction import process_notice_extraction
from ai.test_llm_evaluation import row
from backend.db.init_db import init_db


class NoticeExtractionTest(unittest.TestCase):
    def setUp(self):
        self.db = init_db(":memory:")
        self.addCleanup(self.db.close)
        self.db.execute("""INSERT INTO bid_notice
            (notice_no,title,api_raw,first_seen_at,updated_at) VALUES ('N1','공고','{}','now','now')""")
        for attachment, kind, body, flag in (
            (1, "CRITERIA", "제출서류는 다음과 같다\n1. 실적증명서 1부\n\n가격 50점", 0),
            (2, "NOTICE", "가점 신청 시 특허증 제출서류", None),
        ):
            self.db.execute("""INSERT INTO bid_attachment
                (id,notice_no,doc_kind,filename,source,download_status,fetched_at,sha256)
                VALUES (?,'N1',?,?,'OPEN_API','SUCCESS','now',?)""",
                (attachment, kind, kind, f"hash{attachment}"))
            self.db.execute("""INSERT INTO bid_document_content
                (attachment_id,read_status,text,read_at,rule_extracted)
                VALUES (?,'SUCCESS',?,'now',?)""", (attachment, body, flag))
        self.db.commit()
        env_patch = patch("ai.notice_extraction.load_env")
        env_patch.start()
        self.addCleanup(env_patch.stop)

    def document_rows(self):
        return self.db.execute("""SELECT name,updated_by,verification_status,source_quote
            FROM required_document_item ORDER BY position""").fetchall()

    def test_separate_requests_in_order_and_idempotent_db_writes(self):
        calls = []

        def fake_call(payload, key):
            self.assertFalse(self.db.in_transaction)
            purpose = payload["text"]["format"]["name"]
            calls.append(purpose)
            if purpose == "evaluation_rules":
                self.assertEqual(self.document_rows(), [])
                result = {"rows": [row()], "issues": []}
            else:
                self.assertEqual(self.db.execute("SELECT updated_by FROM evaluation_rule").fetchone()[0], "LLM")
                self.assertEqual([tuple(item)[:3] for item in self.document_rows()],
                                 [("실적증명서", "PARSER", "REVIEW")])
                result = {"covered_attachment_ids": [1, 2], "issues": [], "items": [
                    dict(stage="QUALIFICATION", submit_to="CONTRACT_DEPT", name="실적증명서",
                         requirement_type="REQUIRED", alternative_group=None, validity_note=None,
                         condition_note=None, source_attachment_id=1, source_location="제출서류",
                         source_quote="1. 실적증명서 1부"),
                    dict(stage="QUALIFICATION", submit_to="CONTRACT_DEPT", name="특허증",
                         requirement_type="CONDITIONAL", alternative_group=None, validity_note=None,
                         condition_note="가점 신청 시", source_attachment_id=2, source_location="가점 안내",
                         source_quote="가점 신청 시 특허증 제출서류"),
                ]}
            return {"status": "completed", "output": [{"content": [
                {"type": "output_text", "text": json.dumps(result)},
            ]}]}

        first = process_notice_extraction(self.db, "N1", caller=fake_call)
        self.assertEqual(first["evaluation"]["saved"], 1)
        self.assertEqual(first["documents"]["llm_saved"], 1)
        self.assertEqual(first["documents"]["verified"], 1)
        self.assertEqual([tuple(item)[:3] for item in self.document_rows()],
                         [("실적증명서", "PARSER", "VERIFIED"), ("특허증", "LLM", "REVIEW")])
        self.assertIsNone(self.db.row_factory)
        second = process_notice_extraction(self.db, "N1", caller=fake_call)
        self.assertEqual(second["evaluation"]["status"], "skipped")
        self.assertEqual(second["documents"]["status"], "already_processed")
        self.assertEqual(calls, ["evaluation_rules", "required_documents"])

    def llm_response(self, items):
        result = {"covered_attachment_ids": [1, 2], "issues": [], "items": items}
        return {"status": "completed", "output": [{"content": [
            {"type": "output_text", "text": json.dumps(result)},
        ]}]}

    def test_rule_item_without_llm_confirmation_stays_review(self):
        calls = []

        def fake_call(payload, key):
            calls.append(payload["text"]["format"]["name"])
            return self.llm_response([])

        result = process_notice_extraction(self.db, "N1", caller=fake_call, skip_evaluation=True)
        self.assertEqual(calls, ["required_documents"])
        self.assertEqual(result["documents"]["status"], "review")
        self.assertEqual([tuple(item)[:3] for item in self.document_rows()],
                         [("실적증명서", "PARSER", "REVIEW")])

    def test_invalid_llm_item_is_rejected_alone_and_wording_only_warns(self):
        valid = dict(stage="QUALIFICATION", submit_to="CONTRACT_DEPT", name="특허증",
                     requirement_type="REQUIRED", alternative_group=None, validity_note=None,
                     condition_note=None, source_attachment_id=2, source_location="가점 안내",
                     source_quote="가점 신청 시 특허증 제출서류")
        invented = dict(valid, name="없는 서류", source_quote="원문에 없는 문장")

        result = process_notice_extraction(
            self.db, "N1", caller=lambda payload, key: self.llm_response([valid, invented]),
            skip_evaluation=True)
        documents = result["documents"]
        self.assertEqual(documents["status"], "review")
        self.assertEqual(documents["rejected"], ["Source quote does not occur in original"])
        self.assertTrue(documents["warnings"][0].startswith("Conditional or optional wording"))
        self.assertEqual([tuple(item)[:3] for item in self.document_rows()],
                         [("실적증명서", "PARSER", "REVIEW"), ("특허증", "LLM", "REVIEW")])

    def test_disagreeing_requirement_type_keeps_one_review_row(self):
        item = dict(stage="QUALIFICATION", submit_to="CONTRACT_DEPT", name="실적증명서",
                    requirement_type="CONDITIONAL", alternative_group=None, validity_note=None,
                    condition_note="신청 시", source_attachment_id=1, source_location="제출서류",
                    source_quote="1. 실적증명서 1부")
        result = process_notice_extraction(
            self.db, "N1", caller=lambda payload, key: self.llm_response([item]), skip_evaluation=True)
        self.assertEqual(result["documents"]["disagreed"], 1)
        rows = self.db.execute("SELECT name,requirement_type,verification_status,condition_note "
                               "FROM required_document_item").fetchall()
        self.assertEqual(len(rows), 1)
        self.assertEqual(tuple(rows[0])[:3], ("실적증명서", "REQUIRED", "REVIEW"))
        self.assertIn("CONDITIONAL", rows[0][3])

    def test_submission_requirement_sentence_is_required_in_rules(self):
        from ai.notice_extraction import rule_documents_for
        source = {"doc_kind": "CRITERIA", "attachment_id": 1, "filename": "c",
                  "content": "제출서류는 다음과 같다" + chr(10) + "1. 실적증명서를 제출한 경우에만 적격심사 대상자로 결정" + chr(10)}
        items = rule_documents_for([source])
        self.assertEqual(len(items), 1)
        for item in items:
            self.assertEqual(item["requirement_type"], "REQUIRED")

    def test_api_failure_preserves_rule_results_and_retry_reuses_rows(self):
        def unavailable(payload, key):
            raise RuntimeError("API unavailable")

        result = process_notice_extraction(self.db, "N1", caller=unavailable)
        self.assertEqual([result[part]["status"] for part in ("evaluation", "documents")], ["failed", "failed"])
        self.assertEqual(self.db.execute("SELECT analysis_status FROM notice_analysis_cache").fetchone()[0], "FAILED")
        self.assertEqual(len(self.document_rows()), 1)
        item_id = self.db.execute("SELECT id FROM required_document_item").fetchone()[0]
        process_notice_extraction(self.db, "N1", caller=unavailable)
        self.assertEqual(self.db.execute("SELECT id FROM required_document_item").fetchall(), [(item_id,)])

    def test_failed_attempts_consume_separate_run_slots(self):
        self.db.executescript("""
            INSERT INTO bid_notice(notice_no,title,api_raw,first_seen_at,updated_at)
            VALUES ('N2','공고2','{}','now','now');
            INSERT INTO bid_attachment(id,notice_no,doc_kind,filename,source,download_status,fetched_at,sha256)
            SELECT id+2,'N2',doc_kind,filename,source,download_status,fetched_at,sha256
            FROM bid_attachment WHERE notice_no='N1';
            INSERT INTO bid_document_content(attachment_id,read_status,text,read_at,rule_extracted)
            SELECT attachment_id+2,read_status,text,read_at,rule_extracted
            FROM bid_document_content WHERE attachment_id IN (1,2);
        """)
        remaining = {"evaluation_rules": 1, "required_documents": 1}
        calls = []

        def reserve(task):
            if not remaining[task]:
                return False
            remaining[task] -= 1
            return True

        def fake_call(payload, key):
            task = payload["text"]["format"]["name"]
            data = json.loads(payload["input"][0]["content"])
            calls.append((data["notice_no"], task))
            if data["notice_no"] == "N1":
                raise RuntimeError("API unavailable")
            result = {"covered_attachment_ids": [3, 4], "issues": [], "items": []}
            return {"status": "completed", "output": [{"content": [
                {"type": "output_text", "text": json.dumps(result)},
            ]}]}

        def process(notice, *, skip_evaluation=False):
            return process_notice_extraction(self.db, notice, caller=fake_call,
                                             reserve_document_llm=lambda _: reserve("required_documents"),
                                             reserve_evaluation_llm=lambda _: reserve("evaluation_rules"),
                                             skip_evaluation=skip_evaluation)

        first = process("N1")
        self.assertEqual(first["evaluation"]["status"], "failed")
        self.assertEqual(first["documents"]["status"], "failed")
        deferred = process("N2")
        self.assertEqual(deferred["evaluation"], {"status": "deferred", "reason": "evaluation_llm_limit"})
        self.assertEqual(deferred["documents"],
                         {"status": "deferred", "reason": "document_llm_limit", "rule_saved": 1})
        self.assertEqual(calls, [("N1", "evaluation_rules"), ("N1", "required_documents")])
        self.assertEqual(self.db.execute(
            "SELECT analysis_status FROM notice_analysis_cache WHERE notice_no='N2'").fetchone()[0], "PENDING")
        item_id = self.db.execute(
            "SELECT id FROM required_document_item WHERE notice_no='N2'").fetchone()[0]

        remaining["required_documents"] = 1
        self.assertEqual(process("N2", skip_evaluation=True)["documents"]["status"], "review")
        self.assertEqual(calls[-1], ("N2", "required_documents"))
        self.assertEqual(self.db.execute(
            "SELECT analysis_status FROM notice_analysis_cache WHERE notice_no='N2'").fetchone()[0], "DONE")
        self.assertEqual(self.db.execute(
            "SELECT id FROM required_document_item WHERE notice_no='N2'").fetchall(), [(item_id,)])

    def test_payload_rejected_before_reserving_document_attempt(self):
        def unexpected_call(*args):
            self.fail("An oversized request must not reserve or call the API")

        result = process_notice_extraction(self.db, "N1", caller=unexpected_call, max_chars=1,
                                           reserve_document_llm=unexpected_call,
                                           skip_evaluation=True)
        self.assertEqual(result["documents"]["status"], "failed")
        self.assertIn("size limit", result["documents"]["error"])

    def test_admin_drafts_support_done_documents_and_unmarked_empty_evaluation(self):
        self.db.execute("INSERT INTO notice_analysis_cache (notice_no, analysis_status) VALUES ('N1','DONE')")
        self.db.execute("UPDATE bid_document_content SET rule_extracted=NULL WHERE attachment_id=1")
        self.db.commit()
        self.db.row_factory = sqlite3.Row
        self.db.execute("PRAGMA query_only=ON")
        item = dict(stage="QUALIFICATION", submit_to="CONTRACT_DEPT", name="실적증명서",
                    requirement_type="REQUIRED", alternative_group=None, validity_note=None,
                    condition_note=None, source_attachment_id=1, source_location="제출서류",
                    source_quote="1. 실적증명서 1부")
        evaluation = {"rows": [row()], "issues": []}
        evaluation_response = {"status": "completed", "output": [{"content": [
            {"type": "output_text", "text": json.dumps(evaluation)},
        ]}]}
        with (patch.dict("os.environ", {"OPENAI_API_KEY": "mock-key", "OPENAI_MODEL": "mock-model"}),
              patch.object(llm_documents, "call_openai",
                           side_effect=[self.llm_response([item]), evaluation_response] * 2) as caller):
            for _ in range(2):
                self.assertEqual(llm_documents.draft_documents(self.db, "N1"), {"items": [item], "issues": []})
                self.assertEqual(llm_evaluation.draft_evaluation(self.db, "N1"), evaluation)
            self.assertEqual(caller.call_count, 4)
            for call in caller.call_args_list:
                self.assertEqual(call.args[0]["model"], "mock-model")
                self.assertEqual(call.kwargs["attempts"], 1)
        self.assertEqual(self.document_rows(), [])
        self.assertEqual(self.db.execute("SELECT count(*) FROM evaluation_rule").fetchone()[0], 0)

    def test_admin_draft_failures_propagate_without_blocking_later_requests(self):
        self.db.execute("INSERT INTO notice_analysis_cache (notice_no, analysis_status) VALUES ('N1','DONE')")
        self.db.commit()
        self.db.row_factory = sqlite3.Row
        invalid_documents = self.llm_response([])
        invalid_documents["output"][0]["content"][0]["text"] = '{"covered_attachment_ids":[99],"issues":[],"items":[]}'
        failure = RuntimeError("API unavailable")
        with (patch.dict("os.environ", {"OPENAI_API_KEY": "mock-key"}),
              patch.object(llm_documents, "call_openai",
                           side_effect=[failure, invalid_documents] * 2) as caller):
            for _ in range(2):
                with self.assertRaises(RuntimeError) as raised:
                    llm_evaluation.draft_evaluation(self.db, "N1")
                self.assertIs(raised.exception, failure)
                with self.assertRaisesRegex(ValueError, "Not all source documents were covered"):
                    llm_documents.draft_documents(self.db, "N1")
            self.assertEqual(caller.call_count, 4)

    def test_full_drafts_use_parser_candidates_and_preserve_original_response(self):
        self.db.execute("""INSERT INTO required_document_item
            (notice_no,stage,position,submit_to,name,requirement_type,updated_by,verification_status)
            VALUES ('N1','QUALIFICATION',1,'CONTRACT_DEPT','기존 후보','REQUIRED','PARSER','REVIEW')""")
        self.db.execute("""INSERT INTO evaluation_rule
            (notice_no,position,category,item_name,rule_type,verification_status,updated_by,extracted_at,updated_at)
            VALUES ('N1',1,'PRICE','기존 배점','FIXED','REVIEW','PARSER','now','now')""")
        self.db.execute("UPDATE bid_document_content SET text='가항 ③ 업체 참여시: 실적증명서' WHERE attachment_id=2")
        self.db.commit()
        self.db.row_factory = sqlite3.Row
        self.db.execute("PRAGMA query_only=ON")
        item = dict(stage="ELIGIBILITY", submit_to="CONTRACT_DEPT", name="실적증명서",
                    requirement_type="CONDITIONAL", alternative_group=None, validity_note=None,
                    condition_note="가항 ③ 업체 참여시", source_attachment_id=2, source_location="입찰참가자격",
                    source_quote="가항 ③ 업체 참여시: 실적증명서")
        invented = {**item, "source_quote": "원문에 없는 문구"}
        evaluation = {"rows": [row()], "issues": []}
        response = {"id": "response-scores", "status": "completed", "output": [{"content": [
            {"type": "output_text", "text": json.dumps(evaluation)},
        ]}]}
        with (patch.dict("os.environ", {"OPENAI_API_KEY": "mock-key", "OPENAI_MODEL": "mock-model"}),
              patch.object(llm_documents, "call_openai", side_effect=[
                  {**self.llm_response([item, invented]), "id": "response-docs"}, response]) as caller):
            documents = llm_documents.draft_documents(self.db, "N1", full_draft=True)
            scores = llm_evaluation.draft_evaluation(self.db, "N1", full_draft=True)

        self.assertEqual(documents["status"], "needs_review")
        self.assertEqual(documents["original_result"]["items"], [item, invented])
        self.assertEqual(documents["items"], [item])
        self.assertIn("Item 2: Source quote", documents["validation_errors"][0])
        self.assertEqual(documents["response_id"], "response-docs")
        self.assertEqual(documents["attachment_ids"], [1, 2])
        self.assertEqual(scores["status"], "ready")
        self.assertEqual(scores["original_result"], evaluation)
        self.assertEqual(scores["rows"], evaluation["rows"])
        self.assertEqual(scores["response_id"], "response-scores")
        self.assertTrue(scores["document_version"] and scores["prompt_version"])
        doc_input, score_input = [json.loads(call.args[0]["input"][0]["content"]) for call in caller.call_args_list]
        self.assertEqual(doc_input["rule_candidates"][0]["name"], "기존 후보")
        self.assertEqual(score_input["mode"], "FULL")
        self.assertEqual(score_input["existing_rows"][0]["item_name"], "기존 배점")
        self.assertEqual(score_input["review_rows"], [])
        for call in caller.call_args_list:
            self.assertEqual(call.kwargs, {"attempts": 1, "notice_no": "N1"})
        self.assertEqual(self.document_rows()[0][0], "기존 후보")
        self.assertEqual(self.db.execute("SELECT item_name FROM evaluation_rule").fetchone()[0], "기존 배점")

    def test_full_draft_empty_and_failures_are_distinct(self):
        self.db.row_factory = sqlite3.Row
        bad_coverage = self.llm_response([])
        bad_coverage["output"][0]["content"][0]["text"] = '{"covered_attachment_ids":[99],"issues":[],"items":[]}'
        with (patch.dict("os.environ", {"OPENAI_API_KEY": "mock-key"}),
              patch.object(llm_documents, "call_openai", side_effect=[self.llm_response([]), bad_coverage,
                           RuntimeError("OpenAI HTTP 429")]) as caller):
            empty, invalid, failed = [llm_documents.draft_documents(self.db, "N1", full_draft=True)
                                      for _ in range(3)]
            self.db.execute("UPDATE bid_document_content SET read_status='FAILED' WHERE attachment_id=1")
            unavailable = llm_documents.draft_documents(self.db, "N1", full_draft=True)

        self.assertEqual(caller.call_count, 3)
        self.assertEqual((empty["status"], empty["original_result"]["items"]), ("empty", []))
        self.assertEqual((invalid["status"], invalid["original_result"]["covered_attachment_ids"]),
                         ("validation_failed", [99]))
        self.assertEqual((failed["status"], failed["reason"]), ("api_failed", "OpenAI HTTP 429"))
        self.assertEqual((unavailable["status"], unavailable["attachment_ids"]), ("source_unavailable", [2]))

    def test_empty_legacy_document_draft_is_not_saved_as_success(self):
        self.db.execute("INSERT INTO notice_analysis_cache (notice_no, analysis_status) VALUES ('N1','DONE')")
        self.db.row_factory = sqlite3.Row
        with (patch.dict("os.environ", {"OPENAI_API_KEY": "mock-key"}),
              patch.object(llm_documents, "call_openai", return_value=self.llm_response([]))):
            with self.assertRaisesRegex(ValueError, "Model returned no items"):
                llm_documents.draft_documents(self.db, "N1")
