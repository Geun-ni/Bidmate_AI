"""Generate and validate LLM evaluation-rule drafts; apply only on explicit request."""

import argparse
import hashlib
import json
import math
import os
import re
import sqlite3
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path

from ai import llm_documents
from ai.env import load_env
from ai.llm_documents import call_openai, parse_response
from backend import evaluation_source
from backend.db.init_db import DEFAULT_DB_PATH


PROMPT = Path(__file__).with_name("evaluation_prompt.txt")
CATEGORIES = ["PRICE", "PERFORMANCE", "MANAGEMENT", "OFFICE", "BONUS", "PENALTY", "PASS_SCORE"]
TYPES = ["GROUP", "FORMULA", "TABLE", "FIXED", "THRESHOLD"]
ROW_FIELDS = {
    "row_id": {"type": ["integer", "null"]},
    "parent_position": {"type": ["integer", "null"]},
    "category": {"type": "string", "enum": CATEGORIES},
    "item_name": {"type": "string"},
    "rule_type": {"type": "string", "enum": TYPES},
    "max_score": {"type": ["number", "null"]},
    "formula": {"type": ["string", "null"]},
    "parameters": {"type": ["string", "null"]},
    "input_key": {"type": ["string", "null"]},
    "rounding_digits": {"type": ["integer", "null"]},
    "rounding_mode": {"type": ["string", "null"], "enum": ["ROUND", "FLOOR", "CEIL", None]},
    "attachment_id": {"type": "integer"},
    "source_location": {"type": "string"},
    "source_quote": {"type": "string"},
    "verification_status": {"type": "string", "enum": ["UNVERIFIED", "REVIEW"]},
}
SCHEMA = {"type": "object", "additionalProperties": False, "required": ["issues", "rows"],
          "properties": {"issues": {"type": "array", "items": {"type": "string"}},
                         "rows": {"type": "array", "items": {"type": "object",
                                  "additionalProperties": False, "required": list(ROW_FIELDS),
                                  "properties": ROW_FIELDS}}}}
PRICE_BOUND = re.compile(r"([0-9]+(?:,[0-9]{3})*(?:\.[0-9]+)?)\s*(억|만)?\s*원\s*(이상|초과|이하|미만)")
PRICE_BAND = re.compile(
    rf"추정\s*가격\s*(?:이|은|:)?\s*{PRICE_BOUND.pattern}"
    rf"(?:\s*(?:(?:[,/·]|및|이고|이면서|하고)\s*)?{PRICE_BOUND.pattern})?"
)


def source_version(sources, rows=()):
    payload = [(s["attachment_id"], s["sha256"], s["read_status"], s["rule_extracted"],
                hashlib.sha256((s["content"] or "").encode()).hexdigest()) for s in sources]
    state = [payload, [{key: row[key] for key in ("id", "position", "verification_status",
             "updated_by", "formula", "source_quote", "updated_at")} for row in rows]]
    return hashlib.sha256(json.dumps(state, ensure_ascii=False).encode()).hexdigest()


def needs_evaluation_fallback(db, notice):
    failed = db.execute("""SELECT 1 FROM bid_attachment a
        JOIN bid_document_content c ON c.attachment_id=a.id
        WHERE a.notice_no=? AND a.doc_kind='CRITERIA' AND c.rule_extracted=0 LIMIT 1""",
        (notice,)).fetchone()
    if not failed:
        return False
    rows = db.execute("SELECT updated_by,verification_status FROM evaluation_rule WHERE notice_no=?",
                      (notice,)).fetchall()
    return not rows or any(tuple(row) == ("PARSER", "REVIEW") for row in rows)


def load_sources(db, notice):
    source = evaluation_source.get(db, notice)
    return [dict(r) for r in db.execute("""SELECT a.id attachment_id, a.filename, a.doc_kind,
        a.sha256, c.read_status, c.text content, c.rule_extracted FROM bid_attachment a
        LEFT JOIN bid_document_content c ON c.attachment_id=a.id
        WHERE a.notice_no=? ORDER BY a.id""", (notice,))
        if evaluation_source.accepts_attachment(source, r["attachment_id"], r["doc_kind"], r["sha256"])]


