"""공고 제출서류 규칙. backend/collector/analyze_documents.py 가 결과를 required_document_item 에 저장하고,
공고 상세 응답 required_documents 로 나간다.

공고마다 아래 셋 중 하나로 정한다.
1. LIST: 공사 종류를 판정했고 그 종류의 목록(기획 검수 목록)이 있으면 그 목록을 그대로 준다.
   지중송전·통신공사감리처럼 추정가격 구간마다 목록이 다르면 구간을 band 로 같이 준다.
   목록 조건은 게시판대로 공고면허제한·제한경쟁입찰자격·공고명이다. 적격심사기준 문구로만 종류를 짐작한 공고는
   목록을 주지 않는다 (아래 2·3, 제출서류 AI 초안 대상).
2. EVALUATION: 목록이 없으면 배점표(evaluation_rule) 심사항목 중, 그 공고 적격심사기준 원문에 증빙서류 문구가 실제로
   있는 것만 준다. 서류마다 원문 근거(공고번호·파일·줄·문장)를 붙인다.
3. GUIDE: 둘 다 아니면 서류 없이 "적격심사기준 확인" 안내만 준다.

목록의 서류명·구분·조건(가점 필요시, A 또는 B 등)은 받은 문장 그대로 둔다. 여러 목록이 같은 문장으로 쓰는 서류는
COMMON 한 곳에 두고 목록에서 가져다 쓴다. 공통 서류는 목록 안에서만 쓰고, 목록이 없는 공고(용역 등)에 따로 붙이지 않는다.
"""
import re

from backend import participation

RULES_VERSION = "2026-12-12.3"  # 목록·판정 규칙을 바꾸면 올린다 → 저장된 공고를 다시 분석한다

GUIDE = "그 밖에 필요한 서류는 공고의 적격심사기준과 입찰공고문을 직접 확인하세요."

BASIC, QUALIFY = "입찰참가신청 및 기본서류", "적격심사서류"
ELIGIBLE, SUPERVISOR = "입찰참가자격 서류", "감독부서 제출서류"  # 배전공사 목록에만 있음


def doc(group, name, condition=None, details=None):
    item = {"group": group, "name": name, "condition": condition, "source": "TYPE_LIST"}
    if details:
        item["details"] = details
    return item


# 여러 목록이 같은 문장으로 쓰는 서류
COMMON = {
    "사업자등록증": "사업자등록증 사본",
    "등기부": "법인등기부등본",
    "인감": "법인 인감증명서 및 사용인감계",
    "전기공사업면허": "전기공사업 면허 및 등록수첩 사본",
    "변전전문수첩": "제한경쟁입찰자격에 해당하는 변전전문업체 등록 수첩",
    "전기기술자": "전기기술자 보유증명서",
    "실적5년": "실적증명확인서(5년)",
    "경영상태": "경영상태 확인서류",
    "부정당": "부정당제재 사실여부 확인서(입찰공고일 기준 최근 2년간)",
    "산재": "산재요양승인/반려여부 확인서 및 사업개시 사업장 현황",
    "신인도": "가점 필요시 신인도 서류",
    "중소기업": "중·소기업 확인서(필요시)",
    "그외": "그 외 적격심사기준에서 요구하는 서류",
}


def common(group, key, condition=None):
    return {**doc(group, COMMON[key], condition), "common": True}


# 전기공사업 송변전 공사 두 목록이 같이 쓰는 앞·뒤 부분
ELECTRIC_BASIC = [common(BASIC, k) for k in ("사업자등록증", "등기부", "인감", "전기공사업면허")] + [
    common(BASIC, "변전전문수첩", "해당시")]  # 공고에 제한경쟁입찰자격이 있으면 그 자격 등록 증빙 (영래 12-12)
ELECTRIC_TAIL = [common(QUALIFY, "경영상태"), common(QUALIFY, "부정당"), common(QUALIFY, "산재"),
                 common(QUALIFY, "신인도", "가점 필요시")]

