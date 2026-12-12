import { useEffect } from "react";

const MESSAGE = "저장하지 않은 변경이 있습니다. 이 화면을 나가면 바꾼 내용이 사라집니다. 나갈까요?";

/**
 * 저장하지 않은 편집이 있을 때(when) 화면을 떠나기 전에 묻는다.
 * - 새로고침·탭 닫기: 브라우저 기본 경고
 * - 화면 안 링크(<a href>)와 data-leave 를 단 버튼: 확인창. 취소하면 이동하지 않는다
 * BrowserRouter 라 useBlocker 를 쓸 수 없어 브라우저 뒤로 가기 버튼은 막지 못한다.
 */
export function useLeaveGuard(when) {
  useEffect(() => {
    if (!when) return undefined;
    const onUnload = (e) => {
      e.preventDefault();
      e.returnValue = "";
    };
    // document 캡처 단계: React·React Router 의 클릭 처리보다 먼저 실행된다
    const onClick = (e) => {
      if (e.defaultPrevented || e.button !== 0 || e.metaKey || e.ctrlKey || e.shiftKey || e.altKey) return;
      const el = e.target.closest?.("a[href], [data-leave]");
      if (!el) return;
      if (el.tagName === "A") {
        if (el.target === "_blank" || el.hasAttribute("download")) return; // 새 탭·내려받기는 이 화면이 그대로 남는다
        const url = new URL(el.href, window.location.href);
        if (!url.protocol.startsWith("http")) return; // mailto: 등
        if (url.origin === window.location.origin && url.pathname === window.location.pathname && url.search === window.location.search) return;
      }
      if (!window.confirm(MESSAGE)) {
        e.preventDefault();
        e.stopPropagation();
      }
    };
    window.addEventListener("beforeunload", onUnload);
    document.addEventListener("click", onClick, true);
    return () => {
      window.removeEventListener("beforeunload", onUnload);
      document.removeEventListener("click", onClick, true);
    };
  }, [when]);
}
