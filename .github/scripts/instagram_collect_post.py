"""오늘 새로 수집된 공고 수를 배경 이미지에 그려 인스타 게시 파일(posts/collect-YYYY-MM-DD.json)을 만든다.

공개 API(/api/notices)의 first_seen_at 이 오늘(한국 시간)인 공고를 공사·용역으로 나눠 센다.
0건이면 파일을 만들지 않는다. GITHUB_OUTPUT 에 file·image·count·date 를 남긴다.
"""
import json
import os
import sys
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

API = os.environ.get("BIDMATE_API", "https://bidmate.kro.kr/api/notices")
FONT = os.environ.get("BIDMATE_FONT", "Pretendard-ExtraBold.otf")  # 워크플로가 받아 둔 Pretendard
BASE = Path("docs/promotion/instagram")
BACKGROUND = BASE / "assets" / "collect-background.png"
DARK = (20, 56, 44)
GREEN = (6, 115, 78)
KST = timezone(timedelta(hours=9))
WEEKDAY = "월화수목금토일"


def fetch_notices():
    request = urllib.request.Request(API, headers={"User-Agent": "bidmate-instagram-action"})
    with urllib.request.urlopen(request, timeout=30) as response:
        return json.load(response)["notices"]


def count_today(notices, today):
    new = [n for n in notices if (n.get("first_seen_at") or "").startswith(today)]
    kinds = [n.get("item_type") for n in new]
    return len(new), kinds.count("Construction"), kinds.count("Service")


def font(size):
    return ImageFont.truetype(FONT, size)


def draw_center(draw, y, text, face, fill):
    width = draw.textlength(text, font=face)
    draw.text(((1080 - width) / 2, y), text, font=face, fill=fill)


def render(total, construction, service, out):
    image = Image.open(BACKGROUND).convert("RGB")
    draw = ImageDraw.Draw(image)
    number, unit = font(190), font(110)
    num_w, unit_w = draw.textlength(str(total), font=number), draw.textlength("건", font=unit)
    x = (1080 - num_w - unit_w - 12) / 2
    draw.text((x, 470), str(total), font=number, fill=GREEN, anchor="ls")
    draw.text((x + num_w + 12, 470), "건", font=unit, fill=GREEN, anchor="ls")
    draw_center(draw, 515, f"공사 {construction}건 · 용역 {service}건", font(46), DARK)
    image.save(out)


def caption(today, total, construction, service):
    day = datetime.strptime(today, "%Y-%m-%d")
    return (f"📢 {day.month}월 {day.day}일({WEEKDAY[day.weekday()]}) 한전 SRM 신규 공고 {total}건이 도착했어요!\n\n"
            f"공사 {construction}건 · 용역 {service}건\n\n"
            "입찰메이트에서 참가자격, 제출서류, 적격심사 배점을 한 번에 확인하세요.\n\n"
            "🌐 bidmate.kro.kr\n\n"
            "#입찰메이트 #한전입찰 #한전SRM #SRM #입찰공고 #신규공고 #적격심사")


def main():
    today = os.environ.get("POST_DATE") or datetime.now(KST).strftime("%Y-%m-%d")
    total, construction, service = count_today(fetch_notices(), today)
    print(f"{today} 신규 {total}건 (공사 {construction}, 용역 {service})")
    if total != construction + service:  # SRM 목록으로 받은 공고는 상세 수집 전까지 공사·용역 구분이 비어 있다
        print(f"::error::공사·용역 구분이 아직 없는 공고 {total - construction - service}건 (상세 수집 전). "
              "수집이 끝난 뒤 다시 실행하세요.")
        return 1
    outputs = {"count": total, "date": today}
    if total:
        image = BASE / "assets" / f"collect-{today}.png"
        post = BASE / "posts" / f"collect-{today}.json"
        render(total, construction, service, image)
        post.write_text(json.dumps({"image_path": image.as_posix(), "caption": caption(today, total, construction, service)},
                                   ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        outputs.update(file=post.as_posix(), image=image.as_posix())
    if os.environ.get("GITHUB_OUTPUT"):
        with open(os.environ["GITHUB_OUTPUT"], "a", encoding="utf-8") as out:
            out.writelines(f"{key}={value}\n" for key, value in outputs.items())
    return 0


if __name__ == "__main__":
    sys.exit(main())
