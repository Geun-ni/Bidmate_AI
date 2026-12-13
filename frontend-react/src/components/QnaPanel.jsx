import { createContext, useCallback, useContext, useEffect, useLayoutEffect, useMemo, useRef, useState } from "react";
import { Link, useLocation } from "react-router-dom";
import { askQna, fetchEvaluation, fetchNotice, fetchNoticeSchedule } from "../api/client.js";
import { answer as localAnswer } from "../lib/qna.js";
import { FeedbackReaction } from "./Feedback.jsx";
import { load, save } from "../lib/storage.js";
import { useAppState } from "../state/AppState.jsx";
import "./QnaPanel.css";

/**
 * AI 질문 패널 (Q&A).
 * - 오른쪽 하단 고정 버튼 → 오른쪽에서 열리는 패널 (휴대폰은 전체 화면)
 * - 공고 상세에서 열면 그 공고를 질문 기준으로 붙인다 (notice_no를 함께 보냄)
 * - 처음 열 때 책임 고지에 동의해야 질문할 수 있다 (브라우저에 기억)
 * - 답변: 백엔드 POST /api/qna (LLM)가 있으면 그 답을, 없으면(404) 화면이 가진 데이터로 규칙 기반 답(lib/qna.js)
 */

const QnaContext = createContext(null);
export const useQna = () => useContext(QnaContext);

const DISCLAIMER =
  "AI 답변은 수집된 데이터를 바탕으로 자동 생성되며 정확하지 않을 수 있습니다. 답변을 근거로 한 입찰 참가·투찰 등의 판단과 그 결과에 대한 책임은 질문자 본인에게 있습니다. 최종 확인은 반드시 공고 원문과 발주기관(한전 SRM)을 통해 해 주세요.";

const SUGGEST_NOTICE = ["우리 업체가 이 공고에 참가할 수 있어?", "적격심사 통과 기준점수는?", "이 공고 일정 정리해줘", "A값이 얼마야?"];
const SUGGEST_GENERAL = ["이번 주에 마감되는 공고 알려줘", "우리 업체가 참가 가능한 공고는?", "적격심사가 뭐야?", "A값이 뭐야?"];
const HISTORY_LIMIT = 6; // 이전 대화는 최근 6개만 함께 보낸다
let qnaApiMissing = false; // 백엔드 질문 API가 없다고 확인되면 이번 접속 동안은 바로 규칙 기반으로 답한다

/**
 * 서버(/api/qna) 답변을 화면용으로 다듬는다 (이슈 #58).
 * - 서버는 원문을 보여 줄 때 "안내 문장 + \n\n관련 원문\n + 원문"을 answer에 넣고, 같은 원문을 sources[].excerpt로도 준다.
 *   본문에는 안내 문장만 남기고 원문은 근거 펼치기로만 보여 준다 (같은 글이 두 번 나오지 않게).
 * - 근거 부족·한도 소진·AI 실패 같은 안내는 상태 필드가 아직 없어 문구로 구분한다. 서버에 상태 필드가 생기면 그 값을 쓴다.
 * - AI 답변의 [S1] 표시는 근거 목록 번호로 바꾼다.
 */
const NOTICE_KINDS = [
  [/한도에 도달/, { key: "limit", label: "AI 한도 소진" }],
  [/AI 답변을 만들지 못해/, { key: "failed", label: "AI 답변 실패" }],
  [/비활성화|설정이 없어/, { key: "off", label: "AI 해석 꺼짐" }],
  [/로그인 후/, { key: "login", label: "로그인하면 AI 설명" }],
  [/요청하신 원문/, { key: "original", label: "원문" }],
  [/확인하지 못했|확인할 수 없|찾지 못했|분량이 많아/, { key: "insufficient", label: "근거 부족" }],
];