def load_case(db, notice, *, require_failure_marker=True):
    sources = load_sources(db, notice)
    if not sources:
        raise ValueError("No attachments for notice")
    criteria = [s for s in sources if s["doc_kind"] == "CRITERIA"]
    if not criteria or (require_failure_marker and not any(s["rule_extracted"] == 0 for s in criteria)):
        raise ValueError("Notice is not marked for evaluation LLM fallback")
    rows = [dict(r) for r in db.execute("SELECT * FROM evaluation_rule WHERE notice_no=? ORDER BY position", (notice,))]
    review_rows = [r for r in rows if r["updated_by"] == "PARSER" and r["verification_status"] == "REVIEW"]
    if not review_rows and any(r["updated_by"] != "PARSER" for r in rows):
        raise ValueError("Existing LLM or user edits require manual review")
    mode = "REVIEW" if review_rows else "FULL"
    if mode == "FULL" and rows:
        raise ValueError("Existing rows have no REVIEW item; inspect parser result")
    usable = [s for s in sources if s["read_status"] == "SUCCESS" and s["content"]]
    if not usable:
        raise ValueError("No readable source; reparse or OCR before LLM")
    if mode == "FULL" and not any(s["doc_kind"] == "CRITERIA" for s in usable):
        raise ValueError("No readable criteria document")
    return mode, sources, rows


def notice_price(db, notice):
    row = db.execute("SELECT presumed_price FROM bid_notice WHERE notice_no=?", (notice,)).fetchone()
    return row[0] if row else None


def payload_for(notice, mode, sources, rows, model, max_output_tokens, *, presumed_price=None):
    if mode == "FULL":
        selected = [dict(attachment_id=s["attachment_id"], filename=s["filename"],
                         doc_kind=s["doc_kind"], content=s["content"]) for s in sources
                    if s["read_status"] == "SUCCESS" and s["content"]]
    else:
        selected = []
        for source in sources:
            if source["read_status"] != "SUCCESS" or not source["content"]:
                continue
            content = source["content"]
            spans = []
            for row in rows:
                if (row["updated_by"] != "PARSER" or row["verification_status"] != "REVIEW"
                        or row["attachment_id"] != source["attachment_id"]):
                    continue
                quote = row["source_quote"] or ""
                at = content.find(quote) if quote else -1
                if at >= 0:
                    spans.append(content[max(0, at - 2500):min(len(content), at + len(quote) + 2500)])
            if spans:
                selected.append(dict(attachment_id=source["attachment_id"], filename=source["filename"],
                                     doc_kind=source["doc_kind"], content="\n[...]\n".join(spans)))
        if not selected:
            raise ValueError("REVIEW source quote not found; inspect original before LLM")
    inputs = {"notice_no": notice, "mode": mode, "sources": selected, "presumed_price_krw": presumed_price,
              "existing_rows": [{key: r[key] for key in ("id", "position", "parent_id", "category",
                  "item_name", "rule_type", "max_score", "formula", "source_location",
                  "source_quote", "verification_status")} for r in rows],
              "review_rows": [r["id"] for r in rows if mode == "REVIEW"
                              and r["updated_by"] == "PARSER" and r["verification_status"] == "REVIEW"]}
    return {"model": model, "store": False, "max_output_tokens": max_output_tokens,
            "instructions": PROMPT.read_text(encoding="utf-8"),
            "input": [{"role": "user", "content": json.dumps(inputs, ensure_ascii=False)}],
            "text": {"format": {"type": "json_schema", "name": "evaluation_rules",
                                "strict": True, "schema": SCHEMA}}}


def validate_price_band(band, source, price):
    if not isinstance(band, dict):
        raise ValueError("Invalid price band")
    quote = band.get("source_quote")
    if not isinstance(quote, str) or not quote.strip() or quote not in source:
        raise ValueError("Price band requires a quote from the source")
    bounds = [band.get("min_krw"), band.get("max_krw")]
    if all(bound is None for bound in bounds):
        raise ValueError("Price band requires a bound")
    for bound, key in zip(bounds, ("min_inclusive", "max_inclusive")):
        if bound is not None and (type(bound) is not int or bound < 0 or type(band.get(key)) is not bool):
            raise ValueError("Price band requires won amounts and explicit boundary inclusivity")
    lo, hi = bounds
    for clause in PRICE_BAND.finditer(quote):
        for value, unit, relation in PRICE_BOUND.findall(clause.group()):
            amount = Decimal(value.replace(",", "")) * {"억": 100000000, "만": 10000, "": 1}[unit]
            key = "min" if relation in ("이상", "초과") else "max"
            if band.get(f"{key}_krw") != amount or band.get(f"{key}_inclusive") != (relation in ("이상", "이하")):
                raise ValueError("Price band does not match the quoted amount or boundary")
    if lo is not None and hi is not None and (
            lo > hi or (lo == hi and not (band["min_inclusive"] and band["max_inclusive"]))):
        raise ValueError("Price band has an empty range")
    if price is not None and (
            (lo is not None and (price < lo or (price == lo and not band["min_inclusive"]))) or
            (hi is not None and (price > hi or (price == hi and not band["max_inclusive"])))):
        raise ValueError("Evaluation rule is outside the notice's estimated price range")


