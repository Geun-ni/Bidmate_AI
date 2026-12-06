"""Finish one collected notice after the evaluation parser has committed its results."""

import argparse
import json
import os
import re
import sqlite3
from contextlib import closing, contextmanager
from datetime import datetime, timezone

from ai import llm_documents, llm_evaluation
from backend import document_rules as rule_documents
from ai.document_staging import ITEM_FIELDS, digest
from ai.env import load_env
from ai.llm_usage import event
from backend.db.init_db import DEFAULT_DB_PATH, init_db


MULTIPLE = re.compile(r"또는|및|[;,·]|등(?:\s|$)")  # the name lists more than one document
CONDITION = re.compile(r"제외|생략|면제|갈음|경우|해당|필요\s*시|예시|별도")
SINGLE_DOC = re.compile(r"자기평가\s*및\s*심사표")  # "및" inside one document's name
DOC_FIELDS = (*ITEM_FIELDS, "source_quote", "source_sha256", "updated_by")


def load_sources(db, notice):
    return [dict(row) for row in db.execute("""
        SELECT a.id AS attachment_id,a.filename,a.doc_kind,a.sha256,c.read_status,c.text AS content
        FROM bid_attachment a LEFT JOIN bid_document_content c ON c.attachment_id=a.id
        WHERE a.notice_no=? ORDER BY a.id
    """, (notice,))]


def document_version(sources):
    return digest(json.dumps(sources, ensure_ascii=False, sort_keys=True))


def rule_documents_for(sources):
    """Rule items that need no interpretation; anything uncertain is left to the LLM."""
    candidates = rule_documents.extract_items(s for s in sources if s["doc_kind"] == "CRITERIA")
    return [item for item in candidates
            if not (item["condition_note"] or CONDITION.search(rule_documents.SUBMIT_REQUIREMENT.sub("", item["source_quote"]))
                    or MULTIPLE.search(SINGLE_DOC.sub("", item["name"]))
                    or not (rule_documents.LIST_ITEM.match(item["source_quote"])
                            or item["source_quote"] == item["name"]))]


def same_document(rule_item, item):
    a, b = (llm_documents.normalize_name(x["name"]) for x in (rule_item, item))
    return rule_item["stage"] == item["stage"] and (a in b or b in a)


def compare_results(rule_items, items):
    """Same document and type: VERIFIED. Same document, different type: one REVIEW row.

    Returns (agreed, disagreed, extra). A disagreeing LLM item is not saved as a second row;
    its view is noted on the rule row so the document is listed once.
    """
    agreed, disagreed, extra = {}, {}, []
    for item in items:
        match = next((rule for rule in rule_items if same_document(rule, item)), None)
        if not match:
            extra.append(item)
        elif (item["requirement_type"] == match["requirement_type"]
                and item["alternative_group"] == match["alternative_group"]):
            agreed[match["position"]] = {**match, "verification_status": "VERIFIED"}
        elif match["position"] not in agreed:
            note = f"룰 {match['requirement_type']}, LLM {item['requirement_type']}로 판단이 다름"
            disagreed[match["position"]] = {**match, "verification_status": "REVIEW",
                                            "condition_note": match["condition_note"] or note}
    for position in agreed:
        disagreed.pop(position, None)
    return list(agreed.values()), list(disagreed.values()), extra


@contextmanager
def save_transaction(db):
    db.execute("BEGIN IMMEDIATE")
    with db:
        yield


def upsert_documents(db, notice, sources, items, updated_by):
    """Keep stable row IDs and the user's checks when an existing item matches."""
    source_map = {source["attachment_id"]: source for source in sources}
    saved = 0
    for item in items:
        source = source_map[item["source_attachment_id"]]
        values = {"verification_status": "REVIEW", **item, "notice_no": notice,
                  "source_sha256": source["sha256"], "updated_by": updated_by}
        rows = db.execute("""SELECT * FROM required_document_item
                           WHERE notice_no=? AND stage=? ORDER BY position""",
                          (notice, item["stage"])).fetchall()
        matches = [row for row in rows
                   if llm_documents.normalize_name(row["name"]) == llm_documents.normalize_name(item["name"])
                   and ((row["condition_note"], row["validity_note"], row["alternative_group"]) ==
                        (item["condition_note"], item["validity_note"], item["alternative_group"])
                        or (row["source_attachment_id"] == item["source_attachment_id"]
                            and row["source_quote"] == item["source_quote"]))]
        if len(matches) > 1:
            raise ValueError("Multiple existing document items match the same result")
        if matches:
            row = matches[0]
            if (row["updated_by"] not in ("PARSER", "LLM")
                    or (updated_by == "PARSER" and row["updated_by"] == "LLM"
                        and row["source_sha256"] == source["sha256"])):
                continue
            values["position"] = row["position"]
        else:
            values["position"] = max((row["position"] for row in rows), default=0) + 1
        if matches and all(matches[0][field] == values[field] for field in DOC_FIELDS):
            continue
        keys = ",".join(DOC_FIELDS)
        placeholders = ",".join("?" for _ in DOC_FIELDS)
        updates = ",".join(f"{field}=excluded.{field}" for field in DOC_FIELDS
                           if field not in ("notice_no", "stage", "position"))
        db.execute(f"""INSERT INTO required_document_item ({keys}) VALUES ({placeholders})
            ON CONFLICT(notice_no,stage,position) DO UPDATE SET {updates}""",
                   [values[field] for field in DOC_FIELDS])
        saved += 1
    return saved