TYPE_LISTS = {
    "가공송전": ELECTRIC_BASIC + [
        common(QUALIFY, "전기기술자"),
        common(QUALIFY, "실적5년"),
        doc(QUALIFY, "가공송전선로 공사 준공실적 증명서(10년)"),
        doc(QUALIFY, "필수장비 관련 한전 발행 보유확인서 또는 장비 제작사와 체결한 임대계약서"),
        doc(QUALIFY, "배치기술자 경력확인서 또는 경력증명서"),
        doc(QUALIFY, "배치기술자 국민연금 가입자 가입증명 또는 고용보험 가입통지서"),
        doc(QUALIFY, "(가점 필요시) 송전기능인력 양성 및 투입실적 관련 서류", "가점 필요시"),
    ] + ELECTRIC_TAIL,
    "변전": ELECTRIC_BASIC + [
        common(QUALIFY, "전기기술자"),
        common(QUALIFY, "실적5년"),
        doc(QUALIFY, "변전전기원 양성 또는 보유실적 확인가능 서류", details=[
            "대한전기협회에서 발급한 양성실적 확인서",
            "대한전기협회에서 발급한 자격증명서 또는 자격증 사본",
            "국민연금 가입자 가입증명"]),
    ] + ELECTRIC_TAIL,
    "정보통신": [doc("제출서류", name, condition) for name, condition in (
        ("사업자등록증 사본", None),
        ("정보통신공사업 면허증 사본", None),
        ("법인등기부등본 원본", None),
        ("최근 5개년 정보통신공사 실적확인서(한국정보통신공사협회 발급)", None),
        ("경영상태 확인서류(2025년)", None),
        ("법인인감증명서 및 사용인감계 원본", None),
        ("정보통신기술자 보유 확인서(협회발행)", None),
        ("부정당제재 사실여부 확인서", None),
        ("행정처분 사실 확인서(입찰공고일 기준 최근 1년간)", None),
        ("산재요양승인/반려여부확인서 및 사업개시사업장현황(근로복지공단 발행, 입찰공고일 기준 최근 2년간)", None),
        ("(가점평가필요시)일자리창출 우대가점 증빙서류", "가점평가필요시"),
        ("그외 적격심사기준에서 요구하는 서류", None))],
    "배전감리": [
        common(BASIC, "사업자등록증"),
        doc(BASIC, "감리업 등록 면허증 사본"),
        common(BASIC, "인감"),
        common(BASIC, "등기부"),
        doc(BASIC, "소기업·소상공인 확인서", "1억 이상일 시 소기업소상공인확인서 중소기업으로 변경"),
        doc(BASIC, "불법하도급 방지 협약서(입찰공고내 붙임파일 양식 참조)"),
        doc(QUALIFY, "감리용역 수행능력 평가서(공고 첨부파일 적격심사기준 내 [양식1]~[양식4])"),
        doc(QUALIFY, "경영상태 확인서류(2025년)"),
        doc(QUALIFY, "감리원 보유확인서"),
        doc(QUALIFY, "감리원 경력확인서"),
        doc(QUALIFY, "참여감리원 수첩 사본"),
        doc(QUALIFY, "공사감리용역수행현황확인서"),
        doc(QUALIFY, "감리원 업무중첩도, 교체빈도, 부실벌점 확인서"),
        doc(QUALIFY, "가점 필요시 기술지정증서, 특허증, 실용신안증 및 등록원부 등", "가점 필요시"),
        doc(QUALIFY, "그외 적격심사기준에서 요구하는 서류"),
    ],
    "폐기물": [common(BASIC, k) for k in ("사업자등록증", "등기부", "인감")] + [
        doc(BASIC, "폐기물처분업 등록증 사본"),
        doc(QUALIFY, "적격업체평가신청서(적격심사기준 양식)"),
        doc(QUALIFY, "각서(적격심사기준 양식)"),
        doc(QUALIFY, "적격업체 자기평가 및 종합평가표(적격심사기준 양식)"),
        doc(QUALIFY, "용역이행 실적증명서(적격심사기준 양식)"),
        doc(QUALIFY, "신용평가등급확인서"),
        doc(QUALIFY, "환경(또는 건설) 신기술.특허 개발(협약) 현황(적격심사기준 양식)"),
        doc(QUALIFY, "신기술.특허 관련 증서 사본 및 시설처리공정도(신기술 적용공정 표시)"),
        doc(QUALIFY, "시설보유 및 적용기술 현황(적격심사기준 양식) 및 증빙서 사본"),
        doc(QUALIFY, "장비보유현황(적격심사기준 양식) 및 등록원부 등 증빙서 사본"),
        doc(QUALIFY, "용역이행능력 평가등급 증명서(적격심사기준 양식)"),
        doc(QUALIFY, "신인도확인서(한국건설자원협회 발행)"),
        doc(QUALIFY, "그 외 가점 필요시 적격심사기준에서 요구하는 서류", "가점 필요시"),
    ],
    "실시설계용역": [common(BASIC, k) for k in ("사업자등록증", "등기부", "인감")] + [
        doc(BASIC, "설계업 등록증"),
        common(BASIC, "중소기업", "필요시"),
        doc(QUALIFY, "적격심사 신청 공문"),
        doc(QUALIFY, "설계용역 사업수행능력 평가서(적격심사기준 내 양식)"),
        doc(QUALIFY, "용역참여신청서(적격심사기준 내 양식)"),
        doc(QUALIFY, "적격심사 자기평가 및 심사표(적격심사기준 내 양식)"),
        doc(QUALIFY, "설계용역 수행능력 자기평가표(적격심사기준 내 양식)"),
        doc(QUALIFY, "참여 전력기술인 자격 사항(적격심사기준 내 양식)"),
        doc(QUALIFY, "참여 전력기술인의 경력 실적 사항(적격심사기준 내 양식)"),
        doc(QUALIFY, "참여기술인 자격증 사본 및 경력확인서"),
        doc(QUALIFY, "국민연금 사업장가입자 가입증명서"),
        doc(QUALIFY, "전력기술인 보유 확인서(전기기술인협회 발행)"),
        doc(QUALIFY, "참여기술인 업무중첩도 확인서(전기기술인협회 발행)"),
        doc(QUALIFY, "용역수행실적(적격심사기준 내 양식)"),
        doc(QUALIFY, "설계용역 수행현황 확인서(전기기술인협회 발행)"),
        common(QUALIFY, "경영상태"),
        doc(QUALIFY, "기술개발 실적 관련 서류"),
        common(QUALIFY, "그외"),
    ],
    "전력구공사": [common(BASIC, k) for k in ("사업자등록증", "등기부", "인감", "전기공사업면허")] + [
        doc(BASIC, "토목공사업 면허 및 등록수첩 사본"),
        doc(QUALIFY, "시공경험분야 득점 집계표(적격심사기준 양식 1)"),
        doc(QUALIFY, "동일종류 공사실적 집계표(적격심사기준 양식 2)"),
        doc(QUALIFY, "토목공사 연도별 실적 집계표(적격심사기준 양식 3)"),
        doc(QUALIFY, "발주기관에서 발급하는 준공실적 증명서(10년)"),
        doc(QUALIFY, "대한건설협회(또는 대한전문건설협회) 토목공사 실적 확인서(5년)"),
        doc(QUALIFY, "발주기관 토목공사 준공실적 증명서(5년)"),
        doc(QUALIFY, "경영상태 득점 집계표(적격심사기준 양식 4)"),
        doc(QUALIFY, "경영상태 확인서"),
        doc(QUALIFY, "하도급 관리 계획서(적격심사기준 양식 6)"),
        doc(QUALIFY, "산출내역서 집계표(적격심사기준 양식 7)"),
        doc(QUALIFY, "(필요 시)신인도 집계표(양식 5)", "필요 시"),
        doc(QUALIFY, "(필요 시)신인도 서류", "필요 시"),
        doc(QUALIFY, "행정처분 사실 확인서(입찰공고일 기준 최근 1년간)"),
        common(QUALIFY, "그외"),
    ],
    # 면허 전문소방시설공사업 또는 일반소방시설공사업 (12-10 받은 목록)
    "소방시설공사": [common(BASIC, k) for k in ("사업자등록증", "등기부", "인감")] + [
        doc(BASIC, "소방시설공사업 면허증 사본"),
        doc(QUALIFY, "적격심사 신청서"),
        doc(QUALIFY, "적격심사 종합득점 집계표"),
        doc(QUALIFY, "관련협회 시공(공사)실적확인서"),
        common(QUALIFY, "경영상태"),
        doc(QUALIFY, "공사기술자보유 현황"),
        doc(QUALIFY, "산재요양승인/반려여부확인서 및 사업개시사업장현황(근로복지공단 발행)"),
        doc(QUALIFY, "부정당업자 제재처분 확인서"),
        common(QUALIFY, "신인도", "가점 필요시"),
        doc(QUALIFY, "그외 적격심사기준에서 요구하는 서류"),
    ],
}

