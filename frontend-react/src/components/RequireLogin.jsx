import { Navigate, useLocation } from "react-router-dom";
import { useAppState } from "../state/AppState.jsx";

/**
 * 로그인한 사용자만 볼 수 있는 화면. 로그인하지 않았으면 로그인 화면으로 보내고,
 * 로그인하면 원래 가려던 화면으로 돌아온다 (Login.jsx 의 state.from).
 * 로그인 확인 중(user === undefined)에는 화면을 그리지 않아 공고 데이터를 미리 부르지 않는다.
 */
export default function RequireLogin({ children }) {
  const { user } = useAppState();
  const location = useLocation();
  if (user === undefined) return <div className="card card-pad"><div className="skeleton" style={{ height: 160 }} /></div>;
  if (!user) return <Navigate to="/login" replace state={{ from: location.pathname + location.search }} />;
  return children;
}
