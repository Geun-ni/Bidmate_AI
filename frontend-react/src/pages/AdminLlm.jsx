import { useEffect, useMemo, useState } from "react";
import { Link, useSearchParams } from "react-router-dom";
import { fetchLlmFailure, fetchLlmFailures, fetchLlmUsage } from "../api/client.js";
import { EmptyState, NoticeBox } from "../components/ui.jsx";
import { useAppState } from "../state/AppState.jsx";
import "./AdminLlm.css";

/**
 * LLM 사용량·실패 사례 (/admin/llm) — 관리자만 (#101).
 * 위에서 아래로: 기간 → 한 줄 요약 → 기능 카드(누르면 그 기능만) → 날짜별 기록(누르면 그날 상세) → 최근 실패
 * API: GET /api/llm-usage?days= (날짜·기능별 집계 + 최근 결과 50건) · GET /api/admin/llm-failures?days= · GET …/<id>
 */
const TASKS = { evaluation_rules: "산식", required_documents: "제출서류", notice_qna: "챗봇", notice_briefing: "브리핑" };
const TASK_DESC = {
  evaluation_rules: "기준서에서 배점표 초안 만들기",
  required_documents: "공고에서 제출서류 초안 만들기",
  notice_qna: "AI 질문 답변",
  notice_briefing: "공고 상세 AI 브리핑",
};
const PHASES = { api: "AI 연결 오류", validation: "답 형식 오류", save: "저장 오류" };

/** HTTP 상태 → 쉬운 말 */
function httpText(code) {
  if (code === 429) return "AI 호출 한도 초과";
  if (code === 401 || code === 403) return "AI 사용 권한(API 키) 문제";
  if (code === 400) return "AI에 보낸 요청 형식 오류";
  if (code >= 500) return "AI 서버 오류";
  return "AI 서버가 요청을 거절함";
}

/**
 * 실패 사유를 쉬운 말로. 서버가 남긴 사유가 있으면 그대로, 없으면 오류 종류·HTTP 상태·단계로 짐작한다.
 * → { text, guessed } (guessed: 서버가 사유를 안 남겨 화면이 짐작한 문장)
 */
function reasonOf(f) {
  if (f.reason) return { text: f.reason, guessed: false };
  if (f.http_status) return { text: `${httpText(Number(f.http_status))} (HTTP ${f.http_status})`, guessed: true };
  if (f.error_type === "connection") return { text: "AI 서버에 연결하지 못함 (시간 초과 포함)", guessed: true };
  if (f.error_type === "invalid_json") return { text: "AI 응답을 읽을 수 없음", guessed: true };
  if (f.error_type) return { text: f.error_type, guessed: true };
  if (f.phase === "validation") return { text: "AI 답이 정해진 형식이나 근거 규칙에 맞지 않음", guessed: true };
  if (f.phase === "save") return { text: "AI 답을 저장하지 못함", guessed: true };
  return { text: "사유가 기록되지 않음", guessed: true };
}
const RESULT_TONE = { 저장: "ok", 답변: "ok", 오류: "bad", "검증 실패": "bad", "저장 실패": "bad" };
const DAYS = [7, 30];

const num = (n) => (n ?? 0).toLocaleString("ko-KR");
const won = (usd, rate) => (usd == null ? "미확인" : `${Math.round(usd * rate).toLocaleString("ko-KR")}원`);
const failsOf = (c) => (c.llm_api_error ?? 0) + (c.llm_validation_failed ?? 0) + (c.llm_save_failed ?? 0);
const doneOf = (c) => (c.llm_saved ?? 0) + (c.llm_answered ?? 0);
const rateText = (ok, all) => (all ? `${Math.round((ok / all) * 100)}%` : "-");
/** 응답 1건당 평균 비용·토큰 (응답이 없으면 null) */
function perCall(cost, tokens, responses, rate) {
  if (!responses) return null;
  const c = cost == null ? "미확인" : `${(Math.round(((cost * rate) / responses) * 10) / 10).toLocaleString("ko-KR")}원`;
  return `1건당 평균 ${c} · ${num(Math.round(tokens / responses))}토큰`;
}