def set_document_status(db, notice, version, status):
    db.execute("""INSERT INTO notice_analysis_cache
        (notice_no,document_version,analysis_status,analyzed_at) VALUES (?,?,?,?)
        ON CONFLICT(notice_no) DO UPDATE SET document_version=excluded.document_version,
        analysis_status=excluded.analysis_status, analyzed_at=excluded.analyzed_at, invalidated_at=NULL""",
        (notice, version, status, datetime.now(timezone.utc).isoformat()))


def documents_done(db, notice, version):
    return db.execute("""SELECT 1 FROM notice_analysis_cache
        WHERE notice_no=? AND document_version=? AND analysis_status='DONE'""",
        (notice, version)).fetchone() is not None


def run_documents(db, notice, request, model, max_output_tokens):
    sources = load_sources(db, notice)
    version = document_version(sources)
    if documents_done(db, notice, version):
        return {"status": "already_processed"}
    readable = [s for s in sources if s["read_status"] == "SUCCESS" and (s["content"] or "").strip()]
    rule_items = rule_documents_for(readable)
    complete_source = {"NOTICE", "CRITERIA"}.issubset({s["doc_kind"] for s in readable})
    with save_transaction(db):
        if document_version(load_sources(db, notice)) != version:
            raise ValueError("Document source changed before saving rule results")
        if documents_done(db, notice, version):
            return {"status": "already_processed"}
        rule_count = upsert_documents(db, notice, readable, rule_items, "PARSER")
        set_document_status(db, notice, version, "PENDING")
    response = None
    phase = "preflight"
    try:
        if not complete_source:
            raise ValueError("Readable notice and criteria are required for LLM extraction")
        payload = llm_documents.request_payload(notice, readable, model, max_output_tokens)
        payload["instructions"] += (
            "\n이번 요청 범위는 적격심사 단계(QUALIFICATION)만이다. "
            "rule_candidates는 비어 있다. 원문만으로 이 단계의 제출서류를 빠짐없이 반환한다. "
            "확정 못 한 사항은 issues에 남긴다."
        )
        requested = request(payload)
        if requested is None:
            return {"status": "deferred", "reason": "document_llm_limit", "rule_saved": rule_count}
        response, result = requested
        phase = "validation"
        items, rejected, warnings = llm_documents.check_output(result, readable)
        outside = [item for item in items if item["stage"] != "QUALIFICATION"]
        items = [item for item in items if item["stage"] == "QUALIFICATION"]
        if not result["items"] and result["issues"]:
            raise ValueError("Document extraction reported unresolved issues without any items")
        agreed, disagreed, extra = compare_results(rule_items, items)
        phase = "save"
        with save_transaction(db):
            if document_version(load_sources(db, notice)) != version:
                raise ValueError("Document source changed during LLM extraction")
            if documents_done(db, notice, version):
                return {"status": "already_processed", "usage": response.get("usage")}
            verified = upsert_documents(db, notice, readable, agreed, "PARSER")
            upsert_documents(db, notice, readable, disagreed, "PARSER")
            saved = upsert_documents(db, notice, readable, extra, "LLM")
            set_document_status(db, notice, version, "DONE")
    except (RuntimeError, ValueError, sqlite3.Error, OSError) as error:
        if phase in ("validation", "save"):
            event("llm_" + phase + "_failed", "required_documents", notice_no=notice, response=response,
                  error_type=type(error).__name__, reason=str(error))
        with save_transaction(db):
            if (document_version(load_sources(db, notice)) == version
                    and not documents_done(db, notice, version)):
                set_document_status(db, notice, version, "FAILED")
        raise
    event("llm_saved", "required_documents", notice_no=notice, response=response, rows=saved + verified)
    return {"status": "review", "rule_saved": rule_count, "verified": verified, "disagreed": len(disagreed),
            "llm_saved": saved,
            "rejected": rejected, "warnings": warnings, "outside_stage": len(outside),
            "issues": result["issues"], "usage": response.get("usage")}


