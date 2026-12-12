import { useState } from "react";
import { Link } from "react-router-dom";
import { downloadAttachment } from "../../api/client.js";
import "./SummaryTab.css";
import { CATEGORY_LABEL, ruleDetail, useEvaluation } from "../../lib/useEvaluation.js";
import { useAppState } from "../../state/AppState.jsx";
import { Disclaimer, EmptyState, JudgmentBadge, NoticeBox, Source, Term } from "../ui.jsx";
import { PQ_MESSAGE } from "../../lib/adapt.js";
import Attachments, { CriteriaFiles, criteriaHint, reviewHint } from "./Attachments.jsx";
import { FeedbackReaction } from "../Feedback.jsx";
import Briefing from "./Briefing.jsx";

export default function SummaryTab({ notice }) {
  const { company, testMode } = useAppState();
  const { judgment } = notice;
  const ev = useEvaluation(notice.id, testMode ? undefined : company?.id);

  return (
    <>
      <Briefing notice={notice} />

      <section className="card card-pad" aria-labelledby="sum-judge" data-reveal>
        <h2 id="sum-judge" className="section-title">
          SRM 투찰제한 <Term>1차 판정</Term>
          {judgment.overall && <JudgmentBadge status={judgment.overall} />}
        </h2>
        {!company && (
          <p className="small" style={{ marginBottom: 10 }}>
            <Link to="/company" className="btn btn-sm btn-primary">업체정보 등록하고 비교하기</Link>
          </p>
        )}
        <div className="table-wrap">
          <table className="table">
            <thead>
              <tr>
                <th scope="col">항목</th>
                <th scope="col">공고 조건</th>
                <th scope="col">우리 업체</th>
                <th scope="col">판정</th>
                <th scope="col">심사 방식</th>
              </tr>
            </thead>
            <tbody>
              {judgment.items.map((item) => (
                <tr key={item.key}>
                  <th scope="row" style={{ background: "transparent", color: "var(--text)", fontSize: ".88rem" }}>
                    {item.key === "qualification" ? <Term>제한경쟁입찰자격</Term> : item.key === "licenseMain" ? <Term>주력분야</Term> : item.label}
                  </th>
                  <td>{item.required}</td>
                  <td>{item.company}</td>
                  <td>
                    {item.status ? <JudgmentBadge status={item.status} compact /> : <span className="muted small">-</span>}
                    {/* 충족·해당 없음·불일치는 뱃지·공고 조건 칸과 같은 내용이라 문장을 숨긴다 (#136). 확인 필요는 할 일을 알려 주므로 유지.
                        reason 값 자체는 AI 질문 답변에서도 쓰므로 그대로 둔다 */}
                    {!["MATCH", "NOT_APPLICABLE", "MISMATCH"].includes(item.status) && <p className="xsmall muted" style={{ marginTop: 4 }}>{item.reason}</p>}
                    <Source text={item.source} label="근거" />
                  </td>
                  <td>
                    <span className={`badge ${item.mode === "AUTO" ? "badge-outline" : "badge-warn"}`}>
                      <Term term={item.mode === "AUTO" ? "자동심사" : "수동심사"}>{item.mode === "AUTO" ? "자동" : "수동"}</Term>
                    </span>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
        {!company && <p className="xsmall muted sum-foot">SRM에 등록된 조건입니다. 업체정보를 등록하면 우리 업체와 비교해 판정합니다.</p>}
        <div style={{ marginTop: 12 }}>
          <Disclaimer>SRM 자동심사를 충족해도 최종 참가 자격을 보장하지 않습니다. 공고문의 추가 조건(실적·대기업 제한·공동수급 등)과 담당자 확인이 우선합니다.</Disclaimer>
        </div>
        {judgment.overall && (
          <FeedbackReaction target="judgment" refId={notice.id} question="이 판정이 맞나요?" extra={{ overall: judgment.overall }} />
        )}
      </section>

      <section className="card card-pad" aria-labelledby="sum-extra" data-reveal>
        <h2 id="sum-extra" className="section-title">공고문 추가 참가 조건</h2>
        <Participation notice={notice} />
        <p className="xsmall muted sum-foot">SRM 코드로 확인할 수 없는 실적·대기업 제한·공동수급 같은 조건입니다.</p>
      </section>

      <section className="card card-pad" aria-labelledby="sum-criteria" data-reveal>
        <h2 id="sum-criteria" className="section-title"><Term>적격심사</Term> 기준</h2>
        <Criteria ev={ev} notice={notice} />
      </section>

      <Attachments notice={notice} />
    </>
  );
}

/** #65: 공고문 입찰참가자격 조항 원문 */
function Participation({ notice }) {
  const p = notice.participation;
  const [dl, setDl] = useState({ busy: false, error: null });

  if (!p) {
    return (
      <p className="small muted" style={{ marginTop: 8 }}>
        공고문 참가자격 조항을 불러오지 못했습니다. 아래 원본 문서의 공고문에서 직접 확인하세요.
      </p>
    );
  }
  if (p.status === "공고문 없음") {
    return <EmptyState title="공고문을 확보하지 못했습니다">SRM에서 공고문 원문을 직접 확인해 주세요.</EmptyState>;
  }
  if (p.status !== "추출됨" || !p.items.length) {
    return (
      <p className="small muted" style={{ marginTop: 8 }}>
        공고문에서 참가자격 조항을 찾지 못했습니다. 원문을 확인하세요.
      </p>
    );
  }

  // 공고마다 다른 조건을 먼저. ※ 항목은 자격 조건이 아니라 참고 사항이라 따로 모으고(꼭 볼 것 먼저),
  // 거의 모든 공고에 같은 일반 제한 조항은 접어서 맨 아래에
  const main = p.items.filter((it) => !it.common && !it.note);
  const notes = p.items.filter((it) => !it.common && it.note).sort((x, y) => Number(y.important) - Number(x.important));
  const common = p.items.filter((it) => it.common);

  // 조항 제목 뒤 문장(intro)은 따로 굵게 보여 주므로 제목에서는 뺀다
  const heading = p.intro && p.heading?.includes(p.intro) ? p.heading.replace(p.intro, "").replace(/[\s:：]+$/, "") : p.heading;

  const download = async () => {
    setDl({ busy: true, error: null });
    try {
      await downloadAttachment(p.attachmentId, p.fileName);
      setDl({ busy: false, error: null });
    } catch (e) {
      setDl({ busy: false, error: `받지 못했습니다: ${e.message}` });
    }
  };

  return (
    <div className="pc">
      {heading && <p className="pc-heading">{heading}</p>}
      {p.intro && <p className="pc-intro">{p.intro}</p>}
      {main.length > 0 && (
        <ol className="pc-list">
          {main.map((it) => <Clause key={it.key} item={it} />)}
        </ol>
      )}
      {notes.length > 0 && (
        <div className="pc-notes">
          <p className="pc-notes-title">참고 사항</p>
          <ul>
            {notes.map((it) => (
              <li key={it.key} className={it.important ? "is-important" : undefined} title={it.source ?? undefined}>
                {it.important && <span className="pc-must" aria-label="꼭 확인">!</span>}
                <span>{it.head}</span>
                {it.details.length > 0 && <ClauseLines lines={it.details} />}
              </li>
            ))}
          </ul>
        </div>
      )}
      {common.length > 0 && (
        <details className="pc-common">
          <summary>
            모든 공고에 들어가는 일반 제한 조항 {common.length}개
            <span className="xsmall muted"> · {common.map((it) => it.common).join(", ")}</span>
          </summary>
          <ol className="pc-list">
            {common.map((it) => <Clause key={it.key} item={it} />)}
          </ol>
        </details>
      )}
      <p className="xsmall muted pc-foot">
        공고문 원문에서 가져온 조항입니다. 우리 업체가 충족하는지는 직접 확인하세요.
        {p.fileName && (
          <>
            {" "}파일:{" "}
            {p.attachmentId ? (
              <button type="button" className="att-link pc-file" onClick={download} disabled={dl.busy} title="눌러서 원본 파일 받기">
                {dl.busy ? "받는 중…" : p.fileName}
              </button>
            ) : (
              p.fileName
            )}
          </>
        )}
      </p>
      {dl.error && <p className="xsmall att-error" role="status">{dl.error}</p>}
    </div>
  );
}

/**
 * 조항 하나. 첫 문장, ①·② 선택 조건, 꼭 봐야 하는 줄(자동 부적격, 담당자 연락 등)은 항상 보이고
 * ○·- 세부 줄과 표만 '세부 내용 보기'로 펼친다. 문장을 중간에서 자르지 않는다.
 */
function Clause({ item }) {
  const [open, setOpen] = useState(false);
  const n = item.details.length;
  return (
    <li>
      <span className="pc-label" aria-hidden="true" title={item.source ?? undefined}>{item.label}</span>
      <div className="pc-body">
        <p className="pc-text">{item.head}</p>
        {item.options.length > 0 && <ClauseLines lines={item.options} className="pc-options" />}
        {item.mustRead.map((l) => (
          <p key={l} className="pc-mustline"><span className="pc-must" aria-label="꼭 확인">!</span>{l.replace(/^※\s*/, "")}</p>
        ))}
        {n > 0 && (
          <>
            <button type="button" className="pc-more" aria-expanded={open} onClick={() => setOpen((v) => !v)}>
              {open ? "세부 내용 접기" : `세부 내용 ${n}줄 보기`}
            </button>
            {open && <ClauseLines lines={item.details} className="pc-rest" />}
          </>
        )}
        {open && item.source && <p className="xsmall muted pc-src">원문 위치: {item.source}</p>}
      </div>
    </li>
  );
}

/** 세부 줄 묶음. " | "로 나뉜 줄이 이어지면 표로 보여 준다 */
function ClauseLines({ lines, className = "" }) {
  const blocks = [];
  for (const l of lines) {
    const isRow = l.includes(" | ");
    const last = blocks[blocks.length - 1];
    if (isRow && last?.table) last.rows.push(l.split(" | ").map((c) => c.trim()));
    else if (isRow) blocks.push({ table: true, rows: [l.split(" | ").map((c) => c.trim())] });
    else blocks.push({ table: false, text: l });
  }
  return (
    <div className={`pc-lines ${className}`}>
      {blocks.map((b, i) =>
        b.table ? (
          <div key={i} className="table-wrap pc-table">
            <table className="table">
              <tbody>
                {b.rows.map((r, j) => (
                  <tr key={j}>{r.map((c, k) => (j === 0 ? <th key={k} scope="col">{c}</th> : <td key={k}>{c}</td>))}</tr>
                ))}
              </tbody>
            </table>
          </div>
        ) : (
          <p key={i}>{b.text}</p>
        ),
      )}
    </div>
  );
}

function Criteria({ ev, notice }) {
  if (ev.state === "loading") return <div className="skeleton" style={{ height: 120, marginTop: 12 }} />;
  if (ev.state === "error") return <EmptyState title="배점을 불러오지 못했습니다">{ev.error.message}</EmptyState>;
  const { evaluation } = ev;
  if (notice.isPq || evaluation.pq) {
    return (
      <div style={{ marginTop: 12 }}>
        <NoticeBox tone="info">
          <strong className="hint-line">PQ(사전심사) 공고입니다.</strong>{evaluation.reason || PQ_MESSAGE}
          <CriteriaFiles notice={notice} />
        </NoticeBox>
      </div>
    );
  }
  if (evaluation.under_review) {
    return (
      <div style={{ marginTop: 12 }}>
        <NoticeBox tone="info">
          <strong className="hint-line">배점은 관리자가 확인하고 있습니다.</strong>{reviewHint(evaluation.review_reason, notice)}
          <CriteriaFiles notice={notice} />
        </NoticeBox>
      </div>
    );
  }
  if (!evaluation.rules.length) {
    return (
      <div style={{ marginTop: 12 }}>
        <NoticeBox tone="danger" icon="!">
          <strong className="hint-line">배점을 확인하지 못했습니다.</strong>{criteriaHint(evaluation.reason, notice)}
          <CriteriaFiles notice={notice} />
        </NoticeBox>
      </div>
    );
  }
  const { summary } = evaluation;
  const rows = evaluation.rules.filter((r) => r.category !== "PASS_SCORE");
  return (
    <>
      {summary.pass_score != null && (
        <p className="pass-score">
          <Term>낙찰자 결정 기준 점수</Term> <strong className="num">{summary.pass_score}점</strong> 이상
        </p>
      )}
      {evaluation.status === "확인 필요" && (
        <NoticeBox tone="warn" icon="!">{evaluation.reason}. 표시된 항목은 원문과 대조해 주세요.</NoticeBox>
      )}
      <div className="table-wrap">
        <table className="table">
          <thead>
            <tr><th scope="col">평가 항목</th><th scope="col">배점</th><th scope="col">내용</th></tr>
          </thead>
          <tbody>
            {rows.map((r) => (
              <tr key={r.id}>
                <td>
                  <strong>{r.name}</strong>
                  {CATEGORY_LABEL[r.category] && r.name !== CATEGORY_LABEL[r.category] && <span className="xsmall muted"> · {CATEGORY_LABEL[r.category]}</span>}
                  {r.verification_status === "REVIEW" && <span className="badge badge-warn" style={{ marginLeft: 6 }}>원문 확인</span>}
                </td>
                <td className="num">{r.max_score == null ? "가감" : `${r.max_score}점`}</td>
                <td className="small">
                  {r.children.length ? r.children.map((c) => `${c.name}${c.max_score != null ? ` ${c.max_score}` : ""}`).join(" · ") : ruleDetail(r)}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      <p className="xsmall muted" style={{ marginTop: 6 }}>
        {summary.source === "업체 업로드" ? "우리 업체가 올린 기준서" : "수집한 기준서"}에서 자동 추출 · 파일: {summary.source_file} · 추출 {summary.extracted_at?.slice(0, 10)}
      </p>
    </>
  );
}