/** ISO 시각 → 한국 날짜 "YYYY-MM-DD"와 "MM.DD HH:mm" */
function kstParts(iso) {
  const d = new Date(iso);
  if (!iso || Number.isNaN(d.getTime())) return { day: "", text: iso ?? "-" };
  const p = new Intl.DateTimeFormat("ko-KR", { timeZone: "Asia/Seoul", year: "numeric", month: "2-digit", day: "2-digit", hour: "2-digit", minute: "2-digit", hour12: false }).formatToParts(d);
  const v = (t) => p.find((x) => x.type === t)?.value ?? "";
  return { day: `${v("year")}-${v("month")}-${v("day")}`, text: `${v("month")}.${v("day")} ${v("hour")}:${v("minute")}` };
}
const dayLabel = (day) => {
  const [, m, d] = day.split("-");
  const w = "일월화수목금토"[new Date(`${day}T00:00:00+09:00`).getDay()];
  return `${Number(m)}월 ${Number(d)}일 (${w})`;
};

export default function AdminLlm() {
  const { user } = useAppState();
  const [params, setParams] = useSearchParams();
  const days = DAYS.includes(Number(params.get("days"))) ? Number(params.get("days")) : 30;
  const [task, setTask] = useState(""); // 기능 카드로 고른 기능 (비우면 전체)
  const [data, setData] = useState({ loading: true, error: "", usage: null, failures: null });

  useEffect(() => {
    if (!user?.is_admin) return undefined;
    let alive = true;
    setData((x) => ({ ...x, loading: true, error: "" }));
    Promise.all([fetchLlmUsage(days), fetchLlmFailures(days)])
      .then(([usage, failures]) => alive && setData({ loading: false, error: "", usage, failures }))
      .catch((e) => alive && setData({ loading: false, error: e.status === 403 ? "관리자만 볼 수 있습니다." : e.message, usage: null, failures: null }));
    return () => {
      alive = false;
    };
  }, [days, user?.is_admin]);

  if (user === undefined) return <p className="muted">불러오는 중…</p>;
  if (!user || !user.is_admin) {
    return (
      <EmptyState
        title="관리자만 볼 수 있는 화면입니다"
        action={user ? <Link to="/" className="btn">추천 공고로</Link> : <Link to="/login" className="btn btn-primary">로그인</Link>}
      >
        {user ? "관리자 계정으로 로그인하면 LLM 사용량과 실패 사례를 볼 수 있습니다." : "관리자 계정으로 로그인해 주세요."}
      </EmptyState>
    );
  }

  return (
    <div className="allm">
      <div className="allm-head">
        <div>
          <h1 className="page-title">LLM 사용량</h1>
          <p className="page-sub">브리핑·AI 초안·챗봇이 AI를 얼마나 썼는지, 비용과 실패를 봅니다. 카드나 날짜를 누르면 자세히 볼 수 있습니다.</p>
        </div>
        <div className="seg-light" role="group" aria-label="기간">
          {DAYS.map((d) => (
            <button key={d} type="button" aria-pressed={days === d} onClick={() => setParams({ days: String(d) })}>최근 {d}일</button>
          ))}
        </div>
      </div>

      {data.error ? (
        <NoticeBox tone="danger" icon="!">{data.error}</NoticeBox>
      ) : data.loading || !data.usage ? (
        <div className="card card-pad"><div className="skeleton" style={{ height: 200 }} /></div>
      ) : (
        <Dashboard days={days} usage={data.usage} failures={data.failures} task={task} setTask={setTask} />
      )}
    </div>
  );
}

