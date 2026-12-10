"""오늘 참가신청 마감 공고 수로 인스타 게시 요청 파일(posts/deadline-YYYY-MM-DD.json)을 만든다.

입찰메이트 공개 API(/api/notices, 사이트 목록과 같은 기준)에서 오늘 마감이고 아직 안 지난 공고를 센다.
0건이면 파일을 만들지 않는다. 만든 파일 경로는 GITHUB_OUTPUT 의 file, 건수는 count 로 넘긴다.

    python .github/scripts/instagram_deadline_post.py
"""
import json
import os
import urllib.request
from collections import Counter
from datetime import datetime, timedelta, timezone
from pathlib import Path

API = "https://bidmate.kro.kr/api/notices"
IMAGE = "docs/promotion/instagram/assets/deadline-notice.png"
POSTS = Path("docs/promotion/instagram/posts")
KST = timezone(timedelta(hours=9))

CAPTION = """⏰ 오늘 {time}, 한전 입찰 참가신청 {count}건 마감!

마감까지 30분 남았어요. 관심 있는 공고가 있다면 지금 입찰메이트에서 우리 업체의 면허·지역 등 참가 조건과 준비 서류를 확인해 보세요. 참가신청은 한전 SRM에서 진행할 수 있습니다.

🔎 입찰메이트 → bidmate.kro.kr
📌 최종 마감 시각과 정확한 참가 조건은 한전 SRM 공고 원문을 확인해 주세요.

#입찰메이트 #한전입찰 #한전SRM #SRM #입찰공고 #입찰참가신청 #적격심사"""


def korean_time(hhmm):
    """'18:00' → '오후 6시', '09:30' → '오전 9시 30분'"""
    h, m = int(hhmm[:2]), int(hhmm[3:5])
    text = f"{'오전' if h < 12 else '오후'} {h % 12 or 12}시"
    return text + (f" {m}분" if m else "")


def closing_today(notices, now):
    """오늘 마감이고 아직 안 지난 공고의 마감 시각 목록 ('YYYY-MM-DD HH:MM')"""
    today, now_s = now.strftime("%Y-%m-%d"), now.strftime("%Y-%m-%d %H:%M")
    return [c[:16] for c in (n.get("attend_req_close_at") or "" for n in notices)
            if c.startswith(today) and c[:16] > now_s]


def make_post(notices, now):
    """→ (게시 요청 dict, 건수). 0건이면 (None, 0)"""
    closes = closing_today(notices, now)
    if not closes:
        return None, 0
    time = Counter(closes).most_common(1)[0][0][11:]  # 대부분 18:00
    caption = CAPTION.format(time=korean_time(time), count=len(closes))
    return {"image_path": IMAGE, "caption": caption}, len(closes)


def main():
    now = datetime.now(KST)
    req = urllib.request.Request(API, headers={"User-Agent": "bidmate-instagram-action"})
    with urllib.request.urlopen(req, timeout=30) as r:
        notices = json.load(r)["notices"]
    post, count = make_post(notices, now)
    out = os.environ.get("GITHUB_OUTPUT")
    if post is None:
        print("오늘 남은 마감 공고 없음 — 게시 요청 안 만듦")
        return
    if not Path(IMAGE).is_file():
        raise SystemExit(f"게시 이미지가 없음: {IMAGE}")
    path = POSTS / f"deadline-{now:%Y-%m-%d}.json"
    path.write_text(json.dumps(post, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"{path}: {count}건\n{post['caption']}")
    if out:
        with open(out, "a", encoding="utf-8") as f:
            f.write(f"file={path}\ncount={count}\ndate={now:%Y-%m-%d}\n")


if __name__ == "__main__":
    main()
