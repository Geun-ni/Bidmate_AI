"""Extract full notices using OpenAI Structured Outputs, then validate and stage."""

import argparse
import json
import os
import re
import sqlite3
import time
from collections import Counter
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

from ai.document_staging import digest, insert_item, open_database
from ai.env import load_env
from backend.document_rules import extract_notice as extract_rule_candidates


DEFAULT_MODEL = "gpt-6-luna"
DRAFT_MAX_CHARS = 300000
DRAFT_MAX_OUTPUT_TOKENS = 16000
PROMPT_PATH = Path(__file__).with_name("required_documents_prompt.txt")
STAGES = ["BASIC", "ELIGIBILITY", "QUALIFICATION", "SUPERVISOR"]
DEPARTMENTS = ["CONTRACT_DEPT", "SUPERVISOR_DEPT"]
REQUIREMENTS = ["REQUIRED", "CONDITIONAL", "OPTIONAL"]
ITEM_PROPERTIES = {
    "stage": {"type": "string", "enum": STAGES},
    "submit_to": {"type": "string", "enum": DEPARTMENTS},
    "name": {"type": "string"},
    "requirement_type": {"type": "string", "enum": REQUIREMENTS},
    "alternative_group": {"type": ["string", "null"]},
    "condition_note": {"type": ["string", "null"]},
    "validity_note": {"type": ["string", "null"]},
    "source_attachment_id": {"type": "integer"},
    "source_location": {"type": "string"},
    "source_quote": {"type": "string"},
}
OUTPUT_SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "required": ["covered_attachment_ids", "issues", "items"],
    "properties": {
        "covered_attachment_ids": {"type": "array", "items": {"type": "integer"}},
        "issues": {"type": "array", "items": {"type": "string"}},
        "items": {
            "type": "array",
            "items": {"type": "object", "additionalProperties": False,
                      "required": list(ITEM_PROPERTIES), "properties": ITEM_PROPERTIES},
        },
    },
}


def load_notice(connection, notice):
    cache = connection.execute(
        "SELECT * FROM notice_analysis_cache WHERE notice_no=?", (notice,)
    ).fetchone()
    sources = [dict(row) for row in connection.execute(
        "SELECT * FROM staging_source WHERE notice_no=? ORDER BY attachment_id", (notice,)
    )]
    if not cache or not sources:
        raise ValueError(f"Unknown notice: {notice}")
    if any(s["read_status"] != "SUCCESS" or not s["content"].strip() for s in sources):
        raise ValueError(f"Missing/empty source content: {notice}")
    if not {"NOTICE", "CRITERIA"}.issubset({s["doc_kind"] for s in sources}):
        raise ValueError(f"Both NOTICE and CRITERIA documents are needed: {notice}")
    return dict(cache), sources


def load_sources(db, notice):
    """Read attachments and extracted text from the collection database."""
    return [dict(row) for row in db.execute("""
        SELECT a.id AS attachment_id,a.filename,a.doc_kind,a.sha256,c.read_status,c.text AS content
        FROM bid_attachment a LEFT JOIN bid_document_content c ON c.attachment_id=a.id
        WHERE a.notice_no=? ORDER BY a.id
    """, (notice,))]


def request_payload(notice, sources, model, max_output_tokens, rule_candidates=None):
    prompt = PROMPT_PATH.read_text(encoding="utf-8")
    inputs = {
        "notice_no": notice,
        "sources": [{key: s[key] for key in
                     ("attachment_id", "filename", "doc_kind", "content")} for s in sources],
        "rule_candidates": rule_candidates or [],
    }
    return {
        "model": model, "store": False, "max_output_tokens": max_output_tokens,
        "instructions": prompt + "\n응답 구조는 지정된 JSON Schema를 따른다. "
        "covered_attachment_ids에 실제 검토한 모든 첨부 ID를 기록한다. "
        "해석이 불확실하거나 원문이 훼손된 부분은 issues에 기록한다. "
        "각 서류는 한 항목으로 분리하고 적용 조건을 보존한다.",
        "input": [{"role": "user", "content": json.dumps(inputs, ensure_ascii=False)}],
        "text": {"format": {"type": "json_schema", "name": "required_documents",
                            "strict": True, "schema": OUTPUT_SCHEMA}},
    }


