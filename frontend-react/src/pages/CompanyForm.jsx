import { useEffect, useMemo, useState } from "react";
import { Link, useNavigate } from "react-router-dom";
import * as api from "../api/client.js";
import { NoticeBox, Term } from "../components/ui.jsx";
import Select from "../components/Select.jsx";
import { toCompanyPayload } from "../lib/adapt.js";
import { feedbackContext, sendFeedback } from "../lib/feedback.js";
import { useLeaveGuard } from "../lib/leaveGuard.js";
import { openPostcode, preloadPostcode } from "../lib/postcode.js";
import { useAppState } from "../state/AppState.jsx";
import TestLoginButton from "../components/TestLoginButton.jsx";
import NotificationSettings from "../components/NotificationSettings.jsx";
import { CONTACT_EMAIL, WITHDRAW_DAYS, WITHDRAW_MAILTO, WITHDRAW_READY } from "./Policy.jsx";
import "./CompanyForm.css";

const EMPTY = { name: "", bizNo: "", representative: "", openingDate: "", address: "", addressDetail: "", juso: null, licenses: [], qualifications: [] };

const digits = (v) => (v ?? "").replace(/\D/g, "");

function validate(form, { isNew, company }) {
  const errors = {};
  if (!form.name.trim()) errors.name = "업체명을 입력하세요.";
  // 사업자등록번호는 새로 등록하거나 바꿀 때 필수 (서버가 같은 번호 업체가 있는지 확인한다)
  if ((isNew || digits(form.bizNo) !== digits(company?.bizNo)) && !/^\d{10}$/.test(digits(form.bizNo)))
    errors.bizNo = "사업자등록번호 숫자 10자리를 입력하세요. (하이픈은 자동으로 제거됩니다)";
  // 대표자명·개업일자는 선택. 개업일자는 값이 있을 때만 형식 확인
  if (form.openingDate && !/^\d{4}-\d{2}-\d{2}$/.test(form.openingDate)) errors.openingDate = "개업일자는 YYYY-MM-DD 형식입니다.";
  else if (form.openingDate && form.openingDate > new Date().toISOString().slice(0, 10)) errors.openingDate = "개업일자가 오늘보다 뒤일 수 없습니다.";
  if (isNew && !form.juso) errors.address = "주소 검색으로 본점 소재지를 선택하세요.";
  form.licenses.forEach((l) => {
    if (!l.regNo.trim()) errors[`lic-${l.code}-regNo`] = "면허(등록)번호를 입력하세요.";
    if (!/^\d{4}-\d{2}-\d{2}$/.test(l.regDate)) errors[`lic-${l.code}-regDate`] = "실제 등록일자를 입력하세요.";
  });
  return errors;
}

/**
 * 업체정보 등록·수정. adminTarget 을 주면 관리자 모드: 그 업체를 관리자 권한으로 보거나(adminMode "view") 고친다("edit")
 * (합류·나가기·알림 설정 등 "내 업체"용 칸은 숨기고, 저장 전에 확인 창을 띄운다). onAdminDone(saved|null)
 */