function Dashboard({ days, usage, failures, task, setTask }) {
  const rate = usage.usd_krw ?? 1400;
  // 기능별 합계
  const byTask = useMemo(() => {
    const m = new Map();
    for (const r of usage.rows) {
      const x = m.get(r.task) ?? { attempts: 0, responses: 0, fails: 0, tokens: 0, cost: 0 };
      x.attempts += r.counts.llm_api_attempt ?? 0;
      x.responses += r.counts.llm_api_response ?? 0;
      x.fails += failsOf(r.counts);
      x.tokens += r.total_tokens ?? 0;
      x.cost = x.cost == null || r.cost_usd == null ? null : x.cost + r.cost_usd;
      m.set(r.task, x);
    }
    return m;
  }, [usage]);
  // 실패 사례에 한국 날짜를 붙여 둔다 (날짜별 상세에서 그날 것만 고르기)
  const failItems = useMemo(() => (failures?.items ?? []).map((f) => ({ ...f, kst: kstParts(f.at) })), [failures]);
  const rows = usage.rows.filter((r) => !task || r.task === task);
  const t = usage.total;
  const attempts = t.counts.llm_api_attempt ?? 0;
  const fails = failsOf(t.counts);

  return (
    <>
      {/* 한 줄 요약 */}
      <section className="card card-pad allm-overview" aria-label="요약">
        <div>
          <p className="xsmall muted">최근 {days}일 예상 비용</p>
          <p className="allm-big num">{won(t.cost_usd, rate)}</p>
        </div>
        <p className="allm-sentence">
          AI를 <strong className="num">{num(attempts)}번</strong> 불렀고 <strong className="num">{num(t.counts.llm_api_response)}번</strong> 답을 받았어요.
          {fails > 0 ? <> 실패는 <strong className="num allm-bad">{num(fails)}번</strong>이에요.</> : " 실패는 없어요."}
          <span className="muted"> (성공률 {rateText(attempts - fails, attempts)} · 토큰 {num(t.total_tokens)})</span>
          {perCall(t.cost_usd, t.total_tokens, t.counts.llm_api_response, rate) && (
            <span className="allm-avg"> 응답 {perCall(t.cost_usd, t.total_tokens, t.counts.llm_api_response, rate)}</span>
          )}
        </p>
        {t.unknown_usage > 0 && <p className="xsmall allm-warn">토큰 수를 알 수 없는 응답이 {num(t.unknown_usage)}건 있어 비용이 실제보다 적게 잡혔을 수 있어요.</p>}
      </section>

      {/* 기능 카드: 누르면 아래가 그 기능만 */}
      <section className="allm-cards" aria-label="기능별">
        <button type="button" className={`card card-pad allm-card${!task ? " on" : ""}`} aria-pressed={!task} onClick={() => setTask("")}>
          <span className="allm-card-name">전체</span>
          <span className="allm-mid num">{won(t.cost_usd, rate)}</span>
          <span className="xsmall muted num">호출 {num(attempts)}번{fails > 0 && <span className="allm-bad"> · 실패 {num(fails)}</span>}</span>
        </button>
        {Object.keys(TASKS).filter((k) => byTask.has(k)).map((k) => {
          const x = byTask.get(k);
          return (
            <button key={k} type="button" className={`card card-pad allm-card${task === k ? " on" : ""}`} aria-pressed={task === k} onClick={() => setTask(task === k ? "" : k)}>
              <span className="allm-card-name">{TASKS[k]} <span className="xsmall muted">{TASK_DESC[k]}</span></span>
              <span className="allm-mid num">{won(x.cost, rate)}</span>
              <span className="xsmall muted num">호출 {num(x.attempts)}번 · 성공률 {rateText(x.attempts - x.fails, x.attempts)}{x.fails > 0 && <span className="allm-bad"> · 실패 {num(x.fails)}</span>}</span>
              {perCall(x.cost, x.tokens, x.responses, rate) && <span className="xsmall allm-avg num">{perCall(x.cost, x.tokens, x.responses, rate)}</span>}
            </button>
          );
        })}
      </section>

      {/* 날짜별 기록: 누르면 그날 상세 */}
      <section className="card allm-days" aria-labelledby="allm-days-title">
        <h2 id="allm-days-title" className="card-title allm-sec-title">
          날짜별 기록 {task && <span className="badge badge-outline">{TASKS[task]}</span>}
          <span className="xsmall muted"> 줄을 누르면 그날 실패 사례와 최근 결과가 펼쳐져요</span>
        </h2>
        {rows.length ? (
          <div className="table-wrap">
            <table className="table allm-table">
              <thead>
                <tr>
                  <th scope="col">날짜</th>
                  <th scope="col">기능</th>
                  <th scope="col" className="r">시도</th>
                  <th scope="col" className="r">응답</th>
                  <th scope="col" className="r">실패</th>
                  <th scope="col" className="r">완료</th>
                  <th scope="col" className="r">토큰 (입력/출력)</th>
                  <th scope="col" className="r">예상 비용</th>
                  <th scope="col"><span className="sr-only">펼치기</span></th>
                </tr>
              </thead>
              {rows.map((r) => (
                <DayRow key={`${r.day}-${r.task}`} row={r} rate={rate} failItems={failItems} recent={usage.recent ?? []} rawDays={failures?.raw_output_days} />
              ))}
            </table>
          </div>
        ) : (
          <EmptyState title={`최근 ${days}일 동안 ${task ? `${TASKS[task]} 기능이 ` : ""}AI를 쓴 기록이 없어요`} />
        )}
      </section>

      <p className="xsmall muted">
        단가: {Object.entries(usage.model_prices_usd_per_1m ?? {}).map(([m, p]) => `${m} 입력 $${p.input} / 출력 $${p.output} (100만 토큰당)`).join(", ") || "-"} · 환율 {num(rate)}원/$ 기준 대략
        {usage.last_event_at && ` · 마지막 기록 ${kstParts(usage.last_event_at).text}`}
      </p>
    </>
  );
}

