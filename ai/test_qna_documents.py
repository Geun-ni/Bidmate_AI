import sqlite3
import unittest
from collections import OrderedDict
from unittest.mock import Mock, patch

from ai import qna
from backend.db.init_db import init_db


class VerifiedDocumentAnswerTest(unittest.TestCase):
    def setUp(self):
        self.db = init_db(":memory:")
        self.addCleanup(self.db.close)
        self.db.row_factory = sqlite3.Row
        self.db.execute("INSERT INTO bid_notice (notice_no,title,api_raw,first_seen_at,updated_at) "
                        "VALUES ('N1','공고','{}','now','now')")
        self.db.execute("""INSERT INTO bid_attachment
            (id,notice_no,doc_kind,filename,source,download_status,fetched_at,sha256)
            VALUES (1,'N1','CRITERIA','기준','OPEN_API','SUCCESS','now','h')""")

    def rows_for(self, updated_by):
        self.db.execute("DELETE FROM required_document_item")
        self.db.execute("""INSERT INTO required_document_item
            (notice_no,position,stage,submit_to,name,requirement_type,verification_status,
             source_attachment_id,source_location,source_quote,updated_by)
            VALUES ('N1',1,'QUALIFICATION','CONTRACT_DEPT','실적증명서','REQUIRED','VERIFIED',
                    1,'제출서류','1. 실적증명서 1부',?)""", (updated_by,))
        return qna.document_rows(self.db, "N1")

    def test_auto_verified_answer_is_hedged_and_carries_ids(self):
        rows = self.rows_for("PARSER")
        answer = qna.verified_document_answer("N1", "실적증명서 제출해야 해?", rows)
        self.assertIn("필수 제출", answer["answer"])
        self.assertIn("사람이 확인하지 않았습니다", answer["answer"])
        self.assertEqual(answer["document_item_ids"], [rows[0]["id"]])
        self.assertTrue(answer["answer_id"])

    def test_user_checked_answer_is_stated_plainly(self):
        rows = self.rows_for("USER")
        answer = qna.verified_document_answer("N1", "실적증명서 제출해야 해?", rows)
        self.assertEqual(answer["answer"].splitlines()[0], "실적증명서: 필수 제출")


class StoredNoticeAnswersTest(unittest.TestCase):
    def setUp(self):
        self.db = init_db(":memory:")
        self.addCleanup(self.db.close)
        self.db.row_factory = sqlite3.Row
        with self.db:
            self.db.execute("""INSERT INTO bid_notice
                (notice_no,title,purchase_type,bid_type,api_raw,first_seen_at,updated_at)
                VALUES ('N1','공고','ConstructionService','QualifiedEval','{}','now','now')""")
        self.caller = Mock(side_effect=AssertionError("Expected a local answer"))

    def answer(self, question):
        return qna.answer(self.db, {"notice_no": "N1", "question": question},
                          {"user_id": "fixture"}, caller=self.caller)

    def test_document_list_returns_all_stages_and_original_conditions(self):
        rows = [
            ("BASIC", 1, "사업자등록증", "REQUIRED", None, None, "VERIFIED"),
            ("ELIGIBILITY", 1, "면허등록증", "REQUIRED", None, None, "VERIFIED"),
            ("QUALIFICATION", 1, "특허증", "CONDITIONAL", "신기술", "가점 신청 시", "VERIFIED"),
            ("QUALIFICATION", 2, "신기술지정증서", "CONDITIONAL", "신기술", "가점 신청 시", "REVIEW"),
            *[("QUALIFICATION", n, f"실적증명서 {n}", "REQUIRED", None, None, "VERIFIED")
              for n in range(3, 8)],
            ("SUPERVISOR", 1, "장비등록증", "REQUIRED", None, None, "VERIFIED"),
        ]
        with self.db:
            self.db.executemany("""INSERT INTO required_document_item (notice_no,stage,position,name,
                requirement_type,alternative_group,condition_note,verification_status,updated_by)
                VALUES ('N1',?,?,?,?,?,?,?,'USER')""", rows)
        result = self.answer("전체 제출서류 목록 알려줘")
        text = result["answer"]
        self.assertEqual(len(result["document_item_ids"]), 10)
        self.assertEqual(text.count("택1 묶음 1 · 조건부 제출"), 2)
        self.assertIn("조건: 가점 신청 시", text)
        self.assertIn("검수 전 · 원문 대조 필요", text)
        for _, _, name, *_ in rows:
            self.assertIn(name, text)
        scoped = self.answer("적격심사 제출서류 전체 알려줘")
        self.assertEqual(len(scoped["document_item_ids"]), 7)
        self.assertNotIn("사업자등록증", scoped["answer"])
        self.caller.assert_not_called()

    def test_verified_document_is_found_at_the_basic_stage(self):
        with self.db:
            self.db.execute("""INSERT INTO required_document_item (notice_no,stage,position,name,
                requirement_type,verification_status,updated_by)
                VALUES ('N1','BASIC',1,'사업자등록증','REQUIRED','VERIFIED','USER')""")
        result = self.answer("사업자등록증 제출해야 해?")
        self.assertEqual(result["answer"], "사업자등록증: 필수 제출")
        self.caller.assert_not_called()

    def test_verified_formula_and_rounding_work_without_indexed_text(self):
        with self.db:
            # USER 산식은 관리자 승인본이라는 이력도 함께 갖는다.
            self.db.execute("""INSERT INTO admin_review
                (notice_no,kind,status,draft,updated_at,published_at,published_source_sha)
                VALUES ('N1','rules','PUBLISHED','[]','now','now','[]')""")  # 첨부 없는 공고의 원문 버전
            self.db.execute("""INSERT INTO evaluation_rule (notice_no,position,category,item_name,rule_type,
                formula,rounding_digits,rounding_mode,verification_status,updated_by,extracted_at,updated_at)
                VALUES ('N1',1,'PRICE','입찰가격','FORMULA','저장한 입찰가격 산식',2,'ROUND',
                        'VERIFIED','USER','now','now')""")
        result = self.answer("입찰가격 산식과 반올림 규칙 알려줘")
        self.assertIn("저장한 입찰가격 산식", result["answer"])
        self.assertIn("소수점 2자리까지 반올림", result["answer"])
        self.assertEqual(result["sources"][0]["field"], "evaluation_rule")
        self.assertIn("저장한 입찰가격 산식", self.answer("이 공고 평가산식 알려줘")["answer"])
        self.assertNotIn("저장한 입찰가격 산식", self.answer("자본금 산식 알려줘")["answer"])
        with self.db:
            self.db.execute("UPDATE evaluation_rule SET verification_status='REVIEW' WHERE notice_no='N1'")
        result = self.answer("입찰가격 산식과 반올림 규칙 알려줘")
        self.assertNotIn("저장한 입찰가격 산식", result["answer"])
        self.caller.assert_not_called()

    def test_participation_combines_srm_or_and_additional_notice_clause(self):
        with self.db:
            self.db.executescript("""
                INSERT INTO bid_restriction_snapshot (notice_no,fetch_status,license_auto_eval_type,fetched_at)
                VALUES ('N1','SUCCESS','Or','now');
                INSERT INTO bid_restriction_category (notice_no,category,fetch_status,item_count,fetched_at)
                VALUES ('N1','LICENSE','SUCCESS',2,'now');
                INSERT INTO bid_restriction_item (notice_no,category,name)
                VALUES ('N1','LICENSE','전기공사업'), ('N1','LICENSE','정보통신공사업');
                INSERT INTO bid_attachment (id,notice_no,doc_kind,filename,source,download_status,fetched_at)
                VALUES (1,'N1','NOTICE','공고문.txt','OPEN_API','SUCCESS','now');
            """)
            self.db.execute("""INSERT INTO bid_document_content (attachment_id,read_status,text,read_at)
                VALUES (1,'SUCCESS',?,'now')""",
                ("3. 입찰참가자격: 다음 조건을 충족해야 한다.\n가. 최근 3년 내 준공 실적 보유\n4. 입찰신청\n마감 후 접수 불가",))
        result = self.answer("이 공고 입찰참가자격 알려줘")
        self.assertIn("하나 이상 충족", result["answer"])
        self.assertIn("다음 조건을 충족해야 한다", result["answer"])
        self.assertIn("최근 3년 내 준공 실적 보유", result["answer"])
        self.assertNotIn("마감 후 접수 불가", result["answer"])
        self.assertEqual(result["sources"][-1]["attachment_id"], 1)
        self.assertIn("본문 2줄", result["sources"][-1]["label"])
        self.caller.assert_not_called()