export default function CompanyForm({ adminTarget = null, adminMode = "edit", onAdminDone }) {
  const app = useAppState();
  const { user, companies, joinRequests, companyLoading, refreshCompany, selectCompany, saveTestCompany } = app;
  const admin = Boolean(adminTarget);
  const adminView = admin && adminMode === "view";
  const company = adminTarget ?? app.company;
  const testMode = !admin && app.testMode;
  const navigate = useNavigate();
  const isNew = !company;
  const [form, setForm] = useState(EMPTY);
  const [region, setRegion] = useState(null); // 주소 검색 결과 → SRM 지역 매칭 결과
  const [errors, setErrors] = useState({});
  const [serverError, setServerError] = useState("");
  const [saving, setSaving] = useState(false);
  const [query, setQuery] = useState("");
  const [results, setResults] = useState([]);
  const [qualOptions, setQualOptions] = useState([]);
  const [start, setStart] = useState(null); // 업체가 없을 때: "create" 새 업체 등록 | "join" 내 업체에 합류
  const [dup, setDup] = useState(null); // 이미 등록된 사업자번호의 업체 (서버 409)
  const set = (patch) => setForm((f) => ({ ...f, ...patch }));

  // 저장된 업체를 칸에 채운다 (업체를 바꾸면 다시)
  const saved = useMemo(() => (company ? { ...EMPTY, ...company, juso: null, addressDetail: "" } : EMPTY), [company]);
  useEffect(() => {
    setForm(saved);
    setRegion(null);
    setErrors({});
    setServerError("");
    setDup(null);
  }, [saved]);
  // 저장하지 않고 다른 화면으로 가면 묻는다 (저장 중·저장 뒤 이동은 제외)
  useLeaveGuard(!adminView && !saving && JSON.stringify(form) !== JSON.stringify(saved));

  // 사업자번호 10자리를 입력하면 이미 등록된 업체인지 바로 확인한다 (저장 전에 합류 안내)
  const [brnDup, setBrnDup] = useState(null);
  const brnDigits = digits(form.bizNo);
  useEffect(() => {
    setBrnDup(null);
    if (testMode || brnDigits.length !== 10 || brnDigits === digits(company?.bizNo)) return undefined;
    let alive = true;
    const t = setTimeout(() => {
      api.lookupCompany(brnDigits)
        .then((r) => alive && setBrnDup(r.companies.find((c) => c.company_id !== company?.id) ?? null))
        .catch(() => {}); // 확인 실패는 저장할 때 서버가 다시 막는다
    }, 300);
    return () => {
      alive = false;
      clearTimeout(t);
    };
  }, [brnDigits, company, testMode]);

  useEffect(() => preloadPostcode(), []); // 주소 검색 스크립트 미리 불러오기
  useEffect(() => {
    api.fetchQualifications().then((r) => setQualOptions(r.qualifications)).catch(() => setQualOptions([]));
  }, []);

  // 면허 검색 (입력이 멈추면 서버에 묻는다)
  useEffect(() => {
    const q = query.trim();
    if (!q) {
      setResults([]);
      return undefined;
    }
    let alive = true;
    const t = setTimeout(() => {
      api
        .searchLicenses(q.toUpperCase()) // 서버는 코드를 대문자로만 찾는다 (a04 → A04)
        .then((r) => alive && setResults(r.licenses.filter((l) => !form.licenses.some((x) => x.code === l.license_code)).slice(0, 12)))
        .catch(() => alive && setResults([]));
    }, 250);
    return () => {
      alive = false;
      clearTimeout(t);
    };
  }, [query, form.licenses]);

  if (user === undefined || (user && companyLoading && !company && !admin)) {
    return <div className="card card-pad"><div className="skeleton" style={{ height: 200 }} /></div>;
  }
  if (!user) {
    return (
      <div className="card card-pad company-form">
        <h1 className="page-title">업체정보</h1>
        <p className="page-sub">업체정보는 로그인한 사용자만 등록·수정할 수 있습니다.</p>
        <div className="form-actions">
          <Link to="/login" state={{ from: "/company" }} className="btn btn-primary">로그인 / 회원가입</Link>
        </div>
        <TestLoginButton to="/company" />
      </div>
    );
  }

  const searchAddress = async () => {
    setServerError("");
    try {
      const picked = await openPostcode();
      if (!picked) return;
      set({ address: picked.address, juso: picked.juso, addressDetail: "" });
      setErrors((e) => ({ ...e, address: undefined }));
      const m = await api.matchRegion(picked.juso.siNm, picked.juso.sggNm).catch(() => null);
      setRegion(m);
    } catch (e) {
      setServerError(e.message);
    }
  };

  const addLicense = (lic) => {
    set({ licenses: [...form.licenses, { code: lic.license_code, name: lic.license_name, regNo: "", regDate: "" }] });
    setQuery("");
  };
  const updateLicense = (code, patch) => set({ licenses: form.licenses.map((l) => (l.code === code ? { ...l, ...patch } : l)) });
  const toggleQualification = (q) =>
    set({
      qualifications: form.qualifications.some((x) => x.code === q.qualification_code)
        ? form.qualifications.filter((x) => x.code !== q.qualification_code)
        : [...form.qualifications, { code: q.qualification_code, name: q.qualification_name }],
    });

  const submit = async (e) => {
    e.preventDefault();
    setServerError("");
    setDup(null);
    const found = validate(form, { isNew, company });
    setErrors(found);
    if (Object.keys(found).length) {
      requestAnimationFrame(() => document.querySelector('[aria-invalid="true"]')?.focus());
      return;
    }
    setSaving(true);
    if (testMode) {
      // 테스트 모드: 서버에 저장하지 않고 이 브라우저에만 남긴다
      try {
        let geo = { areaLimit: company?.areaLimit, areaName: company?.areaName, subAreaCode: company?.subAreaCode, subAreaName: company?.subAreaName };
        if (form.juso) {
          if (!region?.matched) throw new Error("SRM 지역과 매칭되지 않는 주소입니다. 다른 주소로 다시 검색해 주세요.");
          const { regions } = await api.fetchRegions();
          const g = regions.find((x) => x.area_limit === region.area_limit);
          const d = g?.districts.find((x) => x.region_code === region.sub_area_code);
          geo = { areaLimit: region.area_limit, areaName: g?.area_limit_name ?? region.area_limit, subAreaCode: region.sub_area_code, subAreaName: d?.region_name ?? "" };
        }
        const detail = form.addressDetail?.trim();
        saveTestCompany({
          id: "test-company",
          name: form.name.trim(),
          bizNo: form.bizNo.replace(/\D/g, ""),
          address: form.juso ? (detail ? `${form.address} ${detail}` : form.address) : form.address,
          ...geo,
          licenses: form.licenses,
          qualifications: form.qualifications,
        });
        navigate("/", { state: { saved: true } });
      } catch (err) {
        setServerError(err.message);
      } finally {
        setSaving(false);
      }
      return;
    }
    if (admin && !window.confirm(`관리자 권한으로 「${company.name}」 업체정보를 수정합니다. 저장할까요?`)) {
      setSaving(false);
      return;
    }
    try {
      const body = toCompanyPayload(form, { includeAddress: Boolean(form.juso) });
      if (admin) {
        const saved = await api.updateCompany(company.id, body);
        if (app.company?.id === company.id) await refreshCompany(company.id); // 관리자 자신의 업체를 고친 경우 화면도 갱신
        onAdminDone?.(saved);
        return;
      }
      const saved = isNew ? await api.createCompany(body) : await api.updateCompany(company.id, body);
      await refreshCompany(saved.company_id);
      navigate("/", { state: { saved: true } });
    } catch (err) {
      if (err.status === 409 && err.data?.company) setDup(err.data.company);
      else setServerError(err.message);
    } finally {
      setSaving(false);
    }
  };

  const err = (key) => (errors[key] ? <p className="field-error" id={`${key}-err`}>{errors[key]}</p> : null);
  const inv = (key) => ({ "aria-invalid": Boolean(errors[key]), "aria-describedby": errors[key] ? `${key}-err` : undefined });
  const myRole = companies.find((c) => c.company_id === company?.id)?.role;
  // 업체정보 수정은 소유자만 (구성원·관리자는 보기만)
  const canEdit = admin ? !adminView : isNew || testMode || myRole === "OWNER";
  const pending = joinRequests.filter((r) => r.membership_status === "PENDING");

  // 관리자는 업체를 새로 등록하거나 합류하지 않고, 전체 업체 조회·수정 화면으로 안내한다
  if (isNew && !testMode && !admin && user.is_admin) {
    return (
      <div className="company-form">
        <div>
          <h1 className="page-title">업체정보</h1>
          <p className="page-sub">관리자 계정은 업체를 등록하거나 합류하지 않습니다. 아래에서 전체 업체를 보고 고칠 수 있습니다.</p>
        </div>
        <AdminCompaniesLink />
        <NotificationCard />
      </div>
    );
  }

  // 업체가 없으면 먼저 새로 등록할지, 동료가 등록한 업체에 합류할지 고른다
  if (isNew && !testMode && !admin && start !== "create") {
    return (
      <div className="company-form">
        <div>
          <h1 className="page-title">업체정보</h1>
          <p className="page-sub">업체를 등록하거나 합류하면, 업체의 면허·자격·지역으로 참가할 수 있는 공고를 골라 드립니다.</p>
        </div>
        <PendingRequests requests={pending} onChanged={() => refreshCompany()} />
        {start === "join" ? (
          <JoinCompany onBack={() => setStart(null)} onRequested={() => refreshCompany()} />
        ) : (
          <div className="start-grid">
            <button type="button" className="card card-pad start-card" onClick={() => setStart("create")}>
              <strong>새 업체 등록</strong>
              <span className="small muted">우리 업체가 아직 등록되지 않았다면 직접 등록합니다. 등록한 사람이 업체 소유자가 됩니다.</span>
            </button>
            <button type="button" className="card card-pad start-card" onClick={() => setStart("join")}>
              <strong>내 업체에 합류</strong>
              <span className="small muted">동료가 이미 등록했다면 사업자등록번호로 찾아 합류를 요청합니다. 소유자가 승인하면 함께 씁니다.</span>
            </button>
          </div>
        )}
        <NotificationCard />
        <Withdraw />
      </div>
    );
  }

  // 입력칸에서 Enter로 바로 저장되지 않게 한다 (저장 버튼으로만 저장)
  const blockEnter = (e) => {
    if (e.key === "Enter" && e.target.tagName === "INPUT") e.preventDefault();
  };

  return (
    <form className="company-form" onSubmit={submit} onKeyDown={blockEnter} noValidate>
      {admin && (
        <div>
          <button type="button" className="btn btn-sm" onClick={() => onAdminDone?.(null)}>← 목록으로</button>
        </div>
      )}
      <div>
        <h1 className="page-title">{adminView ? "업체정보 조회 (관리자)" : admin ? "업체정보 수정 (관리자)" : "업체정보"}</h1>
        <p className="page-sub">
          {adminView ? `「${company.name}」 업체 정보입니다. 고치려면 [업체정보 수정 (관리자)]에서 하세요.`
            : admin ? `「${company.name}」 업체를 관리자 권한으로 고칩니다.` : "입력한 면허·자격·지역으로 참가할 수 있는 공고를 찾아 드립니다."}
        </p>
      </div>

      {admin && !adminView && (
        <NoticeBox tone="warn" icon="!">
          <strong>관리자 권한으로 다른 업체 정보를 고치는 중입니다.</strong> 업체가 요청했거나 잘못된 정보를 바로잡을 때만 수정하세요. 저장하면 그 업체 구성원 모두의 추천 결과가 바뀝니다.
        </NoticeBox>
      )}
      {!admin && user.is_admin && <AdminCompaniesLink />}

      {!admin && companies.length > 1 && (
        <div className="field">
          <label className="field-label" htmlFor="company-pick">수정할 업체</label>
          <Select
            id="company-pick"
            value={company?.id ?? ""}
            onChange={(v) => selectCompany(v)}
            options={companies.map((c) => ({ value: c.company_id, label: c.company_name }))}
          />
        </div>
      )}

      {!admin && <PendingRequests requests={pending} onChanged={() => refreshCompany()} />}

      {!canEdit && !admin && (
        <NoticeBox tone="info">업체정보는 <strong>업체 소유자</strong>만 수정할 수 있습니다. 바꿀 내용이 있으면 소유자에게 요청하세요.</NoticeBox>
      )}
      <NoticeBox tone="info">
        입력한 정보는 <strong>업체가 직접 제공한 정보</strong>로, 입찰메이트가 진위를 검증하지 않습니다. 같은 사업자등록번호로는 업체를 하나만 등록할 수 있고, 이미 등록된 번호면 그 업체에 합류하도록 안내합니다.
      </NoticeBox>
      {testMode && (
        <NoticeBox tone="warn" icon="🧪">
          <strong>테스트 모드</strong> — 업체정보를 서버가 아니라 이 브라우저에만 저장합니다. 판정·추천은 실제 공고로 계산됩니다.
        </NoticeBox>
      )}

      <fieldset className="form-fieldset" disabled={!canEdit}>
      <section className="card card-pad form-section" aria-labelledby="sec-basic" data-reveal>
        <h2 id="sec-basic" className="card-title">기본 정보</h2>
        <div className="form-grid">
          <label className="field">
            <span className="field-label">사업자등록번호<span className="req">*</span></span>
            <input className="input num" inputMode="numeric" placeholder="숫자 10자리" value={form.bizNo} onChange={(e) => set({ bizNo: e.target.value })} {...inv("bizNo")} />
            <span className="field-hint">동료가 이 번호로 업체를 찾아 합류를 요청합니다.</span>
            {err("bizNo")}
          </label>
          <label className="field">
            <span className="field-label">업체명<span className="req">*</span></span>
            <input className="input" value={form.name} onChange={(e) => set({ name: e.target.value })} {...inv("name")} />
            {err("name")}
          </label>
          <label className="field">
            <span className="field-label">대표자명</span>
            <input className="input" value={form.representative} onChange={(e) => set({ representative: e.target.value })} {...inv("representative")} />
            {err("representative")}
          </label>
          <label className="field">
            <span className="field-label">개업일자</span>
            <input className="input" type="date" value={form.openingDate} onChange={(e) => set({ openingDate: e.target.value })} {...inv("openingDate")} />
            <span className="field-hint">사업자등록증의 개업연월일</span>
            {err("openingDate")}
          </label>
        </div>
        {brnDup && (admin ? (
          <NoticeBox tone="warn" icon="!">이 사업자등록번호는 이미 다른 업체(<strong>{brnDup.company_name}</strong>)가 쓰고 있어 저장할 수 없습니다.</NoticeBox>
        ) : <DuplicateNotice company={brnDup} onRequested={() => refreshCompany()} />)}
      </section>

      <section className="card card-pad form-section" aria-labelledby="sec-region" data-reveal>
        <h2 id="sec-region" className="card-title">본점 소재지</h2>
        <div className="form-grid">
          <div className="field span-2">
            <span className="field-label">본점 주소<span className="req">*</span></span>
            <div className="join-row">
              <input className="input" readOnly value={form.address} placeholder="주소 검색 버튼을 눌러 선택하세요" onClick={searchAddress} {...inv("address")} />
              <button type="button" className="btn" onClick={searchAddress}>{form.address ? "주소 변경" : "주소 검색"}</button>
            </div>
            <span className="field-hint">등기부등본의 본점 주소를 검색해 고르세요. SRM 지역(광역·시군구)은 고른 주소로 자동으로 정해집니다.</span>
            {err("address")}
          </div>
          {form.juso && (
            <label className="field span-2">
              <span className="field-label">상세 주소</span>
              <input className="input" placeholder="동·호수 등 (선택)" value={form.addressDetail} onChange={(e) => set({ addressDetail: e.target.value })} />
            </label>
          )}
          <div className="field span-2">
            <span className="field-label">SRM 지역</span>
            {form.juso ? (
              region?.matched ? (
                <p className="small"><span className="badge badge-ok">매칭됨</span> {form.juso.siNm} {form.juso.sggNm} → <span className="num">{region.area_limit}_{region.sub_area_code}</span></p>
              ) : region ? (
                <p className="small"><span className="badge badge-danger">매칭 실패</span> SRM 지역 기준정보에 없는 시군구입니다. 다른 주소로 다시 검색하거나 관리자에게 알려 주세요.</p>
              ) : (
                <p className="small muted">확인 중…</p>
              )
            ) : company ? (
              <p className="small">{company.areaName} · {company.subAreaName} <span className="muted xsmall num">({company.areaLimit}_{company.subAreaCode})</span></p>
            ) : (
              <p className="small muted">주소를 고르면 표시됩니다.</p>
            )}
          </div>
        </div>
      </section>

      <section className="card card-pad form-section" aria-labelledby="sec-license" data-reveal>
        <h2 id="sec-license" className="card-title">보유 면허</h2>
        <div className="field license-search">
          <label className="field-label" htmlFor="lic-search">면허 검색</label>
          <input id="lic-search" className="input" placeholder="예: 전기공사업, A06" value={query} onChange={(e) => setQuery(e.target.value)} autoComplete="off" />
          {query && (
            <ul className="search-results" data-lenis-prevent role="listbox" aria-label="면허 검색 결과">
              {results.length ? (
                results.map((l) => (
                  <li key={l.license_code}>
                    <button type="button" className="search-item" onClick={() => addLicense(l)}>
                      <span>
                        <span className="num search-code">{l.license_code}</span> {l.license_name}
                      </span>
                    </button>
                  </li>
                ))
              ) : (
                <li className="muted small" style={{ padding: 10 }}>검색 결과가 없습니다.</li>
              )}
            </ul>
          )}
        </div>

        {form.licenses.length === 0 ? (
          <p className="small muted">등록한 면허가 없습니다. 위에서 검색해 추가하세요.</p>
        ) : (
          <ul className="license-rows">
            {form.licenses.map((l) => (
              <li key={l.code} className="license-row">
                <div className="license-name">
                  <strong>{l.name}</strong>
                  <span className="muted xsmall num">{l.code}</span>
                </div>
                <label className="field">
                  <span className="field-label small">면허(등록)번호<span className="req">*</span></span>
                  <input className="input" value={l.regNo} onChange={(e) => updateLicense(l.code, { regNo: e.target.value })} {...inv(`lic-${l.code}-regNo`)} />
                  {err(`lic-${l.code}-regNo`)}
                </label>
                <label className="field">
                  <span className="field-label small">실제 등록일자<span className="req">*</span></span>
                  <input className="input" type="date" value={l.regDate} onChange={(e) => updateLicense(l.code, { regDate: e.target.value })} {...inv(`lic-${l.code}-regDate`)} />
                  {err(`lic-${l.code}-regDate`)}
                </label>
                <button type="button" className="btn btn-ghost btn-sm" onClick={() => set({ licenses: form.licenses.filter((x) => x.code !== l.code) })} aria-label={`${l.name} 삭제`}>
                  삭제
                </button>
              </li>
            ))}
          </ul>
        )}
      </section>

      <section className="card card-pad form-section" aria-labelledby="sec-qual" data-reveal>
        <h2 id="sec-qual" className="card-title"><Term>제한경쟁입찰자격</Term></h2>
        <p className="small muted">보유한 자격을 모두 선택하세요. 등록번호와 일자는 받지 않습니다.</p>
        <div className="qual-grid">
          {qualOptions.map((q) => (
            <label key={q.qualification_code} className="chip-check">
              <input type="checkbox" checked={form.qualifications.some((x) => x.code === q.qualification_code)} onChange={() => toggleQualification(q)} />
              {q.qualification_name}
            </label>
          ))}
        </div>
        <p className="xsmall muted">주력분야는 입력받지 않습니다. 주력분야 제한이 있는 공고는 &lsquo;확인 필요&rsquo;로 표시됩니다.</p>
      </section>
      </fieldset>

      {admin ? <Members companyId={company.id} readOnly /> : company && myRole === "OWNER" && <Members companyId={company.id} onOwnerChanged={() => refreshCompany(company.id)} />}

      {!testMode && !admin && <NotificationCard />}

      {dup && (admin ? (
        <NoticeBox tone="warn" icon="!">이 사업자등록번호는 이미 다른 업체(<strong>{dup.company_name}</strong>)가 쓰고 있어 저장할 수 없습니다.</NoticeBox>
      ) : <DuplicateNotice company={dup} onRequested={() => refreshCompany()} />)}
      {serverError && <NoticeBox tone="danger" icon="!">{serverError}</NoticeBox>}

      <div className="form-actions">
        {isNew && !testMode && <button type="button" className="btn btn-ghost" onClick={() => setStart(null)}>← 처음으로</button>}
        <span className="spacer" />
        {admin ? (
          <button type="button" className="btn" onClick={() => onAdminDone?.(null)}>← 목록으로</button>
        ) : (
          <Link to="/" className="btn">{canEdit ? "취소" : "추천 공고로"}</Link>
        )}
        {canEdit && <button type="submit" className="btn btn-primary" disabled={saving || Boolean(brnDup)}>{saving ? "저장 중…" : admin ? "관리자 권한으로 저장" : "저장하고 추천 공고 보기"}</button>}
      </div>

      {company && !testMode && !admin && (myRole === "OWNER" || myRole === "MEMBER") && (
        <CompanyExit company={company} owner={myRole === "OWNER"} onDone={() => { setStart(null); refreshCompany(null); }} />
      )}
      {!testMode && !admin && !user.is_admin && <Withdraw />}
    </form>
  );
}