def call_openai(payload, api_key, attempts=3, timeout=180, *, notice_no=None):
    from ai.llm_usage import event

    if payload.get("model") == "gpt-6-luna" and "reasoning" not in payload:
        payload = {**payload, "reasoning": {"effort": "low"}}

    task = payload.get("text", {}).get("format", {}).get("name", "openai")
    request = Request(
        "https://api.openai.com/v1/responses",
        data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
        headers={"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"},
        method="POST",
    )
    for attempt in range(attempts):
        meta = {"payload": payload, "attempt": attempt + 1}
        if notice_no is not None:
            meta["notice_no"] = notice_no
        event("llm_api_attempt", task, **meta)
        try:
            with urlopen(request, timeout=timeout) as response:
                result = json.load(response)
                event("llm_api_response", task, response=result, **meta)
                return result
        except HTTPError as error:
            # Avoid printing remote response bodies or credentials.
            event("llm_api_error", task, http_status=error.code, **meta)
            if error.code not in (429, 500, 502, 503, 504) or attempt == attempts - 1:
                raise RuntimeError(f"OpenAI HTTP {error.code}") from None
            time.sleep(2 ** attempt)
        except (URLError, TimeoutError, OSError):
            # Ambiguous network failures may have been billed; do not auto-repeat.
            event("llm_api_error", task, error_type="connection", **meta)
            raise RuntimeError("OpenAI connection failed; inspect before retrying") from None
        except (ValueError, UnicodeError):
            event("llm_api_error", task, error_type="invalid_json", **meta)
            raise RuntimeError("OpenAI response was not valid JSON") from None


def draft_api_key(payload):
    if len(json.dumps(payload, ensure_ascii=False)) > DRAFT_MAX_CHARS:
        raise ValueError("LLM input exceeds the configured size limit")
    key = os.environ.get("OPENAI_API_KEY", "").strip()
    if not key:
        raise ValueError("OPENAI_API_KEY is required for LLM drafts")
    return key


def request_draft(payload):
    """Make one API attempt for the supplied draft request."""
    return parse_response(call_openai(payload, draft_api_key(payload), attempts=1))


def review_draft(notice_no, sources, item_key, required_kinds, build_payload, validate_items):
    """Return the original response and validated draft for the backend to record."""
    readable = [s for s in sources if s["read_status"] == "SUCCESS" and (s["content"] or "").strip()]
    version = [(s["attachment_id"], s["doc_kind"], s["filename"], s["sha256"], digest(s["content"]))
               for s in readable]
    record = {"notice_no": notice_no, "status": "source_unavailable", item_key: [],
              "original_result": None, "issues": [], "validation_errors": [], "reason": None,
              "model": None, "response_id": None, "prompt_version": None,
              "document_version": digest(json.dumps(version)), "attachment_ids": [s["attachment_id"] for s in readable]}
    missing = required_kinds - {s["doc_kind"] for s in readable}
    if missing:
        return {**record, "reason": "Missing readable source: " + ", ".join(sorted(missing))}

    load_env()
    model = os.environ.get("OPENAI_MODEL", DEFAULT_MODEL)
    payload = build_payload(readable, model)
    record.update(model=model, prompt_version=digest(json.dumps([payload["instructions"], payload["text"]])))
    try:
        key = draft_api_key(payload)
    except ValueError as error:
        return {**record, "status": "preflight_failed", "reason": str(error)}
    try:
        response = call_openai(payload, key, attempts=1, notice_no=notice_no)
    except RuntimeError as error:
        return {**record, "status": "api_failed", "reason": str(error)}
    if not isinstance(response, dict):
        return {**record, "status": "invalid_response", "reason": "Invalid provider response"}
    record["response_id"] = response.get("id")
    try:
        result = parse_response(response)
    except (TypeError, ValueError, AttributeError) as error:
        return {**record, "status": "invalid_response", "reason": str(error)}

    record["original_result"] = result
    issues = result.get("issues") if isinstance(result, dict) else None
    if isinstance(issues, list) and all(isinstance(issue, str) for issue in issues):
        record["issues"] = issues
    try:
        items, errors = validate_items(result, readable)
    except (TypeError, ValueError) as error:
        return {**record, "status": "validation_failed", "validation_errors": [str(error)], "reason": str(error)}
    record[item_key] = items
    record["validation_errors"] = errors
    if errors and not items:
        return {**record, "status": "validation_failed", "reason": errors[0]}
    if not items:
        return {**record, "status": "empty", "reason": "Model returned no items"}
    return {**record, "status": "needs_review" if errors or record["issues"] else "ready"}


