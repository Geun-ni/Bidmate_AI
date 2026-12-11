import { useEffect, useState } from "react";
import { Link } from "react-router-dom";
import * as api from "../api/client.js";
import { EmptyState, NoticeBox } from "../components/ui.jsx";
import { toCompany } from "../lib/adapt.js";
import { shortDateTime } from "../lib/format.js";
import { useAppState } from "../state/AppState.jsx";
import CompanyForm from "./CompanyForm.jsx";
import "./CompanyForm.css";

const PAGE = 50;
const fmtBrn = (v) => (/^\d{10}$/.test(v ?? "") ? `${v.slice(0, 3)}-${v.slice(3, 5)}-${v.slice(5)}` : v || "-");

/**
 * 전체 업체 조회 (/admin/companies) · 업체정보 수정 (/admin/companies/edit) — 관리자만 (#119).
 * 업체가 요청했거나 잘못된 정보를 바로잡을 때 관리자 권한으로 고친다 (소유자 넘기기·삭제는 아직 없음).
 * 목록: GET /api/admin/companies?q=&limit=&offset= (검색·페이지는 서버가. q: 업체명 일부·사업자번호, 하이픈 있어도 됨)
 * 보기·수정: GET·PUT /api/companies/<id>, GET /api/companies/<id>/members
 */
export default function AdminCompanies({ mode = "view" }) {
  const { user } = useAppState();
  const [data, setData] = useState(null); // { total, companies }
  const [error, setError] = useState("");
  const [q, setQ] = useState("");
  const [query, setQuery] = useState(""); // 입력이 멈춘 뒤의 검색어 (서버에 묻는 값)
  const [offset, setOffset] = useState(0);
  const [target, setTarget] = useState(null); // 보거나 고치는 업체 (toCompany 모양)
  const [opening, setOpening] = useState("");
  const [saved, setSaved] = useState("");
  const [reloadKey, setReloadKey] = useState(0);

  useEffect(() => {
    const t = setTimeout(() => {
      setQuery(q.trim());
      setOffset(0);
    }, 300);
    return () => clearTimeout(t);
  }, [q]);

  // 한 페이지 받기 (검색어·페이지가 바뀌거나 저장한 뒤)
  useEffect(() => {
    if (!user?.is_admin) return undefined;
    let alive = true;
    setError("");
    api
      .fetchAdminCompanies({ q: query, limit: PAGE, offset })
      .then((r) => alive && setData(r))
      .catch((e) => alive && setError(e.message));
    return () => {
      alive = false;
    };
  }, [user?.is_admin, query, offset, reloadKey]);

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
            setReloadKey((k) => k + 1);
          }
          setTarget(null);
        }}
      />
    );
  }

  const actions = (c) =>
    opening === c.company_id ? (
      <span className="small muted">여는 중…</span>
    ) : (
      <button type="button" className="btn btn-sm" onClick={() => open(c.company_id)} disabled={Boolean(opening)}>
        {mode === "edit" ? "수정" : "보기"}
      </button>
    );

  return (
    <div className="company-form admin-company-list">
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

      <section className="card card-pad form-section admin-company-section">
        <label className="field">
          <span className="field-label">업체 찾기</span>
          <input className="input" value={q} onChange={(e) => setQ(e.target.value)} placeholder="업체명 일부, 또는 사업자등록번호 10자리" />
          <span className="field-hint">사업자등록번호는 하이픈(-)이 있어도 됩니다.</span>
        </label>

        {!data && !error ? (
          <div className="skeleton" style={{ height: 120 }} />
        ) : data && data.companies.length === 0 ? (
          <p className="small muted">{query ? "조건에 맞는 업체가 없습니다." : "등록된 업체가 없습니다."}</p>
        ) : data ? (
          <>
            <p className="xsmall muted">
              {query ? `「${query}」 검색 결과 ` : "전체 "}업체 {data.total}곳 (최근 수정 순)
              {data.total > PAGE && ` · ${offset + 1}~${Math.min(offset + PAGE, data.total)}번째`}
            </p>
            <div className="admin-company-table-wrap">
              <table className="admin-company-table">
                <thead>
                  <tr>
                    <th scope="col">업체명</th>
                    <th scope="col">사업자번호</th>
                    <th scope="col">본점 지역</th>
                    <th scope="col">소유자</th>
                    <th scope="col">구성원·대기</th>
                    <th scope="col">면허</th>
                    <th scope="col">최근 수정</th>
                    <th scope="col"><span className="sr-only">{mode === "edit" ? "수정" : "보기"}</span></th>
                  </tr>
                </thead>
                <tbody>
                  {data.companies.map((c) => (
                    <tr key={c.company_id}>
                      <td><strong>{c.company_name}</strong></td>
                      <td className="num">{fmtBrn(c.business_registration_no)}</td>
                      <td>{c.area_limit_name ? `${c.area_limit_name} · ${c.region_name ?? ""}` : "-"}</td>
                      <td className="admin-company-owner">{c.owner_email ?? "-"}</td>
                      <td className="num">
                        {c.member_count ?? 0}명{c.pending_count ? <span className="badge badge-warn admin-company-pending">대기 {c.pending_count}</span> : null}
                      </td>
                      <td className="num">{c.license_count ?? 0}개</td>
                      <td className="num xsmall">{c.updated_at ? shortDateTime(c.updated_at) : "-"}</td>
                      <td>{actions(c)}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
            {data.total > PAGE && (
              <div className="admin-company-pager">
                <button type="button" className="btn btn-sm" disabled={offset === 0} onClick={() => setOffset(Math.max(0, offset - PAGE))}>← 이전</button>
                <span className="small num">{Math.floor(offset / PAGE) + 1} / {Math.ceil(data.total / PAGE)}</span>
                <button type="button" className="btn btn-sm" disabled={offset + PAGE >= data.total} onClick={() => setOffset(offset + PAGE)}>다음 →</button>
              </div>
            )}
          </>
        ) : null}
      </section>
    </div>
  );
}

