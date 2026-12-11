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
FONT = os.environ.get("BIDMATE_FONT", "Pretendard-Black.otf")  # 워크플로가 받아 둔 Pretendard
BASE = Path("docs/promotion/instagram")
BACKGROUND = BASE / "assets" / "collect-background.png"
DARK = (20, 56, 44)
GREEN = (8, 117, 79)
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


def draw_tracked(draw, top, text, face, tracking, fill):
    """글자 사이 간격(tracking)을 줘서 가운데 정렬. top 은 글자 윗선"""
    width = sum(face.getlength(ch) for ch in text) + tracking * (len(text) - 1)
    x, y = (1080 - width) / 2, top - face.getbbox(text)[1]
    for ch in text:
        draw.text((x, y), ch, font=face, fill=fill)
        x += face.getlength(ch) + tracking


def render(total, construction, service, out):
    """영래 시안(12-11)과 같은 자리·크기: '17건' 윗선 307, '공사 N건 · 용역 N건' 윗선 548"""
    image = Image.open(BACKGROUND).convert("RGB")
    draw = ImageDraw.Draw(image)
    draw_tracked(draw, 307, f"{total}건", font(214), -8, GREEN)
    draw_tracked(draw, 548, f"공사 {construction}건 · 용역 {service}건", font(56), -0.25, DARK)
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
