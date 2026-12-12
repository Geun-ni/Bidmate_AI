"""PQ(사전심사) 공고: 참가자격은 그대로, 배점·점수·필요서류는 안내만, 관리자 검토·AI 초안 대상에서 뺀다.

    python -m unittest tests.test_pq -v
"""
import sqlite3
import unittest

from backend import admin_review, notices_api, scoring
from backend.db.init_db import init_db

PQ = "154kV 북과천변전소 토건공사 건설사업관리용역(PQ,SOQ)"


class PqTest(unittest.TestCase):
    def setUp(self):
        self.db = init_db(":memory:")
        self.db.row_factory = sqlite3.Row  # 서버 연결과 같게
        self.addCleanup(self.db.close)
        for no, title in (("P1", PQ), ("P2", "책임감리용역PQ"), ("N1", "일반 배전공사")):
            self.db.execute("""INSERT INTO bid_notice (notice_no, title, company_id_src, purchase_type, bid_type,
                api_raw, first_seen_at, updated_at, attend_req_close_at)
                VALUES (?, ?, 'COM01', 'ConstructionService', 'QualifiedEval', '{}', '', '', '2099-01-01 18:00:00')""",
                            (no, title))
            # 배점 2개만 뽑힌 상태 (가격 70, 수행능력 30) + 규칙 제출서류 1개
            for pos, (cat, name, score) in enumerate((("PRICE", "입찰가격", 70), ("PERFORMANCE", "당해용역수행능력", 30)), 1):
                self.db.execute("INSERT INTO evaluation_rule (notice_no,position,category,item_name,rule_type,max_score,"
                                "verification_status,updated_by,extracted_at,updated_at) "
                                "VALUES (?,?,?,?,'TABLE',?,'REVIEW','PARSER','','')", (no, pos, cat, name, score))
            self.db.execute("INSERT INTO required_document_item (notice_no,stage,submit_to,position,name,requirement_type,"
                            "verification_status,updated_by) VALUES (?,'BASIC','CONTRACT_DEPT',1,'사업자등록증 사본',"
                            "'REQUIRED','REVIEW','PARSER')", (no,))
            self.db.execute("INSERT INTO bid_attachment (notice_no,doc_kind,filename,source,download_status,fetched_at) "
                            "VALUES (?,'CRITERIA','기준서.hwp','SRM_FALLBACK','SUCCESS','now')", (no,))
        self.db.commit()

    def test_detail_hides_evaluation_and_documents(self):
        notice = notices_api.get_notice(self.db, "P1")
        self.assertTrue(notice["is_pq"])
        self.assertEqual(notice["required_documents"]["items"], [])
        self.assertEqual(notice["required_documents"]["note"], notices_api.PQ_MESSAGE)
        self.assertFalse(notice["required_documents"]["under_review"])
        ev = notices_api.get_evaluation(self.db, "P2")
        self.assertEqual((ev["rules"], ev["reason"], ev["pq"]), ([], notices_api.PQ_MESSAGE, True))
        self.assertEqual(scoring.calculate(self.db, "P1", {})["reason"], notices_api.PQ_MESSAGE)
        # 저장된 값은 지우지 않는다
        self.assertEqual(self.db.execute("SELECT count(*) FROM evaluation_rule WHERE notice_no='P1'").fetchone()[0], 2)
        # 일반 공고도 부분 추출 산식은 검토 전 공개하지 않는다.
        self.assertFalse(notices_api.get_notice(self.db, "N1")["is_pq"])
        self.assertEqual(notices_api.get_evaluation(self.db, "N1")["rules"], [])
        self.assertTrue(notices_api.get_evaluation(self.db, "N1")["under_review"])

    def test_pq_by_notice_header(self):
        """공고명에 PQ 가 없어도 공고문 첫 줄 공고 종류 칸에 PQ 가 있으면 PQ ('전자공개입찰 공고문[용역, PQ]')"""
        for no, head in (("N1", "전자공개입찰 공고문[용역, PQ]"), ("P1", "용역 전자입찰 공고문[PQ + SOQ]")):
            aid = self.db.execute("INSERT INTO bid_attachment (notice_no,doc_kind,filename,source,download_status,fetched_at) "
                                  "VALUES (?,'NOTICE','공고문.hwp','SRM_FALLBACK','SUCCESS','now')", (no,)).lastrowid
            self.db.execute("INSERT INTO bid_document_content (attachment_id,read_status,text,read_at) "
                            "VALUES (?,'SUCCESS',?,'now')", (aid, f"\n {head}\n1. 용역명 : 변전 설계용역"))
        self.db.commit()
        self.assertTrue(notices_api.is_pq(self.db, "N1"))
        self.assertTrue(notices_api.get_notice(self.db, "N1")["is_pq"])
        self.assertEqual(notices_api.get_notice(self.db, "N1")["required_documents"]["items"], [])
        # 본문 중간의 'PQ' 는 판정에 안 쓴다 (첫 줄 공고 종류 칸만)
        aid = self.db.execute("INSERT INTO bid_attachment (notice_no,doc_kind,filename,source,download_status,fetched_at) "
                              "VALUES ('P2','NOTICE','공고문.hwp','SRM_FALLBACK','SUCCESS','now')").lastrowid
        self.db.execute("UPDATE bid_notice SET title='일반 감리용역' WHERE notice_no='P2'")
        self.db.execute("INSERT INTO bid_document_content (attachment_id,read_status,text,read_at) "
                        "VALUES (?,'SUCCESS','전자입찰 공고문\n3. 사업수행능력(PQ) 신청 [PQ]','now')", (aid,))
        self.db.commit()
        self.assertFalse(notices_api.is_pq(self.db, "P2"))

    def test_pq_not_in_admin_review(self):
        admin = {"is_admin": True}
        self.db.execute("DELETE FROM evaluation_rule")
        for no in ("P1", "N1"):  # 이미 검토를 시작한 PQ 공고도 목록에서 뺀다
            self.db.execute("INSERT INTO admin_review (notice_no, kind, status, draft, updated_at) "
                            "VALUES (?, 'rules', 'DRAFT', '[]', '')", (no,))
        self.db.commit()
        nos = [r["notice_no"] for r in admin_review.list_reviews(self.db, admin, "rules")["reviews"]]
        self.assertEqual(nos, ["N1"])


if __name__ == "__main__":
    unittest.main()