def parse_response(response):
    if response.get("status") != "completed":
        raise ValueError("Incomplete/failed response; result was not staged")
    texts = []
    for output in response.get("output", []):
        for part in output.get("content", []):
            if part.get("type") == "refusal":
                raise ValueError("Model refused extraction; result was not staged")
            if part.get("type") == "output_text":
                texts.append(part["text"])
    if not texts:
        raise ValueError("Response has no structured output")
    return json.loads("".join(texts))


def call_ollama(payload, api_key=""):
    base_url = os.environ.get("OLLAMA_BASE_URL", "http://localhost:11434").rstrip("/")
    request = Request(
        base_url + "/api/chat",
        data=json.dumps({
            "model": payload["model"], "stream": False, "think": False,
            "messages": [
                {"role": "system", "content": payload["instructions"]},
                *payload["input"],
            ],
            "format": payload["text"]["format"]["schema"],
            "options": {"temperature": 0, "num_ctx": 65536,
                        "num_predict": payload["max_output_tokens"]},
        }, ensure_ascii=False).encode("utf-8"),
        headers={"Content-Type": "application/json"}, method="POST",
    )
    try:
        with urlopen(request, timeout=1800) as response:
            native = json.load(response)
    except HTTPError as error:
        raise RuntimeError(f"Ollama HTTP {error.code}") from None
    except (URLError, TimeoutError):
        raise RuntimeError("Ollama connection failed") from None
    return {
        "provider": "ollama", "model": native.get("model"),
        "status": "completed" if native.get("done") and native.get("done_reason") == "stop" else "incomplete",
        "output": [{"content": [{"type": "output_text",
                                "text": native.get("message", {}).get("content", "")}]}],
        "usage": {"input_tokens": native.get("prompt_eval_count"),
                  "output_tokens": native.get("eval_count"),
                  "total_duration_ns": native.get("total_duration")},
        "native_response": native,
    }


def normalize_name(name):
    return re.sub(r"[\s·ㆍ]", "", name).casefold()


CONDITION_CUE = re.compile(r"경우|해당|때에는|필요시|신청시|제출시|참여시|참가시|에한하|에따라|이라면|면제|생략|불요|제출하지")
EXEMPTION_CUE = re.compile(r"면제|생략|제출불요|제출하지아니|제출하지않|제출할필요없")
ALTERNATIVE_CUE = re.compile(r"또는|택1|대신|갈음|대체")
LIMITED_CUE = re.compile(r"경우에만|에한하여|해당자만|필요시|신청시|[①-⑳]업체(?:참여|참가)시")
SUBMIT_REQUIREMENT = re.compile(r"제출(?:한|하는|했을|하지아니한|하지않은)경우에만")  # 제출 자체가 요건인 문장
MANDATORY_CUE = re.compile(r"반드시제출|필수제출|제출하여야|제출해야")
OPTIONAL_CUE = re.compile(r"선택제출|선택적으로제출|제출할수있")


def check_item(item, source_map):
    """Hard checks: an item that fails cannot be stored safely."""
    if not isinstance(item, dict) or set(item) != set(ITEM_PROPERTIES):
        raise ValueError("Invalid item fields")
    for field in ("name", "source_location", "source_quote"):
        if not isinstance(item[field], str) or not item[field].strip():
            raise ValueError(f"Missing {field}")
    if len(item["name"]) > 200 or "\n" in item["name"]:
        raise ValueError("Document name must be a concise single item")
    if item["stage"] not in STAGES or item["submit_to"] not in DEPARTMENTS:
        raise ValueError("Invalid stage or department")
    if item["requirement_type"] not in REQUIREMENTS:
        raise ValueError("Invalid requirement type")
    for field in ("alternative_group", "condition_note", "validity_note"):
        if item[field] is not None and (
            not isinstance(item[field], str) or not item[field].strip()
        ):
            raise ValueError(f"Invalid {field}")
    if (item["stage"] == "SUPERVISOR") != (item["submit_to"] == "SUPERVISOR_DEPT"):
        raise ValueError("Supervisor stage/department mismatch")
    attachment = item["source_attachment_id"]
    if type(attachment) is not int or attachment not in source_map:
        raise ValueError("Unknown source attachment")
    if item["source_quote"] not in source_map[attachment]["content"]:
        raise ValueError("Source quote does not occur in original")