# 공고명 VLF·광학 진단 용역 (12-10 받은 목록). 받은 문장 그대로, '기술삿사무소' 오타만 고침
DIAGNOSIS_BASIC = [common(BASIC, k) for k in ("사업자등록증", "등기부", "인감")]
DIAGNOSIS_QUALIFY = [
    doc(QUALIFY, "적격심사신청서(적격심사기준 서식)"),
    doc(QUALIFY, "적격심사 자기평가 및 심사표(적격심사기준 서식)"),
    doc(QUALIFY, "용역이행 실적증명서(적격심사기준 양식)"),
    doc(QUALIFY, "용역 실적 집계표(적격심사기준 양식)"),
    common(QUALIFY, "경영상태"),
]
DIAGNOSIS_TAIL = [doc(QUALIFY, "부정당제재 사실여부 확인서"), common(QUALIFY, "신인도", "가점 필요시"), common(QUALIFY, "그외")]
ENGINEER_COUNT = "기술자보유증명서 2부(공고일 기준, 개찰일 기준)"
TYPE_LISTS["VLF진단"] = DIAGNOSIS_BASIC + [
    doc(BASIC, "엔지니어링사업자 또는 기술사사무소 신고증"),
    common(BASIC, "중소기업", "필요시"),
    doc(BASIC, "국민연금 가입자 가입증명 또는 국민건강보험 피보험자 자격확인서"),
    doc(BASIC, "엔지니어링 기술자 경력확인서 또는 기술자격수첩"),
    doc(BASIC, "VLF진단 자격증 사본"),
    doc(BASIC, "진단장비 구매계약서 또는 임대계약서 사본(원본 확인) 및 사진"),
    doc(BASIC, "공인기관 또는 장비 제조사에서 발행한 2년 이내의 장비 교정확인서"),
    doc(BASIC, "참여진단원 현황(서식)"),
    doc(BASIC, "참여 진단장비 현황"),
    doc(BASIC, "장비(공구) 확보기준에 따른 장비(공구)보유 증빙"),
] + DIAGNOSIS_QUALIFY + [doc(QUALIFY, ENGINEER_COUNT)] + DIAGNOSIS_TAIL
TYPE_LISTS["광학진단"] = DIAGNOSIS_BASIC + [
    doc(BASIC, "엔지니어링사업자 신고증"),
    common(BASIC, "중소기업", "필요시"),
    doc(BASIC, ENGINEER_COUNT),
    doc(BASIC, "입찰신청마감일 이전 구매한 구매계약서(또는 임대계약서) 사본(원본확인) 및 사진"),
    doc(BASIC, "국민연금 가입자 가입증명"),
    doc(BASIC, "엔지니어링 기술자 경력확인서 또는 기술자격수첩"),
] + DIAGNOSIS_QUALIFY + DIAGNOSIS_TAIL