def process_notice_extraction(db, notice, *, caller=llm_documents.call_openai,
                              max_chars=300000, max_output_tokens=16000,
                              reserve_document_llm=None, reserve_evaluation_llm=None,
                              skip_evaluation=False):
    """Run evaluation fallback, then save rule documents and cross-check them with an LLM.

    Call with a collected notice and a connection with no active transaction.
    Share each task's reservation callback across the collection run.
    Each callback returns True once, immediately before a paid attempt.
    A failed call still consumes the reservation. A deferred document
    keeps its saved rule results and PENDING status. A rule item the LLM
    independently confirms is VERIFIED; any other item is REVIEW.
    Use skip_evaluation when processing documents outside the evaluation budget.
    """
    if db.in_transaction:
        raise ValueError("Commit the collector's evaluation parser results first")
    load_env()
    model = os.environ.get("OPENAI_MODEL", llm_documents.DEFAULT_MODEL)

    def request(payload, *, reserve=None):
        if len(json.dumps(payload, ensure_ascii=False)) > max_chars:
            raise ValueError("LLM input exceeds the configured size limit")
        key = os.environ.get("OPENAI_API_KEY", "").strip()
        if not key and caller is llm_documents.call_openai:
            raise ValueError("OPENAI_API_KEY is required for LLM fallback")
        if reserve is not None and not reserve(notice):
            return None
        if caller is llm_documents.call_openai:
            response = caller(payload, key, attempts=1)
        else:
            response = caller(payload, key)
        try:
            return response, llm_documents.parse_response(response)
        except (ValueError, TypeError, AttributeError, KeyError):
            event("llm_validation_failed", payload["text"]["format"]["name"],
                  notice_no=notice, response=response)
            raise ValueError("LLM response could not be parsed") from None

    row_factory = db.row_factory
    db.row_factory = sqlite3.Row
    result = {"notice_no": notice, "evaluation": {"status": "skipped"}}
    try:
        phase = None
        response = None
        try:
            if not skip_evaluation and llm_evaluation.needs_evaluation_fallback(db, notice):
                mode, sources, rows = llm_evaluation.load_case(db, notice)
                version = llm_evaluation.source_version(sources, rows)
                requested = request(llm_evaluation.payload_for(
                    notice, mode, sources, rows, model, max_output_tokens,
                    presumed_price=llm_evaluation.notice_price(db, notice)), reserve=reserve_evaluation_llm)
                if requested is None:
                    result["evaluation"] = {"status": "deferred", "reason": "evaluation_llm_limit"}
                else:
                    response, draft = requested
                    phase = "validation"
                    llm_evaluation.validate(draft, mode, sources, rows, llm_evaluation.notice_price(db, notice))
                    phase = "save"
                    llm_evaluation.apply(db, notice, version, mode, draft)
                    event("llm_saved", "evaluation_rules", notice_no=notice, response=response, rows=len(draft["rows"]))
                    result["evaluation"] = {"status": "review", "saved": len(draft["rows"]),
                                            "issues": draft["issues"], "usage": response.get("usage")}
        except (RuntimeError, ValueError, sqlite3.Error, OSError) as error:
            if phase:
                event("llm_" + phase + "_failed", "evaluation_rules", notice_no=notice, response=response,
                      error_type=type(error).__name__, reason=str(error))
            result["evaluation"] = {"status": "failed", "error": str(error)}
        try:
            result["documents"] = run_documents(
                db, notice, lambda payload: request(payload, reserve=reserve_document_llm),
                model, max_output_tokens)
        except (RuntimeError, ValueError, sqlite3.Error, OSError) as error:
            result["documents"] = {"status": "failed", "error": str(error)}
        return result
    finally:
        db.row_factory = row_factory


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", default=DEFAULT_DB_PATH)
    parser.add_argument("--notice", required=True)
    parser.add_argument("--execute", action="store_true", required=True, help="Enable paid API and DB writes")
    args = parser.parse_args()
    with closing(init_db(args.db)) as db:
        if not db.execute("SELECT 1 FROM bid_notice WHERE notice_no=?", (args.notice,)).fetchone():
            parser.error("Notice must already have been collected")
        result = process_notice_extraction(db, args.notice)
        print(json.dumps(result, ensure_ascii=False))
        if any(result[task]["status"] == "failed" for task in ("evaluation", "documents")):
            raise SystemExit(1)


if __name__ == "__main__":
    main()
