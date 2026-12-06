"""국세청 사업자등록 상태조회 (공공데이터포털 '국세청_사업자등록정보 진위확인 및 상태조회 서비스' 중 상태조회).

사업자등록번호만 보낸다 (대표자명·개업일자·상호는 안 보냄). 계속사업자여야 통과.
서버 .env 의 NTS_API_KEY (인코딩·디코딩 키 어느 쪽이든). 키가 없으면 확인을 건너뛴다 (로컬·테스트).
"""
import json
import urllib.error
import urllib.parse
import urllib.request

from backend import auth

URL = "https://api.odcloud.kr/api/nts-businessman/v1/status"


class NtsError(ValueError):
    """사용자에게 그대로 보여 줄 문장"""


def check(brn):
    """계속사업자면 True, 키가 없어 건너뛰면 False. 미등록·휴업·폐업·조회 실패면 NtsError"""
    key = auth._env("NTS_API_KEY")
    if not key:
        return False
    query = urllib.parse.urlencode({"serviceKey": urllib.parse.unquote(key)})
    req = urllib.request.Request(f"{URL}?{query}", data=json.dumps({"b_no": [brn]}).encode(),
                                 headers={"Content-Type": "application/json", "Accept": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            data = json.load(resp)["data"][0]
    except (urllib.error.URLError, TimeoutError, ValueError, KeyError, IndexError) as exc:
        raise NtsError("국세청 사업자 확인에 실패했습니다. 잠시 후 다시 시도하세요.") from exc
    code = data.get("b_stt_cd")
    if not code:  # 등록 안 된 번호: b_stt_cd 가 비고 tax_type 에 안내 문장
        raise NtsError("국세청에 등록되지 않은 사업자등록번호입니다. 번호를 확인하세요.")
    if code != "01":
        raise NtsError(f"계속사업자가 아닙니다 ({data.get('b_stt') or '상태 확인 불가'}).")
    return True
