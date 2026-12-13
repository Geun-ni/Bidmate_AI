"""관리자가 공고 원문(공고문·적격심사기준)을 직접 올린다 (#181).

SRM 목록에는 있는데 받기에 실패했거나(다음 수집에서 한 번 더 받아도 실패), 첨부가 없는 공고용.
올린 파일은 공용 첨부(bid_attachment, source=ADMIN_UPLOAD)로 저장해 수집기가 받은 파일과 똑같이 쓴다:
본문 읽기 → 배점 규칙 추출 → 제출서류 분석 → 이 공고만 AI 초안 (뒤에서, 1~2분).
다시 수집해도 관리자가 올린 파일은 지우지 않는다 (collector/collect.py).

    PUT /api/admin/notices/<공고번호>/attachments?kind=NOTICE|CRITERIA&filename=<파일 이름>   (본문 = 파일)
기준서(CRITERIA)는 &same_notice=yes&latest=yes (공고번호 일치·SRM 최신본 확인)가 있어야 받는다.
완전히 읽은 기준서는 SRM 에서 다시 받지 않는다 (backend/criteria_uploads.py).
"""
import hashlib
import sqlite3
import threading

from backend import admin_review, collect_lock, companies_api, criteria_uploads, evaluation_source
from backend.collector import collect
from backend.collector.doc_reader import detect_ext, document_problem
from backend.db.tx import read_snapshot, write_lock
from backend.uploaded_criteria import ALLOWED, MAX_BYTES, UploadError

KINDS = {"NOTICE": "notice_doc_found", "CRITERIA": "criteria_doc_found"}


def _require_admin(user):
    if not user or not user.get("is_admin"):
        raise PermissionError("관리자만 올릴 수 있습니다.")


def upload(db, user, notice_no, kind, filename, data, start_drafts=True, same_notice=None, latest=None):
    """→ {notice_no, attachment_id, doc_kind, filename, read_status, rules, drafting, criteria_upload}. 공고 없으면 None"""
    _require_admin(user)
    if kind not in KINDS:
        raise UploadError("kind 는 NOTICE(공고문) 또는 CRITERIA(적격심사기준)입니다.")
    with read_snapshot(db):
        if db.execute("SELECT 1 FROM bid_notice WHERE notice_no=?", (notice_no,)).fetchone() is None:
            return None
        source_version = admin_review.source_fingerprint(db, notice_no)
        if collect_lock.held(db, notice_no):
            raise UploadError(collect_lock.MESSAGE)
    filename = (filename or "").strip().replace("/", "_").replace("\\", "_")[:200]
    if not filename:
        raise UploadError("파일 이름(filename)이 필요합니다.")
    if not data:
        raise UploadError("빈 파일입니다.")
    if len(data) > MAX_BYTES:
        raise UploadError(f"파일이 너무 큽니다 (최대 {MAX_BYTES // 1024 // 1024}MB).")
    # 수집기와 같은 검사: 문서가 아니면(HTML 오류 페이지 등) 저장하지 않는다
    problem = document_problem(filename, data)
    ext = detect_ext(filename, data)
    if problem or ext not in ALLOWED:
        raise UploadError(problem or f"hwp·hwpx·pdf 파일만 올릴 수 있습니다 ({ext or '알 수 없는 형식'}).")
    if kind == "CRITERIA" and not (same_notice is True and latest is True):
        raise UploadError("기준서는 공고번호 일치와 SRM 최신본 여부를 모두 '예'로 확인해야 올릴 수 있습니다.")
    if kind != "CRITERIA":
        out, _ = _save(db, notice_no, kind, filename, data, start_drafts, source_version)
        return out
    started = criteria_uploads.begin(db, notice_no)  # 추출이 끝날 때까지 수집기가 이 기준서를 받지 않는다
    try:
        out, issues = _save(db, notice_no, kind, filename, data, start_drafts, source_version, started)
        sha = hashlib.sha256(data).hexdigest()
        with write_lock(db):
            state, reason = _judge(db, notice_no, out, sha, issues)
            criteria_uploads.finish(db, notice_no, started, out["attachment_id"], state, reason)
            status = criteria_uploads.status(db, notice_no)
    except Exception:
        db.rollback()
        with write_lock(db):
            criteria_uploads.finish(db, notice_no, started, None, "INCOMPLETE", "업로드 처리 중 오류가 났습니다.")
        raise
    return {**out, "criteria_upload": {"state": status["state"], "reason": status["reason"]}}


