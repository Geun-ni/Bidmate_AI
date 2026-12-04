"""Extract reviewable qualification-document candidates from explicit clauses."""

import argparse
import csv
import json
import re
import sqlite3
from pathlib import Path


LIST_START = re.compile(r"제출서류는\s*다음|다음의\s*적격심사서류|제출서류\s*목록|다음\s*각\s*호의\s*서류")
LIST_ITEM = re.compile(r"^\s*(?:\d+[.)]|-)\s*(.+)")
LIST_END = re.compile(r"^\s*(?:제\d+조|[③-⑳]|\[붙임\])")
EXPLICIT = re.compile(r"※\s*제출서류\s*[:：]\s*(.+)")
FORMS = re.compile(r"[‘'“](시설보유\s*및\s*적용기술\s*현황|장비보유\s*현황)[’'”]")
GENERIC = re.compile(r"기타\s*별도\s*제출|별도\s*제출\s*요청|낙찰자\s*선정에\s*필요|^\s*\d+[.)]\s*(?:시공경험|경영상태)\s*$")
TRANSMITTAL = re.compile(r"^\s*(?:첨\s*부|붙\s*임)")
DOC_NAME = re.compile(r"^[가-힣A-Za-z0-9·ㆍ/\s]{2,40}(?:서|증|원|표|등본|수첩|현황|명세|사본|서류|인감계)$")
NOT_DOC = re.compile(r"가감점|가점|기타|그\s*밖|별도|목록")
ENUMERATION = re.compile(r"(?:기본|심사|제출|적격심사)서류\d*\s*\((.+)\)")
QUOTED = re.compile(r"[「“]([^」”]{2,40})[」”]")
SUBMIT_REQUIREMENT = re.compile(r"제출\s*(?:한|하는|했을|하지\s*아니한|하지\s*않은)\s*경우에만")  # 제출 자체가 요건인 문장
REGISTRATION = re.compile(r"업종등록\s*기준\s*충족\s*여부를\s*확인할\s*수\s*있는\s*서류")


def is_form_text(name):
    """Form labels ("공고번호 :") and score-table rows are not documents."""
    return name.endswith((":", "：")) or "|" in name


def split_documents(text):
    """Individual document names of a comma-separated enumeration."""
    for part in re.split(r"\s*[,，、]\s*", text):
        part = re.sub(r"\s*등\s*$", "", part.strip(" .*"))
        if DOC_NAME.match(part) and not NOT_DOC.search(part):
            yield part


def name_from_list(value):
    if REGISTRATION.search(value):
        return REGISTRATION.search(value).group(0)
    value = re.sub(r"^제\d+조의\s*규정에\s*의한\s*", "", value)
    value = re.sub(r"\s+\d+\s*(?:부|식)\b.*$", "", value)
    value = re.sub(r"\s*\([^)]*(?:서식|제출)[^)]*\).*", "", value)
    return value.strip(" .")


def extract_source(source):
    lines = source["content"].splitlines()
    remaining = 0
    list_context = ""
    for number, raw in enumerate(lines, 1):
        line = raw.strip()
        if remaining and (not line or LIST_END.match(line)):
            remaining = 0
        if remaining:
            match = LIST_ITEM.match(line)
            if match and not GENERIC.search(line):
                name = name_from_list(match.group(1))
                if name and len(name) <= 180 and not is_form_text(name):
                    yield name, number, raw, list_context
            remaining -= 1
        if LIST_START.search(line) and not TRANSMITTAL.match(line):
            remaining = 25
            list_context = line
        enumeration = ENUMERATION.search(line)
        if enumeration:
            for name in split_documents(enumeration.group(1)):
                yield name, number, name, line
        if re.search(r"제출|발급|발행", line):
            for quoted in QUOTED.finditer(line):
                for name in split_documents(quoted.group(1)):
                    yield name, number, name, line
        explicit = EXPLICIT.search(line)
        if explicit and not GENERIC.search(explicit.group(1)):
            value = explicit.group(1)
            if re.search(r"신기술지정증서\s*,\s*특허증", value):
                for name in ("신기술지정증서", "특허증", "실용신안증", "등록원부"):
                    if name in value:
                        yield name, number, raw, "가점 평가항목 적용 시; 예시·조건 확인 필요"
            elif len(value) <= 180 and not is_form_text(value):
                parts = list(split_documents(value))
                if len(parts) > 1:
                    for name in parts:
                        yield name, number, name, line
                else:
                    yield value.strip(" ."), number, raw, "제출서류 명시; 복합 서류 분리 검토 필요"
        if "시설, 장비 등은" in line and "명시하여야" in line:
            for match in FORMS.finditer(line):
                yield match.group(1), number, raw, "시설·장비 평가대상인 경우"


def extract_notice(connection, notice):
    sources = connection.execute(
        "SELECT attachment_id,filename,content FROM staging_source "
        "WHERE notice_no=? AND doc_kind='CRITERIA' AND read_status='SUCCESS' ORDER BY attachment_id",
        (notice,),
    )
    return {"notice_no": notice, "rule_version": "explicit-criteria-v2",
            "verification_status": "REVIEW", "items": extract_items(sources)}


def extract_items(sources):
    items = []
    seen = set()
    for source in sources:
        for name, line_number, quote, context in extract_source(source):
            key = re.sub(r"\s+", "", name)
            if key in seen:
                continue
            seen.add(key)
            condition = (quote if re.search(r"필요시|필요 시|가점|경우|예시|또는", SUBMIT_REQUIREMENT.sub("", quote))
                         else context if re.search(r"이미 제출|예시|가점", context) else None)
            items.append({"name": name, "stage": "QUALIFICATION", "submit_to": "CONTRACT_DEPT",
                          "requirement_type": "CONDITIONAL" if condition else "REQUIRED",
                          "alternative_group": None, "condition_note": condition, "validity_note": None,
                          "source_attachment_id": source["attachment_id"],
                          "source_location": f"{source['filename']}:{line_number}", "source_quote": quote,
                          "verification_status": "REVIEW"})
    for position, item in enumerate(items, 1):
        item["position"] = position
    return items


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", type=Path, default=Path(".local/document-staging.sqlite3"))
    parser.add_argument("--split-file", type=Path, default=Path("ai/splits/notices_20261121.csv"))
    parser.add_argument("--split", choices=("development", "validation", "test"), default="development")
    parser.add_argument("--output", type=Path, default=Path(".local/rule-documents.jsonl"))
    args = parser.parse_args()
    with args.split_file.open(encoding="utf-8-sig", newline="") as stream:
        notices = [row["notice_no"] for row in csv.DictReader(stream) if row["split"] == args.split]
    connection = sqlite3.connect(args.db)
    connection.row_factory = sqlite3.Row
    try:
        records = [extract_notice(connection, notice) for notice in notices]
    finally:
        connection.close()
    args.output.parent.mkdir(parents=True, exist_ok=True)
    with args.output.open("w", encoding="utf-8") as stream:
        for record in records:
            stream.write(json.dumps(record, ensure_ascii=False) + "\n")
    print(json.dumps({"notices": len(records), "items": sum(len(r["items"]) for r in records),
                      "zero_items": sum(not r["items"] for r in records)}, ensure_ascii=False))


if __name__ == "__main__":
    main()
