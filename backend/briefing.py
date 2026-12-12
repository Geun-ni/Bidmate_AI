"""공고 상세 AI 브리핑 (#90). AI 함수는 ai/notice_briefing.generate_briefing (용희), 여기는 근거 모으기·저장.

GET  /api/notices/<번호>/briefing → 저장된 요약만 보여 준다 (LLM 안 부름)
POST /api/notices/<번호>/briefing → 없거나 근거가 바뀌었으면 만든다. 만드는 중이면 202 generating
응답 {"status": "ready"|"generating"|"missing"|"unavailable", "briefing": {...}|null}
  ready: 요약 있음 / generating: 다른 요청이 만드는 중 / missing: 아직 안 만듦 / unavailable: 요약할 근거 없음
근거(참가자격·제한·배점·제출서류)·서류 검토 상태·모델·프롬프트 버전이 바뀌면 version 이 달라져 옛 요약은 missing 이 된다.
하루 횟수 제한 없음 (#115). 같은 공고·근거 버전은 한 번만 만들고 저장한 결과를 다시 쓴다.
.env BRIEFING_DAILY_LLM_LIMIT=0 이면 새로 만들기만 막는다 (운영 중 끄기용, 저장된 요약은 그대로 보임)"""

import hashlib
import json
import os
from datetime import datetime, timezone

from ai.env import load_env
from ai.llm_documents import DEFAULT_MODEL
from ai.notice_briefing import MAX_INPUT_CHARS, PROMPT_VERSION
from backend import admin_review, auth, notices_api, participation
from backend.db.tx import read_snapshot

STALE_SECONDS = 120          # 만드는 중 표시가 이보다 오래되면 (서버가 죽는 등) 다시 만들 수 있다
MAX_TEXT = 600               # 근거 1개 글자 수 상한
INPUT_BUDGET = MAX_INPUT_CHARS - 500  # AI 함수 입력 상한(12,000자)보다 조금 작게
RESTRICTIONS = {"LICENSE": "참가 면허", "QUALIFIED": "유자격 분야", "REGION": "지역 제한", "LICENSE_MAIN": "주력 분야"}


class LimitReached(Exception):
    """429: 브리핑 새로 만들기가 꺼져 있음 (BRIEFING_DAILY_LLM_LIMIT=0)"""


class BriefingFailed(Exception):
    """502: AI 호출·검증 실패 (다시 누르면 다시 시도)"""


def _cut(text):
    text = " ".join(str(text).split())
    return text if len(text) <= MAX_TEXT else text[:MAX_TEXT - 1] + "…"


def evidence(db, notice_no):
    """AI 브리핑에 넣을 근거. 공개 여부 확인과 결과 조회를 한 시점의 데이터로"""
    with read_snapshot(db):
        return _evidence(db, notice_no)


def _evidence(db, notice_no):
    """→ (근거 목록, 제출서류 검토 중 여부). 우선순위: 참가자격 > 제한 > 배점 > 제출서류, 입력 상한까지만"""
    found = []
    part = participation.for_notice(db, notice_no)
    for n, item in enumerate(part.get("items", []), 1):
        found.append({"id": f"P{n}", "kind": "participation", "label": f"입찰참가자격 {item['label']}".strip(),
                      "text": _cut(item["text"]), "attachment_id": part.get("attachment_id"),
                      "location": item.get("source")})
    for category, label in RESTRICTIONS.items():
        cond = notices_api._conditions(db, notice_no, category)
        names = [i.get("sub_area_name") or i.get("name") or i.get("code") for i in cond["items"]]
        if cond["status"] == "수집됨" and any(names):
            found.append({"id": f"R{category}", "kind": "restriction", "label": label,
                          "text": _cut(", ".join(n for n in names if n))})
    ev = notices_api.get_evaluation(db, notice_no) or {}
    summary = ev.get("summary") or {}
    parts = [f"{name} {summary[key]}점" for key, name in
             (("pass_score", "적격 통과점수"), ("price_max", "입찰가격 배점"), ("performance_max", "수행능력 등 배점"))
             if summary.get(key) is not None]
    if parts:
        found.append({"id": "E0", "kind": "evaluation", "label": "적격심사 배점 요약", "text": ", ".join(parts)})
    for n, rule in enumerate(ev.get("rules") or [], 1):
        if rule["category"] == "PASS_SCORE":
            continue
        children = ", ".join(f"{c['name']}({c['max_score']}점)" if c["max_score"] is not None else c["name"]
                             for c in rule["children"])
        text = f"{rule['name']} 배점 {rule['max_score']}점" if rule["max_score"] is not None else rule["name"]
        found.append({"id": f"E{n}", "kind": "evaluation", "label": rule["name"],
                      "text": _cut(f"{text}: {children}" if children else text)})
    docs = [dict(r) for r in db.execute("""
        SELECT id, name, requirement_type, alternative_group, condition_note, source_attachment_id, source_location, source_quote
        FROM required_document_item WHERE notice_no=? ORDER BY stage, position""", (notice_no,))]
    cache = db.execute("SELECT analysis_status FROM notice_analysis_cache WHERE notice_no=?", (notice_no,)).fetchone()
    under_review = admin_review.documents_under_review(db, notice_no, docs, cache["analysis_status"] if cache else None)
    if not under_review and not notices_api.is_pq(db, notice_no):  # PQ 는 서류 요약을 안 준다
        for d in docs:
            found.append({"id": f"D{d['id']}", "kind": "document", "label": d["name"],
                          "text": _cut(d["source_quote"] or d["name"]), "requirement_type": d["requirement_type"],
                          "condition_note": d["condition_note"], "alternative_group": d["alternative_group"],
                          "attachment_id": d["source_attachment_id"],
                          "location": d["source_location"]})
    kept, used = [], 0
    for entry in found:
        size = len(json.dumps({k: v for k, v in entry.items() if k not in ("attachment_id", "location")},
                              ensure_ascii=False)) + 2
        if used + size > INPUT_BUDGET:
            break
        kept.append(entry)
        used += size
    return kept, under_review