/** 업체 소유자·관리자: 합류 요청 승인·거절, 소유자 넘기기. readOnly: 관리자 조회용 (목록만) */
function Members({ companyId, onOwnerChanged, readOnly = false }) {
  const [members, setMembers] = useState(null);
  const [error, setError] = useState("");
  useEffect(() => {
    api.fetchMembers(companyId).then((r) => setMembers(r.members)).catch((e) => setError(e.message));
  }, [companyId]);
  const decide = async (userId, status) => {
    setError("");
    try {
      const r = await api.setMemberStatus(companyId, userId, status);
      setMembers(r.members);
    } catch (e) {
      setError(e.message);
    }
  };
  const handOver = async (m) => {
    if (!window.confirm(`${m.email} 님에게 소유자를 넘길까요? 넘기면 나는 구성원이 되어 업체정보를 수정할 수 없습니다.`)) return;
    setError("");
    try {
      await api.transferOwner(companyId, m.user_id);
      onOwnerChanged();
    } catch (e) {
      setError(e.message);
    }
  };
  if (!members || members.length < (readOnly ? 1 : 2)) return error ? <NoticeBox tone="danger" icon="!">{error}</NoticeBox> : null;
  const LABEL = { ACTIVE: "소속", PENDING: "승인 대기", REJECTED: "거절됨" };
  return (
    <section className="card card-pad form-section" aria-labelledby="sec-members">
      <h2 id="sec-members" className="card-title">업체 구성원</h2>
      <ul className="member-list">
        {members.map((m) => (
          <li key={m.user_id}>
            <span>{m.email}</span>
            <span className="badge badge-outline">{m.role === "OWNER" ? "소유자" : LABEL[m.membership_status]}</span>
            {!readOnly && m.role !== "OWNER" && m.membership_status === "PENDING" && (
              <span className="member-actions">
                <button type="button" className="btn btn-sm btn-primary" onClick={() => decide(m.user_id, "ACTIVE")}>승인</button>
                <button type="button" className="btn btn-sm" onClick={() => decide(m.user_id, "REJECTED")}>거절</button>
              </span>
            )}
            {!readOnly && m.role !== "OWNER" && m.membership_status === "ACTIVE" && (
              <span className="member-actions">
                <button type="button" className="btn btn-sm" onClick={() => handOver(m)}>소유자 넘기기</button>
              </span>
            )}
          </li>
        ))}
      </ul>
      {error && <NoticeBox tone="danger" icon="!">{error}</NoticeBox>}
    </section>
  );
}

