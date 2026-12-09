import { Link } from "react-router-dom";
import { dday, shortDateTime } from "../../lib/format.js";
import { nextDeadline, trackStage } from "../../lib/notice.js";
import { useAppState } from "../../state/AppState.jsx";
import { Dday, Highlight, JudgmentBadge, Money, NoticeStatusBadge, Star, isInactive } from "../ui.jsx";
import "./NoticeCard.css";

/**
 * track: 관심공고 따라가기 보기. 투찰 마감이 지나도 개찰 전이면 진행 중으로 보고,
 * 다음 일정(신청 마감·투찰 마감·개찰)을 배지로 보여 준다.
 */
export default function NoticeCard({ notice, highlight, track = false }) {
  const { isFavorite, toggleFavorite } = useAppState();
  const stage = track ? trackStage(notice) : null;
  const inactive = track ? stage.done || notice.status === "CANCELLED" : isInactive(notice);
  const deadline = nextDeadline(notice);
  const missing = Object.entries(notice.documents).filter(([, d]) => d.status === "MISSING");
  const reviewReasons = notice.judgment?.reviewReasons ?? [];
  const overall = notice.judgment?.overall;

  return (
    <article className={`notice-card card j-${overall ?? "NONE"}${inactive ? " is-inactive" : ""}`}>
      <div className="nc-top">
        <div className="nc-badges">
          {track ? <StageBadge stage={stage} /> : <Dday iso={deadline.iso} inactive={inactive} />}
          {/* 따라가기 보기: '마감'(참가신청 마감)은 단계 배지가 대신 알려 주므로 뺀다 */}
          {!(track && notice.status === "CLOSED") && <NoticeStatusBadge status={notice.status} />}
          {notice.isNew && <span className="badge nc-new" title="최근 24시간 안에 새로 수집된 공고">NEW</span>}
          {notice.notStarted && <span className="badge badge-outline" title="참가신청 기간이 아직 시작되지 않았습니다">신청 {shortDateTime(notice.schedule.applyStart)} 시작</span>}
          {overall && <JudgmentBadge status={overall} ended={inactive} />}
        </div>
        <Star active={isFavorite(notice.id)} onToggle={() => toggleFavorite(notice.id)} title={notice.title} />
      </div>

      <h3 className="nc-title">
        <Link to={`/notices/${notice.id}`} className="nc-link"><Highlight text={notice.title} query={highlight} /></Link>
      </h3>
      <p className="nc-meta small muted">
        <span className={`type-tag type-${notice.type}`} title={notice.typeEstimated ? "공고명으로 추정한 구분" : undefined}>{notice.type === "SERVICE" ? "용역" : "공사"}</span>
        <span><Highlight text={notice.issuer} query={highlight} /></span>
        <span aria-hidden="true">·</span>
        <span className="num"><Highlight text={notice.id} query={highlight} /></span>
        <span aria-hidden="true">·</span>
        <span>{notice.regionLabel}</span>
        {notice.noticeDate && (
          <>
            <span aria-hidden="true">·</span>
            <span className="num">공고일 {notice.noticeDate.slice(2).replace(/-/g, ".")}</span>
          </>
        )}
      </p>

      <dl className="nc-facts">
        <div>
          <dt>추정가격</dt>
          <dd><Money value={notice.estimatedPrice} /></dd>
        </div>
        {/* 따라가기 보기에서 참가신청이 끝났으면 신청 마감 대신 개찰 일시를 보여 준다 (시간 순서: 투찰 마감 → 개찰) */}
        {track && stage.key !== "applyEnd" ? (
          <>
            <div>
              <dt>투찰 마감</dt>
              <dd className="num">{shortDateTime(notice.schedule.bidEnd)}</dd>
            </div>
            <div>
              <dt>개찰</dt>
              <dd className="num">{notice.schedule.opening ? shortDateTime(notice.schedule.opening) : <span className="muted">-</span>}</dd>
            </div>
          </>
        ) : (
          <>
            <div>
              <dt>참가신청 마감</dt>
              <dd className="num">{shortDateTime(notice.schedule.applyEnd)}</dd>
            </div>
            <div>
              <dt>투찰 마감</dt>
              <dd className="num">{shortDateTime(notice.schedule.bidEnd)}</dd>
            </div>
          </>
        )}
      </dl>

      {(reviewReasons.length > 0 || notice.correction || missing.length > 0) && (
        <ul className="nc-notes">
          {notice.correction && <li className="note-warn">{notice.correction}</li>}
          {reviewReasons.map((r) => (
            <li key={r} className="note-warn">확인 필요: {r}</li>
          ))}
          {missing.length > 0 && (
            <li className="note-danger">
              {missing.map(([k]) => (k === "criteria" ? "적격심사기준" : "공고문")).join("·")} 미확보 — 일부 분석이 제한됩니다
            </li>
          )}
        </ul>
      )}
    </article>
  );
}

/** 다음 일정 배지: "투찰 마감 D-2", "개찰 D-DAY", "개찰 끝남" */
function StageBadge({ stage }) {
  if (stage.done || !stage.iso) return <span className="dday dday-over">{stage.label}</span>;
  const d = dday(stage.iso);
  return <span className={`dday dday-${d.level}`}>{stage.label} {d.label}</span>;
}