class DocumentAnswerCallsTest(unittest.TestCase):
    def test_sources_follow_citation_ids_in_answer_order(self):
        first = qna.source("N1", "첫 번째 조항", "document", excerpt="근거 A")
        second = qna.source("N1", "두 번째 조항", "document", excerpt="근거 B")
        evidence = [(ref, ref["excerpt"]) for ref in (first, second)]
        raw = {"status": "completed", "output": [{"content": [{
            "type": "output_text",
            "text": '{"answer":"두 번째 조항 [S2]. 첫 번째 조항 [S1]. 다시 두 번째 조항 [S2].","source_ids":["S1","S2"]}',
        }]}]}
        with (patch.dict("os.environ", {"OPENAI_API_KEY": "fixture-key", "QNA_DAILY_LLM_LIMIT": "1"}),
              patch.object(qna, "load_env"), patch.object(qna, "event"),
              patch.object(qna, "CACHE", OrderedDict())):
            answer = qna.document_answer({"user_id": "test-user"}, "N1", "제출 조건 해석",
                                         evidence, Mock(return_value=raw))
        self.assertEqual(answer["sources"], [second, first])

    def test_new_questions_can_exceed_previous_daily_limit(self):
        raw = {"status": "completed", "output": [{"content": [{
            "type": "output_text", "text": '{"answer":"근거에 따른 답변 [S1]","source_ids":["S1"]}',
        }]}]}
        caller = Mock(return_value=raw)
        ref = qna.source("N1", "적격심사기준", "document", excerpt="실적증명서를 제출한다.")
        evidence = [(ref, ref["excerpt"])]
        user = {"user_id": "test-user"}

        with (patch.dict("os.environ", {"OPENAI_API_KEY": "fixture-key", "QNA_DAILY_LLM_LIMIT": "10"}),
              patch.object(qna, "load_env"), patch.object(qna, "event"),
              patch.object(qna, "CACHE", OrderedDict())):
            for number in range(12):
                answer = qna.document_answer(user, "N1", f"실적증명서 적용 조건 {number}", evidence, caller)
                self.assertEqual(answer["answer"], "근거에 따른 답변 [S1]")
            self.assertEqual(caller.call_count, 12)
            qna.document_answer(user, "N1", "실적증명서 적용 조건 11", evidence, caller)
            self.assertEqual(caller.call_count, 12)
            with patch.dict("os.environ", {"QNA_DAILY_LLM_LIMIT": "0"}):
                answer = qna.document_answer(user, "N1", "실적증명서 적용 조건 13", evidence, caller)
                self.assertIn("비활성화", answer["answer"])
            self.assertEqual(caller.call_count, 12)


if __name__ == "__main__":
    unittest.main()
