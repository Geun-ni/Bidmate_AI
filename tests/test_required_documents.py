"""제출서류 규칙 저장 (backend/collector/analyze_documents.py, LLM 호출 없음) → 공고 상세 응답(required_documents).

    python -m unittest tests.test_required_documents -v
"""
import shutil
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from backend import admin_review, document_sets, notices_api
from backend.collector.analyze_documents import analyze_notice
from backend.db.init_db import DEFAULT_DB_PATH, init_db


@unittest.skipUnless(DEFAULT_DB_PATH.exists(), "수집 DB 없음")
class RequiredDocumentsTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.path = Path(self.tmp) / "t.sqlite3"
        shutil.copy(DEFAULT_DB_PATH, self.path)
        self.db = init_db(self.path)
        self.db.row_factory = sqlite3.Row
        # 공고문·기준서 본문이 다 있는 공고 하나
        self.no = self.db.execute(f"""
            SELECT a.notice_no FROM bid_attachment a JOIN bid_document_content c ON c.attachment_id = a.id
            WHERE c.read_status = 'SUCCESS' AND a.notice_no NOT IN (SELECT n.notice_no FROM bid_notice n WHERE {admin_review.PQ_SQL}) GROUP BY a.notice_no
            HAVING sum(a.doc_kind = 'NOTICE') > 0 AND sum(a.doc_kind = 'CRITERIA') > 0 LIMIT 1""").fetchone()[0]
        self.db.execute("DELETE FROM required_document_item WHERE notice_no=?", (self.no,))
        self.db.execute("DELETE FROM notice_analysis_cache WHERE notice_no=?", (self.no,))
        self.db.commit()

    def tearDown(self):
        self.db.close()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_not_analyzed_yet(self):
        self.assertEqual(notices_api.get_notice(self.db, self.no)["required_documents"],
                         {"status": None, "analyzed_at": None, "band": None, "note": None, "items": [],
                          "under_review": False, "review_reason": None})

    def test_rule_saves_parser_items(self):
        analyze_notice(self.db, self.no)
        docs = notices_api.get_notice(self.db, self.no)["required_documents"]
        self.assertEqual(docs["status"], "DONE")
        self.assertTrue(all(i["updated_by"] == "PARSER" for i in docs["items"]))
        if docs["items"]:
            self.assertTrue({"stage", "name", "requirement_type", "source_quote"} <= docs["items"][0].keys())