def wording_problems(item):
    """Soft checks: wording that may not match requirement_type. They only warn."""
    problems = []
    quote = normalize_name(item["source_quote"])
    note = normalize_name(item["condition_note"] or "")
    if item["requirement_type"] == "CONDITIONAL" and not item["condition_note"]:
        problems.append("Conditional documents need a condition")
    if item["requirement_type"] == "CONDITIONAL" and not CONDITION_CUE.search(quote):
        problems.append("Conditional document quote must include the condition")
    if EXEMPTION_CUE.search(quote) and (item["requirement_type"] != "CONDITIONAL"
                                        or not EXEMPTION_CUE.search(note)):
        problems.append("Document exemption must be preserved in the condition")
    if item["requirement_type"] == "REQUIRED" and (
            LIMITED_CUE.search(SUBMIT_REQUIREMENT.sub("", quote)) or OPTIONAL_CUE.search(quote)):
        problems.append("Conditional or optional wording cannot be saved as unconditional")
    if item["requirement_type"] == "OPTIONAL" and MANDATORY_CUE.search(quote) and not OPTIONAL_CUE.search(quote):
        problems.append("Mandatory wording cannot be saved as optional")
    return problems


def check_output(result, sources, *, strict_items=False):
    """Return (items, rejected, warnings).

    A malformed response raises. An item that fails check_item is rejected on its own;
    wording problems add warnings. Strict drafts exclude affected items and invalid groups.
    """
    if not isinstance(result, dict) or set(result) != set(OUTPUT_SCHEMA["required"]):
        raise ValueError("Invalid extraction object")
    covered = result["covered_attachment_ids"]
    if not isinstance(covered, list) or any(type(i) is not int for i in covered):
        raise ValueError("Invalid covered attachment IDs")
    source_map = {s["attachment_id"]: s for s in sources}
    if len(covered) != len(set(covered)) or set(covered) != set(source_map):
        raise ValueError("Not all source documents were covered")
    if not isinstance(result["issues"], list) or any(
        not isinstance(issue, str) for issue in result["issues"]
    ):
        raise ValueError("Invalid issues")
    if not isinstance(result["items"], list):
        raise ValueError("items must be an array")
    items, rejected, warnings = [], [], []
    seen = set()
    groups = {}
    for position, item in enumerate(result["items"], 1):
        try:
            check_item(item, source_map)
        except ValueError as error:
            rejected.append(f"Item {position}: {error}" if strict_items else str(error))
            continue
        where = f" [name={item['name'][:60]!r} quote={item['source_quote'][:120]!r}]"
        key = (item["stage"], normalize_name(item["name"]), item["condition_note"],
               item["validity_note"], item["alternative_group"])
        if key in seen:
            rejected.append("Duplicate document item" + where)
            continue
        problems = wording_problems(item)
        warnings.extend(problem + where for problem in problems)
        if strict_items and problems:
            continue
        seen.add(key)
        if item["alternative_group"]:
            group_key = (item["stage"], item["submit_to"], item["alternative_group"])
            groups.setdefault(group_key, []).append((normalize_name(item["name"]), normalize_name(item["source_quote"])))
        items.append(item)
    invalid_groups = set()
    for group_key, group in groups.items():
        names = {name for name, _ in group}
        if len(names) < 2:
            warnings.append(f"An alternative group needs at least two distinct items [group={group_key[2]!r}]")
            invalid_groups.add(group_key)
        elif not any(ALTERNATIVE_CUE.search(quote) and all(name in quote for name in names) for _, quote in group):
            warnings.append(f"Alternative documents require a shared quote showing the alternatives [group={group_key[2]!r}]")
            invalid_groups.add(group_key)
    if strict_items and invalid_groups:
        items = [item for item in items if (item["stage"], item["submit_to"], item["alternative_group"])
                 not in invalid_groups]
    return items, rejected, warnings