def _version(notice_no, found, under_review):
    load_env()
    model = os.environ.get("OPENAI_MODEL") or DEFAULT_MODEL
    raw = json.dumps([notice_no, found, under_review, model, PROMPT_VERSION], ensure_ascii=False, sort_keys=True)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def _now():
    return datetime.now(timezone.utc)


def _fresh(row, now):
    return (now - datetime.fromisoformat(row["updated_at"])).total_seconds() < STALE_SECONDS


def _view(row, version, now):
    if row is None or row["version"] != version:
        return {"status": "missing", "briefing": None}
    if row["status"] == "READY":
        return {"status": "ready", "briefing": json.loads(row["briefing"]), "updated_at": row["updated_at"]}
    if row["status"] == "EMPTY":
        return {"status": "unavailable", "briefing": None}
    return {"status": "generating" if _fresh(row, now) else "missing", "briefing": None}


def _exists(db, notice_no):
    return db.execute(f"SELECT 1 FROM bid_notice WHERE notice_no=? AND {notices_api.SCOPE}", (notice_no,)).fetchone()


def _row(db, notice_no):
    return db.execute("SELECT * FROM notice_briefing WHERE notice_no=?", (notice_no,)).fetchone()


def _save(db, notice_no, version, status, briefing=None):
    db.execute("""INSERT INTO notice_briefing(notice_no, version, status, briefing, updated_at) VALUES (?,?,?,?,?)
        ON CONFLICT(notice_no) DO UPDATE SET version=excluded.version, status=excluded.status,
        briefing=excluded.briefing, updated_at=excluded.updated_at""",
               (notice_no, version, status, json.dumps(briefing, ensure_ascii=False) if briefing else None,
                _now().isoformat()))


def _disabled():
    """BRIEFING_DAILY_LLM_LIMIT=0 (또는 숫자가 아닌 값)이면 새로 만들지 않는다. 없거나 비어 있거나 양수면 제한 없음"""
    value = (auth._env("BRIEFING_DAILY_LLM_LIMIT") or "").strip()
    if not value:  # 'BRIEFING_DAILY_LLM_LIMIT=' 처럼 값만 비어 있어도 설정 없음 (#115)
        return False
    try:
        return int(value) <= 0
    except ValueError:
        return True


def get_briefing(db, notice_no):
    """GET: 저장된 요약 (LLM 안 부름). 없는 공고 → None (404)"""
    if not _exists(db, notice_no):
        return None
    found, under_review = evidence(db, notice_no)
    return _view(_row(db, notice_no), _version(notice_no, found, under_review), _now())


def generate(db, notice_no, caller=None):
    """POST: 요약을 만든다 (같은 근거로 이미 있으면 그대로). 없는 공고 → None (404)"""
    if not _exists(db, notice_no):
        return None
    found, under_review = evidence(db, notice_no)
    version = _version(notice_no, found, under_review)
    now = _now()
    db.execute("BEGIN IMMEDIATE")  # 동시에 눌러도 LLM 은 1번만
    try:
        view = _view(_row(db, notice_no), version, now)
        if view["status"] != "missing":
            db.commit()
            return view
        if not found:
            _save(db, notice_no, version, "EMPTY")
            db.commit()
            return {"status": "unavailable", "briefing": None}
        if _disabled():
            db.rollback()
            raise LimitReached("지금은 AI 요약을 새로 만들 수 없습니다. 잠시 뒤 다시 시도하세요.")
        _save(db, notice_no, version, "GENERATING")
        db.commit()
    except BaseException:
        if db.in_transaction:
            db.rollback()
        raise
    if caller is None:
        from ai.notice_briefing import generate_briefing as caller
    try:
        result = caller(notice_no, found, documents_under_review=under_review)
    except Exception as exc:
        with db:
            db.execute("DELETE FROM notice_briefing WHERE notice_no=? AND version=? AND status='GENERATING'",
                       (notice_no, version))
        raise BriefingFailed("AI 요약을 만들지 못했습니다. 잠시 뒤 다시 시도하세요.") from exc
    with db:
        _save(db, notice_no, version, "READY" if result else "EMPTY", result)
    return _view(_row(db, notice_no), version, _now())
