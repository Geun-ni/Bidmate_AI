import { useState } from "react";
import { downloadAttachment } from "../../api/client.js";
import "./Attachments.css";

const SRM_URL = "https://srm.kepco.net";

/**
 * FUNC-018: 수집한 원본 문서(공고문·적격심사기준) 목록.
 * 파일 이름이나 [다운로드]를 누르면 서버에 저장된 원본을 받는다 (GET /api/attachments/<id>).
 * 서버가 아직 파일 받기를 지원하지 않으면(404) 그 줄에 안내와 SRM 바로가기를 보여 준다.
 */
export default function Attachments({ notice }) {
  // 못 받은 파일(RETRY)은 위 파일 줄에 이미 보이므로 여기서는 파일 자체가 없는 경우만
  const missing = Object.entries(notice.documents).filter(([, d]) => d.status === "PENDING" || d.status === "MISSING");
  const [state, setState] = useState({}); // 첨부 id → { busy, error }

  const download = async (f) => {
    setState((s) => ({ ...s, [f.id]: { busy: true } }));
    try {
      await downloadAttachment(f.id, f.name);
      setState((s) => ({ ...s, [f.id]: {} }));
    } catch (e) {
      const error = e.status === 404 ? "서버에서 아직 파일 받기를 지원하지 않습니다. SRM에서 받아 주세요." : `받지 못했습니다: ${e.message}`;
      setState((s) => ({ ...s, [f.id]: { error } }));
    }
  };

  return (
    <section className="card card-pad" aria-labelledby="att-title" data-reveal>
      <h2 id="att-title" className="section-title">원본 문서</h2>
      <p className="section-desc">배점·일정은 아래 문서에서 추출했습니다. 판단이 필요한 내용은 SRM 원문으로 꼭 확인하세요.</p>

      <ul className="att-list">
        {notice.attachments.map((f) => (
          <li key={f.id} className={f.ok ? undefined : "att-missing"}>
            <span className="att-kind">{f.kind}</span>
            <div className="att-main">
              {f.ok ? (
                <button type="button" className="att-name att-link" onClick={() => download(f)} title="눌러서 원본 파일 받기">{f.name}</button>
              ) : (
                <span className="att-name">{f.name}</span>
              )}
              <span className="xsmall muted">
                {f.ok ? `${f.ext?.toUpperCase() ?? ""} · ${f.size} · 출처: ${f.origin}` : `아직 받지 못함 (SRM에 파일이 열리면 자동으로 다시 받습니다) · 출처: ${f.origin}`}
              </span>
              {state[f.id]?.error && <span className="xsmall att-error" role="status">{state[f.id].error}</span>}
            </div>
            <div className="att-actions">
              {f.ok && (
                <button type="button" className="btn btn-sm btn-primary" onClick={() => download(f)} disabled={state[f.id]?.busy}>
                  {state[f.id]?.busy ? "받는 중…" : "⬇ 다운로드"}
                </button>
              )}
              <a className="btn btn-sm" href={SRM_URL} target="_blank" rel="noreferrer">SRM ↗</a>
            </div>
          </li>
        ))}
        {missing.map(([key, d]) => (
          <li key={key} className="att-missing">
            <span className="att-kind">{key === "criteria" ? "적격심사기준" : "공고문"}</span>
            <div className="att-main">
              <span className="att-name">{d.status === "PENDING" ? "수집 전" : "미확보"}</span>
              <span className="xsmall muted">
                {d.status === "PENDING" ? "아직 첨부파일을 수집하지 않았습니다." : "공식 API 첨부와 SRM 추가 조회에서 찾지 못했습니다."}
              </span>
            </div>
            <div className="att-actions">
              <a className="btn btn-sm" href={SRM_URL} target="_blank" rel="noreferrer">SRM에서 찾기 ↗</a>
            </div>
          </li>
        ))}
      </ul>
    </section>
  );
}

