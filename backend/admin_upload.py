"""관리자가 공고 원문(공고문·적격심사기준)을 직접 올린다 (#181).

SRM 목록에는 있는데 받기에 실패했거나(다음 수집에서 한 번 더 받아도 실패), 첨부가 없는 공고용.
올린 파일은 공용 첨부(bid_attachment, source=ADMIN_UPLOAD)로 저장해 수집기가 받은 파일과 똑같이 쓴다:
본문 읽기 → 배점 규칙 추출 → 제출서류 분석 → 이 공고만 AI 초안 (뒤에서, 1~2분).
다시 수집해도 관리자가 올린 파일은 지우지 않는다 (collector/collect.py).

    PUT /api/admin/notices/<공고번호>/attachments?kind=NOTICE|CRITERIA&filename=<파일 이름>   (본문 = 파일)
"""
import threading

from backend import collect_lock, companies_api
from backend.collector import collect
from backend.collector.doc_reader import detect_ext, document_problem
from backend.uploaded_criteria import ALLOWED, MAX_BYTES, UploadError

KINDS = {"NOTICE": "notice_doc_found", "CRITERIA": "criteria_doc_found"}


def _require_admin(user):
    if not user or not user.get("is_admin"):
        raise PermissionError("관리자만 올릴 수 있습니다.")


def upload(db, user, notice_no, kind, filename, data, start_drafts=True):
    """→ {notice_no, attachment_id, doc_kind, filename, read_status, rules, drafting}. 공고 없으면 None"""
    _require_admin(user)
    if kind not in KINDS:
        raise UploadError("kind 는 NOTICE(공고문) 또는 CRITERIA(적격심사기준)입니다.")
    if db.execute("SELECT 1 FROM bid_notice WHERE notice_no=?", (notice_no,)).fetchone() is None:
        return None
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
    if collect_lock.held(db, notice_no):
        raise UploadError(collect_lock.MESSAGE)
    # 관리자가 올린 파일은 정정공고가 아니다. 수집기가 처리를 마친 상태였으면 처리 버전도 같이 올린다
    # (승인본은 원문이 달라져 다시 반영할 때까지 숨는다)
    processed = db.execute("SELECT processed_source_sha FROM bid_notice WHERE notice_no=?", (notice_no,)).fetchone()[0]
    in_sync = processed is None or processed == collect.attachment_version(db, notice_no)
    collect.save_attachment(db, notice_no, kind, filename, "ADMIN_UPLOAD", data)
    if in_sync:
        db.execute("UPDATE bid_notice SET processed_source_sha=? WHERE notice_no=?",
                   (collect.attachment_version(db, notice_no), notice_no))
        db.commit()
    att = db.execute("""SELECT a.id, d.read_status FROM bid_attachment a
        LEFT JOIN bid_document_content d ON d.attachment_id = a.id WHERE a.notice_no=? AND a.filename=?""",
                     (notice_no, filename)).fetchone()
    db.execute(f"UPDATE bid_notice SET {KINDS[kind]}=1 WHERE notice_no=?", (notice_no,))
    db.commit()
    rules = None
    try:  # 수집기가 공고 1건을 받은 뒤와 같은 처리 (실패해도 파일은 남긴다)
        rules = collect.refresh_evaluation_rules(db, notice_no)[0]
        db.commit()
    except Exception as exc:
        db.rollback()
        print(f"[admin_upload] {notice_no} 배점 추출 실패: {type(exc).__name__}: {exc}"[:300], flush=True)
    collect.analyze_now(db, notice_no)
    drafting = bool(start_drafts and att[1] == "SUCCESS")
    if drafting:
        threading.Thread(target=_draft, args=(notice_no,), daemon=True).start()
    return {"notice_no": notice_no, "attachment_id": att[0], "doc_kind": kind, "filename": filename,
            "read_status": att[1], "rules": rules, "drafting": drafting}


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