/** 날짜·기능 한 줄 (표의 한 행). 누르면 바로 아래에 숫자 뜻, 그날 실패 사례, 그날 최근 결과를 펼친다 */
function DayRow({ row, rate, failItems, recent, rawDays }) {
  const [open, setOpen] = useState(false);
  const c = row.counts;
  const attempts = c.llm_api_attempt ?? 0;
  const fails = failsOf(c);
  const dayRecent = recent.filter((e) => e.task === row.task && (e.at_kst ?? "").slice(0, 10) === row.day);
  // 연결·HTTP 오류는 서버가 실패 사례에 쌓지 않아서, 최근 결과 기록에서 가져와 함께 보여 준다
  const apiErrors = dayRecent
    .filter((e) => e.event === "llm_api_error")
    .map((e, i) => ({ ...e, key: `api-${e.at}-${i}`, phase: "api", kst: { day: row.day, text: kstParts(e.at).text } }));
  const dayFails = [
    ...failItems.filter((f) => f.task === row.task && f.kst.day === row.day).map((f) => ({ ...f, key: `case-${f.id}` })),
    ...apiErrors,
  ].sort((a, b) => String(b.at).localeCompare(String(a.at)));
  const toggle = () => setOpen((o) => !o);
  return (
    <tbody className={`allm-day${open ? " open" : ""}`}>
      <tr className="allm-day-row" tabIndex={0} aria-expanded={open} onClick={toggle} onKeyDown={(e) => (e.key === "Enter" || e.key === " ") && (e.preventDefault(), toggle())}>
        <td>{dayLabel(row.day)}</td>
        <td>{row.task_name}</td>
        <td className="r num">{num(attempts)}</td>
        <td className="r num">{num(c.llm_api_response)}</td>
        <td className={`r num${fails ? " allm-bad" : ""}`}>{num(fails)}</td>
        <td className="r num">{num(doneOf(c))}</td>
        <td className="r num">{num(row.input_tokens)} / {num(row.output_tokens)}</td>
        <td className="r num">{won(row.cost_usd, rate)}</td>
        <td className="allm-caret" aria-hidden="true">{open ? "▴" : "▾"}</td>
      </tr>
      {open && (
        <tr className="allm-day-detail-row">
          <td colSpan={9}>
            <div className="allm-day-detail">
              <dl className="allm-rates">
                <div>
                  <dt>응답률</dt>
                  <dd className="num">{rateText(c.llm_api_response ?? 0, attempts)}</dd>
                  <p className="xsmall muted num">요청 {num(attempts)}건 중 AI가 답한 {num(c.llm_api_response)}건</p>
                </div>
                <div>
                  <dt>완료율</dt>
                  <dd className="num">{rateText(doneOf(c), c.llm_api_response ?? 0)}</dd>
                  <p className="xsmall muted num">답 {num(c.llm_api_response)}건 중 저장·답변까지 끝난 {num(doneOf(c))}건</p>
                </div>
                <div>
                  <dt>응답 1건당</dt>
                  <dd className="num">{c.llm_api_response ? (row.cost_usd == null ? "미확인" : `${(Math.round(((row.cost_usd * rate) / c.llm_api_response) * 10) / 10).toLocaleString("ko-KR")}원`) : "-"}</dd>
                  <p className="xsmall muted num">{c.llm_api_response ? `평균 ${num(Math.round(row.total_tokens / c.llm_api_response))}토큰` : "응답 없음"}</p>
                </div>
              </dl>
              <p className="xsmall muted allm-legend">
                시도: AI에 요청을 보낸 횟수 · 응답: AI가 답을 돌려준 횟수 · 완료: 초안 저장·질문 답변까지 끝난 횟수 ·
                실패: 연결 오류 {num(c.llm_api_error)} · 답 형식 오류 {num(c.llm_validation_failed)} · 저장 오류 {num(c.llm_save_failed)}
              </p>

              <h3 className="allm-sub">이날 실패 사례 <span className="muted num">{dayFails.length}건</span></h3>
              {fails > dayFails.length && (
                <p className="xsmall allm-warn allm-gap">
                  실패 {num(fails)}건 중 {num(dayFails.length)}건만 자세한 기록이 있어요. 나머지는 서버가 최근 결과 50건만 보내 줘서 지금 화면에서 볼 수 없어요.
                </p>
              )}
              <FailureList items={dayFails} rawDays={rawDays} empty="이날 실패 사례가 없어요." />

              <h3 className="allm-sub">이날 최근 결과 <span className="muted num">{dayRecent.length}건</span></h3>
              {dayRecent.length ? (
                <ul className="allm-events">
                  {dayRecent.map((e, i) => (
                    <li key={`${e.at}-${i}`}>
                      <span className="xsmall muted num">{(e.at_kst ?? "").slice(11, 16)}</span>
                      <span className={`allm-result ${RESULT_TONE[e.result] ?? ""}`}>{e.result}</span>
                      {e.notice_no ? <Link to={`/notices/${e.notice_no}`} target="_blank" rel="noreferrer" className="small num">{e.notice_no} ↗</Link> : <span className="small muted">공고 없음</span>}
                      {e.reason && <span className="xsmall muted allm-ev-reason">{e.reason}</span>}
                    </li>
                  ))}
                </ul>
              ) : (
                <p className="small muted">최근 결과 50건 안에 이날 기록이 없어요. (서버는 최근 50건만 보내 줍니다)</p>
              )}
            </div>
          </td>
        </tr>
      )}
    </tbody>
  );
}

