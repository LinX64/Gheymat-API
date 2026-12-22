from datetime import datetime, timedelta, timezone
from pathlib import Path

ASSETS = Path(__file__).resolve().parent / "story"
TEHRAN = timezone(timedelta(hours=3, minutes=30))
CODES = ("usd", "eur", "gbp", "try")
MAX_AGE = timedelta(minutes=30)
PERSIAN = str.maketrans("0123456789,", "۰۱۲۳۴۵۶۷۸۹٬")


def values(rates):
    by_code = {r.get("code"): r for r in rates}
    found = []
    for code in CODES:
        rate = by_code.get(code) or {}
        price = rate.get("sell") or rate.get("price")
        if isinstance(price, bool) or not isinstance(price, (int, float)) or price <= 0:
            return None
        found.append(round(price))
    return found


def write(out, latest, now):
    fetched = datetime.fromisoformat(latest["fetchedAt"].replace("Z", "+00:00"))
    prices = values(latest["rates"])
    if prices is None or not timedelta(0) <= now - fetched <= MAX_AGE:
        return None
    from PIL import Image, ImageDraw, ImageFont

    image = Image.open(ASSETS / "background.png").convert("RGB")
    draw = ImageDraw.Draw(image)
    digits = str(ASSETS / "digits.ttf")
    clock = fetched.astimezone(TEHRAN).strftime("%H:%M").translate(PERSIAN)
    draw.text((522, 470), clock, font=ImageFont.truetype(digits, 50), fill="#ffffff", anchor="rm")
    for row, price in enumerate(prices):
        draw.text((205, 665 + row * 235), f"{price:,}".translate(PERSIAN),
                  font=ImageFont.truetype(digits, 92), fill="#ffffff", anchor="lm")
    path = Path(out) / "social" / f"rates-{now:%Y%m%d%H}.jpg"
    path.parent.mkdir(parents=True, exist_ok=True)
    image.save(path, quality=92)
    return path
