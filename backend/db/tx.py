"""확인한 것과 쓰는 것·보여 주는 것이 같은 시점의 데이터가 되게 하는 트랜잭션 도우미."""
from contextlib import contextmanager


@contextmanager
def write_lock(db):
    """버전을 읽기 전에 쓰기 잠금을 잡는다. 확인과 저장 사이에 수집기가 원문을 바꾸지 못하게.
    안에서는 commit 하는 함수를 부르지 않는다. AI 호출·SRM 요청은 밖에서 한다"""
    if db.in_transaction:
        db.commit()
    db.execute("BEGIN IMMEDIATE")
    try:
        yield
    except BaseException:
        db.rollback()
        raise
    db.commit()


@contextmanager
def read_snapshot(db):
    """공개 여부 확인과 결과 행 조회를 한 시점의 데이터로 읽는다. 이미 트랜잭션 안이면 그 트랜잭션을 쓴다"""
    if db.in_transaction:
        yield
        return
    db.execute("BEGIN")
    try:
        yield
    finally:
        db.commit()