def validate_totals(rows):
    for position, row in enumerate(rows, 1):
        children = [child for child in rows if child["parent_position"] == position
                    and child["category"] not in ("BONUS", "PENALTY", "PASS_SCORE")]
        cap = row["max_score"]
        if row["rule_type"] == "GROUP" and cap is not None and any(
                child["max_score"] is not None and child["max_score"] > cap for child in children):
            raise ValueError("An evaluation item exceeds its parent score cap")
    roots = [row for row in rows if row["parent_position"] is None
             and row["category"] not in ("BONUS", "PENALTY", "PASS_SCORE")]
    totals = {float(value) for row in roots for value in re.findall(
        r"(?m)^\s*(?:총\s*배점|총\s*합계)\s*[:|]?\s*(\d+(?:\.\d+)?)\s*점", row["source_quote"])}
    if len(totals) == 1 and len(roots) > 1 and all(row["max_score"] is not None for row in roots):
        if not math.isclose(sum(row["max_score"] for row in roots), totals.pop(), abs_tol=1e-6):
            raise ValueError("Extracted scores do not match the stated total")


def validate(result, mode, sources, existing, presumed_price=None, *, allow_empty=False):
    if not isinstance(result, dict) or set(result) != {"issues", "rows"}:
        raise ValueError("Invalid LLM result")
    if not isinstance(result["issues"], list) or any(not isinstance(x, str) for x in result["issues"]):
        raise ValueError("Invalid issues")
    if not isinstance(result["rows"], list):
        raise ValueError("Invalid rows")
    source_map = {s["attachment_id"]: s for s in sources}
    review_rows = {r["id"]: r for r in existing
                  if r["updated_by"] == "PARSER" and r["verification_status"] == "REVIEW"}
    seen = set()
    for position, row in enumerate(result["rows"], 1):
        if not isinstance(row, dict) or set(row) != set(ROW_FIELDS):
            raise ValueError("Invalid row fields")
        if row["category"] not in CATEGORIES or row["rule_type"] not in TYPES:
            raise ValueError("Unknown evaluation type")
        if any(not isinstance(row[field], str) or not row[field].strip()
               for field in ("item_name", "source_quote", "source_location")):
            raise ValueError("Name and source evidence required")
        if type(row["attachment_id"]) is not int:
            raise ValueError("Invalid source attachment")
        source = source_map.get(row["attachment_id"])
        if not source or source["read_status"] != "SUCCESS" or row["source_quote"] not in source["content"]:
            raise ValueError("Source quote is not in the original document")
        if row["verification_status"] not in ("UNVERIFIED", "REVIEW"):
            raise ValueError("LLM cannot verify its own result")
        if row["rule_type"] == "FORMULA" and (not isinstance(row["formula"], str) or not row["formula"].strip()):
            raise ValueError("FORMULA row needs a formula")
        params = {}
        if row["parameters"] is not None:
            params = json.loads(row["parameters"]) if isinstance(row["parameters"], str) else None
            if not isinstance(params, dict):
                raise ValueError("parameters must be a JSON object string")
            if "price_band" in params:
                validate_price_band(params["price_band"], source["content"], presumed_price)
        if PRICE_BAND.search(row["source_quote"]) and "price_band" not in params:
            raise ValueError("An explicitly quoted price band must be supplied")
        if row["category"] == "PASS_SCORE":
            score = params.get("pass_score")
            if row["rule_type"] != "THRESHOLD" or type(score) not in (int, float) or not math.isfinite(score) or score < 0:
                raise ValueError("Pass score requires a numeric threshold")
        if row["max_score"] is not None and (type(row["max_score"]) not in (int, float)
                or not math.isfinite(row["max_score"]) or (row["max_score"] < 0 and row["category"] != "PENALTY")):
            raise ValueError("Invalid max_score")
        digits, rounding = row["rounding_digits"], row["rounding_mode"]
        if (rounding not in (None, "ROUND", "FLOOR", "CEIL") or (digits is None) != (rounding is None)
                or (digits is not None and (type(digits) is not int or digits < 0))):
            raise ValueError("Rounding mode and precision must be specified together")
        rounding_cues = {"ROUND": r"반올림|사사오입", "FLOOR": r"절사|버림|절삭",
                         "CEIL": r"(?<!반)올림|절상"}
        if rounding and not re.search(rounding_cues[rounding], row["source_quote"]):
            raise ValueError("Rounding rule must be supported by the quoted text")
        if rounding == "ROUND":
            precision = re.findall(r"소[수숫]점\s*(?:이하\s*)?(첫|둘|셋|넷|다섯|여섯)\s*째\s*자리\s*에서\s*반올림",
                                   row["source_quote"])
            orders = ("첫", "둘", "셋", "넷", "다섯", "여섯")
            if len(set(precision)) == 1 and digits != orders.index(precision[0]):
                raise ValueError("Rounding precision does not match the quoted digit")
        if mode == "REVIEW":
            if (type(row["row_id"]) is not int or row["row_id"] not in review_rows
                    or row["row_id"] in seen or row["parent_position"] is not None):
                raise ValueError("REVIEW may update each existing REVIEW row once")
            if row["category"] != review_rows[row["row_id"]]["category"]:
                raise ValueError("REVIEW cannot change the target row category")
            seen.add(row["row_id"])
        elif row["row_id"] is not None or (row["parent_position"] is not None and
                (type(row["parent_position"]) is not int or not 1 <= row["parent_position"] < position)):
            raise ValueError("Invalid FULL row hierarchy")
        elif row["parent_position"] is not None and result["rows"][row["parent_position"] - 1]["rule_type"] != "GROUP":
            raise ValueError("FULL parent row must be a GROUP")
    if mode == "REVIEW" and seen != set(review_rows):
        raise ValueError("LLM did not cover every REVIEW row")
    if mode == "FULL":
        if allow_empty and not result["rows"]:
            return
        if not result["rows"] or result["issues"]:
            raise ValueError("Full extraction incomplete; draft cannot be saved")
        validate_totals(result["rows"])