/** 합류 요청 버튼 (요청하면 소유자 승인 전까지 대기) */
function JoinButton({ company, onRequested }) {
  const [state, setState] = useState({ busy: false, error: "", done: false });
  const join = async () => {
    setState({ busy: true, error: "", done: false });
    try {
      await api.requestJoin(company.company_id);
      setState({ busy: false, error: "", done: true });
      onRequested();
    } catch (e) {
      setState({ busy: false, error: e.message, done: false });
    }
  };
  if (state.done) return <span className="small">합류 요청을 보냈습니다. 소유자가 승인하면 함께 쓸 수 있습니다.</span>;
  return (
    <>
      <button type="button" className="btn btn-sm btn-primary" onClick={join} disabled={state.busy}>{state.busy ? "요청 중…" : "이 업체에 합류 요청"}</button>
      {state.error && <p className="field-error">{state.error}</p>}
    </>
  );
}

/** 사업자등록번호로 기존 업체 찾아 합류 요청 */
function JoinCompany({ onBack, onRequested }) {
  const [brn, setBrn] = useState("");
  const [found, setFound] = useState(null);
  const [error, setError] = useState("");
  const find = async (e) => {
    e.preventDefault();
    setError("");
    setFound(null);
    try {
      setFound((await api.lookupCompany(brn)).companies);
    } catch (err) {
      setError(err.message);
    }
  };
  return (
    <section className="card card-pad form-section" aria-labelledby="join-title">
      <h2 id="join-title" className="card-title">내 업체에 합류</h2>
      <p className="small muted">동료가 등록한 업체의 사업자등록번호를 입력하세요. 업체 소유자가 승인하면 업체정보를 함께 씁니다.</p>
      <form className="join-row" onSubmit={find}>
        <input className="input num" inputMode="numeric" placeholder="사업자등록번호 10자리" value={brn} onChange={(e) => setBrn(e.target.value)} aria-label="사업자등록번호" />
        <button type="submit" className="btn" disabled={!brn.trim()}>찾기</button>
      </form>
      {error && <p className="field-error">{error}</p>}
      {found && found.length === 0 && (
        <p className="small">이 번호로 등록된 업체가 없습니다. 번호를 확인하거나, 우리 업체를 새로 등록하세요.</p>
      )}
      {found?.map((c) => (
        <div key={c.company_id} className="join-found">
          <p>
            <strong>{c.company_name}</strong> <span className="muted small">({c.area_limit_name} · {c.region_name})</span>
            <br />
            <span className="small">이 업체가 맞나요?</span>
          </p>
          <JoinButton company={c} onRequested={onRequested} />
        </div>
      ))}
      <div className="form-actions">
        <button type="button" className="btn btn-ghost" onClick={onBack}>← 처음으로</button>
      </div>
    </section>
  );
}

