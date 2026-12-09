/**
 * 본점 주소 검색: 다음(카카오) 우편번호 서비스 (키 없이 브라우저에서 동작).
 *
 * 백엔드는 행안부 도로명주소 팝업 결과의 시도·시군구 이름(juso.siNm, sggNm)을 받아 SRM 지역으로 바꾼다.
 * 행안부 팝업은 결과를 서버로 POST 해서 돌려주는 방식이라 정적 화면만으로는 받을 수 없어,
 * 같은 이름 체계(시도 정식 명칭 + 시군구)를 주는 다음 우편번호 결과를 그 모양으로 바꿔 보낸다.
 */
// t1.daumcdn.net 도메인 종료 안내에 따라 t1.kakaocdn.net 으로 옮김
const SCRIPT = "https://t1.kakaocdn.net/mapjsapi/bundle/postcode/prod/postcode.v2.js";

// 다음 우편번호는 시도를 '서울', '경기'처럼 줄여서 줄 때가 있어 정식 명칭으로 맞춘다
const SIDO_FULL = {
  서울: "서울특별시", 부산: "부산광역시", 대구: "대구광역시", 인천: "인천광역시", 광주: "광주광역시",
  대전: "대전광역시", 울산: "울산광역시", 세종: "세종특별자치시", 세종시: "세종특별자치시", 경기: "경기도",
  강원: "강원특별자치도", 충북: "충청북도", 충남: "충청남도", 전북: "전북특별자치도", 전남: "전라남도",
  경북: "경상북도", 경남: "경상남도", 제주: "제주특별자치도",
};

let loading = null;
function loadScript() {
  if (window.daum?.Postcode) return Promise.resolve();
  if (!loading) {
    loading = new Promise((resolve, reject) => {
      const s = document.createElement("script");
      s.src = SCRIPT;
      s.async = true;
      s.onload = () => resolve();
      s.onerror = () => {
        loading = null;
        reject(new Error("주소 검색을 불러오지 못했습니다. 네트워크를 확인해 주세요."));
      };
      document.head.appendChild(s);
    });
  }
  return loading;
}

/** 업체정보 화면에 들어오면 미리 불러 둔다 (버튼을 누른 뒤 기다리지 않게) */
export function preloadPostcode() {
  loadScript().catch(() => {});
}

/**
 * 주소 검색 창을 열고 → { address, juso: { siNm, sggNm } } (닫으면 null)
 *
 * 팝업 창(window.open)이 아니라 **화면 안의 창(레이어)**으로 연다.
 * 팝업 방식은 스크립트를 처음 불러오는 사이 '사용자 클릭'이 끊겨 브라우저 팝업 차단에 걸리고
 * "팝업을 열 수 없습니다" 알림만 뜨는 문제가 있었다.
 */
export async function openPostcode() {
  await loadScript();
  return new Promise((resolve) => {
    const overlay = document.createElement("div");
    overlay.className = "postcode-overlay";
    overlay.innerHTML = `
      <div class="postcode-box" role="dialog" aria-modal="true" aria-label="본점 주소 검색">
        <div class="postcode-head">
          <strong>본점 주소 검색</strong>
          <button type="button" class="btn btn-ghost btn-sm postcode-close" aria-label="주소 검색 닫기">✕</button>
        </div>
        <div class="postcode-body"></div>
      </div>`;
    document.body.appendChild(overlay);
    const prevOverflow = document.body.style.overflow;
    document.body.style.overflow = "hidden";

    let finished = false;
    const finish = (value) => {
      if (finished) return;
      finished = true;
      document.removeEventListener("keydown", onKey);
      document.body.style.overflow = prevOverflow;
      overlay.remove();
      resolve(value);
    };
    const onKey = (e) => e.key === "Escape" && finish(null);
    document.addEventListener("keydown", onKey);
    overlay.querySelector(".postcode-close").addEventListener("click", () => finish(null));
    overlay.addEventListener("mousedown", (e) => e.target === overlay && finish(null)); // 바깥을 누르면 닫기

    new window.daum.Postcode({
      width: "100%",
      height: "100%",
      oncomplete(data) {
        const road = data.roadAddress || data.address;
        const extra = data.buildingName && data.apartment === "Y" ? ` (${data.buildingName})` : "";
        finish({
          address: `${road}${extra}`,
          juso: { siNm: SIDO_FULL[data.sido] ?? data.sido, sggNm: data.sigungu ?? "" },
        });
      },
    }).embed(overlay.querySelector(".postcode-body"), { autoClose: false });
  });
}