export function shapeServerAnswer(r) {
  let text = String(r?.answer ?? "답변을 받지 못했습니다.");
  const cut = text.indexOf("\n\n관련 원문\n");
  const hadExcerpts = cut >= 0;
  if (hadExcerpts) text = text.slice(0, cut);
  let sources = r?.sources ?? [];
  // [S3] [S1] … → 처음 나온 순서대로 근거 1, 2 … (서버가 주는 sources 순서와 같다)
  const cited = [...new Set([...text.matchAll(/\[(S\d+)\]/g)].map((m) => m[1]))];
  if (cited.length) {
    const numbered = cited.length === sources.length;
    text = text.replace(/\s*\[(S\d+)\]/g, (_, id) => (numbered ? ` [근거 ${cited.indexOf(id) + 1}]` : "")).trim();
    if (numbered) sources = sources.map((s, i) => ({ ...s, num: i + 1 }));
  }
  // note: 안내 종류 배지. (메시지의 notice 칸은 질문 기준 공고번호라 이름을 따로 쓴다)
  const note = NOTICE_KINDS.find(([re]) => re.test(text))?.[1] ?? null;
  return {
    kind: "answer",
    text,
    sources,
    note,
    // 원문을 달라고 한 질문은 첫 원문을 펼쳐서 보여 준다
    openFirst: note?.key === "original" || (hadExcerpts && sources.length === 1),
    answerId: r?.answer_id ?? null,
    documentItemIds: r?.document_item_ids ?? [],
  };
}