/** 저장하려던 사업자등록번호가 이미 등록된 경우 (서버 409) */
function DuplicateNotice({ company, onRequested }) {
  return (
    <NoticeBox tone="warn" icon="!">
      <p>
        이미 등록된 업체입니다: <strong>{company.company_name}</strong>
        {company.area_limit_name && <span className="muted"> ({company.area_limit_name} · {company.region_name})</span>}.
        같은 회사라면 새로 등록하지 말고 합류를 요청하세요.
      </p>
      <div style={{ marginTop: 8 }}><JoinButton company={company} onRequested={onRequested} /></div>
    </NoticeBox>
  );
}

/** 합류 요청 승인 대기 안내 + 요청 취소 */
function PendingRequests({ requests, onChanged }) {
  const [error, setError] = useState("");
  const cancel = async (r) => {
    if (!window.confirm(`${r.company_name} 합류 요청을 취소할까요?`)) return;
    setError("");
    try {
      await api.leaveCompany(r.company_id);
      onChanged();
    } catch (e) {
      setError(e.message);
    }
  };
  return (
    <>
      {requests.map((r) => (
        <NoticeBox key={r.company_id} tone="warn" icon="!">
          <div className="pending-row">
            <span><strong>{r.company_name}</strong> 합류 요청이 승인 대기 중입니다. 업체 소유자가 승인하면 업체정보를 함께 쓸 수 있습니다.</span>
            <button type="button" className="btn btn-sm" onClick={() => cancel(r)}>요청 취소</button>
          </div>
        </NoticeBox>
      ))}
      {error && <NoticeBox tone="danger" icon="!">{error}</NoticeBox>}
    </>
  );
}

