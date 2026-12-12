"""공고 제출서류 규칙 (backend/document_sets.py). 저장·상세 응답은 tests/test_required_documents.py.

    python -m unittest tests.test_document_sets -v
"""
import unittest

from backend import document_sets
from backend.db.init_db import init_db

DISTRIBUTION_NOTICE = """1. 공 사 명 : 지장이설공사
3. 입찰참가자격 : 아래 조건을 모두 충족하는 업체
가. 전기공사업법에 의한 전기공사업 등록업체
나. 당해 공사종류와의 동종실적 보유업체
(1) 공사종류 : □배전저압(내선계기 공사) □배전가공선 □배전지중 □배전활선
(2) 입찰공고일 전일 기준으로 한국전기공사협회에 공시된 최근 10년 이내 1건 실적
4. 현장설명 : 생략"""


class DocumentSetsTest(unittest.TestCase):
    def setUp(self):
        self.db = init_db(":memory:")
        self.addCleanup(self.db.close)
        self.next_id = 1

    def notice(self, no, item_type, licenses=(), qualified=(), criteria=None, items=(), title="공고", price=None,
               notice_text=None):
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
        if notice_text is not None:  # 공고문 (입찰참가자격 조항)
            aid = self.next_id
            self.next_id += 1
            self.db.execute("INSERT INTO bid_attachment (id,notice_no,doc_kind,filename,source,download_status,"
                            "fetched_at,sha256) VALUES (?,?,'NOTICE','공고문.hwp','OPEN_API','SUCCESS','now','n')",
                            (aid, no))
            self.db.execute("INSERT INTO bid_document_content (attachment_id,read_status,text,read_at,rule_extracted) "
                            "VALUES (?,'SUCCESS',?,'now',1)", (aid, notice_text))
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
        by_name = {i["name"]: i for i in r["items"]}  # 받은 문장 그대로, 자격 있으면 내는 서류라 해당시 (영래 12-12)
        self.assertEqual(by_name["제한경쟁입찰자격에 해당하는 변전전문업체 등록 수첩"]["condition"], "해당시")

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

    def test_fire_construction_by_license(self):
        for n, licenses in enumerate((["전문소방시설공사업"], ["일반소방시설공사업(기계)", "일반소방시설공사업(전기)"],
                                      ["전문소방시설공사업", "일반소방시설공사업"])):
            r = self.notice(f"F{n}", "Construction", licenses)
            self.assertEqual((r["mode"], r["type"]["name"], r["type"]["basis"]), ("LIST", "소방시설공사", "공고면허제한"))
            self.assertEqual(len(r["items"]), 13)
        self.assertEqual(self.names(r)[3], "소방시설공사업 면허증 사본")
        item = next(i for i in r["items"] if i["name"] == "가점 필요시 신인도 서류")
        self.assertEqual(item["condition"], "가점 필요시")
        # 다른 면허가 같이 있거나, 소방 감리·설계 용역이면 이 목록이 아니다
        self.assertIsNone(self.notice("G1", "Construction", ["전문소방시설공사업", "전기공사업"])["type"])
        self.assertIsNone(self.notice("G2", "Service", ["일반소방공사감리업(기계)"])["type"])
        self.assertIsNone(self.notice("G3", "Service", ["전문소방시설설계업"])["type"])

    def test_vlf_and_optical_diagnosis_by_title(self):
        eng = ["엔지니어링사업(전기설비)", "기술사사무소(전기전자응용)"]
        r = self.notice("V1", "Service", eng, title="경주 화랑로 지중화공사 VLF 진단용역")
        self.assertEqual((r["mode"], r["type"]["name"], r["type"]["basis"]), ("LIST", "VLF진단", "공고명"))
        self.assertEqual(len(r["items"]), 22)
        self.assertIn("엔지니어링사업자 또는 기술사사무소 신고증", self.names(r))  # 오타(기술삿) 고침
        self.assertEqual(self.notice("V2", "Service", eng, title="26년도 부안지사 VLF진단 단가용역")["type"]["name"],
                         "VLF진단")
        r = self.notice("O1", "Service", eng, title="2027년 영월지사 광학진단용역")
        self.assertEqual((r["type"]["name"], len(r["items"])), ("광학진단", 17))
        self.assertEqual(self.notice("O2", "Service", eng, title="2026년 군산지사 배전설비 광학카메라 진단용역")
                         ["type"]["name"], "광학진단")
        item = next(i for i in r["items"] if i["name"] == "중·소기업 확인서(필요시)")
        self.assertEqual(item["condition"], "필요시")
        # 감리용역은 제목에 VLF 진단이 있어도 이 목록이 아니다
        r = self.notice("S1", "Service", ["감리업(전력전문감리)"],
                        title="VLF 진단 불량 지중케이블 교체 및 직매해소 감리용역(강서양천지사)")
        self.assertEqual(r["type"]["name"], "배전감리")
        self.assertIsNone(self.notice("S2", "Service", [], title="VLF진단 불량케이블 교체공사 감리")["type"])

    def test_supervision_split_by_title(self):
        illegal = "불법하도급 방지 협약서(입찰공고내 붙임파일 양식 참조)"
        both = ["감리업(전력종합감리)", "감리업(전력전문감리)"]
        cases = (("154kV 광석S/S 건설공사 변전 책임감리용역", ["감리업(전력종합감리)"], "송변전감리", "책임"),
                 ("154kV 아산-예산T/L 용량증대 전선교체공사 감리용역(PQ)", ["감리업(전력종합감리)"], "송변전감리", "T/L"),
                 ("고흥 다랑도 #1~#4호 해월철탑 보강공사 감리용역(PQ)", both, "송변전감리", "철탑"),
                 ("신서산S/S 345kV #5Sh.R 불량교체공사 감리용역(PQ)", ["감리업(전력종합감리)"], "송변전감리", "345kV"),
                 ("조도 군도, 손죽도 배전철탑 보수 및 항공등 설치공사 감리용역", both, "송변전감리", "철탑"),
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
        self.assertEqual(shared, {"사업자등록증 사본", "법인등기부등본", "법인 인감증명서 및 사용인감계"})

    def test_application_letter_removed_everywhere(self):  # 입찰참가신청서(공문)은 필수 아님 (영래 12-06)
        lists = list(document_sets.TYPE_LISTS.values()) + [
            i for bands in document_sets.BANDED_LISTS.values() for _f, _b, i in bands if i is not None]
        self.assertFalse([d for items in lists for d in items if "입찰참가신청서" in d["name"]])

    def test_telecom_supervision_by_license_and_band(self):
        licenses = ["기술사사무소(정보통신)", "엔지니어링사업(정보통신)"]
        over = self.notice("N1", "Service", licenses, price=100_000_000)
        under = self.notice("N2", "Service", licenses[:1], price=99_999_999)
        self.assertEqual((over["mode"], over["type"]["name"], over["band"]), ("LIST", "통신공사감리", "추정가격 1억 이상"))
        self.assertEqual((under["mode"], under["band"]), ("LIST", "추정가격 1억 미만"))
        self.assertIn("참여감리원 경력확인서", self.names(over))
        self.assertNotIn("참여감리원 경력확인서", self.names(under))
        self.assertIn("소기업·소상공인 확인서", self.names(under))
        mixed = self.notice("N3", "Service", licenses + ["감리업(전력전문감리)"], price=300_000_000)
        self.assertIsNone(mixed["type"])                              # 다른 면허가 섞이면 아님

    def test_waste_by_title(self):
        r = self.notice("N1", "Service", ["폐기물종합처분업"], title="154kV 이원-도계 T/L 건설 폐기물처리 용역")
        self.assertEqual((r["mode"], r["type"]["name"], r["type"]["basis"]), ("LIST", "폐기물", "공고명"))
        by_name = {i["name"]: i for i in r["items"]}
        self.assertEqual(by_name["그 외 가점 필요시 적격심사기준에서 요구하는 서류"]["condition"], "가점 필요시")

    def test_design_service_needs_design_licenses_only(self):
        design = ["설계업(종합설계)", "설계업(전문설계1종)"]
        r = self.notice("N1", "Service", design, title="남양주 왕숙1지구 배전간선 설치공사 실시설계용역", price=64_916_101)
        self.assertEqual((r["mode"], r["type"]["name"], r["band"]), ("LIST", "실시설계용역", None))  # 금액 구간 없음
        self.assertIn("참여기술인 업무중첩도 확인서(전기기술인협회 발행)", self.names(r))
        self.assertEqual(self.notice("N2", "Service", design, title="변전 실시설계", price=5)["type"], None)  # 용역 없음
        for n, licenses in enumerate((["엔지니어링사업(전기설비)"], ["전문소방시설설계업"],
                                      design + ["측량업(측지측량업)"])):        # 설계업만 있는 게 아니면 아님
            r = self.notice(f"X{n}", "Service", licenses, title="154kV 금산-무주T/L 종단설계 기술검토 용역", price=240_896_538)
            self.assertIsNone(r["type"], licenses)

    def test_design_survey_under_100m_only(self):
        licenses = ["설계업(종합설계)", "측량업(측지측량업)"]
        title = "154kV 금남분기T/L 건설사업 경과지 설계 측량 용역"
        under = self.notice("N1", "Service", licenses, title=title, price=30_200_000)
        self.assertEqual((under["mode"], under["type"]["name"], under["band"]), ("LIST", "설계측량", "추정가격 1억 미만"))
        self.assertIn("면허 등록증", self.names(under))
        for no, price in (("N2", 100_000_000), ("N3", None)):     # 1억 이상·추정가격 없음은 목록 없음
            r = self.notice(no, "Service", licenses, title=title, price=price)
            self.assertEqual((r["type"]["name"], r["mode"]), ("설계측량", "GUIDE"))

    def test_power_tunnel_needs_both_licenses(self):
        title = "무안지역 전기공급시설 전력구공사(운남#2-신장성 해저터널 수직구#1)"
        r = self.notice("N1", "Construction", ["토목공사업", "전기공사업"], title=title)
        self.assertEqual((r["mode"], r["type"]["name"]), ("LIST", "전력구공사"))
        by_name = {i["name"]: i for i in r["items"]}
        self.assertEqual(by_name["(필요 시)신인도 서류"]["condition"], "필요 시")
        self.assertIn("토목공사업 면허 및 등록수첩 사본", by_name)
        r = self.notice("N2", "Service", ["건설엔지니어링업(종합)"], title="전력구공사 감독권한대행 등 건설사업관리용역")
        self.assertIsNone(r["type"])

    def test_distribution_by_experience_clause_and_band(self):
        """전기공사업만 + 제한경쟁 없음 + 공고문 동종실적 조항에 '배전' → 배전공사 목록 (추정가격 구간별, 영래 12-07)"""
        small = self.notice("N1", "Construction", ["전기공사업"], price=200_000_000, notice_text=DISTRIBUTION_NOTICE)
        self.assertEqual((small["mode"], small["type"]["name"], small["type"]["basis"], small["band"]),
                         ("LIST", "배전공사", "공고문 동종실적", "추정가격 1.6억 이상 3억 미만"))
        self.assertIn("배전가공선", small["type"]["matched"])
        self.assertTrue(small["note"].startswith("감독부서 제출서류"))
        by_name = {i["name"]: i for i in small["items"]}
        self.assertEqual(by_name["시공인증서 사본"]["condition"], "택1 ② 시공인증 및 유자격인력 보유로 낼 때")
        self.assertEqual(by_name["(공증 확인 불가 및 추가확인이 필요한 경우)발주처 발급 실적증명서"]["condition"],
                         "택1 ① 동종실적 보유로 낼 때; 공증 확인 불가 및 추가확인이 필요한 경우")
        self.assertEqual({i["group"] for i in small["items"]},
                         {"입찰참가신청 및 기본서류", "입찰참가자격 서류", "적격심사서류", "감독부서 제출서류"})
        mid = self.notice("N2", "Construction", ["전기공사업"], price=300_000_000, notice_text=DISTRIBUTION_NOTICE)
        big = self.notice("N3", "Construction", ["전기공사업"], price=1_000_000_000, notice_text=DISTRIBUTION_NOTICE)
        self.assertEqual((mid["band"], big["band"]), ("추정가격 3억 이상 10억 미만", "추정가격 10억 이상 50억 미만"))
        self.assertNotIn("시공인증서 사본", self.names(mid))                  # 3억 이상은 동종실적만
        self.assertIsNone(next(i for i in mid["items"] if i["name"].startswith("전기공사협회에서 발급한 실적증명서"))
                          ["condition"])
        self.assertIn("전기공사협회에서 발급한 실적증명서(전기공사 실적확인원 서식 제 2호, 한전발주공사)", self.names(big))
        self.assertNotIn("전기공사협회에서 발급한 실적증명서(전기공사 실적확인원 서식 제 2호, 한전발주공사)",
                         self.names(mid))

    def test_distribution_needs_all_conditions(self):
        out = [
            self.notice("N1", "Construction", ["전기공사업"], price=5_000_000_000, notice_text=DISTRIBUTION_NOTICE),
            self.notice("N2", "Construction", ["전기공사업"], price=159_999_999, notice_text=DISTRIBUTION_NOTICE),
        ]
        self.assertEqual([(r["type"]["name"], r["mode"]) for r in out], [("배전공사", "GUIDE")] * 2)  # 목록 없는 구간
        r = self.notice("N3", "Construction", ["전기공사업"], price=200_000_000,
                        notice_text=DISTRIBUTION_NOTICE.replace("□배전저압(내선계기 공사) □배전가공선 □배전지중 □배전활선",
                                                                "변전소 전기공사"))
        self.assertIsNone(r["type"])                                          # 동종실적에 배전 없음
        r = self.notice("N4", "Construction", ["전기공사업"], ["배전활선 유자격"], price=200_000_000,
                        notice_text=DISTRIBUTION_NOTICE)
        self.assertNotEqual((r["type"] or {}).get("name"), "배전공사")        # 제한경쟁입찰자격 있음
        r = self.notice("N5", "Construction", ["전기공사업", "토목공사업"], price=200_000_000,
                        notice_text=DISTRIBUTION_NOTICE)
        self.assertIsNone(r["type"])                                          # 면허가 전기공사업만이 아님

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

    def test_criteria_text_only_gets_no_list(self):
        """게시판 목록 조건은 제한경쟁입찰자격 → 기준서 문구로만 변전·가공송전을 짐작한 공고는 목록 없음 (12-12)"""
        for no, text, kind in (("N1", "추정가격 50억원 미만 변전 건설공사 적격심사기준\n변전전기원 양성실적", "변전"),
                               ("N2", "송전기능인력 양성 및 투입실적", "가공송전")):
            r = self.notice(no, "Construction", ["전기공사업"], criteria=text)
            self.assertEqual((r["type"]["name"], r["type"]["basis"]), (kind, "적격심사기준 문구"))
            self.assertNotEqual(r["mode"], "LIST")
        r = self.notice("N3", "Construction", ["전기공사업"], ["변전전문 변압기2급"])
        self.assertEqual(r["mode"], "LIST")                                # 자격으로 판정하면 그대로 목록

    def test_continuity_test_by_license_and_band(self):
        """도통시험: 공고면허제한 전기공사업 + 제한경쟁 도통시험 유자격, 추정가격 50억 미만만 목록 (게시판 12-12)"""
        q = ["도통시험 유자격 인증업체(규격 : 100mm)"]
        r = self.notice("N1", "Construction", ["전기공사업"], q, price=195_000_000)
        self.assertEqual((r["mode"], r["type"]["name"], r["band"]), ("LIST", "도통시험", "추정가격 50억 미만"))
        self.assertIn("도통시험 유자격 업체 인증서", self.names(r))
        self.assertIn("한전에서 발행한 장비 인증 문서", self.names(r))
        self.assertEqual(len(r["items"]), 11)
        r = self.notice("N2", "Construction", ["전기공사업"], q, price=6_000_000_000)
        self.assertNotEqual(r["mode"], "LIST")                             # 50억 이상은 목록 없음
        r = self.notice("N3", "Service", ["측량업(측지측량업)", "측량업(기타-공공측량업)"], q, price=86_000_000,
                        title="지중화공사 위치탐사 및 도통시험 동시공법")
        self.assertIsNone(r["type"])                                       # 측량업 동시공법 용역은 유형 아님

    def test_distribution_tower_with_overhead_exemption(self):
        """배전철탑: 자격 칸의 '복도체 가공송전선로'는 실적증명 생략 예외 → 공고문·기준서가 배전공사면 배전공사"""
        q = ["복도체 가공송전선로 건설공사"]
        r = self.notice("N1", "Construction", ["전기공사업"], q, price=233_000_000,
                        criteria="배전공사 적격심사기준\n제1조 목적", notice_text="배전공사 전자입찰 공고문\n1. 공 사 명 : 배전철탑 철거공사")
        self.assertEqual((r["mode"], r["type"]["name"], r["band"]), ("LIST", "배전공사", "추정가격 1.6억 이상 3억 미만"))
        r = self.notice("N2", "Construction", ["전기공사업"], q, criteria="가공송전 공사 적격심사기준")
        self.assertEqual(r["type"]["name"], "가공송전")                     # 배전공사 문서가 아니면 그대로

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


if __name__ == "__main__":
    unittest.main()
