"""Rate of 👍/👎 user reactions to extracted data, by confidence (verification status) and source.

Reads beta_feedback reactions. ref_id is the id of a required_document_item (target "documents"),
of an evaluation_rule (target "rules"), or a chatbot answer (target "qna"; the payload's
document_item_ids point at the rows behind the answer).
"""
import argparse
import json
import sqlite3
from collections import Counter, defaultdict
from pathlib import Path

TABLES = {"documents": "required_document_item", "rules": "evaluation_rule"}


def row_key(db, table, row_id):
    row = db.execute(f"SELECT verification_status,updated_by FROM {table} WHERE id=?", (row_id,)).fetchone()
    return tuple(row) if row else None


def report(db):
    """{group: Counter(up, down)} where group is (target, verification_status, updated_by)."""
    groups = defaultdict(Counter)
    for target, value, ref_id, payload in db.execute(
            "SELECT target,value,ref_id,payload FROM beta_feedback WHERE kind='reaction'"):
        if target in TABLES:
            keys = [(target, *k) for k in [row_key(db, TABLES[target], ref_id)] if k]
        elif target == "qna":
            try:
                ids = json.loads(payload or "{}").get("document_item_ids", [])
            except (TypeError, ValueError):
                ids = []
            keys = [("qna", *k) for k in (row_key(db, TABLES["documents"], i) for i in ids) if k]
            keys = keys or [("qna", "-", "-")]
        else:
            continue
        for key in keys:
            groups[key][value] += 1
    return groups


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", type=Path, default=Path("bidmate.sqlite3"))
    args = parser.parse_args()
    db = sqlite3.connect(args.db)
    print(f"{'target':10s} {'status':10s} {'source':8s} {'up':>4s} {'down':>5s} {'up rate':>8s}")
    for (target, status, source), count in sorted(report(db).items()):
        total = count["up"] + count["down"]
        print(f"{target:10s} {status:10s} {source:8s} {count['up']:4d} {count['down']:5d} {count['up'] / total:8.0%}")


if __name__ == "__main__":
    main()