/**
 * 받아 온 적격심사기준 파일 받기 버튼. 배점을 못 읽었을 때 안내 상자 안에서 원문을 바로 열 수 있게 한다.
 * 받은 기준서가 없으면 아무것도 그리지 않는다.
 */
export function CriteriaFiles({ notice }) {
  const files = notice.attachments.filter((f) => f.ok && f.kind === "적격심사기준");
  const [state, setState] = useState({}); // 첨부 id → { busy, error }
  if (!files.length) return null;

  const download = async (f) => {
    setState((s) => ({ ...s, [f.id]: { busy: true } }));
    try {
      await downloadAttachment(f.id, f.name);
      setState((s) => ({ ...s, [f.id]: {} }));
    } catch (e) {
      setState((s) => ({ ...s, [f.id]: { error: `받지 못했습니다: ${e.message}` } }));
    }
  };

  return (
    <div className="criteria-files">
      {files.map((f) => (
        <div key={f.id} className="criteria-file">
          <button type="button" className="btn btn-sm btn-primary" onClick={() => download(f)} disabled={state[f.id]?.busy}>
            {state[f.id]?.busy ? "받는 중…" : "⬇ 기준서 받기"}
          </button>
          <span className="criteria-file-name">{f.name}{f.size ? ` · ${f.size}` : ""}</span>
          {state[f.id]?.error && <span className="xsmall att-error" role="status">{state[f.id].error}</span>}
        </div>
      ))}
    </div>
  );
}

/**
 * 배점이 없을 때 안내 문구. 이유(서버 reason)와 사용자가 할 일을 줄을 나눠 보여 준다.
 * inScoreTab: 점수 계산 탭(올리기 칸이 바로 아래)에서 쓸 때
 */
export function criteriaHint(reason = "", notice, { inScoreTab = false } = {}) {
  const hasFile = notice.attachments.some((f) => f.ok && f.kind === "적격심사기준");
  const upload = inScoreTab ? "아래에서 올려 주세요" : "점수 계산 탭에서 올려 주세요";
  let lines;
  if (/AI 분석 대기/.test(reason) && hasFile) {
    lines = [
      "기준서 파일은 받았지만 배점표 모양이 달라 자동으로 읽지 못했습니다.",
      "관리자가 기준서를 확인해 배점을 등록하는 중이며, 등록되면 이곳에서 바로 계산할 수 있습니다.",
      "그동안 아래 기준서를 열어 배점을 직접 확인하세요.",
    ];
  } else if (/DRM/.test(reason)) {
    lines = ["기준서에 문서보안(DRM)이 걸려 자동으로 읽지 못했습니다.", `SRM에서 기준서를 받아 ${upload}.`];
  } else {
    lines = [`${reason}.`, `SRM 첨부파일을 확인하거나, 적격심사기준 파일을 ${upload}.`];
  }
  return lines.map((l, i) => (
    <span key={i} className="hint-line">{l}</span>
  ));
}

/**
 * 배점을 관리자가 검토 중일 때 안내 (서버 evaluation.under_review, #202).
 * 공개 전이라 서버가 배점을 주지 않으므로 기준서 올리기 안내 대신 기다리라고 알린다.
 * reviewReason: "corrected" = 공고가 정정되어 다시 확인 중
 */
export function reviewHint(reviewReason, notice) {
  const hasFile = notice.attachments.some((f) => f.ok && f.kind === "적격심사기준");
  const lines = [
    reviewReason === "corrected" ? "공고가 정정되어 관리자가 바뀐 배점을 다시 확인하고 있습니다." : "관리자가 기준서를 보고 배점을 확인하고 있습니다.",
    "확인이 끝나면 배점이 표시되고 점수 계산 탭에서 바로 계산할 수 있습니다.",
    hasFile ? "그동안 아래 기준서를 열어 배점을 직접 확인하세요." : "그동안 SRM 원문에서 배점을 직접 확인하세요.",
  ];
  return lines.map((l, i) => (
    <span key={i} className="hint-line">{l}</span>
  ));
}
