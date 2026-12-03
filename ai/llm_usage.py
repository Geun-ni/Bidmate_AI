"""Metadata-only usage events for collection and Q&A service logs."""

import json
import sys
from datetime import datetime, timezone


def event(action, task, *, payload=None, response=None, **metadata):
    record = {"event": action, "task": task, "at": datetime.now(timezone.utc).isoformat(), **metadata}
    if payload:
        record["model"] = payload.get("model")
    if isinstance(response, dict):
        if action == "llm_api_response" and isinstance(response.get("status"), str):
            record["provider_status"] = response["status"]
        usage = response.get("usage")
        if action == "llm_api_response" and isinstance(usage, dict):
            for key in ("input_tokens", "output_tokens", "total_tokens"):
                if type(usage.get(key)) is int:
                    record[key] = usage[key]
        if isinstance(response.get("id"), str):
            record["response_id"] = response["id"]
    # Both the collector and the service runner capture stderr.
    print(json.dumps(record, ensure_ascii=False), file=sys.stderr, flush=True)
    try:  # 같은 기록을 DB(llm_usage_event)에도 남긴다 — 사용량 조회 화면용. 실패해도 서비스는 계속
        from backend.llm_usage_store import record_event
        record_event(record)
    except Exception:
        pass
