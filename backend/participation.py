"""공고문 '입찰참가자격' 조항 원문 (이슈 #51 1단계) — 규칙으로 조항을 잘라 항목(가·나·다…)별로 돌려준다.

SRM 투찰제한 코드로는 알 수 없는 실적·소기업·본점 소재지·공동도급 같은 조건이 여기 있다.
요약·판정은 하지 않는다 (원문 그대로). 공고 상세 응답의 participation 으로 나간다.

    조항 시작: '3. 입찰참가자격 등 : …' / '3. 입찰 참가요건 : …' / '4. 입찰 참여자격'
    조항 끝:   다음 큰 번호 줄 ('4. 현장설명 …')
    항목:      '가. …' '나) …' 로 시작하는 줄 (없으면 ①② · 1) 2) · ※). 그 아래 ○·- 줄은 앞 항목에 붙인다
    PQ(사업수행능력) 공고처럼 참가자격 조항이 따로 없으면 '조항 못 찾음'
"""
import re

HEADING = re.compile(r"^\s*(\d{1,2})\s*\.\s*(?:입찰\s*)?(?:참가|참여)\s*(?:자격|요건)")
TOP = re.compile(r"^\s*(\d{1,2})\s*\.\s+\S")
ITEM = re.compile(r"^\s*([가-하])\s*[.)]\s*(.*)")
# 가·나·다 가 없는 조항은 ①② / 1) 2) / ※ 로 나눈다 (E012607136: '①, ② 항목 중 1개를 충족하는 업체')
SUB_ITEM = re.compile(r"^\s*([①-⑳]|\d{1,2}\)|※)\s*(.*)")
MAX_LINES = 120  # 조항이 비정상적으로 길면 (끝 번호를 못 찾음) 여기서 자른다


def extract(text):
    """공고문 본문 → {"section", "heading", "intro", "items": [{"label", "text", "line"}], "start_line", "end_line"}
    조항을 못 찾으면 None. line 은 본문 줄 번호(1부터)"""
    lines = (text or "").splitlines()
    start = next((i for i, line in enumerate(lines) if HEADING.match(line)), None)
    if start is None:
        return None
    number = int(HEADING.match(lines[start]).group(1))
    end = len(lines)
    for i in range(start + 1, min(len(lines), start + 1 + MAX_LINES)):
        m = TOP.match(lines[i])
        if m and int(m.group(1)) == number + 1:
            end = i
            break
    else:
        end = min(len(lines), start + 1 + MAX_LINES)
    heading = lines[start].strip()
    intro = re.split(r"[:：]", heading, maxsplit=1)[1].strip() if re.search(r"[:：]", heading) else ""
    body = range(start + 1, end)
    marker = ITEM if any(ITEM.match(lines[i]) for i in body) else SUB_ITEM
    items = []
    for i in body:
        line = lines[i].strip()
        if not line:
            continue
        m = marker.match(line)
        if m:
            items.append({"label": m.group(1), "text": m.group(2).strip(), "line": i + 1})
        elif items:
            items[-1]["text"] += "\n" + line
        else:
            intro = f"{intro}\n{line}".strip()
    return {"section": number, "heading": heading, "intro": intro or None, "items": items,
            "start_line": start + 1, "end_line": end}


def for_notice(db, notice_no):
    """공고 상세용: 읽은 공고문에서 조항을 찾는다 → {"status", "source", ...}
    status: 추출됨 | 조항 못 찾음 | 공고문 없음"""
    docs = db.execute("""SELECT a.id, a.filename, c.text FROM bid_attachment a
        JOIN bid_document_content c ON c.attachment_id = a.id
        WHERE a.notice_no=? AND a.doc_kind='NOTICE' AND a.download_status='SUCCESS' AND c.read_status='SUCCESS'
        ORDER BY a.id""", (notice_no,)).fetchall()
    if not docs:
        return {"status": "공고문 없음", "items": []}
    for attachment_id, filename, text in docs:
        found = extract(text)
        if found:
            for item in found["items"]:
                label = "" if item["label"] == "※" else f" {item['label']}" + ("호" if ITEM.match(item["label"] + ".") else "")
                item["source"] = f"공고문 {found['section']}항{label} (본문 {item['line']}줄)"
            return {"status": "추출됨", "attachment_id": attachment_id, "filename": filename, **found}
    return {"status": "조항 못 찾음", "attachment_id": docs[0][0], "filename": docs[0][1], "items": []}
