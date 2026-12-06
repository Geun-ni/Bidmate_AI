"""국세청 사업자등록정보 진위확인 (공공데이터포털 '국세청_사업자등록정보 진위확인 및 상태조회 서비스').

서버 .env 의 NTS_API_KEY (인코딩·디코딩 키 어느 쪽이든). 키가 없으면 확인을 건너뛴다.
사업자번호·대표자명·개업일자·상호가 국세청 등록 정보와 맞고, 계속사업자여야 통과한다.
"""
import json
import urllib.error
import urllib.parse
import urllib.request

from backend import auth

URL = "https://api.odcloud.kr/api/nts-businessman/v1/validate"


class NtsError(ValueError):
    pass


def verify(brn, representative, opening_date, company_name):
    """통과하면 True, 키가 없어 건너뛰면 False. 안 맞거나 휴·폐업이면 NtsError(사용자에게 보여 줄 문장)"""
    key = auth._env("NTS_API_KEY")
    if not key:
        return False
    body = {"businesses": [{"b_no": brn, "start_dt": opening_date.replace("-", ""),
                            "p_nm": representative, "b_nm": company_name}]}
    query = urllib.parse.urlencode({"serviceKey": urllib.parse.unquote(key)})
    req = urllib.request.Request(f"{URL}?{query}", data=json.dumps(body, ensure_ascii=False).encode(),
                                 headers={"Content-Type": "application/json", "Accept": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            data = json.load(resp)["data"][0]
    except (urllib.error.URLError, TimeoutError, ValueError, KeyError, IndexError) as exc:
        raise NtsError("국세청 사업자 확인에 실패했습니다. 잠시 후 다시 시도하세요.") from exc
    if data.get("valid") != "01":
        raise NtsError("국세청 사업자등록정보와 맞지 않습니다. 사업자등록번호·대표자명·개업일자·업체명을 확인하세요.")
    status = data.get("status") or {}
    if status.get("b_stt_cd") != "01":
        raise NtsError(f"계속사업자가 아닙니다 ({status.get('b_stt') or '상태 확인 불가'}).")
    return True
