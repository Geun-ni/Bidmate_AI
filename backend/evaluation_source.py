"""정정된 공고의 배점에 적용할 기준서와 재업로드가 필요한 상태."""

import json
import sqlite3


def get(db, notice_no):
    try:
        row = db.execute("""SELECT attachment_id, sha256, state FROM notice_evaluation_source
                            WHERE notice_no=?""", (notice_no,)).fetchone()
    except sqlite3.OperationalError as exc:
        if str(exc) != "no such table: notice_evaluation_source":
            raise
        return None  # 일괄 추출 미리보기에서 이전 스키마의 읽기 전용 DB를 열 수 있다.
    return tuple(row) if row else None


def set_source(db, notice_no, attachment_id, sha256, state):
    db.execute("""INSERT INTO notice_evaluation_source (notice_no, attachment_id, sha256, state)
        VALUES (?, ?, ?, ?) ON CONFLICT(notice_no) DO UPDATE SET
        attachment_id=excluded.attachment_id, sha256=excluded.sha256, state=excluded.state""",
               (notice_no, attachment_id, sha256, state))


def official_criteria(db, notice_no):
    return db.execute("""SELECT id, sha256 FROM bid_attachment
        WHERE notice_no=? AND doc_kind='CRITERIA' AND source<>'ADMIN_UPLOAD'
          AND download_status='SUCCESS' AND sha256 IS NOT NULL ORDER BY id""", (notice_no,))


def new_criteria(db, notice_no, previous):
    """이전 수집에서 본 첨부와 해시가 다른 공식 기준서. 내용이 같은 파일은 하나로 본다."""
    known = set(previous.split(","))
    return {sha: attachment_id for attachment_id, sha in official_criteria(db, notice_no) if sha not in known}


def select_collected(db, notice_no, previous, downloads, corrected):
    if previous is None and not corrected:
        return
    known = set((previous or "").split(","))
    confirmed = dict(db.execute("""SELECT sha256, id FROM bid_attachment
        WHERE notice_no=? AND doc_kind='CRITERIA' AND source<>'ADMIN_UPLOAD' AND download_status='SUCCESS'
          AND sha256 IS NOT NULL AND filename IN (SELECT value FROM json_each(?)) ORDER BY id""",
        (notice_no, json.dumps([name for name, ok in downloads.items() if ok]))))
    candidates = {sha: attachment_id for sha, attachment_id in confirmed.items() if sha not in known}
    source = get(db, notice_no)
    if corrected and not candidates:
        if not confirmed or not all(downloads.values()):
            set_source(db, notice_no, None, None, "source_uncertain")
            return
        if source and source[2] == "save_failed":
            return
        if source and source[1] in confirmed:
            candidates = {source[1]: confirmed[source[1]]}
        else:
            candidates = confirmed
    if len(candidates) == 1:
        sha, attachment_id = next(iter(candidates.items()))
        if not source or source[:2] != (attachment_id, sha):
            set_source(db, notice_no, attachment_id, sha, "pending")
    elif candidates:
        set_source(db, notice_no, None, None, "source_uncertain")


def review_reason(db, notice_no):
    source = get(db, notice_no)
    if source and source[2] != "ready":
        return source[2]
    previous = db.execute("SELECT processed_source_sha FROM bid_notice WHERE notice_no=?", (notice_no,)).fetchone()
    if previous and previous[0] is not None and new_criteria(db, notice_no, previous[0]):
        return "pending"
    if source and not db.execute("""SELECT 1 FROM bid_attachment
        WHERE notice_no=? AND id=? AND sha256=? AND download_status='SUCCESS'""",
        (notice_no, source[0], source[1])).fetchone():
        return "source_uncertain"
    return None


def save_failed(db, notice_no, attempted):
    """실패한 요청이 뒤늦게 끝났어도 다른 기준서의 처리 상태를 덮지 않는다."""
    if get(db, notice_no) == attempted:
        attachment_id, sha = attempted[:2] if attempted else (None, None)
        set_source(db, notice_no, attachment_id, sha, "save_failed")