TYPE_NOTES = {
    "정보통신": "적격심사기준 숙지 후 공문제출",
    "배전감리": "상기 서류 목록은 참고사항으로 실제 서류 준비 시 입찰자는 직접 적격심사기준, 입찰공고문 등 본 공고를 "
                "구성하는 서류를 반드시 숙지하신 후 준비하시기 바라며, 서류 누락의 책임은 입찰자에게 있음",
}

# 송변전감리는 배전감리와 같은 목록에서 불법하도급 방지 협약서만 뺀다 (영래 확인 12-06)
TYPE_LISTS["송변전감리"] = [i for i in TYPE_LISTS["배전감리"] if not i["name"].startswith("불법하도급")]
TYPE_NOTES["송변전감리"] = TYPE_NOTES["배전감리"]

# 추정가격(presumed_price, VAT 제외) 구간마다 목록이 다른 종류: [(구간 하한, 구간 이름, 목록)] 높은 구간부터.
# 목록이 None 인 구간은 목록을 주지 않는다. 적격심사기준 문구로만 판정한 공고에는 쓰지 않는다 (영래 목록 기준, 12-06)
UNDERGROUND_BASIC = [common(BASIC, k) for k in ("사업자등록증", "등기부", "인감", "전기공사업면허")] + [
    doc(BASIC, "지중송전 전문회사 등록 및 연장 관련 증빙서류")]
UNDERGROUND_TAIL = [
    common(QUALIFY, "전기기술자"),
    doc(QUALIFY, "발주기관이 발급하는 준공실적 증명서 또는 기성실적증명서"),
    doc(QUALIFY, "지중송전접속원 양성실적 서류", details=[
        "교육기관에서 발급한 교육수료증(또는 교육확인서)",
        "국민연금 가입자 가입증명"]),
    common(QUALIFY, "경영상태"),
    doc(QUALIFY, "부정당제재 사실여부 확인서(공고일로부터 최근 2년간)"),
    doc(QUALIFY, "행정처분 사실 확인서(공고일로부터 최근 2년간)"),
    doc(QUALIFY, "산재요양승인/반려여부 확인서 및 사업개시 사업장 현황(공고일로부터 최근 3년간)"),
    doc(QUALIFY, "나라장터 G2B 신인도 조회 내역 캡쳐화면"),
    common(QUALIFY, "신인도", "가점 필요시"),
]
TELECOM_SUPERVISION_BASIC = [
    common(BASIC, "사업자등록증"),
    doc(BASIC, "기술사사무소(정보통신) 또는 엔지니어링사업자(정보통신) 등록증 사본"),
    common(BASIC, "인감"),
    common(BASIC, "등기부"),
]
BANDED_LISTS = {
    "통신공사감리": [
        (100_000_000, "추정가격 1억 이상", TELECOM_SUPERVISION_BASIC + [
            common(BASIC, "중소기업", "필요시"),
            doc(QUALIFY, "적격심사신청서(적격심사기준 서식)"),
            doc(QUALIFY, "적격심사 자기평가 및 심사표(적격심사기준 서식)"),
            doc(QUALIFY, "발주처 발행 실적증명서 또는 협회 실적증명서"),
            doc(QUALIFY, "용역수행현황확인서"),
            doc(QUALIFY, "기술용역이행 실적증명서(필요시, 적격심사기준 서식)", "필요시"),
            doc(QUALIFY, "경영상태평가 증빙서류(필요시)", "필요시"),
            doc(QUALIFY, "기술자(감리원) 보유증명서"),
            doc(QUALIFY, "참여감리원 경력확인서"),
            doc(QUALIFY, "참여감리원 국민연금 가입자 가입증명"),
            doc(QUALIFY, "그외 적격심사기준에서 요구하는 서류"),
        ]),
        (float("-inf"), "추정가격 1억 미만", TELECOM_SUPERVISION_BASIC + [
            doc(BASIC, "소기업·소상공인 확인서"),
            doc(QUALIFY, "적격심사신청서(적격심사기준 서식)"),
            doc(QUALIFY, "적격심사 자기평가 및 심사표(적격심사기준 서식)"),
            doc(QUALIFY, "용역수행현황확인서"),
            doc(QUALIFY, "경영상태평가 증빙서류(필요시)", "필요시"),
            doc(QUALIFY, "그외 적격심사기준에서 요구하는 서류"),
        ]),
    ],
    # 1억 이상은 사업수행능력 평가기준 파일까지 봐야 해서 목록 없음 (영래 12-06)
    "설계측량": [
        (100_000_000, "추정가격 1억 이상", None),
        (float("-inf"), "추정가격 1억 미만", [common(BASIC, k) for k in ("사업자등록증", "등기부", "인감")] + [
            doc(BASIC, "면허 등록증"),
            common(BASIC, "중소기업", "필요시"),
            doc(QUALIFY, "적격심사 신청서(적격심사기준 내 양식)"),
            doc(QUALIFY, "적격심사 자기평가 및 심사표(적격심사기준 내 양식)"),
            common(QUALIFY, "경영상태"),
            common(QUALIFY, "그외"),
        ]),
    ],
    "지중송전": [
        (5_000_000_000, "추정가격 50억 이상", UNDERGROUND_BASIC + [
            doc(QUALIFY, "실적 증명서(양식 1)"),
            doc(QUALIFY, "산출내역서 집계표(양식 2)"),
            doc(QUALIFY, "적격심사 요청 공문(양식 3)"),
            doc(QUALIFY, "적격심사 종합득점 집계표(양식 4), 적격심사 제출 서류 목록표"),
        ] + UNDERGROUND_TAIL),
        (float("-inf"), "추정가격 50억 미만", UNDERGROUND_BASIC + [
            doc(QUALIFY, "적격심사 요청 공문(서식 1)"),
            doc(QUALIFY, "적격심사 종합득점 집계표(서식 2)"),
        ] + UNDERGROUND_TAIL),
    ],
}

