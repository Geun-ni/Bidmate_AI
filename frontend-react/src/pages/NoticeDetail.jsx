import { useEffect, useRef, useState } from "react";
import { fetchNotice, fetchNoticeSchedule } from "../api/client.js";
import { Link, useLocation, useNavigate, useParams, useSearchParams } from "react-router-dom";
import SummaryTab from "../components/detail/SummaryTab.jsx";
import ScoreTab from "../components/detail/ScoreTab.jsx";
import DocsTab from "../components/detail/DocsTab.jsx";
import { Dday, EmptyState, JudgmentBadge, Money, NoticeBox, NoticeStatusBadge, Star, Term, isInactive } from "../components/ui.jsx";
import { downloadIcs } from "../lib/calendar.js";
import { fullDateTime, shortDateTime, timeLeft } from "../lib/format.js";
import { STEPS, currentStep, nextDeadline } from "../lib/notice.js";
import { useAppState } from "../state/AppState.jsx";
import { useQna } from "../components/QnaPanel.jsx";
import "./NoticeDetail.css";

const TABS = [
  { id: "summary", label: "자격·심사기준 요약" },
  { id: "score", label: "점수 계산" },
  { id: "docs", label: "필요서류" },
];

export default function NoticeDetail() {
  const { id } = useParams();
  const [params, setParams] = useSearchParams();
  const { user, requireLogin, notices, loading, isFavorite, toggleFavorite, withJudgment } = useAppState();
  const qna = useQna();
  const listed = notices.find((n) => n.id === id);
  // 진행 중 목록에 없는 공고(마감된 공고, 주소로 바로 들어온 공고)는 따로 받는다
  const [single, setSingle] = useState({ id: null, notice: null, error: null });
  useEffect(() => {
    if (loading || listed || single.id === id) return undefined;
    let alive = true;
    fetchNotice(id)
      .then((n) => alive && setSingle({ id, notice: n, error: null }))
      .catch((e) => alive && setSingle({ id, notice: null, error: e }));
    return () => {
      alive = false;
    };
  }, [id, loading, listed, single.id]);
  // 적격심사 서류 제출기한: 날짜가 없고 기준서 원문 문구만 있다
  const [docDue, setDocDue] = useState(null);
  // 남은 시간 표시를 1분마다 새로 계산
  const [now, setNow] = useState(() => new Date());
  useEffect(() => {
    const t = setInterval(() => setNow(new Date()), 60000);
    return () => clearInterval(t);
  }, []);
  useEffect(() => {
    let alive = true;
    setDocDue(null);
    fetchNoticeSchedule(id)
      .then((r) => alive && setDocDue(r.events.find((e) => e.event_type === "QUALIFICATION_DOC_DUE") ?? null))
      .catch(() => {});
    return () => {
      alive = false;
    };
  }, [id]);
  const tabRefs = useRef([]);
  const tab = TABS.some((t) => t.id === params.get("tab")) ? params.get("tab") : "summary";
  const navigate = useNavigate();
  const location = useLocation();
  // 앱 안에서 들어왔으면 이전 화면(필터·스크롤 유지)으로, 주소로 바로 들어왔으면 목록으로
  const goBack = () => (location.key !== "default" ? navigate(-1) : navigate("/"));

  const notice = listed ?? (single.id === id ? withJudgment(single.notice) : null);
  const pending = !notice && (loading || single.id !== id);
  if (pending) return <div className="card card-pad"><div className="skeleton" style={{ height: 160 }} /></div>;
  if (!notice && single.error?.status === 401 && !user) {
    return (
      <div className="card">
        <EmptyState title="로그인하면 공고를 볼 수 있습니다" action={<Link to="/login" state={{ from: location.pathname }} className="btn btn-primary">로그인 / 회원가입</Link>} />
      </div>
    );
  }
  if (!notice) {
    return (
      <div className="card">
        <EmptyState title="공고를 찾을 수 없습니다" action={<Link to="/" className="btn btn-primary">추천 공고로 돌아가기</Link>}>
          {single.error?.status === 404 ? "수집 범위(한전 공사·용역 적격심사)에 없는 공고번호입니다." : "공고를 불러오지 못했습니다. 잠시 후 다시 시도해 주세요."}
        </EmptyState>
      </div>
    );
  }

  const inactive = isInactive(notice);
  const step = currentStep(notice, now);
  // 기준서 문구에서 '통보일로부터 N일 이상'의 N
  const dueDays = docDue?.note?.match(/(\d+)\s*일\s*이상/)?.[1] ?? docDue?.note?.match(/(\d+)\s*일/)?.[1] ?? null;
  const deadline = nextDeadline(notice);
  const selectTab = (next) => setParams(next === "summary" ? {} : { tab: next }, { replace: true });
  const onTabKey = (e, index) => {
    const delta = e.key === "ArrowRight" ? 1 : e.key === "ArrowLeft" ? -1 : 0;
    if (!delta) return;
    const next = (index + delta + TABS.length) % TABS.length;
    selectTab(TABS[next].id);
    tabRefs.current[next]?.focus();
  };

  return (
    <div className="detail">
      <div className="detail-nav no-print">
        <button type="button" className="btn btn-sm back-btn" onClick={goBack}>
          <span aria-hidden="true">←</span> 목록으로
        </button>
        <nav className="breadcrumb small" aria-label="위치">
          <Link to="/">추천 공고</Link> <span aria-hidden="true">›</span> <span className="num">{notice.id}</span>
        </nav>
      </div>

      <header className="card card-pad detail-head" data-reveal>
        <div className="dh-top">
          <div className="nc-badges">
            <Dday iso={deadline.iso} inactive={inactive} />
            <NoticeStatusBadge status={notice.status} />
            {notice.notStarted && <span className="badge badge-outline">참가신청 {fullDateTime(notice.schedule.applyStart)} 시작</span>}
            {notice.judgment.overall && <JudgmentBadge status={notice.judgment.overall} ended={inactive} />}
          </div>
          <Star active={isFavorite(notice.id)} onToggle={() => toggleFavorite(notice.id)} title={notice.title} />
        </div>
        <h1 className="dh-title">{notice.title}</h1>
        <p className="small muted">{notice.issuer} · <span className="num">{notice.id}</span> · {notice.category} · {notice.regionLabel}</p>

        {notice.correction && <NoticeBox tone="warn" icon="!">{notice.correction}</NoticeBox>}

        <dl className="dh-facts">
          <div><dt><Term>추정가격</Term></dt><dd><Money value={notice.estimatedPrice} /></dd></div>
          <div><dt><Term>기초금액</Term></dt><dd><Money value={notice.basePrice} /></dd></div>
          {/* 날짜는 아래 1·2·3 단계에 남은 시간과 함께 나오므로, 단계가 안 보이는 취소 공고에서만 여기 보여 준다 */}
          {step < 0 && (
            <>
              <div><dt>참가신청 마감</dt><dd className="num">{fullDateTime(notice.schedule.applyEnd)}</dd></div>
              <div><dt>투찰 마감</dt><dd className="num">{fullDateTime(notice.schedule.bidEnd)}</dd></div>
              <div><dt>개찰</dt><dd className="num">{fullDateTime(notice.schedule.opening)}</dd></div>
            </>
          )}
          {notice.aAmount !== null && (
            <div>
              <dt><Term>A값</Term></dt>
              <dd>{notice.aAmount === 0 ? <span className="muted" title="SRM에 A값이 0으로 등록됨 (주로 용역 공고)">해당 없음</span> : <Money value={notice.aAmount} />}</dd>
            </div>
          )}
          {docDue && (
            <div className="span-all doc-due">
              <dt>적격심사 서류 제출기한 <span className="badge badge-warn" style={{ marginLeft: 4 }}>통보 후 지정</span></dt>
              <dd>
                <p>
                  개찰 후 <strong>적격심사 대상자 통보</strong>
                  {dueDays ? <>일로부터 <strong>{dueDays}일 이상</strong> (정확한 날짜는 통보서 확인)</> : "를 받으면 기한이 정해집니다"}
                </p>
                <details className="source">
                  <summary>기준서 원문 보기</summary>
                  <blockquote>{docDue.note}</blockquote>
                </details>
              </dd>
            </div>
          )}
        </dl>

        {step >= 0 && (
          <ol className="stepper" aria-label="입찰 진행 단계">
            {STEPS.map((s, i) => {
              const iso = notice.schedule[s.key];
              const left = timeLeft(iso, now);
              return (
                <li key={s.key} className={i < step ? "done" : i === step ? "current" : ""} aria-current={i === step ? "step" : undefined}>
                  <span className="step-dot num">{i < step ? "✓" : i + 1}</span>
                  <span className="step-label"><Term term={s.term}>{s.label}</Term></span>
                  <span className="step-date num">{iso ? shortDateTime(iso) : "미정"}</span>
                  <span className={`step-left num${left && i === step ? " now" : ""}`}>{iso ? (left ?? (s.key === "opening" ? "개찰됨" : "마감됨")) : ""}</span>
                </li>
              );
            })}
          </ol>
        )}

        <div className="dh-actions no-print">
          <DocStatus documents={notice.documents} />
          <span className="spacer" />
          <button type="button" className="btn btn-sm btn-primary" onClick={() => (user ? qna.openQna(notice.id) : requireLogin("AI 질문은 로그인 후 이용할 수 있습니다."))} title={user ? undefined : "AI 질문은 로그인 후 쓸 수 있습니다"}>💬 이 공고에 대해 묻기</button>
          {!inactive && (
            <button type="button" className="btn btn-sm" onClick={() => downloadIcs(notice)}>📅 내 캘린더에 추가 (.ics)</button>
          )}
          <ShareButton notice={notice} />
        </div>
      </header>

      <div className="tabs no-print" role="tablist" aria-label="공고 상세" data-reveal style={{ "--i": 1 }}>
        {TABS.map((t, i) => (
          <button
            key={t.id}
            ref={(el) => (tabRefs.current[i] = el)}
            type="button"
            role="tab"
            id={`tab-${t.id}`}
            aria-selected={tab === t.id}
            aria-controls={`panel-${t.id}`}
            tabIndex={tab === t.id ? 0 : -1}
            onClick={() => selectTab(t.id)}
            onKeyDown={(e) => onTabKey(e, i)}
          >
            {t.label}
          </button>
        ))}
      </div>

      <div role="tabpanel" id={`panel-${tab}`} aria-labelledby={`tab-${tab}`} className="tab-panel">
        {tab === "summary" && <SummaryTab notice={notice} />}
        {tab === "score" && <ScoreTab key={notice.id} notice={notice} />}
        {tab === "docs" && <DocsTab notice={notice} />}
      </div>
    </div>
  );
}