def draft_evaluation(db, notice_no, *, full_draft=False):
    """Extract a complete evaluation for a backend-selected notice, or use the legacy fallback."""
    if full_draft:
        candidates = [dict(row) for row in db.execute("""SELECT * FROM evaluation_rule
            WHERE notice_no=? AND updated_by='PARSER' ORDER BY position""", (notice_no,))]
        price = notice_price(db, notice_no)

        def build_payload(sources, model):
            return payload_for(notice_no, "FULL", sources, candidates, model,
                               llm_documents.DRAFT_MAX_OUTPUT_TOKENS, presumed_price=price)

        def validate_items(result, sources):
            validate(result, "FULL", sources, [], price, allow_empty=True)
            return result["rows"], []

        result = llm_documents.review_draft(notice_no, load_sources(db, notice_no), "rows", {"CRITERIA"},
                                            build_payload, validate_items)
        return {**result, "presumed_price_krw": price}

    eligible = db.execute("""
        SELECT 1 FROM bid_attachment a WHERE a.notice_no=? AND a.doc_kind='CRITERIA'
          AND NOT EXISTS (SELECT 1 FROM evaluation_rule e WHERE e.notice_no=a.notice_no)
        LIMIT 1
    """, (notice_no,)).fetchone()
    if eligible is None:
        return None
    mode, sources, existing = load_case(db, notice_no, require_failure_marker=False)
    if existing:
        return None
    presumed_price = notice_price(db, notice_no)

    load_env()
    model = os.environ.get("OPENAI_MODEL", llm_documents.DEFAULT_MODEL)
    payload = payload_for(notice_no, mode, sources, existing, model, llm_documents.DRAFT_MAX_OUTPUT_TOKENS,
                          presumed_price=presumed_price)
    result = llm_documents.request_draft(payload)
    validate(result, mode, sources, existing, presumed_price)
    return result