/** 그날 실패 목록. 펼치지 않아도 사유·공고·모델·토큰과 AI 응답 본문까지 모두 보인다 */
function FailureList({ items, rawDays, empty }) {
  if (!items.length) return <p className="small muted">{empty}</p>;
  return (
    <ul className="allm-fails">
      {items.map((f) => {
        const r = reasonOf(f);
        return (
          <li key={f.key ?? f.id}>
            <div className="allm-fail-head">
              <span className="xsmall muted num">{f.kst?.text ?? kstParts(f.at).text}</span>
              <span className="badge badge-warn">{PHASES[f.phase] ?? f.phase}</span>
              <span className="allm-fail-reason">{r.text}</span>
              {r.guessed && <span className="xsmall muted" title="서버가 실패 사유를 남기지 않아, 오류 종류로 짐작한 설명입니다">사유 미기록</span>}
            </div>
            {f.id ? (
              <FailureDetail id={f.id} at={f.at} rawDays={rawDays} hasRaw={f.has_raw_output} />
            ) : (
              <div className="allm-fail-detail">
                <dl>
                  {f.http_status && <div><dt>HTTP 상태</dt><dd className="num">{f.http_status}</dd></div>}
                  {f.error_type && <div><dt>오류 종류</dt><dd>{f.error_type}</dd></div>}
                  {f.notice_no && <div><dt>공고</dt><dd><Link to={`/notices/${f.notice_no}`} target="_blank" rel="noreferrer" className="num">{f.notice_no} ↗</Link></dd></div>}
                  {f.response_id && <div><dt>응답 번호</dt><dd className="num">{f.response_id}</dd></div>}
                </dl>
                <p className="xsmall muted">AI 연결 단계에서 실패해서 AI 응답 본문이 없어요.</p>
              </div>
            )}
          </li>
        );
      })}
    </ul>
  );
}