/** 소유자: 업체 삭제 (되돌릴 수 없음) · 구성원: 업체 나가기 */
function CompanyExit({ company, owner, onDone }) {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const run = async () => {
    const ok = owner
      ? window.confirm(`'${company.name}' 업체를 삭제할까요?

업체정보, 면허·자격, 저장한 점수 계산 입력값이 모두 지워지고 되돌릴 수 없습니다.`)
      : window.confirm(`'${company.name}' 업체에서 나갈까요?

나가면 이 업체 정보로 공고 추천을 받을 수 없습니다. 다시 쓰려면 합류를 요청해 소유자 승인을 받아야 합니다.`);
    if (!ok) return;
    setBusy(true);
    setError("");
    try {
      await (owner ? api.deleteCompany(company.id) : api.leaveCompany(company.id));
      onDone();
    } catch (e) {
      setError(e.message);
    } finally {
      setBusy(false);
    }
  };
  return (
    <section className="card card-pad form-section company-exit" aria-labelledby="sec-exit">
      <h2 id="sec-exit" className="card-title">{owner ? "업체 삭제" : "업체 나가기"}</h2>
      <p className="small muted">
        {owner
          ? "업체와 업체 데이터(면허·자격·점수 계산 입력값)가 모두 지워지고 되돌릴 수 없습니다. 승인된 다른 구성원이 있으면 삭제할 수 없으니, 먼저 소유자를 넘기거나 구성원이 나가야 합니다."
          : "이 업체에서 나갑니다. 소유자는 나갈 수 없으니 소유자라면 먼저 소유자를 넘기세요."}
      </p>
      {error && <NoticeBox tone="danger" icon="!">{error}</NoticeBox>}
      <div>
        <button type="button" className="btn btn-sm btn-danger" onClick={run} disabled={busy}>
          {busy ? "처리 중…" : owner ? "업체 삭제" : "업체 나가기"}
        </button>
      </div>
    </section>
  );
}

