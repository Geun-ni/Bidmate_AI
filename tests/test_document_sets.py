"""공고 기본 제출서류 (backend/document_sets.py → 공고 상세 default_documents).

    python -m unittest tests.test_document_sets -v
"""
import unittest

from backend import document_sets, notices_api
from backend.db.init_db import init_db


class DocumentSetsTest(unittest.TestCase):
    def setUp(self):
        self.db = init_db(":memory:")
        self.addCleanup(self.db.close)
        self.next_id = 1

    def notice(self, no, item_type, licenses=(), qualified=(), criteria=None, items=(), title="공고", price=None):
        self.db.execute("INSERT INTO bid_notice (notice_no,title,api_raw,first_seen_at,updated_at,item_type,"
                        "presumed_price) VALUES (?,?,'{}','now','now',?,?)", (no, title, item_type, price))
        for category, names in (("LICENSE", licenses), ("QUALIFIED", qualified)):
            for name in names:
                self.db.execute("INSERT INTO bid_restriction_item (notice_no,category,name) VALUES (?,?,?)",
                                (no, category, name))
        if criteria is not None:
            aid = self.next_id
            self.next_id += 1
            self.db.execute("INSERT INTO bid_attachment (id,notice_no,doc_kind,filename,source,download_status,"
                            "fetched_at,sha256) VALUES (?,?,'CRITERIA','기준서.hwp','OPEN_API','SUCCESS','now','h')",
                            (aid, no))
            self.db.execute("INSERT INTO bid_document_content (attachment_id,read_status,text,read_at,rule_extracted) "
                            "VALUES (?,'SUCCESS',?,'now',1)", (aid, criteria))
        for position, item in enumerate(items, 1):
            self.db.execute("INSERT INTO evaluation_rule (notice_no,position,category,item_name,rule_type,"
                            "verification_status,updated_by,extracted_at,updated_at) "
                            "VALUES (?,?,'BONUS',?,'TABLE','REVIEW','PARSER','','')", (no, position, item))
        self.db.commit()
        return document_sets.for_notice(self.db, no)

    def names(self, result):
        return [i["name"] for i in result["items"]]

    # 1. 목록 4개
    def test_overhead_list_by_qualification(self):
        r = self.notice("N1", "Construction", ["전기공사업"], ["복도체 가공송전선로 건설공사"])
        self.assertEqual((r["mode"], r["type"]["name"], r["type"]["basis"]), ("LIST", "가공송전", "제한경쟁입찰자격"))
        self.assertEqual(r["type"]["matched"], "복도체 가공송전선로 건설공사")
        self.assertIn("제한경쟁입찰자격에 해당하는 변전전문업체 등록 수첩", self.names(r))  # 받은 문장 그대로 (확인 예정)

    def test_conditions_and_alternatives_kept(self):
        r = self.notice("N1", "Construction", ["전기공사업"], ["복도체 가공송전선로 건설공사"])
        by_name = {i["name"]: i for i in r["items"]}
        self.assertEqual(by_name["(가점 필요시) 송전기능인력 양성 및 투입실적 관련 서류"]["condition"], "가점 필요시")
        self.assertEqual(by_name["가점 필요시 신인도 서류"]["condition"], "가점 필요시")
        self.assertIn("필수장비 관련 한전 발행 보유확인서 또는 장비 제작사와 체결한 임대계약서", by_name)
        self.assertIn("배치기술자 경력확인서 또는 경력증명서", by_name)
        self.assertEqual({i["group"] for i in r["items"]}, {"입찰참가신청 및 기본서류", "적격심사서류"})

    def test_substation_details_kept(self):
        r = self.notice("N1", "Construction", ["전기공사업"], ["변전전문 변압기2급"])
        item = next(i for i in r["items"] if i["name"].startswith("변전전기원"))
        self.assertEqual(len(item["details"]), 3)

    def test_telecom_and_supervision_by_license(self):
        r = self.notice("N1", "Construction", ["정보통신공사업"])
        self.assertEqual((r["mode"], r["type"]["name"], r["type"]["basis"]), ("LIST", "정보통신", "공고면허제한"))
        self.assertIn("(가점평가필요시)일자리창출 우대가점 증빙서류", self.names(r))
        r = self.notice("N2", "Service", ["감리업(전력전문감리)"])
        self.assertEqual(r["type"]["name"], "배전감리")
        item = next(i for i in r["items"] if i["name"] == "소기업·소상공인 확인서")
        self.assertEqual(item["condition"], "1억 이상일 시 소기업소상공인확인서 중소기업으로 변경")

    def test_supervision_split_by_title(self):
        illegal = "불법하도급 방지 협약서(입찰공고내 붙임파일 양식 참조)"
        both = ["감리업(전력종합감리)", "감리업(전력전문감리)"]
        cases = (("154kV 광석S/S 건설공사 변전 책임감리용역", ["감리업(전력종합감리)"], "송변전감리", "책임"),
                 ("154kV 아산-예산T/L 용량증대 전선교체공사 감리용역(PQ)", ["감리업(전력종합감리)"], "송변전감리", "T/L"),
                 ("고흥 다랑도 #1~#4호 해월철탑 보강공사 감리용역(PQ)", both, "송변전감리", "철탑"),
                 ("신서산S/S 345kV #5Sh.R 불량교체공사 감리용역(PQ)", ["감리업(전력종합감리)"], "송변전감리", "345kV"),
                 ("조도 군도, 손죽도 배전철탑 보수 및 항공등 설치공사 감리용역", both, "배전감리", None),
                 ("문경S/S 모곡D/L 일반 1회선 신설공사 감리용역", ["감리업(전력종합감리)"], "배전감리", None),
                 ("154kV 군산 배전 감리용역", ["감리업(전력전문감리)"], "배전감리", None))  # 154kV 는 기준 아님
        for n, (title, licenses, kind, matched) in enumerate(cases):
            r = self.notice(f"N{n}", "Service", licenses, title=title)
            self.assertEqual((r["mode"], r["type"]["name"]), ("LIST", kind), title)
            if kind == "송변전감리":
                self.assertEqual((r["type"]["basis"], r["type"]["matched"]), ("공고명", matched))
            self.assertEqual(illegal in self.names(r), kind == "배전감리", title)  # 송변전감리만 협약서 뺌
        transmission, distribution = self.notice("T", "Service", both, title="책임감리"), self.notice("D", "Service", both)
        self.assertEqual(len(distribution["items"]) - len(transmission["items"]), 1)

    def test_common_documents_shared_in_lists(self):
        overhead = self.notice("N1", "Construction", ["전기공사업"], ["복도체 가공송전선로 건설공사"])
        supervision = self.notice("N2", "Service", ["감리업(전력전문감리)"])
        shared = {i["name"] for i in overhead["items"] if i.get("common")} & \
                 {i["name"] for i in supervision["items"] if i.get("common")}
        self.assertEqual(shared, {"입찰참가신청서(공문)", "사업자등록증 사본", "법인등기부등본",
                                  "법인 인감증명서 및 사용인감계"})

    def test_underground_list_by_price_band(self):
        q = ["지중송전 협력회사"]
        under = self.notice("N1", "Construction", ["전기공사업"], q, price=4_999_999_999)
        edge = self.notice("N2", "Construction", ["전기공사업"], ["345kV 지중송전 시공 전문회사"], price=5_000_000_000)
        self.assertEqual((under["mode"], under["type"]["name"], under["band"]), ("LIST", "지중송전", "추정가격 50억 미만"))
        self.assertEqual((edge["mode"], edge["band"]), ("LIST", "추정가격 50억 이상"))   # 딱 50억은 이상
        self.assertIn("적격심사 요청 공문(서식 1)", self.names(under))
        self.assertNotIn("실적 증명서(양식 1)", self.names(under))
        self.assertIn("실적 증명서(양식 1)", self.names(edge))
        self.assertIn("적격심사 종합득점 집계표(양식 4), 적격심사 제출 서류 목록표", self.names(edge))
        for r in (under, edge):
            by_name = {i["name"]: i for i in r["items"]}
            self.assertEqual(by_name["지중송전접속원 양성실적 서류"]["details"],
                             ["교육기관에서 발급한 교육수료증(또는 교육확인서)", "국민연금 가입자 가입증명"])
            self.assertIn("발주기관이 발급하는 준공실적 증명서 또는 기성실적증명서", by_name)   # A 또는 B 그대로
            self.assertIn("부정당제재 사실여부 확인서(공고일로부터 최근 2년간)", by_name)       # 공통 문구와 달라 따로
            self.assertEqual(by_name["가점 필요시 신인도 서류"]["condition"], "가점 필요시")

    def test_underground_without_price_or_qualification(self):
        r = self.notice("N1", "Construction", ["전기공사업"], ["지중송전 협력회사"])        # 추정가격 없음
        self.assertNotEqual(r["mode"], "LIST")
        r = self.notice("N2", "Construction", ["전기공사업"], criteria="HVDC 지중송전 위탁정비공사 적격심사기준",
                        price=1_000_000_000)                                       # 자격 아닌 기준서 문구 판정
        self.assertEqual(r["type"]["name"], "지중송전")
        self.assertNotEqual(r["mode"], "LIST")

    def test_type_by_criteria_text(self):
        r = self.notice("N1", "Construction", ["전기공사업"], criteria="제1조 지중송전 공사 적격심사기준")
        self.assertEqual((r["type"]["name"], r["type"]["basis"]), ("지중송전", "적격심사기준 문구"))
        self.assertNotEqual(r["mode"], "LIST")                    # 지중송전 목록은 아직 없음

    # 2. 심사항목 보완
    def test_evaluation_documents_need_own_evidence(self):
        text = "가. 시공실적은 기준 제4조에 의한 전기공사 시공실적 및 당해공사 시공실적 증명서로 한다."
        r = self.notice("N1", "Construction", ["건축공사업"], criteria=text, items=["시공경험", "유동비율"])
        self.assertEqual(r["mode"], "EVALUATION")
        self.assertEqual(self.names(r), ["시공실적 증명서"])          # 신용평가등급 확인서는 원문에 없어 안 붙음
        evidence = r["items"][0]["evidence"]
        self.assertEqual((evidence["notice_no"], evidence["location"]), ("N1", "기준서.hwp:1"))
        self.assertEqual(evidence["quote"], text)
        self.assertEqual(r["items"][0]["evaluation_items"], ["시공경험"])

    def test_evaluation_on_request_kept(self):
        text = "3. 기술용역이행 실적증명서 1부 (필요시 제출, 별지 제3호 서식)"
        r = self.notice("N1", "Service", ["엔지니어링사업"], criteria=text, items=["가. 유사실적"])
        self.assertEqual(r["items"][0]["condition"], "필요시 제출 (원문)")

    def test_evaluation_other_context_not_used(self):
        text = "다. 재정상태는 협회가 발행한 공사감리용역수행현황확인서 또는 재정상태 검토보고서 제출"
        r = self.notice("N1", "Service", ["엔지니어링사업"], criteria=text, items=["유사용역수행실적"])
        self.assertEqual(r["mode"], "GUIDE")                      # 다른 항목 문장은 근거로 안 씀

    def test_evaluation_condition(self):
        text = "- 안전보건경영시스템 인증은 인증기관의 장이 발급한 ‘안전보건경영시스템 인증실적 증명서’를 제출하여야 한다."
        r = self.notice("N1", "Service", ["엔지니어링사업"], criteria=text, items=["안전보건경영시스템 인증을"])
        self.assertEqual(r["items"][0]["condition"], "가점 필요시")

    # 3. 안내만
    def test_evaluation_without_match_is_guide(self):
        r = self.notice("N1", "Service", ["측량업"], criteria="제1조 목적", items=["유동비율", "신인도"])
        self.assertEqual((r["mode"], r["items"]), ("GUIDE", []))
        self.assertTrue(r["guide"])

    def test_no_evaluation_is_guide(self):
        r = self.notice("N1", "Service", ["폐기물처리업"])
        self.assertEqual((r["mode"], r["type"], r["items"]), ("GUIDE", None, []))

    def test_service_gets_no_electric_documents(self):
        text = "1. 일반용역이행실적증명서 1부(별지 제3호 서식)"
        r = self.notice("N1", "Service", ["폐기물처리업"], criteria=text, items=["이행실적"])
        self.assertEqual(self.names(r), ["일반용역이행실적증명서"])
        self.assertFalse(set(self.names(r)) & set(document_sets.COMMON.values()))

    def test_in_notice_detail(self):
        import sqlite3
        self.notice("N1", "Construction", ["정보통신공사업"])
        self.db.execute("UPDATE bid_notice SET company_id_src='COM01', purchase_type='ConstructionService', "
                        "bid_type='QualifiedEval'")                # 서비스 범위 공고만 상세가 나온다
        self.db.row_factory = sqlite3.Row                         # 상세 API 는 Row 로 연결해 쓴다
        self.assertEqual(notices_api.get_notice(self.db, "N1")["default_documents"]["mode"], "LIST")


if __name__ == "__main__":
    unittest.main()