def _judge(db, notice_no, out, sha, issues):
    """현재도 올린 기준서이며 그 기준서의 완전 추출 결과가 저장됐는지 확인한다."""
    attachment_id = out["attachment_id"]
    doc = db.execute("""SELECT c.read_status, c.rule_extracted FROM bid_attachment a
        LEFT JOIN bid_document_content c ON c.attachment_id=a.id
        WHERE a.id=? AND a.source='ADMIN_UPLOAD' AND a.sha256=?""", (attachment_id, sha)).fetchone()
    if doc is None:
        return "INCOMPLETE", "배점을 저장한 뒤 기준서가 바뀌었습니다."
    if doc[0] != "SUCCESS":
        return "INCOMPLETE", "파일 본문을 읽지 못했습니다."
    if out["rules"] is None:
        return "INCOMPLETE", "배점 저장에 실패했습니다."
    if (out["rules"] == 0 and doc[1] == 1 and not evaluation_source.review_reason(db, notice_no)
            and admin_review.has_current_approval(db, "rules", notice_no)):
        return "COMPLETE", None
    other_source = db.execute("""SELECT 1 FROM evaluation_rule WHERE notice_no=?
        AND (attachment_id IS NOT ? OR source_sha256 IS NOT ?) LIMIT 1""", (notice_no, attachment_id, sha)).fetchone()
    if out["rules"] > 0 and not other_source and admin_review.rules_complete(db, notice_no):
        return "COMPLETE", None
    return "INCOMPLETE", " / ".join(issues[:3]) or "올린 기준서의 배점을 모두 저장하지 못했습니다."


def _save(db, notice_no, kind, filename, data, start_drafts, source_version, started=None):
    prepared = collect.prepare_attachment(notice_no, filename, data)
    recovery_source = None
    with write_lock(db):
        if collect_lock.held(db, notice_no):
            raise UploadError(collect_lock.MESSAGE)
        if admin_review.source_fingerprint(db, notice_no) != source_version:
            raise UploadError("업로드하는 동안 첨부 원문이 바뀌었습니다. 최신 기준서를 확인한 뒤 다시 올려 주세요.")
        upload = criteria_uploads.status(db, notice_no) if started else None
        if started and (not upload or upload["uploaded_at"] != started or upload["state"] != "EXTRACTING"):
            raise UploadError("기준서 업로드 상태가 바뀌었습니다. 화면을 새로고침한 뒤 다시 확인해 주세요.")
        # 수집기가 처리 중인 원문 버전은 보존하고, 완료된 버전에 관리자 첨부만 추가할 때 같이 갱신한다.
        processed = db.execute("SELECT processed_source_sha FROM bid_notice WHERE notice_no=?", (notice_no,)).fetchone()[0]
        in_sync = processed is None or processed == collect.attachment_version(db, notice_no)
        if not collect.write_attachment(db, notice_no, kind, filename, "ADMIN_UPLOAD", prepared):
            raise UploadError("업로드할 원문 파일을 확인해 주세요.")
        if in_sync:
            db.execute("UPDATE bid_notice SET processed_source_sha=? WHERE notice_no=?",
                       (collect.attachment_version(db, notice_no), notice_no))
        att = db.execute("""SELECT a.id, d.read_status, a.sha256 FROM bid_attachment a
            LEFT JOIN bid_document_content d ON d.attachment_id=a.id WHERE a.notice_no=? AND a.filename=?""",
                         (notice_no, filename)).fetchone()
        db.execute(f"UPDATE bid_notice SET {KINDS[kind]}=1 WHERE notice_no=?", (notice_no,))
        source = evaluation_source.get(db, notice_no)
        if started and source and (source[2] != "ready" or not admin_review.has_current_approval(db, "rules", notice_no)):
            recovery_source = (att[0], att[2], "pending")
            evaluation_source.set_source(db, notice_no, *recovery_source)
        attempted = evaluation_source.get(db, notice_no)
    rules, issues = None, []
    try:  # 수집기가 공고 1건을 받은 뒤와 같은 처리 (실패해도 파일은 남긴다)
        saved, issues, detail_issues = collect.refresh_evaluation_rules(db, notice_no, recovery_source=recovery_source)
        db.commit()
        rules = saved
        issues = issues + detail_issues
    except Exception as exc:
        db.rollback()
        if isinstance(exc, sqlite3.Error):
            with write_lock(db):
                evaluation_source.save_failed(db, notice_no, attempted)
        print(f"[admin_upload] {notice_no} 배점 추출 실패: {type(exc).__name__}: {exc}"[:300], flush=True)
    collect.analyze_now(db, notice_no)
    drafting = bool(start_drafts and att[1] == "SUCCESS" and (kind != "CRITERIA" or rules is not None))
    if drafting:
        threading.Thread(target=_draft, args=(notice_no,), daemon=True).start()
    return ({"notice_no": notice_no, "attachment_id": att[0], "doc_kind": kind, "filename": filename,
             "read_status": att[1], "rules": rules, "drafting": drafting, "criteria_upload": None}, issues)


def _draft(notice_no):
    """이 공고만 AI 초안 (제출서류·배점). 결과는 관리자 검토 이력(llm_draft_run)에 남는다"""
    from backend import llm_drafts, notifications
    db = companies_api.connect()
    try:
        out = llm_drafts.run(db, log=lambda s: print(f"[admin_upload] {s}", flush=True), notices={notice_no})
        notifications.drafts_done(db, out)
    except Exception as exc:
        print(f"[admin_upload] {notice_no} AI 초안 실패: {type(exc).__name__}: {exc}"[:300], flush=True)
    finally:
        db.close()
