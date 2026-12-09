"""입찰가격 산식이 문서에 여러 개일 때 맞는 하나 고르기 (2026-12-04 '산식이 2가지' 7건).

    python -m unittest tests.test_price_formula_pick -v
"""
import unittest

from backend.db.extract_evaluation_rules import extract_notice
from backend.db.init_db import init_db

PASS = "종합평점이 95점 이상인 자를 낙찰자로 결정한다.\n"

# 구간마다 배점표 + 산식이 반복 (E012608425 감리 기준서 형태). 둘째 구간 산식도 '90 - 20×' 로 적혀 있다
REPEATED = PASS + """1. 추정가격 4천만원미만 용역
[표]
심사분야 | 심사항목 | 심 사 요 소 | 배 점 / 한 도 | 비 고
해당용역 / 수행능력 / 【10】 | 이행실적 / 【10】 | ○ 이행실적 | 10 |
입찰가격 / 【 90 】 |  | ○ 입찰가격에 의한 평점 계산(주) | 90 |
합 계 |  |  | 100 |
[표 끝]
(주) 입찰가격 평가산식 = [수식: rm 90~-~20~ TIMES ~ LEFT | ~ LEFT ( {90} over {100} - {입찰가격} over {예정가격} RIGHT ) ~ TIMES ~100~ RIGHT |]
* 입찰가격을 예정가격으로 나눈 결과 소수점 이하의 숫자가 있는 경우에는 소수점 다섯째자리에서 반올림
* 입찰가격이 예정가격이하로서 예정가격의 100분의 90.25이상인 경우의 평점은 85점으로 한다.
* 최저평점은 2점으로 한다.
2. 추정가격 4천만원이상 1억원미만 용역
[표]
심사분야 | 심사항목 | 심 사 요 소 | 배 점 / 한 도 | 비 고
해당용역 / 수행능력 / 【20】 | 이행실적 / 【20】 | ○ 이행실적 | 20 |
입찰가격 / 【 80 】 |  | ○ 입찰가격에 의한 평점 계산(주) | 80 |
합 계 |  |  | 100 |
[표 끝]
(주) 입찰가격 평가산식 = [수식: rm 90~-~20~ TIMES ~ LEFT | ~ LEFT ( {90} over {100} - {입찰가격} over {예정가격} RIGHT ) ~ TIMES ~100~ RIGHT |]
* 입찰가격을 예정가격으로 나눈 결과 소수점 이하의 숫자가 있는 경우에는 소수점 다섯째자리에서 반올림
* 입찰가격이 예정가격이하로서 예정가격의 100분의 90.25이상인 경우의 평점은 75점으로 한다.
* 최저평점은 2점으로 한다.
"""

# 표 칸 하나에 '고시금액 이상 / 미만' 산식이 같이 (등기용역, E012608408 형태)
ONE_CELL = PASS + """[표]
구 분 | 심사분야 | 심 사 항 목 | 배점한도
추정가격 / 5억원 이상 | 추정가격 5억원 미만
Ⅰ. 해당용역 수행능력 | 1.이행실적 | 이행실적비율 | 40 | 30
Ⅱ. 입찰가격 | ※ 입찰가격 계산식 참조 | 60 | 70
합 계 |  | 100 | 100
① 입찰가격 계산식 / 사업예산규모 / 계산식 / 예외사항 / 추정가격 / 고시금액 / 이상 / [수식: BIGCIRC `평점(점)`=`배점한도-`2` TIMES vert ( {90} over {100} - {입찰가격} over {예정가격} ) TIMES 100 vert] / 입찰가격이 예정가격 이하로서 예정가격의 97.5%이상인 경우에는 입찰가격이 예정가격의 97.5%인 경우의 점수로 평가 / 추정가격 / 고시금액 / 미만 / [수식: BIGCIRC `평점(점)=배점한도-4 TIMES vert ( {90} over {100} - {입찰가격} over {예정가격} ) TIMES 100 vert] / 입찰가격이 예정가격 이하로서 예정가격의 93.75%이상인 경우에는 입찰가격이 예정가격의 93.75%인 경우의 점수로 평가 / - 입찰가격을 예정가격으로 나눈 결과 소수점 이하의 숫자가 있는 경우에는 소수점 다섯째자리에서 반올림함. / - 최저평점은 2점으로 함.
[표 끝]
"""


class PriceFormulaPickTest(unittest.TestCase):
    def price_row(self, text, price):
        db = init_db(":memory:")
        self.addCleanup(db.close)
        db.execute("INSERT INTO bid_notice (notice_no, title, presumed_price, item_type, notice_date, api_raw, "
                   "first_seen_at, updated_at) VALUES ('T1', '시험 용역', ?, 'Service', '20261201', '{}', 't', 't')",
                   (price,))
        result = extract_notice(db, "T1", docs=[(None, None, text, "hwp")])
        self.assertNotIn("산식이", " ".join(result["issues"]))
        return next(r for r in result["rows"] if r["category"] == "PRICE")

    def test_formula_right_after_chosen_table(self):
        row = self.price_row(REPEATED, 35_000_000)
        self.assertEqual((row["max_score"], row["parameters"]["cap"]["score"]), (90, 85))

    def test_band_inside_one_cell(self):
        row = self.price_row(ONE_CELL, 200_000_000)
        self.assertEqual((row["max_score"], row["parameters"]["vars"]["계수"]), (70, 4))


if __name__ == "__main__":
    unittest.main()