/** 알림 설정 칸 (사용자 개인 설정: 내 아이디, 메일로 받을 알림) */
/** 회원 탈퇴 (#166). 비밀번호를 확인하고 탈퇴 상태로 바꾼다 (30일 보관 뒤 삭제, 복구 없음).
 *  막는 경우(관리자·구성원 있는 업체 소유자 등)와 비밀번호 틀림은 서버 400 문구를 그대로 보여 준다.
 *  탈퇴 API(#173)가 배포되기 전(WITHDRAW_READY=false)에는 비밀번호 칸 없이 화면에서 탈퇴 요청을 보낸다 (#175).
 *  배포 뒤에도 서버가 404면 메일로 요청하도록 안내한다. 업체정보 화면 form 안에 들어가므로 form 을 쓰지 않는다 */
function Withdraw() {
  if (!WITHDRAW_READY) return <WithdrawRequest />;
  return <WithdrawForm />;
}

// 탈퇴 API 전: 로그인한 채로 탈퇴 요청을 의견 보내기로 보낸다. 세션 회원으로 기록돼 메일보다 본인 확인이 확실하다.
// 관리자는 의견 관리(알림)에서 보고 회원관리에서 삭제한 뒤 가입 이메일로 알린다 (#175 후속)
function WithdrawRequest() {
  const { user, company } = useAppState();
  const [open, setOpen] = useState(false);
  const [reason, setReason] = useState("");
  const [agree, setAgree] = useState(false);
  const [state, setState] = useState({ busy: false, error: "", done: false });
  const send = async () => {
    if (!window.confirm("탈퇴를 요청할까요? 운영팀이 확인하면 회원·업체 정보가 바로 삭제되고 복구할 수 없습니다.")) return;
    setState({ busy: true, error: "", done: false });
    try {
      await sendFeedback({
        kind: "general",
        category: "INCONVENIENT", // 의견 유형에 '탈퇴'가 없어 머리말로 구분한다
        message: [
          "[회원 탈퇴 요청]",
          `가입 이메일: ${user.email}`,
          `업체: ${company?.name ?? "없음"}`,
          `사유: ${reason.trim() || "(적지 않음)"}`,
        ].join("\n"),
        email: user.email,
        context: { ...feedbackContext({ user, company }), request: "withdraw" },
      });
      setState({ busy: false, error: "", done: true });
    } catch (e) {
      setState({ busy: false, error: e.message, done: false });
    }
  };
  return (
    <section className="card card-pad form-section company-exit" aria-labelledby="sec-withdraw">
      <h2 id="sec-withdraw" className="card-title">회원 탈퇴</h2>
      {state.done ? (
        <NoticeBox tone="info">
          탈퇴 요청을 보냈습니다. 운영팀이 확인한 뒤 회원·업체 정보를 삭제하고, 결과를 가입한 이메일({user.email})로 알려 드립니다.
        </NoticeBox>
      ) : !open ? (
        <>
          <p className="small muted">입찰메이트 계정을 없앱니다. 여기서 탈퇴를 요청하면 운영팀이 확인한 뒤 처리합니다.</p>
          <div><button type="button" className="btn btn-sm btn-danger" onClick={() => setOpen(true)}>회원 탈퇴</button></div>
        </>
      ) : (
        <>
          <ul className="withdraw-notes small">
            <li>운영팀이 확인하면 회원·업체 정보를 바로 삭제합니다. 삭제한 뒤에는 복구할 수 없습니다.</li>
            <li>구성원이 있는 업체의 소유자라면 먼저 다른 구성원에게 소유자를 넘겨 주세요.</li>
            <li>처리 결과는 가입한 이메일({user.email})로 알려 드립니다.</li>
            <li>자세한 내용은 <Link to="/privacy" target="_blank" rel="noreferrer">개인정보처리방침</Link>을 확인하세요.</li>
          </ul>
          <label className="field">
            <span className="field-label">탈퇴 사유 (선택)</span>
            <textarea className="input" rows={3} maxLength={500} value={reason} onChange={(e) => setReason(e.target.value)} placeholder="서비스 개선에 참고합니다." />
          </label>
          <label className="auth-check">
            <input type="checkbox" checked={agree} onChange={(e) => setAgree(e.target.checked)} /> 위 내용을 확인했고 탈퇴를 요청합니다.
          </label>
          {state.error && <NoticeBox tone="danger" icon="!">{state.error} 계속 안 되면 가입한 이메일 계정에서 <a href={WITHDRAW_MAILTO}>{CONTACT_EMAIL}</a>으로 요청해 주세요.</NoticeBox>}
          <div className="withdraw-actions">
            <button type="button" className="btn btn-sm" onClick={() => { setOpen(false); setAgree(false); setState({ busy: false, error: "", done: false }); }} disabled={state.busy}>취소</button>
            <button type="button" className="btn btn-sm btn-danger" onClick={send} disabled={state.busy || !agree}>
              {state.busy ? "보내는 중…" : "탈퇴 요청 보내기"}
            </button>
          </div>
        </>
      )}
    </section>
  );
}