# 일반 배전공사 (면허 전기공사업만, 제한경쟁입찰자격 없음, 공고문 동종실적 조항에 '배전'). 영래 목록 3개 (docs/reference/제출서류)
DISTRIBUTION_BASIC = [common(BASIC, k) for k in ("사업자등록증", "전기공사업면허", "인감", "등기부", "부정당")] + [
    doc(BASIC, "불법하도급 방지 협약서(입찰공고내 붙임파일 양식 참조)")]
DISTRIBUTION_EXPERIENCE = ("전기공사협회에서 발급한 실적증명서(전기공사 실적확인원 서식 제 2호)",
                           "(공증 확인 불가 및 추가확인이 필요한 경우)발주처 발급 실적증명서")
NO_NOTARY = "공증 확인 불가 및 추가확인이 필요한 경우"


def _distribution_eligibility(choice=None):
    """입찰참가자격 서류: 동종실적 보유. choice 가 있으면 (1.6억~3억) 시공인증·유자격인력과 택1"""
    def cond(extra=None):
        return "; ".join(filter(None, (choice, extra))) or None
    return [doc(ELIGIBLE, DISTRIBUTION_EXPERIENCE[0], cond()), doc(ELIGIBLE, DISTRIBUTION_EXPERIENCE[1], cond(NO_NOTARY))]


def _distribution_qualify(engineer, extra=(), tail=()):
    return ([doc(QUALIFY, "전기공사협회에서 발급한 전기공사실적확인원(5년간)")] + list(extra) + [
        doc(QUALIFY, "경영상태확인서류(2025년)"),
        doc(QUALIFY, engineer),
        doc(QUALIFY, "행정처분 사실 확인서(입찰공고일 기준 최근 1년간)"),
        doc(QUALIFY, "산재요양승인/반려여부확인서 및 사업개시사업장현황(근로복지공단 발행, 입찰공고일 기준 최근 2년간)"),
        doc(QUALIFY, "가점 필요시 일자리 창출 우대가점 서류(적격심사 기준 참조)", "가점 필요시"),
    ] + list(tail))


def _distribution_supervisor(insurance_until):
    return [doc(SUPERVISOR, name, condition) for name, condition in (
        ("인원장비 서류심사 요청 공문 1부", None),
        ("유자격 전공자의 자격증(앞면, 뒷면) 사본", None),
        ("전기원 국민연금 가입자 가입증명원(상세내역 포함, 전체이력) 또는 고용보험 피보험자격 취득 신고명세 통지서"
         f"(사업주용{insurance_until})", None),
        ("전기공사기술자 보유증명서(개찰일 이후 발급)", None),
        ("4대 사회보험 사업장 가입자 명부", None),
        ("장비 보유증명서(배전 총액계약 시공회사 관리절차서 장비 확보기준 참조)", None),
        ("(전공자 인증평가 합격 증빙 필요시) 전공자 QR코드 자격증(앞면, 뒷면) 사본", "전공자 인증평가 합격 증빙 필요시"))]


