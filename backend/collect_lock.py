"""수집 중인 공고는 관리자가 고치지 못하게 한다.

수집기는 아직 다 받지 못한 공고번호를 collect_hold 표에 적고, 공고 차례(받기 → 분석 → AI 초안)가 끝날 때마다 지운다.
수집기가 살아 있는지는 옆 파일(<DB>.collecting)의 SQLite 배타 잠금으로 본다. 프로세스가 죽으면 잠금이 저절로 풀려
표에 남은 번호는 무시된다 (영구 잠김 없음).
"""
import sqlite3
from pathlib import Path

MESSAGE = "현재 수집중인 공고이므로 수정이 불가합니다. 수집이 끝난 뒤에 확인해주세요."


def _lock_path(db):
    path = next((r[2] for r in db.execute("PRAGMA database_list") if r[1] == "main"), "")
    return path + ".collecting" if path else None


def start(db):
    """수집기 1개만 돈다 → 잠금 연결 (finish 로 푼다). 이미 도는 수집기가 있으면 None"""
    lock = sqlite3.connect(_lock_path(db), timeout=5, isolation_level=None)  # 5초: 서버의 확인과 겹치면 기다림
    try:
        lock.execute("BEGIN EXCLUSIVE")
    except sqlite3.OperationalError:
        lock.close()
        return None
    with db:
        db.execute("DELETE FROM collect_hold")  # 죽은 실행이 남긴 번호
    return lock


def running(db):
    path = _lock_path(db)
    if not path or not Path(path).exists():
        return False
    probe = sqlite3.connect(path, timeout=0, isolation_level=None)
    try:
        probe.execute("SELECT count(*) FROM sqlite_master").fetchone()  # 수집기가 배타 잠금 중이면 읽지 못한다
        return False
    except sqlite3.OperationalError:
        return True
    finally:
        probe.close()


def hold(db, notice_nos):
    with db:
        db.executemany("INSERT OR IGNORE INTO collect_hold (notice_no) VALUES (?)", [(n,) for n in notice_nos])


def release(db, notice_no):
    with db:
        db.execute("DELETE FROM collect_hold WHERE notice_no=?", (notice_no,))


def finish(db, lock):
    with db:
        db.execute("DELETE FROM collect_hold")
    lock.close()


def held(db, notice_no):
    """지금 관리자가 고치면 안 되는 공고인지"""
    return bool(db.execute("SELECT 1 FROM collect_hold WHERE notice_no=?", (notice_no,)).fetchone()) and running(db)