def apply(db, notice, version, mode, result):
    db.execute("BEGIN IMMEDIATE")
    try:
        current_mode, sources, existing = load_case(db, notice)
        if current_mode != mode or source_version(sources, existing) != version:
            raise ValueError("Source or parser results changed during LLM call")
        validate(result, mode, sources, existing, notice_price(db, notice))
        now = datetime.now(timezone.utc).isoformat()
        if mode == "FULL":
            ids = []
            for position, row in enumerate(result["rows"], 1):
                parent = ids[row["parent_position"] - 1] if row["parent_position"] else None
                source = next(s for s in sources if s["attachment_id"] == row["attachment_id"])
                cur = db.execute("""INSERT INTO evaluation_rule
                    (notice_no,parent_id,position,category,item_name,rule_type,max_score,formula,
                     formula_source,parameters,input_key,rounding_digits,rounding_mode,attachment_id,
                     source_sha256,source_location,source_quote,verification_status,updated_by,extracted_at,updated_at)
                    VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,'REVIEW','LLM',?,?)""",
                    (notice,parent,position,row["category"],row["item_name"],row["rule_type"],
                     row["max_score"],row["formula"],"TEXT" if row["formula"] else None,
                     row["parameters"],
                     row["input_key"],row["rounding_digits"],row["rounding_mode"],row["attachment_id"],
                     source["sha256"],row["source_location"],row["source_quote"],now,now))
                ids.append(cur.lastrowid)
        else:
            for row in result["rows"]:
                source = next(s for s in sources if s["attachment_id"] == row["attachment_id"])
                db.execute("""UPDATE evaluation_rule SET category=?,item_name=?,rule_type=?,max_score=?,
                    formula=?,formula_source=?,parameters=?,input_key=?,rounding_digits=?,rounding_mode=?,
                    attachment_id=?,source_sha256=?,source_location=?,source_quote=?,
                    verification_status='REVIEW',updated_by='LLM',updated_at=? WHERE id=? AND notice_no=?""",
                    (row["category"],row["item_name"],row["rule_type"],row["max_score"],row["formula"],
                     "TEXT" if row["formula"] else None,
                     row["parameters"],
                     row["input_key"],row["rounding_digits"],row["rounding_mode"],row["attachment_id"],
                     source["sha256"],row["source_location"],row["source_quote"],now,row["row_id"],notice))
        db.commit()
    except Exception:
        db.rollback()
        raise


def main():
    load_env()
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", type=Path, default=DEFAULT_DB_PATH)
    parser.add_argument("--notice", required=True)
    parser.add_argument("--model", default=os.environ.get("OPENAI_MODEL", "gpt-6-luna"))
    parser.add_argument("--output", type=Path, default=Path(".local/llm-evaluation"))
    parser.add_argument("--max-chars", type=int, default=300000)
    parser.add_argument("--max-output-tokens", type=int, default=16000)
    parser.add_argument("--execute", action="store_true", help="Call paid API")
    parser.add_argument("--apply-draft", type=Path, help="Save an already generated JSON draft without another API call")
    args = parser.parse_args()
    if args.apply_draft and args.execute:
        parser.error("Use --execute or --apply-draft, not both")
    db = sqlite3.connect(f"file:{args.db}?mode={'rw' if args.apply_draft else 'ro'}", uri=True)
    db.row_factory = sqlite3.Row
    try:
        mode, sources, rows = load_case(db, args.notice)
        version = source_version(sources, rows)
        if args.apply_draft:
            draft = json.loads(args.apply_draft.read_text(encoding="utf-8"))
            if (draft.get("notice_no"), draft.get("mode"), draft.get("version")) != (args.notice, mode, version):
                raise ValueError("Draft does not match current notice, mode, and source version")
            apply(db, args.notice, version, mode, draft["result"])
            print(json.dumps({"notice_no": args.notice, "mode": mode, "rows": len(draft["result"]["rows"]),
                              "applied": True}, ensure_ascii=False))
            return
        presumed_price = notice_price(db, args.notice)
        payload = payload_for(args.notice, mode, sources, rows, args.model, args.max_output_tokens,
                              presumed_price=presumed_price)
        chars = len(json.dumps(payload, ensure_ascii=False))
        if chars > args.max_chars:
            raise ValueError(f"Input exceeds --max-chars ({chars}); no text was truncated")
        if not args.execute:
            print(json.dumps({"notice_no": args.notice, "mode": mode, "input_chars": chars,
                              "review_rows": sum(r["verification_status"] == "REVIEW" for r in rows)},
                             ensure_ascii=False))
            return
        key = os.environ.get("OPENAI_API_KEY", "").strip()
        if not key:
            raise ValueError("Set OPENAI_API_KEY before --execute")
        response = call_openai(payload, key)
        result = parse_response(response)
        validate(result, mode, sources, rows, presumed_price)
        args.output.mkdir(parents=True, exist_ok=True)
        path = args.output / f"{args.notice}-{version[:12]}.json"
        path.write_text(json.dumps({"notice_no": args.notice, "mode": mode, "version": version,
                                    "result": result, "usage": response.get("usage")},
                                   ensure_ascii=False, indent=2), encoding="utf-8")
        print(json.dumps({"notice_no": args.notice, "mode": mode, "rows": len(result["rows"]),
                          "issues": result["issues"], "applied": False, "review_file": str(path),
                          "usage": response.get("usage")}, ensure_ascii=False))
    finally:
        db.close()


if __name__ == "__main__":
    main()