CHOICE_EXPERIENCE, CHOICE_CERTIFIED = "택1 ① 동종실적 보유로 낼 때", "택1 ② 시공인증 및 유자격인력 보유로 낼 때"
BANDED_LISTS["배전공사"] = [
    (5_000_000_000, "추정가격 50억 이상", None),
    (1_000_000_000, "추정가격 10억 이상 50억 미만", DISTRIBUTION_BASIC + _distribution_eligibility() + _distribution_qualify(
        "전기공사기술자 보유증명서(입찰공고일 기준 1부)",
        extra=[doc(QUALIFY, "전기공사협회에서 발급한 실적증명서(전기공사 실적확인원 서식 제 2호, 한전발주공사)")])
        + _distribution_supervisor(", 신고일자 계약체결일 이내")),
    (300_000_000, "추정가격 3억 이상 10억 미만", DISTRIBUTION_BASIC + _distribution_eligibility() + _distribution_qualify(
        "전기공사기술자 보유증명서(입찰공고일 기준 1부)") + _distribution_supervisor(", 신고일자 계약체결일 이내")),
    (160_000_000, "추정가격 1.6억 이상 3억 미만", DISTRIBUTION_BASIC + _distribution_eligibility(CHOICE_EXPERIENCE) + [
        doc(ELIGIBLE, name, "; ".join(filter(None, (CHOICE_CERTIFIED, condition)))) for name, condition in (
            ("시공인증서 사본", None),
            ("유자격 전공자의 자격증(앞면, 뒷면) 사본", None),
            ("무정전 및 지중배전 시공능력 인증평가제 관련 시공능력 보유 증빙(입찰공고문 참조)", None),
            ("해당 전기원 국민연금 가입자 가입증명원(상세내역 포함, 전체이력)(“처리일자” 입찰신청마감일 이내)", None),
            ("(국민연금 가입증명서 발행 불가능한 경우) 고용보험 피보험자격 취득 신고명세 통지서(사업주용)"
             "(신고일자 입찰신청마감일 이내)", "국민연금 가입증명서 발행 불가능한 경우"))]
        + _distribution_qualify("전기공사기술자 보유증명서(입찰공고일 기준)",
                                tail=[doc(QUALIFY, "그 외 적격심사 필요 서류")])
        + _distribution_supervisor(")(신고일자 입찰신청마감일 이내")),
    (float("-inf"), "추정가격 1.6억 미만", None),
]
BANDED_LISTS["도통시험"] = [
    (5_000_000_000, "추정가격 50억 이상", None),
    (float("-inf"), "추정가격 50억 미만", [common(BASIC, k) for k in ("사업자등록증", "등기부", "인감", "전기공사업면허")] + [
        doc(BASIC, "도통시험 유자격 업체 인증서"),
        doc(BASIC, "한전에서 발행한 장비 인증 문서"),
        doc(BASIC, "부정당제재 사실여부 확인서"),
        doc(QUALIFY, "전기공사 시공실적서(5년)"),
        common(QUALIFY, "경영상태"),
        common(QUALIFY, "전기기술자"),
        doc(QUALIFY, "가점 필요시 일자리창출 서류", "가점 필요시"),
    ]),
]
TYPE_NOTES["배전공사"] = ("감독부서 제출서류(인원장비 서류심사)는 공사감독자와 협의 후 감독부서에 직접 제출. "
                       "상기 서류 목록은 참고사항으로 실제 서류 준비 시 입찰자는 직접 적격심사기준, 입찰공고문 등 본 공고를 "
                       "구성하는 서류를 반드시 숙지하신 후 준비하시기 바라며, 서류 누락의 책임은 입찰자에게 있음")


def _distribution_experience_line(db, notice_no):
    """공고문 입찰참가자격 조항 중 동종실적 항목에 '배전'이 있으면 그 줄"""
    for item in participation.for_notice(db, notice_no).get("items", []):
        if "동종" in item["text"] and "배전" in item["text"]:
            return next(line.strip() for line in item["text"].splitlines() if "배전" in line)
    return None


# 감리업 용역 중 공고명으로 송변전감리를 가른다: 책임·T/L·철탑(배전철탑 포함)·345/765kV (영래 12-06, 12-12)
TRANSMISSION_TITLE = re.compile(r"책임|T\s*/\s*L|철탑")
EHV_TITLE = re.compile(r"(?:345|765)\s*kV")
TELECOM_SUPERVISION_LICENSES = {"기술사사무소(정보통신)", "엔지니어링사업(정보통신)"}
FIRE_LICENSES = ("전문소방시설공사업", "일반소방시설공사업")  # 일반소방시설공사업(기계)·(전기) 포함


# 심사항목 → 증빙서류. 공고의 배점표에 그 심사항목이 있고, 그 공고 적격심사기준 원문에 증빙서류 문구(phrase)가 있을 때만 쓴다.
# 처음 확인한 공고(ref)는 기록용. 실제 근거는 공고마다 자기 원문에서 찾은 줄을 준다.
EVALUATION_DOCS = [
    # (심사항목 정규식, 증빙서류, 원문 문구 정규식, 조건, 처음 확인한 공고)
    (r"신용평가|경영상태|재무비율|유동비율|부채비율|자본비율|신용도", "신용평가등급 확인서",
     r"신용평가등급\s*확인서", "신용평가등급으로 경영상태를 평가하는 경우", "E012608189"),
    (r"경영상태|재무비율|유동비율|부채비율|자본비율", "정기결산서 등 경영상태평가 증빙서류",
     r"정기결산서", "재무비율로 경영상태를 평가하는 경우", "E012608231"),
    (r"시공경험|전기공사\s*실적|동종공사\s*실적|해당업종\s*실적", "시공실적 증명서",
     r"시공실적.{0,30}증명서", None, "E012607842"),
    (r"산업재해\s*벌점", "산재요양승인/반려여부 확인서 및 사업개시 사업장 현황",
     r"산재요양승인", None, "E012607829"),
    (r"안전보건경영시스템", "안전보건경영시스템 인증실적 증명서",
     r"안전보건경영시스템\s*인증실적\s*증명서", "가점 필요시", "E012608220"),
    (r"감리원|감리용역수행능력|참여감리원", "감리원 경력확인서",
     r"감리원\s*경력\s*확인서", None, "E012606821"),
    (r"참여감리원|감리원", "감리원 보유확인서",
     r"감리원\s*보유\s*확인서", None, "E012606821"),
    (r"업무중첩도|부실벌점|중복배치", "감리원 업무중첩도·교체빈도·부실벌점 확인서",
     r"업무중첩도.{0,3}교체빈도.{0,3}부실벌점\s*확인서", None, "E012606821"),
    (r"유사용역수행실적|감리업체\s*실적", "공사감리용역수행현황확인서",
     r"유사용역.{0,20}수행실적.{0,5}\|\s*공사감리용역\s*수행현황\s*확인서|제출서류\s*[:：].{0,10}공사감리용역\s*수행현황\s*확인서",
     None, "E012606821"),
    (r"책임감리원자격", "감리원수첩, 관련 자격증 사본 또는 감리원경력확인서",
     r"감리원\s*수첩", "가점 필요시", "E012606821"),
    (r"불법하도급", "불법하도급 판정 기여 증빙서류(한전 발주자 공문)",
     r"불법하도급\s*판정에\s*기여한\s*증빙서류", "가점 필요시", "E012606821"),
    (r"개발실적", "신기술지정증서, 특허증, 실용신안증 및 등록원부 등",
     r"신기술지정증서", "가점 필요시", "E012606821"),
    (r"유사실적|수행능력|이행실적|수행실적", "기술용역이행 실적증명서",
     r"기술용역\s*이행\s*실적\s*증명서", None, "E012608231"),
    (r"유사실적|수행능력|이행실적|수행실적", "일반용역이행실적증명서",
     r"일반용역\s*이행\s*실적\s*증명서", None, "E012608189"),
]