def validate_output(result, sources):
    """Strict form of check_output: any rejected item or warning is an error."""
    _, rejected, warnings = check_output(result, sources)
    if rejected or warnings:
        raise ValueError((rejected + warnings)[0])


def draft_documents(db, notice_no, *, full_draft=False):
    """Extract the complete list for a backend-selected notice, or use the legacy fallback."""
    if full_draft:
        candidates = [dict(row) for row in db.execute("""SELECT stage, name, requirement_type, condition_note,
            source_attachment_id, source_quote FROM required_document_item
            WHERE notice_no=? AND updated_by='PARSER' ORDER BY stage, position""", (notice_no,))]

        def build_payload(sources, model):
            return request_payload(notice_no, sources, model, DRAFT_MAX_OUTPUT_TOKENS, candidates)

        def validate_items(result, sources):
            items, rejected, warnings = check_output(result, sources, strict_items=True)
            return items, rejected + warnings

        return review_draft(notice_no, load_sources(db, notice_no), "items", {"NOTICE", "CRITERIA"},
                            build_payload, validate_items)

    eligible = db.execute("""
        SELECT 1 FROM notice_analysis_cache c
        WHERE c.notice_no=? AND c.analysis_status='DONE'
          AND NOT EXISTS (SELECT 1 FROM required_document_item i WHERE i.notice_no=c.notice_no)
    """, (notice_no,)).fetchone()
    if eligible is None:
        return None
    sources = [s for s in load_sources(db, notice_no)
               if s["read_status"] == "SUCCESS" and (s["content"] or "").strip()]
    if not {"NOTICE", "CRITERIA"}.issubset({s["doc_kind"] for s in sources}):
        raise ValueError("Readable notice and criteria are required for LLM drafts")

    load_env()
    model = os.environ.get("OPENAI_MODEL", DEFAULT_MODEL)
    result = request_draft(request_payload(notice_no, sources, model, DRAFT_MAX_OUTPUT_TOKENS))
    validate_output(result, sources)
    if not result["items"]:
        raise ValueError("Model returned no items")
    return {"items": result["items"], "issues": result["issues"]}


def stage_output(connection, notice, version, sources, result, provenance):
    validate_output(result, sources)
    source_map = {s["attachment_id"]: s for s in sources}
    with connection:
        connection.execute("BEGIN IMMEDIATE")
        current, current_sources = load_notice(connection, notice)
        if current["document_version"] != version or current_sources != sources:
            raise ValueError("Source changed during extraction")
        if current["analysis_status"] == "DONE":
            raise ValueError("Human-reviewed notice is protected")
        connection.execute(
            "DELETE FROM staging_evidence WHERE item_id IN (SELECT id FROM required_document_item WHERE notice_no=?)",
            (notice,),
        )
        connection.execute("DELETE FROM required_document_item WHERE notice_no=?", (notice,))
        positions = Counter()
        for extracted in result["items"]:
            item = dict(extracted)
            positions[item["stage"]] += 1
            item.update(notice_no=notice, position=positions[item["stage"]],
                        verification_status="REVIEW",
                        context=json.dumps(provenance, ensure_ascii=False))
            extractor = provenance.get("provider", "openai") + "-documents-v1"
            insert_item(connection, item, source_map[item["source_attachment_id"]], extractor)
        # Model extraction and exact-quote checks still require semantic review.
        connection.execute(
            "UPDATE notice_analysis_cache SET analysis_status='PENDING' WHERE notice_no=?", (notice,)
        )