function DocStatus({ documents }) {
  const items = [
    ["notice", "공고문"],
    ["criteria", "적격심사기준"],
  ];
  return (
    <ul className="doc-status" aria-label="문서 확보 상태">
      {items.map(([key, label]) => {
        const st = documents[key]?.status;
        const ok = st === "OK";
        const wait = st === "PENDING" || st === "RETRY"; // 수집 전 · 파일은 찾았지만 아직 못 받음 (다시 받는 중)
        const title = st === "RETRY" ? `${documents[key].fileName} — SRM에 파일이 아직 열리지 않아 다시 받는 중` : documents[key]?.fileName ?? (st === "PENDING" ? "아직 수집하지 않음" : "첨부에서 찾지 못함");
        return (
          <li key={key} className={`badge ${ok ? "badge-ok" : wait ? "badge-warn" : "badge-danger"}`} title={title}>
            {ok ? "✓" : wait ? "…" : "✕"} {label} {ok ? "확보" : st === "RETRY" ? "받는 중" : st === "PENDING" ? "수집 전" : "미확보"}
          </li>
        );
      })}
    </ul>
  );
}

/** 공고 링크 공유: 휴대폰은 공유 창(카톡 등), 그 밖에는 링크 복사. 받는 사람도 로그인해야 공고를 볼 수 있다 */
function ShareButton({ notice }) {
  const [done, setDone] = useState("");
  useEffect(() => {
    if (!done) return undefined;
    const t = setTimeout(() => setDone(""), 2500);
    return () => clearTimeout(t);
  }, [done]);
  const url = `${window.location.origin}/notices/${encodeURIComponent(notice.id)}`;
  const share = async () => {
    const mobile = window.matchMedia("(pointer: coarse)").matches;
    if (mobile && navigator.share) {
      try {
        await navigator.share({ title: notice.title, url });
        return;
      } catch (e) {
        if (e.name === "AbortError") return; // 공유 창을 닫음
      }
    }
    try {
      await navigator.clipboard.writeText(url);
      setDone("링크를 복사했습니다");
    } catch {
      window.prompt("아래 링크를 복사하세요.", url); // 클립보드 권한이 없을 때
    }
  };
  return (
    <button type="button" className="btn btn-sm" onClick={share} aria-live="polite">
      {done ? `✓ ${done}` : "🔗 링크 복사"}
    </button>
  );
}