ON_REQUEST = re.compile(r"필요\s*시\s*제출")


def _restrictions(db, notice_no, category):
    return [r[0] for r in db.execute("SELECT name FROM bid_restriction_item WHERE notice_no=? AND category=? "
                                     "ORDER BY rowid", (notice_no, category))]


def criteria_sources(db, notice_no):
    return [{"attachment_id": r[0], "filename": r[1], "text": r[2] or ""} for r in db.execute("""
        SELECT a.id, a.filename, c.text FROM bid_attachment a JOIN bid_document_content c ON c.attachment_id = a.id
        WHERE a.notice_no=? AND a.doc_kind='CRITERIA' AND c.read_status='SUCCESS' ORDER BY a.id""", (notice_no,))]


def classify(db, notice_no, sources=None):
    """공사 종류 판정 → {"name", "basis", "matched"} 또는 None.
    basis: 제한경쟁입찰자격 / 공고면허제한 / 공고명 / 적격심사기준 문구. matched 는 판정에 쓴 실제 값.
    공고명 판정 중 면허 조건이 같이 있는 것(설계측량·실시설계용역·전력구공사)은 면허도 맞아야 한다."""
    row = db.execute("SELECT item_type, title FROM bid_notice WHERE notice_no=?", (notice_no,)).fetchone()
    item_type, title = (row[0], row[1] or "") if row else (None, "")
    licenses = _restrictions(db, notice_no, "LICENSE")
    qualified = _restrictions(db, notice_no, "QUALIFIED")
    overhead = [q for q in qualified if "가공송전선로" in q]
    if overhead and item_type == "Construction" and licenses == ["전기공사업"] and _distribution_documents(db, notice_no):
        # 배전철탑 공사: '가공송전선로 적격 등록업체는 실적증명서 제출 생략' 이 자격 칸에 들어온다. 공고문·기준서가 배전공사 문서
        return {"name": "배전공사", "basis": "배전공사 공고문", "matched": overhead[0]}
    for name in qualified:
        for kind, words in (("가공송전", ("가공송전선로",)), ("변전", ("변전전문", "변전소 건설공사")),
                            ("지중송전", ("지중송전",)), ("도통시험", ("도통시험",))):
            if any(w in name for w in words):
                if kind == "도통시험" and licenses != ["전기공사업"]:
                    continue  # 측량업 '위치탐사 및 도통시험 동시공법' 용역은 목록이 없다
                return {"name": kind, "basis": "제한경쟁입찰자격", "matched": name}
    if item_type == "Construction" and licenses == ["정보통신공사업"]:
        return {"name": "정보통신", "basis": "공고면허제한", "matched": "정보통신공사업"}
    if item_type == "Construction" and licenses and all(x.startswith(FIRE_LICENSES) for x in licenses):
        return {"name": "소방시설공사", "basis": "공고면허제한", "matched": ", ".join(licenses)}
    if item_type == "Service" and licenses and all(x.startswith("감리업(전력") for x in licenses):
        hit = TRANSMISSION_TITLE.search(title) or ("감리" in title and EHV_TITLE.search(title))
        if hit:
            return {"name": "송변전감리", "basis": "공고명", "matched": hit.group(0)}
        return {"name": "배전감리", "basis": "공고면허제한", "matched": ", ".join(licenses)}
    if item_type == "Service" and licenses and set(licenses) <= TELECOM_SUPERVISION_LICENSES:
        return {"name": "통신공사감리", "basis": "공고면허제한", "matched": ", ".join(licenses)}
    if item_type == "Service" and "진단" in title and "감리" not in title:  # VLF 진단 불량 … 감리용역은 감리 목록
        for kind, word in (("VLF진단", "VLF"), ("광학진단", "광학")):
            if word in title.upper():
                return {"name": kind, "basis": "공고명", "matched": f"{word}, 진단"}
    if "폐기물" in title:
        return {"name": "폐기물", "basis": "공고명", "matched": "폐기물"}
    if "설계" in title and "측량" in title and licenses and all(x.startswith(("설계업", "측량업")) for x in licenses):
        return {"name": "설계측량", "basis": "공고명", "matched": "설계, 측량"}
    if "설계" in title and "용역" in title and licenses and all(x.startswith("설계업") for x in licenses):
        return {"name": "실시설계용역", "basis": "공고명", "matched": "설계, 용역"}
    if "전력구" in title and "공사" in title and set(licenses) == {"전기공사업", "토목공사업"}:
        return {"name": "전력구공사", "basis": "공고명", "matched": "전력구, 공사"}
    if item_type == "Construction" and licenses == ["전기공사업"]:
        if not _restrictions(db, notice_no, "QUALIFIED"):
            line = _distribution_experience_line(db, notice_no)
            if line:
                return {"name": "배전공사", "basis": "공고문 동종실적", "matched": line[:120]}
        sources = criteria_sources(db, notice_no) if sources is None else sources
        for src in sources:
            lines = src["text"].splitlines()
            for kind, test in (("가공송전", lambda l, i: "송전기능인력" in l or "가공송전" in l),
                               ("변전", lambda l, i: "변전전기원" in l or (i < 15 and "변전 건설공사" in l)),
                               ("지중송전", lambda l, i: "지중송전" in l),
                               ("배전", lambda l, i: "배전" in l)):
                hit = next((l.strip() for i, l in enumerate(lines) if test(l, i)), None)
                if hit:
                    return {"name": kind, "basis": "적격심사기준 문구", "matched": hit[:120]}
    return None


