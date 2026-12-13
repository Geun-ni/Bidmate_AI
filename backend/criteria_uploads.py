"""관리자가 올린 적격심사기준과 SRM 재수집 (admin_upload · collector · admin_review).

EXTRACTING   업로드·추출 중 → 그 기준서는 다시 받지 않는다 (10분 넘게 남아 있으면 실패로 본다)
COMPLETE     올린 파일에서 완전 추출한 배점을 저장함 → 같은 기준서의 자동 재수집 제외 (정정공고면 다시 받는다)
INCOMPLETE   못 읽었거나 일부만 → 다음 수집에서 다시 받고, 또 못 받으면 하루 1번
SRM_RECEIVED SRM 기준서를 받음 → 올린 기준서는 더 쓰지 않는다

begin 외에는 commit 하지 않는다.
"""
from datetime import datetime, timedelta

from backend import evaluation_source

EXTRACT_TIMEOUT = timedelta(minutes=10)
UNUSED = "SRM 기준서를 새로 받아 사용하지 않음"
COLUMNS = ("attachment_id", "state", "reason", "uploaded_at", "retried_on")


def _now():
    return datetime.now().astimezone()


def status(db, notice_no):
    r = db.execute(f"SELECT {', '.join(COLUMNS)} FROM admin_criteria_upload WHERE notice_no=?", (notice_no,)).fetchone()
    if r is None:
        return None
    out = dict(zip(COLUMNS, r))
    if out["state"] == "EXTRACTING" and _now() - datetime.fromisoformat(out["uploaded_at"]) > EXTRACT_TIMEOUT:
        out.update(state="INCOMPLETE", reason="추출이 끝나지 않았습니다.")
    return out


def begin(db, notice_no):
    started = _now().isoformat(timespec="microseconds")
    with db:
        db.execute("""INSERT INTO admin_criteria_upload (notice_no, state, uploaded_at) VALUES (?, 'EXTRACTING', ?)
            ON CONFLICT(notice_no) DO UPDATE SET attachment_id=NULL, state='EXTRACTING', reason=NULL,
            uploaded_at=excluded.uploaded_at, retried_on=NULL""", (notice_no, started))
    return started


def finish(db, notice_no, started, attachment_id, state, reason):
    db.execute("""UPDATE admin_criteria_upload SET attachment_id=?, state=?, reason=?
        WHERE notice_no=? AND uploaded_at=? AND state='EXTRACTING'""",
               (attachment_id, state, reason, notice_no, started))


def skips_download(db, notice_no):
    """이번 수집에서 이 공고의 기준서를 받지 않는지. 새 정정공고(needs_recollect)는 받는다"""
    s = status(db, notice_no)
    marked = evaluation_source.get(db, notice_no)
    waiting_for_upload = bool(marked and marked[2] == "save_failed")
    if not waiting_for_upload and (s is None or s["state"] not in ("COMPLETE", "EXTRACTING")):
        return False
    return not db.execute("SELECT needs_recollect FROM bid_notice WHERE notice_no=?", (notice_no,)).fetchone()[0]


def retry_due(db, notice_no):
    """다 받은 공고여도 SRM 기준서를 다시 받아야 하는지"""
    s = status(db, notice_no)
    marked = evaluation_source.get(db, notice_no)
    return bool(s and s["state"] == "INCOMPLETE" and s["retried_on"] != _now().date().isoformat()
                and not (marked and marked[2] == "save_failed"))


def settle(db, notice_no):
    """수집이 이 공고를 받은 뒤: 올린 뒤에 SRM 기준서를 받았으면 올린 것을 대신한다. 못 받았으면 오늘 시도로 적는다.
    내용이 같으면 올린 행을 SRM 것으로 바꾸고(승인 유지), 다르면 올린 본문을 빼서 정정 처리가 새 원문만 보게 한다"""
    s = status(db, notice_no)
    if s is None or s["state"] == "SRM_RECEIVED":
        return
    # 첨부 fetched_at은 초 단위로 기록된다.
    uploaded_at = datetime.fromisoformat(s["uploaded_at"]).isoformat(timespec="seconds")
    got = db.execute("""SELECT id, filename, source, sha256, fetched_at FROM bid_attachment
        WHERE notice_no=? AND doc_kind='CRITERIA' AND source <> 'ADMIN_UPLOAD' AND download_status='SUCCESS'
          AND refetch_error IS NULL AND fetched_at >= ?""", (notice_no, uploaded_at)).fetchall()
    if not got:
        if s["state"] == "INCOMPLETE":
            db.execute("UPDATE admin_criteria_upload SET retried_on=? WHERE notice_no=?",
                       (_now().date().isoformat(), notice_no))
        return
    admin = db.execute("SELECT id, sha256 FROM bid_attachment WHERE id=? AND source='ADMIN_UPLOAD'",
                       (s["attachment_id"],)).fetchone()
    if admin:
        same = next((g for g in got if g[3] == admin[1]), None)
        if same:
            db.execute("DELETE FROM bid_attachment WHERE id=?", (same[0],))
            db.execute("UPDATE bid_attachment SET filename=?, source=?, fetched_at=? WHERE id=?",
                       (same[1], same[2], same[4], admin[0]))
        else:
            db.execute("UPDATE bid_document_content SET read_status='FAILED', error=? WHERE attachment_id=?",
                       (UNUSED, admin[0]))
    db.execute("UPDATE admin_criteria_upload SET state='SRM_RECEIVED', reason=NULL WHERE notice_no=?", (notice_no,))