function WithdrawForm() {
  const { signOut } = useAppState();
  const navigate = useNavigate();
  const [open, setOpen] = useState(false);
  const [password, setPassword] = useState("");
  const [agree, setAgree] = useState(false);
  const [state, setState] = useState({ busy: false, error: "", missing: false });
  const close = () => {
    setOpen(false);
    setPassword("");
    setAgree(false);
    setState({ busy: false, error: "", missing: false });
  };
  const run = async () => {
    if (!window.confirm("정말 탈퇴할까요? 탈퇴하면 바로 로그아웃되고 다시 로그인할 수 없습니다.")) return;
    setState({ busy: true, error: "", missing: false });
    try {
      await api.withdraw(password);
      window.alert(`탈퇴했습니다. 회원 정보는 ${WITHDRAW_DAYS}일 뒤 삭제됩니다.`);
      await signOut();
      navigate("/", { replace: true });
    } catch (e) {
      // 401: 로그인이 풀림 (비밀번호 틀림은 400). /api/auth/* 는 client.js 가 알리지 않아 여기서 알린다 → 위쪽 '다시 로그인' 안내
      if (e.status === 401) {
        setState({ busy: false, error: "로그인이 만료되어 탈퇴하지 못했습니다. 다시 로그인한 뒤 탈퇴해 주세요.", missing: false });
        window.dispatchEvent(new Event(api.UNAUTHORIZED_EVENT));
      }
      // 404·405: 서버에 탈퇴 API 가 아직 없다
      else if (e.status === 404 || e.status === 405) setState({ busy: false, error: "", missing: true });
      else setState({ busy: false, error: e.message, missing: false });
    }
  };
  return (
    <section className="card card-pad form-section company-exit" aria-labelledby="sec-withdraw">
      <h2 id="sec-withdraw" className="card-title">회원 탈퇴</h2>
      {!open ? (
        <>
          <p className="small muted">입찰메이트 계정을 없앱니다. 탈퇴는 되돌릴 수 없습니다.</p>
          <div><button type="button" className="btn btn-sm btn-danger" onClick={() => setOpen(true)}>회원 탈퇴</button></div>
        </>
      ) : (
        <>
          <ul className="withdraw-notes small">
            <li>탈퇴하면 바로 로그아웃되고, 이 계정으로 다시 로그인할 수 없습니다.</li>
            <li>회원 정보는 {WITHDRAW_DAYS}일 동안 보관한 뒤 삭제하며, 탈퇴는 되돌릴 수 없습니다. 같은 이메일로 다시 가입하면 새 계정으로 시작합니다.</li>
            <li>혼자 쓰던 업체는 바로 삭제되고, 다른 업체 소속과 합류 요청도 바로 빠집니다.</li>
            <li>구성원이 있거나 합류 요청이 와 있는 업체의 소유자는 먼저 업체 구성원에서 소유자를 넘기거나 요청을 처리해야 합니다.</li>
            <li>자세한 내용은 <Link to="/privacy" target="_blank" rel="noreferrer">개인정보처리방침</Link>을 확인하세요.</li>
          </ul>
          <label className="field">
            <span className="field-label">비밀번호 확인</span>
            <input className="input" type="password" autoComplete="current-password" value={password} onChange={(e) => setPassword(e.target.value)} aria-label="탈퇴 비밀번호 확인" />
          </label>
          <label className="auth-check">
            <input type="checkbox" checked={agree} onChange={(e) => setAgree(e.target.checked)} /> 위 내용을 확인했고 탈퇴합니다.
          </label>
          {state.missing && (
            <NoticeBox tone="warn" icon="!">
              회원 탈퇴 기능을 준비하고 있습니다. 지금은 가입한 이메일 계정에서 <a href={`mailto:${CONTACT_EMAIL}`}>{CONTACT_EMAIL}</a>으로 탈퇴를 요청해 주시면 본인 확인 뒤 처리합니다.
            </NoticeBox>
          )}
          {state.error && <NoticeBox tone="danger" icon="!">{state.error}</NoticeBox>}
          <div className="withdraw-actions">
            <button type="button" className="btn btn-sm" onClick={close} disabled={state.busy}>취소</button>
            <button type="button" className="btn btn-sm btn-danger" onClick={run} disabled={state.busy || !password || !agree}>
              {state.busy ? "처리 중…" : "탈퇴하기"}
            </button>
          </div>
        </>
      )}
    </section>
  );
}
function NotificationCard() {
  return (
    <section className="card card-pad form-section" aria-labelledby="sec-noti">
      <h2 id="sec-noti" className="card-title">알림 설정</h2>
      <NotificationSettings />
    </section>
  );
}

/** 관리자: 전체 업체 조회 / 업체정보 수정 화면으로 가는 버튼 (따로) */
function AdminCompaniesLink() {
  return (
    <div className="start-grid">
      <Link to="/admin/companies" className="card card-pad start-card admin-companies-link">
        <strong>전체 업체 조회 (관리자) →</strong>
        <span className="small muted">전체 업체의 정보와 구성원을 봅니다. 고칠 수는 없습니다.</span>
      </Link>
      <Link to="/admin/companies/edit" className="card card-pad start-card admin-companies-link">
        <strong>업체정보 수정 (관리자) →</strong>
        <span className="small muted">업체가 요청했거나 잘못된 정보를 관리자 권한으로 고칩니다.</span>
      </Link>
    </div>
  );
}