/** 지금 주소가 공고 상세면 그 공고번호 */
function noticeFromPath(pathname) {
  const m = pathname.match(/^\/notices\/([^/?#]+)/);
  return m ? decodeURIComponent(m[1]) : null;
}

export function QnaProvider({ children }) {
  const location = useLocation();
  const [open, setOpen] = useState(false);
  const [pinned, setPinned] = useState(null); // 질문 기준 공고 (null이면 전체)
  const [messages, setMessages] = useState([]); // { id, role: user|assistant, text, sources?, kind?: answer|pending|unavailable|error }
  const [consent, setConsent] = useState(() => load("qnaConsent", false));
  const pageNotice = noticeFromPath(location.pathname);

  // 공고 상세로 옮기면 그 공고를 기준으로, 목록으로 가면 기준을 푼다 (패널이 열려 있어도 따라간다)
  useEffect(() => setPinned(pageNotice), [pageNotice]);

  const openQna = useCallback((noticeId) => {
    if (noticeId !== undefined) setPinned(noticeId);
    setOpen(true);
  }, []);

  const agree = useCallback(() => {
    setConsent(true);
    save("qnaConsent", true);
  }, []);

  const value = useMemo(
    () => ({ open, setOpen, openQna, pinned, setPinned, messages, setMessages, consent, agree }),
    [open, openQna, pinned, messages, consent, agree],
  );
  return <QnaContext.Provider value={value}>{children}</QnaContext.Provider>;
}

/** 답변 기다리는 말풍선. 2초가 넘으면 글로도 알리고, 오래 걸리면 한 번 더 바꾼다 */
function PendingBubble() {
  const [sec, setSec] = useState(0);
  useEffect(() => {
    const t = setInterval(() => setSec((x) => x + 1), 1000);
    return () => clearInterval(t);
  }, []);
  return (
    <p className="qna-bubble qna-typing" role="status" aria-label="답변 작성 중">
      <span /><span /><span />
      {sec >= 2 && <em className="qna-typing-text">{sec >= 15 ? "조금 더 걸리고 있어요. 잠시만 기다려 주세요…" : "답변을 만들고 있어요…"}</em>}
    </p>
  );
}

/** 답변 복사 (근거 번호 표시까지 화면 글 그대로) */
function CopyButton({ text }) {
  const [state, setState] = useState("");
  const copy = async () => {
    try {
      await navigator.clipboard.writeText(text);
      setState("복사했어요");
    } catch {
      setState("복사하지 못했어요");
    }
    setTimeout(() => setState(""), 2000);
  };
  return (
    <button type="button" className="qna-copy" onClick={copy} aria-label="답변 복사">
      {state || "복사"}
    </button>
  );
}

// 답변 한 글자씩 표시 (이슈 #209). 길어도 TYPE_MAX_MS 안에 끝나도록 한 번에 여러 글자씩 늘린다
const TYPE_TICK = 20;
const TYPE_MAX_MS = 2500;
const reducedMotion = () => window.matchMedia?.("(prefers-reduced-motion: reduce)").matches;
// 이모지·합성 문자가 반쪽으로 보이지 않게 화면에 보이는 글자 단위로 자른다
const graphemes = (s) => (Intl.Segmenter ? [...new Intl.Segmenter("ko", { granularity: "grapheme" }).segment(s)].map((g) => g.segment) : Array.from(s));

function TypedText({ text, onDone }) {
  const parts = useMemo(() => graphemes(text), [text]);
  const [count, setCount] = useState(0);
  useEffect(() => {
    const step = Math.max(1, Math.ceil(parts.length / (TYPE_MAX_MS / TYPE_TICK)));
    const t = setInterval(() => setCount((c) => Math.min(parts.length, c + step)), TYPE_TICK);
    return () => clearInterval(t);
  }, [parts]);
  useEffect(() => {
    if (count >= parts.length) onDone();
  }, [count, parts.length, onDone]);
  // 화면 읽기 프로그램에는 전체 답을 한 번만 읽어 준다
  return (
    <>
      <span aria-hidden="true">{parts.slice(0, count).join("")}</span>
      <span className="sr-only">{text}</span>
    </>
  );
}

/** 오른쪽 하단 고정 버튼 + 패널 */
export default function QnaPanel() {
  const { open, setOpen, openQna, pinned, setPinned, messages, setMessages, consent, agree } = useQna();
  const { user, company, testMode, notices, withJudgment } = useAppState();
  const [text, setText] = useState("");
  const [busy, setBusy] = useState(false);
  const [checked, setChecked] = useState(false);
  const [typing, setTyping] = useState(null); // 한 글자씩 표시 중인 새 답변 id (지난 답변은 다시 재생하지 않는다)
  const showAll = useCallback(() => setTyping(null), []);
  const listRef = useRef(null);
  const inputRef = useRef(null);
  const fabRef = useRef(null);
  const pinnedTitle = pinned ? notices.find((n) => n.id === pinned)?.title : null;

  // 스크롤 위치 (#192, Claude 대화처럼).
  // 질문을 보내면 그 질문을 목록 맨 위로 올리고 아래에서 답을 기다린다. 마지막 대화 아래에 빈 공간(tail)을 둬서
  // 짧은 대화도 질문이 위에 머문다. 답이 와도 화면을 움직이지 않으므로 긴 답은 첫 부분부터 읽는다.
  // 아래에 내용이 더 있으면 ↓ 버튼을 보여 준다. 열 때·저장된 대화를 불러올 때는 맨 아래로
  const tailRef = useRef(null);
  const prevCount = useRef(0);
  const [showDown, setShowDown] = useState(false);
  const contentEnd = (el) => el.scrollHeight - (tailRef.current?.offsetHeight ?? 0) - el.clientHeight; // 빈 공간 빼고 맨 아래
  const updateDown = () => {
    const el = listRef.current;
    if (el) setShowDown(contentEnd(el) - el.scrollTop > 40);
  };
  const toBottom = () => {
    const el = listRef.current;
    if (el) el.scrollTo({ top: Math.max(contentEnd(el), 0), behavior: "smooth" });
  };
  useLayoutEffect(() => {
    const el = listRef.current;
    const grew = messages.length > prevCount.current;
    prevCount.current = messages.length;
    if (!el || !tailRef.current) return;
    const lastUser = [...messages].reverse().find((m) => m.role === "user");
    const q = lastUser && el.querySelector(`[data-msg-id="${lastUser.id}"]`);
    const msgs = el.querySelectorAll(".qna-msg");
    const end = msgs[msgs.length - 1];
    // 마지막 질문부터 끝까지가 목록 높이보다 짧으면 그만큼 빈 공간을 둔다
    tailRef.current.style.height = q && end ? `${Math.max(0, el.clientHeight - (end.getBoundingClientRect().bottom - q.getBoundingClientRect().top) - 24)}px` : "0px";
    const last = messages[messages.length - 1];
    if (grew && last?.kind === "pending" && q) el.scrollTop += q.getBoundingClientRect().top - el.getBoundingClientRect().top - 8;
    else if (grew) el.scrollTop = el.scrollHeight;
    updateDown();
  }, [messages, typing]); // eslint-disable-line react-hooks/exhaustive-deps
  useEffect(() => {
    const el = listRef.current;
    if (el) el.scrollTop = el.scrollHeight;
    updateDown();
    if (!open) setTyping(null); // 닫았다 열면 다 표시된 상태로
  }, [open]); // eslint-disable-line react-hooks/exhaustive-deps

  // 열리면 입력창에 커서, Esc로 닫기
  useEffect(() => {
    if (!open) return undefined;
    if (consent) requestAnimationFrame(() => inputRef.current?.focus());
    const onKey = (e) => {
      if (e.key === "Escape") {
        setOpen(false);
        fabRef.current?.focus();
      }
    };
    document.addEventListener("keydown", onKey);
    return () => document.removeEventListener("keydown", onKey);
  }, [open, consent, setOpen]);

  const send = async (question) => {
    const q = question.trim();
    if (!q || busy) return;
    setTyping(null); // 앞 답변이 아직 나오는 중이면 바로 전체로
    const id = Date.now();
    // 이전 대화: 공고 상세에서 물으면 같은 공고에 대한 대화만 보낸다 (이슈 #41)
    const history = messages
      .filter((m) => m.kind === "answer" || m.kind === "local" || m.role === "user")
      .filter((m) => !pinned || m.notice === pinned)
      .slice(-HISTORY_LIMIT)
      .map((m) => ({ role: m.role, text: m.text }));
    setMessages((ms) => [...ms, { id, role: "user", text: q, notice: pinned }, { id: id + 1, role: "assistant", kind: "pending", text: "", question: q, notice: pinned }]);
    setText("");
    setBusy(true);
    let reply = null;
    if (!qnaApiMissing) {
      try {
        const r = await askQna({
          question: q,
          notice_no: pinned ?? undefined,
          company_id: testMode ? undefined : company?.id, // 테스트 업체는 서버에 없다
          history,
        });
        // 백엔드가 "화면에서 답하라"(delegate: local)고 하면 아래 규칙 기반 답변으로 넘긴다 (이슈 #41)
        if (r?.delegate !== "local") reply = shapeServerAnswer(r);
      } catch (e) {
        if (e.status === 404) qnaApiMissing = true;
        else reply = { kind: "error", text: `답변을 받지 못했습니다: ${e.message}`, retry: q };
      }
    }
    if (!reply) {
      // LLM이 없으면 규칙 기반 답변 (공고·배점·일정 데이터)
      try {
        let notice = pinned ? notices.find((n) => n.id === pinned) ?? null : null;
        if (pinned && !notice) notice = withJudgment(await fetchNotice(pinned));
        const r = await localAnswer(q, {
          notice,
          notices,
          company,
          loadEvaluation: fetchEvaluation,
          loadSchedule: fetchNoticeSchedule,
        });
        reply = { kind: r.help ? "help" : "local", text: r.text, sources: r.sources };
      } catch (e) {
        reply = { kind: "error", text: `답변을 만들지 못했습니다: ${e.message}`, retry: q };
      }
    }
    setMessages((ms) => ms.map((m) => (m.id === id + 1 ? { ...m, ...reply } : m)));
    // 서버 답변·화면 규칙 답변 모두 한 글자씩 (움직임 줄이기 설정이면 바로 전체)
    setTyping((reply.kind === "answer" || reply.kind === "local") && reply.text && !reducedMotion() ? id + 1 : null);
    setBusy(false);
    requestAnimationFrame(() => inputRef.current?.focus());
  };

  const onKeyDown = (e) => {
    // Enter 보내기, Shift+Enter 줄바꿈 (한글 조합 중 Enter는 무시)
    if (e.key === "Enter" && !e.shiftKey && !e.nativeEvent.isComposing) {
      e.preventDefault();
      send(text);
    }
  };

  const suggestions = pinned ? SUGGEST_NOTICE : SUGGEST_GENERAL;

  // 로그아웃하거나 다른 계정으로 바뀌면 이전 대화를 지우고 패널을 닫는다
  const userKey = user?.user_id ?? user?.email ?? null;
  useEffect(() => {
    setMessages([]);
    setOpen(false);
  }, [userKey, setMessages, setOpen]);

  // 로그인하지 않으면 AI 질문을 쓸 수 없다 (공고 목록·상세와 같은 기준)
  if (!user) return null;

  return (
    <>
      {!open && (
        <button ref={fabRef} type="button" className="qna-fab" onClick={() => openQna()} aria-label="AI에게 질문하기">
          <span aria-hidden="true">💬</span>
          <span className="qna-fab-label">AI 질문</span>
        </button>
      )}

      {open && (
        <aside className="qna-panel" role="dialog" aria-modal="false" aria-labelledby="qna-title">
          <header className="qna-head">
            <div>
              <h2 id="qna-title">AI에게 질문하기</h2>
              <p className="xsmall muted">수집한 공고·배점·일정 데이터로 답합니다 · 베타</p>
            </div>
            <div className="qna-head-actions">
              {messages.length > 0 && (
                <button type="button" className="btn btn-ghost btn-sm" onClick={() => setMessages([])} title="대화 지우기">지우기</button>
              )}
              <button type="button" className="btn btn-ghost btn-sm" onClick={() => setOpen(false)} aria-label="질문 창 닫기">✕</button>
            </div>
          </header>

          {!consent ? (
            <div className="qna-consent">
              <p className="qna-consent-title">이용 전에 확인해 주세요</p>
              <p className="small">{DISCLAIMER}</p>
              <label className="qna-check">
                <input type="checkbox" checked={checked} onChange={(e) => setChecked(e.target.checked)} />
                위 내용을 확인했으며, 답변 활용에 대한 책임이 저에게 있음에 동의합니다.
              </label>
              <button type="button" className="btn btn-primary" disabled={!checked} onClick={agree}>동의하고 시작하기</button>
            </div>
          ) : (
            <>
              <div className="qna-context">
                {pinned ? (
                  <span className="qna-chip" title={pinnedTitle ?? pinned}>
                    📌 <span className="num">{pinned}</span> 기준{pinnedTitle && <span className="qna-chip-title"> · {pinnedTitle}</span>}
                    <button type="button" onClick={() => setPinned(null)} aria-label="공고 기준 해제">✕</button>
                  </span>
                ) : (
                  <span className="xsmall muted">전체 공고 기준 · 공고 상세에서 열면 그 공고를 기준으로 묻습니다</span>
                )}
                {company && <span className="xsmall muted">· 업체: {company.name}</span>}
              </div>

              <div className="qna-list-wrap">
              <div ref={listRef} className="qna-list" data-lenis-prevent aria-live="polite" onScroll={updateDown}>
                {messages.length === 0 && (
                  <div className="qna-empty">
                    <p className="small muted">이런 걸 물어볼 수 있어요</p>
                    <div className="qna-suggest">
                      {suggestions.map((s) => (
                        <button key={s} type="button" className="qna-suggest-btn" onClick={() => send(s)}>{s}</button>
                      ))}
                    </div>
                    <Link to="/connect" className="qna-connect small" onClick={() => setOpen(false)}>내 Claude·ChatGPT에서도 입찰메이트 쓰기 →</Link>
                  </div>
                )}
                {messages.map((m) =>
                  m.role === "user" ? (
                    <div key={m.id} className="qna-msg user" data-msg-id={m.id}>
                      <p className="qna-bubble">{m.text}</p>
                      {m.notice && <span className="xsmall muted num">📌 {m.notice}</span>}
                    </div>
                  ) : (
                    <div key={m.id} className={`qna-msg bot ${m.kind}`}>
                      {m.kind === "pending" ? (
                        <PendingBubble />
                      ) : (
                        <>
                          {/* 한 글자씩 표시 중에는 말풍선을 누르면 바로 전체를 보여 준다 */}
                          <div className={`qna-bubble${m.note ? ` qna-note qna-note-${m.note.key}` : ""}`} onClick={m.id === typing ? showAll : undefined}>
                            {m.note && <span className="qna-note-badge">{m.note.label}</span>}
                            {m.id === typing ? <TypedText text={m.text} onDone={showAll} /> : m.text}
                          </div>
                          {m.id === typing ? (
                            <button type="button" className="btn btn-ghost btn-sm qna-show-all" onClick={showAll}>전체 보기</button>
                          ) : (
                          <>
                          {m.sources?.length > 0 && <Sources sources={m.sources} openFirst={m.openFirst} />}
                          {(m.kind === "answer" || m.kind === "local") && (
                            <>
                              <p className="xsmall qna-warn">
                                {m.kind === "local" ? "데이터 기반 자동 답변 · " : ""}참고용 답변 · 공고 원문 확인 필요
                                <CopyButton text={m.text} />
                              </p>
                              <FeedbackReaction
                                compact
                                target="qna"
                                // 서버 답변이면 서버가 준 answer_id로, 화면이 만든 답변이면 화면 메시지 번호로 (이슈 #67)
                                refId={m.answerId ?? `local-${m.id}`}
                                question="이 답변이 도움이 됐나요?"
                                extra={{
                                  question: m.question,
                                  answer: m.text.slice(0, 1000),
                                  source: m.kind === "local" ? "rule" : "server",
                                  answer_id: m.answerId ?? null,
                                  document_item_ids: m.documentItemIds ?? [],
                                  notice_kind: m.note?.key ?? null, // 근거 부족·한도 소진 같은 안내였는지
                                  notice_no: m.notice ?? pinned ?? null,
                                }}
                              />
                            </>
                          )}
                          </>
                          )}
                          {m.kind === "error" && m.retry && (
                            <button type="button" className="btn btn-sm" onClick={() => send(m.retry)}>다시 시도</button>
                          )}
                        </>
                      )}
                    </div>
                  ),
                )}
                <div ref={tailRef} className="qna-tail" aria-hidden="true" />
              </div>
              {showDown && (
                <button type="button" className="qna-down" onClick={toBottom} aria-label="맨 아래로">↓</button>
              )}
              </div>

              <form
                className="qna-form"
                onSubmit={(e) => {
                  e.preventDefault();
                  send(text);
                }}
              >
                <textarea
                  ref={inputRef}
                  className="input qna-input"
                  rows={2}
                  value={text}
                  onChange={(e) => setText(e.target.value)}
                  onKeyDown={onKeyDown}
                  placeholder={pinned ? "이 공고에 대해 질문하세요" : "질문을 입력하세요"}
                  title="Enter 보내기 · Shift+Enter 줄바꿈"
                  maxLength={500}
                  aria-label="질문 입력"
                />
                <button type="submit" className="btn btn-primary" disabled={busy || !text.trim()}>보내기</button>
              </form>
              <p className="qna-foot xsmall muted">AI 답변은 참고용이며 정확하지 않을 수 있습니다. 활용에 대한 책임은 질문자에게 있습니다.</p>
            </>
          )}
        </aside>
      )}
    </>
  );
}

/**
 * 답변 근거. 원문 발췌(excerpt)가 있는 근거는 제목을 누르면 채팅창 안에서 펼친다 (원문 줄바꿈 유지, 이슈 #41).
 * 발췌가 없고 공고번호만 있으면 공고 상세로 가는 링크.
 */
function Sources({ sources, openFirst = false }) {
  const [open, setOpen] = useState(() => new Set(openFirst && sources[0]?.excerpt ? [0] : []));
  const toggle = (i) =>
    setOpen((prev) => {
      const next = new Set(prev);
      if (next.has(i)) next.delete(i);
      else next.add(i);
      return next;
    });
  const withExcerpt = sources.some((s) => s.excerpt);
  return (
    <div className="qna-sources xsmall muted">
      <span>근거:</span>
      {withExcerpt ? (
        <ul className="qna-src-list">
          {sources.map((s, i) => (
            <li key={i}>
              {s.excerpt ? (
                <>
                  <button type="button" className="qna-src-toggle" aria-expanded={open.has(i)} onClick={() => toggle(i)}>
                    <span aria-hidden="true">{open.has(i) ? "▾" : "▸"}</span> {s.num ? `[근거 ${s.num}] ` : ""}{s.label ?? "원문"}
                  </button>
                  {open.has(i) && <blockquote className="qna-excerpt">{s.excerpt}</blockquote>}
                </>
              ) : s.notice_no ? (
                <Link to={`/notices/${s.notice_no}`}>{s.label ?? s.notice_no}</Link>
              ) : (
                <span>{s.label}</span>
              )}
            </li>
          ))}
        </ul>
      ) : (
        sources.map((s, i) => (
          <span key={i}>
            {i > 0 ? ", " : " "}
            {s.notice_no ? <Link to={`/notices/${s.notice_no}`}>{s.label ?? s.notice_no}</Link> : s.label}
          </span>
        ))
      )}
    </div>
  );
}