class AnalyzeNoticeTest(unittest.TestCase):
    """규칙(document_sets) 결과를 저장하고 DONE. 같은 원문·규칙은 다시 안 돌고, LLM·사람이 넣은 목록은 덮지 않는다"""

    def setUp(self):
        self.db = init_db(":memory:")
        self.addCleanup(self.db.close)
        self.db.row_factory = sqlite3.Row

    def notice(self, no, item_type, licenses=(), qualified=(), criteria=None, items=(), price=None, notice_text=None):
        self.db.execute("INSERT INTO bid_notice (notice_no,title,api_raw,first_seen_at,updated_at,item_type,"
                        "presumed_price,attend_req_close_at,company_id_src,purchase_type,bid_type) "
                        "VALUES (?,'공고','{}','now','now',?,?,'2099-01-01','COM01','ConstructionService',"
                        "'QualifiedEval')", (no, item_type, price))  # 상세는 서비스 범위 공고만 나온다
        for category, names in (("LICENSE", licenses), ("QUALIFIED", qualified)):
            for name in names:
                self.db.execute("INSERT INTO bid_restriction_item (notice_no,category,name) VALUES (?,?,?)",
                                (no, category, name))
        if criteria is not None:
            aid = self.db.execute("INSERT INTO bid_attachment (notice_no,doc_kind,filename,source,download_status,"
                                  "fetched_at,sha256) VALUES (?,'CRITERIA','기준서.hwp','OPEN_API','SUCCESS','now','h1')",
                                  (no,)).lastrowid
            self.db.execute("INSERT INTO bid_document_content (attachment_id,read_status,text,read_at,rule_extracted) "
                            "VALUES (?,'SUCCESS',?,'now',1)", (aid, criteria))
        if notice_text is not None:
            aid = self.db.execute("INSERT INTO bid_attachment (notice_no,doc_kind,filename,source,download_status,"
                                  "fetched_at,sha256) VALUES (?,'NOTICE','공고문.hwp','OPEN_API','SUCCESS','now','n1')",
                                  (no,)).lastrowid
            self.db.execute("INSERT INTO bid_document_content (attachment_id,read_status,text,read_at,rule_extracted) "
                            "VALUES (?,'SUCCESS',?,'now',1)", (aid, notice_text))
        for position, item in enumerate(items, 1):
            self.db.execute("INSERT INTO evaluation_rule (notice_no,position,category,item_name,rule_type,"
                            "verification_status,updated_by,extracted_at,updated_at) "
                            "VALUES (?,?,'BONUS',?,'TABLE','REVIEW','PARSER','','')", (no, position, item))
        self.db.commit()

    def rows(self, no):
        return [dict(r) for r in self.db.execute("SELECT * FROM required_document_item WHERE notice_no=? "
                                                 "ORDER BY stage, position", (no,))]

    def docs(self, no):
        return notices_api.get_notice(self.db, no)["required_documents"]

    def test_list_saved_verified_with_details_and_band(self):
        self.notice("N1", "Construction", ["전기공사업"], ["지중송전 협력회사"], price=6_000_000_000)
        self.assertEqual(analyze_notice(self.db, "N1")["mode"], "LIST")
        docs = self.docs("N1")
        self.assertEqual((docs["status"], docs["band"]), ("DONE", "추정가격 50억 이상"))
        rows = self.rows("N1")
        self.assertTrue(all(r["verification_status"] == "VERIFIED" and r["updated_by"] == "PARSER" for r in rows))
        self.assertEqual({r["stage"] for r in rows}, {"BASIC", "QUALIFICATION"})
        names = [r["name"] for r in rows]
        parent = names.index("지중송전접속원 양성실적 서류")
        self.assertEqual(names[parent + 1:parent + 3],
                         ["교육기관에서 발급한 교육수료증(또는 교육확인서)", "국민연금 가입자 가입증명"])  # 세부 서류는 따로
        detail = rows[parent + 1]
        self.assertEqual((detail["requirement_type"], detail["condition_note"]),
                         ("REQUIRED", "지중송전접속원 양성실적 서류 세부 서류"))
        bonus = next(r for r in rows if r["name"] == "가점 필요시 신인도 서류")
        self.assertEqual((bonus["requirement_type"], bonus["condition_note"]), ("CONDITIONAL", "가점 필요시"))

    def test_distribution_stages_and_supervisor_dept(self):
        from tests.test_document_sets import DISTRIBUTION_NOTICE
        self.notice("N1", "Construction", ["전기공사업"], price=200_000_000, notice_text=DISTRIBUTION_NOTICE)
        self.assertEqual(analyze_notice(self.db, "N1")["mode"], "LIST")
        rows = self.rows("N1")
        self.assertEqual({r["stage"] for r in rows}, {"BASIC", "ELIGIBILITY", "QUALIFICATION", "SUPERVISOR"})
        self.assertEqual({r["submit_to"] for r in rows if r["stage"] == "SUPERVISOR"}, {"SUPERVISOR_DEPT"})
        self.assertEqual({r["submit_to"] for r in rows if r["stage"] != "SUPERVISOR"}, {"CONTRACT_DEPT"})
        cert = next(r for r in rows if r["name"] == "시공인증서 사본")
        self.assertEqual((cert["stage"], cert["requirement_type"]), ("ELIGIBILITY", "CONDITIONAL"))
        self.assertEqual(self.docs("N1")["band"], "추정가격 1.6억 이상 3억 미만")

    def test_list_note_and_telecom_stage(self):
        self.notice("N1", "Service", ["감리업(전력전문감리)"])
        self.notice("N2", "Construction", ["정보통신공사업"])
        analyze_notice(self.db, "N1")
        analyze_notice(self.db, "N2")
        self.assertTrue(self.docs("N1")["note"].startswith("상기 서류 목록은 참고사항"))
        self.assertEqual({r["stage"] for r in self.rows("N2")}, {"QUALIFICATION"})   # 구분 없는 목록

    def test_evaluation_saved_with_evidence(self):
        text = "가. 시공실적은 전기공사 시공실적 및 당해공사 시공실적 증명서로 한다."
        self.notice("N1", "Construction", ["건축공사업"], criteria=text, items=["시공경험"])
        self.assertEqual(analyze_notice(self.db, "N1")["mode"], "EVALUATION")
        (row,) = self.rows("N1")
        self.assertEqual((row["name"], row["verification_status"], row["source_quote"], row["source_location"]),
                         ("시공실적 증명서", "REVIEW", text, "기준서.hwp:1"))
        self.assertEqual(row["source_sha256"], "h1")

    def test_guide_done_without_items(self):
        self.notice("N1", "Service", ["세탁업"], criteria="제1조 목적")
        self.assertEqual(analyze_notice(self.db, "N1"), {"status": "done", "saved": 0, "mode": "GUIDE"})
        self.assertEqual((self.docs("N1")["status"], self.docs("N1")["items"]), ("DONE", []))

    def test_same_source_and_rules_skipped_rules_change_reruns(self):
        self.notice("N1", "Construction", ["정보통신공사업"])
        analyze_notice(self.db, "N1")
        self.assertEqual(analyze_notice(self.db, "N1"), {"status": "already_processed"})
        with mock.patch.object(document_sets, "RULES_VERSION", "next"):
            self.assertEqual(analyze_notice(self.db, "N1")["status"], "done")

    def test_old_parser_rows_replaced(self):
        self.notice("N1", "Construction", ["정보통신공사업"])
        self.db.execute("INSERT INTO required_document_item (notice_no,stage,position,name,requirement_type,"
                        "updated_by,verification_status) VALUES ('N1','QUALIFICATION',1,'옛 규칙 서류','REQUIRED',"
                        "'PARSER','REVIEW')")
        self.db.commit()
        analyze_notice(self.db, "N1")
        self.assertNotIn("옛 규칙 서류", [r["name"] for r in self.rows("N1")])

    def test_llm_or_user_list_kept(self):
        self.notice("N1", "Construction", ["정보통신공사업"])
        self.db.execute("INSERT INTO required_document_item (notice_no,stage,position,name,requirement_type,"
                        "updated_by,verification_status) VALUES ('N1','BASIC',1,'관리자가 넣은 서류','REQUIRED',"
                        "'USER','VERIFIED')")
        self.db.commit()
        self.assertEqual(analyze_notice(self.db, "N1"), {"status": "kept"})
        self.assertEqual([r["name"] for r in self.rows("N1")], ["관리자가 넣은 서류"])


if __name__ == "__main__":
    unittest.main()