def _distribution_documents(db, notice_no):
    """공고문·적격심사기준 첫 줄이 '배전공사 …' (예: '배전공사 전자입찰 공고문', '배전공사 적격심사기준')"""
    rows = db.execute("""SELECT c.text FROM bid_attachment a JOIN bid_document_content c ON c.attachment_id = a.id
        WHERE a.notice_no=? AND a.doc_kind IN ('NOTICE', 'CRITERIA') AND c.read_status='SUCCESS'""", (notice_no,))
    return any((r[0] or "").strip().startswith("배전공사") for r in rows)


def _find_line(sources, phrase):
    pattern = re.compile(phrase)
    for src in sources:
        for number, line in enumerate(src["text"].splitlines(), 1):
            if pattern.search(line):
                return {"attachment_id": src["attachment_id"], "location": f"{src['filename']}:{number}",
                        "quote": line.strip()[:300]}
    return None


def evaluation_documents(db, notice_no, sources):
    """배점표 심사항목 중 원문 근거가 있는 증빙서류만 → 항목 목록 (같은 서류는 한 번)"""
    items = [r[0] for r in db.execute("SELECT DISTINCT item_name FROM evaluation_rule WHERE notice_no=? "
                                      "ORDER BY item_name", (notice_no,))]
    out, seen = [], set()
    for item_pattern, name, phrase, condition, _ref in EVALUATION_DOCS:
        if name in seen:
            continue
        matched = [i for i in items if re.search(item_pattern, i)]
        if not matched:
            continue
        evidence = _find_line(sources, phrase)
        if evidence is None:
            continue
        seen.add(name)
        if ON_REQUEST.search(evidence["quote"]):  # 원문에 "필요시 제출"이 있으면 조건으로 남긴다
            condition = "; ".join(filter(None, (condition, "필요시 제출 (원문)")))
        out.append({"group": QUALIFY, "name": name, "condition": condition, "source": "EVALUATION_ITEM",
                    "evaluation_items": matched, "evidence": {"notice_no": notice_no, **evidence}})
    return out


def for_notice(db, notice_no):
    """공고 1건 제출서류 → {type, mode: LIST / EVALUATION / GUIDE, items, note, guide, band}"""
    sources = criteria_sources(db, notice_no)
    notice_type = classify(db, notice_no, sources)
    result = {"type": notice_type, "mode": "GUIDE", "items": [], "note": None, "guide": GUIDE, "band": None}
    if notice_type and notice_type["name"] in BANDED_LISTS and notice_type["basis"] != "적격심사기준 문구":
        price = db.execute("SELECT presumed_price FROM bid_notice WHERE notice_no=?", (notice_no,)).fetchone()[0]
        if price is not None:  # 추정가격이 없으면 구간을 추측하지 않는다
            band, items = next((b, i) for floor, b, i in BANDED_LISTS[notice_type["name"]] if price >= floor)
            if items is not None:
                return {**result, "mode": "LIST", "items": [dict(i) for i in items], "band": band,
                        "note": TYPE_NOTES.get(notice_type["name"])}
    if notice_type and notice_type["name"] in TYPE_LISTS and notice_type["basis"] != "적격심사기준 문구":
        return {**result, "mode": "LIST", "items": [dict(i) for i in TYPE_LISTS[notice_type["name"]]],
                "note": TYPE_NOTES.get(notice_type["name"])}
    items = evaluation_documents(db, notice_no, sources)
    if items:
        return {**result, "mode": "EVALUATION", "items": items}
    return result