function FailureDetail({ id, at, rawDays, hasRaw }) {
  const [s, setS] = useState({ loading: true, error: "", data: null });
  useEffect(() => {
    let alive = true;
    fetchLlmFailure(id)
      .then((data) => alive && setS({ loading: false, error: "", data }))
      .catch((e) => alive && setS({ loading: false, error: e.message, data: null }));
    return () => {
      alive = false;
    };
  }, [id]);
  if (s.error) return <div className="allm-fail-detail"><NoticeBox tone="danger" icon="!">{s.error}</NoticeBox></div>;
  if (s.loading) return <div className="allm-fail-detail"><div className="skeleton" style={{ height: 60 }} /></div>;
  const d = s.data;
  return (
    <div className="allm-fail-detail">
      <dl>
        <div><dt>사유</dt><dd>{d.reason || <span className="muted">서버가 사유를 기록하지 않았어요</span>}</dd></div>
        {d.error_type && <div><dt>오류 종류</dt><dd>{d.error_type}</dd></div>}
        {d.notice_no && <div><dt>공고</dt><dd><Link to={`/notices/${d.notice_no}`} target="_blank" rel="noreferrer" className="num">{d.notice_no} ↗</Link></dd></div>}
        <div><dt>모델</dt><dd className="num">{d.model || "-"}</dd></div>
        <div><dt>토큰</dt><dd className="num">입력 {num(d.input_tokens)} · 출력 {num(d.output_tokens)}</dd></div>
        {d.attachment_ids?.length > 0 && <div><dt>사용한 첨부</dt><dd className="num">#{d.attachment_ids.join(", #")}</dd></div>}
      </dl>
      <p className="xsmall muted allm-raw-title">AI가 돌려준 응답 본문</p>
      {d.raw_output ? (
        <pre className="allm-raw">{d.raw_output}</pre>
      ) : (
        <p className="small muted">
          {hasRaw
            ? "응답 본문이 비어 있어요."
            : Date.now() - new Date(at).getTime() > (rawDays ?? 30) * 86400000
              ? `응답 본문은 ${rawDays ?? 30}일만 보관해서 지금은 볼 수 없어요.`
              : "AI 쪽에서 응답 본문을 기록하지 않았어요."}
        </p>
      )}
    </div>
  );
}