def extract(connection, notice, folder, model, max_chars, max_output_tokens,
            execute=False, caller=None, provider="openai"):
    if provider not in ("openai", "ollama"):
        raise ValueError("Unknown LLM provider")
    if caller is None:
        caller = call_ollama if provider == "ollama" else call_openai
    cache, sources = load_notice(connection, notice)
    if cache["analysis_status"] == "DONE":
        return {"notice_no": notice, "status": "already_reviewed"}
    # Candidate lists are hints only; the model still audits every source for omissions.
    candidates = extract_rule_candidates(connection, notice)["items"]
    payload = request_payload(notice, sources, model, max_output_tokens, candidates)
    input_chars = len(json.dumps(payload, ensure_ascii=False))
    if input_chars > max_chars:
        raise ValueError(f"Input exceeds --max-chars ({input_chars}); no text was truncated")
    cache_input = payload if provider == "openai" else {"provider": provider, "payload": payload}
    key = digest(json.dumps(cache_input, ensure_ascii=False, sort_keys=True))
    folder.mkdir(parents=True, exist_ok=True)
    raw_path = folder / f"{key}.response.json"
    if not execute:
        return {"notice_no": notice, "status": "dry_run", "input_chars": input_chars,
                "cached_response": raw_path.exists(), "model": model}
    if raw_path.exists():
        response = json.loads(raw_path.read_text(encoding="utf-8"))
    else:
        api_key = os.environ.get("OPENAI_API_KEY", "").strip()
        if provider == "openai" and not api_key:
            raise ValueError("Set OPENAI_API_KEY before --execute")
        response = caller(payload, api_key)
        temporary = raw_path.with_suffix(".tmp")
        temporary.write_text(json.dumps(response, ensure_ascii=False), encoding="utf-8")
        temporary.replace(raw_path)
    result = parse_response(response)
    validate_output(result, sources)
    record = {
        "notice_no": notice, "document_version": cache["document_version"],
        "reviewer": "", "review_complete": False, "items": result["items"],
        "issues": result["issues"], "provider": provider, "model": model, "response_id": response.get("id"),
        "usage": response.get("usage"), "request_hash": key,
    }
    # Save a usable reviewer handoff even when there are zero extracted items.
    review_path = folder / f"{key}.review.jsonl"
    review_path.write_text(json.dumps(record, ensure_ascii=False) + "\n", encoding="utf-8")
    stage_output(connection, notice, cache["document_version"], sources, result, {
        "provider": provider, "model": model, "response_id": response.get("id"), "request_hash": key,
        "issues": result["issues"], "review_file": str(review_path),
    })
    return {"notice_no": notice, "status": "needs_review", "items": len(result["items"]),
            "issues": result["issues"], "review_file": str(review_path), "usage": response.get("usage")}


def main():
    load_env()
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", type=Path, default=Path(".local/document-staging.sqlite3"))
    selection = parser.add_mutually_exclusive_group(required=True)
    selection.add_argument("--notice")
    selection.add_argument("--all", action="store_true")
    parser.add_argument("--provider", choices=("openai", "ollama"),
                        default=os.environ.get("LLM_PROVIDER", "openai"))
    parser.add_argument("--model")
    parser.add_argument("--output", type=Path, default=Path(".local/llm-documents"))
    parser.add_argument("--max-chars", type=int, default=300000)
    parser.add_argument("--max-output-tokens", type=int, default=16000)
    parser.add_argument("--execute", action="store_true")
    args = parser.parse_args()
    if args.model is None:
        args.model = (os.environ.get("OLLAMA_MODEL", "qwen3.5:4b") if args.provider == "ollama"
                      else os.environ.get("OPENAI_MODEL", DEFAULT_MODEL))
    if args.max_chars <= 0 or args.max_output_tokens <= 0:
        parser.error("Limits must be positive")
    connection = open_database(args.db)
    failures = 0
    try:
        notices = [args.notice] if args.notice else [
            row[0] for row in connection.execute("SELECT notice_no FROM staging_notice ORDER BY notice_no")
        ]
        for notice in notices:
            try:
                result = extract(connection, notice, args.output, args.model,
                                 args.max_chars, args.max_output_tokens, args.execute,
                                 provider=args.provider)
            except (ValueError, RuntimeError, sqlite3.Error, OSError) as error:
                failures += 1
                result = {"notice_no": notice, "status": "failed", "error": str(error)}
            print(json.dumps(result, ensure_ascii=False), flush=True)
    finally:
        connection.close()
    if failures:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
