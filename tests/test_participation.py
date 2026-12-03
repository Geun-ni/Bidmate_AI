"""공고문 입찰참가자격 조항 원문 추출 (이슈 #51 1단계).

    python -m unittest tests.test_participation -v
"""
import unittest

from backend.participation import extract

NOTICE = """1. 공 사 명 : 배전공사
2. 공사개요
3. 입찰참가자격 등 : 다음의 조건을 모두 갖춘 업체
가. 전기공사업 등록업체
나. 소기업·소상공인 확인서를 소지한 업체
○ 확인서가 확인되지 않을 경우 입찰참가자격이 없습니다.
- 제출 마감일부터 5일 이내에 확인이 되지 않는 경우
다. 경기도 내에 본점소재지를 두고 있는 업체
라. 공동도급에 관한 사항 : 해당사항 없음
4. 현장설명 : 생략함
5. 입찰참가신청
가. 신청방법 : 한전전자조달시스템"""


class ParticipationTest(unittest.TestCase):
    def test_section_items(self):
        r = extract(NOTICE)
        self.assertEqual((r["section"], r["intro"], r["start_line"], r["end_line"]), (3, "다음의 조건을 모두 갖춘 업체", 3, 9))
        self.assertEqual([i["label"] for i in r["items"]], ["가", "나", "다", "라"])
        self.assertIn("5일 이내", r["items"][1]["text"])                 # ○ · - 줄은 앞 항목에 붙음
        self.assertNotIn("신청방법", " ".join(i["text"] for i in r["items"]))  # 다음 조항(5.)의 가. 는 안 들어감

    def test_other_headings_and_markers(self):
        r = extract("1. 공사명\n3. 입찰 참가요건 : 아래 ①, ② 중 1개\n① 전기공사업\n② 토목공사업\n※ 공동도급 가능\n4. 현장설명")
        self.assertEqual([i["label"] for i in r["items"]], ["①", "②", "※"])
        self.assertIsNone(extract("1. 용역명\n3. 사업수행능력(PQ) 신청\n4. 현장설명"))
