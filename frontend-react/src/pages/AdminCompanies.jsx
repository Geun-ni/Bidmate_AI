import { useEffect, useMemo, useState } from "react";
import { Link } from "react-router-dom";
import * as api from "../api/client.js";
import { EmptyState, NoticeBox } from "../components/ui.jsx";
import { toCompany } from "../lib/adapt.js";
import { shortDateTime } from "../lib/format.js";
import { useAppState } from "../state/AppState.jsx";
import CompanyForm from "./CompanyForm.jsx";
import "./CompanyForm.css";

const digits = (v) => (v ?? "").replace(/\D/g, "");

/**
 * 전체 업체 조회·수정 (/admin/companies) — 관리자만.
 * 업체가 요청했거나 잘못된 정보를 바로잡을 때 관리자 권한으로 고친다 (소유자 넘기기·삭제는 아직 없음).
 * API: GET /api/companies (관리자는 전체: id·이름·수정 시각), GET /api/companies/lookup?brn= (사업자번호로 찾기),
 *      GET·PUT /api/companies/<id>, GET /api/companies/<id>/members
 */
export default function AdminCompanies({ mode = "view" }) {
  const { user } = useAppState();
  const [list, setList] = useState(null);
  const [error, setError] = useState("");
  const [q, setQ] = useState("");
  const [byBrn, setByBrn] = useState(null); // 사업자번호 10자리로 찾은 결과
  const [target, setTarget] = useState(null); // 보거나 고치는 업체 (toCompany 모양)
  const [opening, setOpening] = useState("");
  const [saved, setSaved] = useState("");

  const load = () => {
    setError("");
    api.fetchCompanies().then((r) => setList(r.companies)).catch((e) => setError(e.message));
  };
  useEffect(() => {
    if (user?.is_admin) load();
  }, [user?.is_admin]);

  // 사업자번호 10자리를 넣으면 서버에서 그 번호의 업체를 찾는다 (전체 목록에는 번호가 없다)
  const brn = digits(q);
  useEffect(() => {
    setByBrn(null);
    if (brn.length !== 10) return undefined;
    let alive = true;
    api.lookupCompany(brn).then((r) => alive && setByBrn(r.companies)).catch(() => alive && setByBrn([]));
    return () => {
      alive = false;
    };
  }, [brn]);

  const shown = useMemo(() => {
    if (byBrn) return byBrn;
    const word = q.trim().toLowerCase();
    return (list ?? []).filter((c) => !word || c.company_name.toLowerCase().includes(word));
  }, [list, q, byBrn]);

  const open = async (id) => {
    setOpening(id);
    setError("");
    setSaved("");
    try {
      setTarget(toCompany(await api.fetchCompany(id)));
      window.scrollTo(0, 0);
    } catch (e) {
      setError(`업체를 불러오지 못했습니다: ${e.message}`);
    } finally {
      setOpening("");
    }
  };

  if (user === undefined) return <p className="muted">불러오는 중…</p>;
  if (!user || !user.is_admin) {
    return (
      <EmptyState
        title="관리자만 볼 수 있는 화면입니다"
        action={user ? <Link to="/" className="btn">추천 공고로</Link> : <Link to="/login" className="btn btn-primary">로그인</Link>}
      >
        {user ? "관리자 계정으로 로그인하면 전체 업체를 보고 고칠 수 있습니다." : "관리자 계정으로 로그인해 주세요."}
      </EmptyState>
    );
  }

  if (target) {
    return (
      <CompanyForm
        key={target.id}
        adminTarget={target}
        adminMode={mode}
        onAdminDone={(r) => {
          if (r) {
            setSaved(`「${r.company_name ?? target.name}」 업체정보를 저장했습니다.`);
            load();
          }
          setTarget(null);
        }}
      />
    );
  }

  return (
    <div className="company-form">
      <div>
        <h1 className="page-title">{mode === "edit" ? "업체정보 수정 (관리자)" : "전체 업체 조회 (관리자)"}</h1>
        <p className="page-sub">
          {mode === "edit"
            ? "업체가 요청했거나 잘못된 정보를 바로잡을 때 관리자 권한으로 고칩니다. 고칠 업체를 찾아 [수정]을 누르세요."
            : "전체 업체의 정보와 구성원을 봅니다. 여기서는 고칠 수 없습니다."}
        </p>
      </div>

      {saved && <NoticeBox tone="ok" icon="✓">{saved}</NoticeBox>}
      {error && <NoticeBox tone="danger" icon="!">{error}</NoticeBox>}

      <section className="card card-pad form-section">
        <label className="field">
          <span className="field-label">업체 찾기</span>
          <input className="input" value={q} onChange={(e) => setQ(e.target.value)} placeholder="업체명 일부, 또는 사업자등록번호 10자리" />
          <span className="field-hint">사업자등록번호는 숫자 10자리를 모두 넣으면 찾습니다.</span>
        </label>

        {list === null && !error ? (
          <div className="skeleton" style={{ height: 120 }} />
        ) : shown.length === 0 ? (
          <p className="small muted">{byBrn ? "이 사업자등록번호로 등록된 업체가 없습니다." : "조건에 맞는 업체가 없습니다."}</p>
        ) : (
          <>
            <p className="xsmall muted">{byBrn ? "사업자등록번호로 찾은 업체" : `업체 ${shown.length}곳 (최근 수정 순)`}</p>
            <ul className="admin-company-list">
              {shown.map((c) => (
                <li key={c.company_id} className="admin-company-row">
                  <strong>{c.company_name}</strong>
                  <span className="xsmall muted">
                    {c.area_limit_name ? `${c.area_limit_name} · ${c.region_name ?? ""}` : c.updated_at ? `수정 ${shortDateTime(c.updated_at)}` : ""}
                  </span>
                  {opening === c.company_id ? (
                    <span className="small muted">여는 중…</span>
                  ) : (
                    <button type="button" className="btn btn-sm" onClick={() => open(c.company_id)} disabled={Boolean(opening)}>
                      {mode === "edit" ? "수정" : "보기"}
                    </button>
                  )}
                </li>
              ))}
            </ul>
          </>
        )}
      </section>
    </div>
  );
}
