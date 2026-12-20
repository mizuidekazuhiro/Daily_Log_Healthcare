"""Local purchase and shooting-place hints. Scores are rankings, not probabilities."""

import hashlib
import math
import re
from datetime import date, timedelta

from domain import JST, norm, timestamp


def alias(value):
    s = norm(value)
    s = "".join(chr(ord(c) + 96) if "ぁ" <= c <= "ゖ" else c for c in s)
    return re.sub(r"[\sーｰ‐−–-]+", "", s)


def number(x):
    try:
        v = float(x)
        return v if math.isfinite(v) and not isinstance(x, bool) else None
    except (ValueError, TypeError, OverflowError):
        return None


def point(lat, lng):
    a, b = number(lat), number(lng)
    if a is not None and b is not None and abs(a) <= 90 and abs(b) <= 180:
        return a, b
    return None


def distance(a, b):
    if not a or not b:
        return math.inf
    x, y = map(math.radians, a)
    u, v = map(math.radians, b)
    h = (
        math.sin((x - u) / 2) ** 2
        + math.cos(x) * math.cos(u) * math.sin((y - v) / 2) ** 2
    )
    return 12742000 * math.asin(math.sqrt(min(h, 1)))


def instant(v):
    try:
        return timestamp(v).astimezone(JST)
    except Exception:  # noqa: BLE001 - date-only or malformed data has no time
        return None


def payment(row, when):
    if row.get("FamilyCard") is not False:
        return None
    status = norm(row.get("Status"))
    if status not in (
        "pending",
        "paid",
        "posted",
        "confirmed",
        "settled",
        "completed",
        "確定",
        "決済済",
        "",
    ):
        return None
    if re.search(
        r"refund|cancel|chargeback|(^|\W)charge(\W|$)|top.?up|recharge|duplicate|reversal|返金|取消|チャージ|重複|入金|返済",
        norm(row.get("Source")) + " " + norm(row.get("Merchant")),
    ):
        return None
    weak = status in ("", "pending")
    t = instant(row.get("Date"))
    if t:
        delta = (t - when).total_seconds() / 60
        if abs(delta) > 90:
            return None
        return (0.45 if weak else 1.0) / (1 + abs(delta) / 60), (
            "仮決済" if weak else "決済"
        ) + ("先" if delta < 0 else "後")
    if row.get("Date"):
        try:
            day = date.fromisoformat(row["Date"])
        except (ValueError, TypeError):
            return None
        if (
            not (when - timedelta(minutes=90)).date()
            <= day
            <= (when + timedelta(minutes=90)).date()
        ):
            return None
    received = instant(row.get("Received At"))
    if received and abs((received - when).total_seconds()) <= 5400:
        return 0.24 / (1 + abs((received - when).total_seconds()) / 3600), "通知のみ"
    return (0.08, "日付のみ") if row.get("Date") else None


def place(when, data, gps):
    samples = []
    if gps and gps.get("point"):
        acc = gps.get("accuracy")
        samples.append(
            (
                gps["point"],
                1 / (1 + (acc if acc is not None else 60) / 55),
                "撮影地点" if acc is not None else "撮影地点・精度不明",
                "",
                "",
            )
        )
    for r in data.get("locations", []):
        at = instant(r.get("Time"))
        if not at:
            continue
        minutes = abs((at - when).total_seconds()) / 60
        if minutes <= 15:
            samples.append(
                (
                    point(r.get("Latitude (raw)"), r.get("Longitude (raw)")),
                    0.65 / (1 + minutes / 6),
                    "前後の測位",
                    r.get("PlaceCategory"),
                    r.get("PlaceLabel"),
                )
            )
    for r in data.get("stays", []) or data.get("daily", []):
        start, end = instant(r.get("SessionStart")), instant(r.get("SessionEnd"))
        if not (start and end and start <= when <= end):
            continue
        minutes = min(
            (end - start).total_seconds() / 60, number(r.get("DurationMin")) or 0
        )
        count = number(r.get("LogCount")) or 0
        if minutes <= 0:
            continue
        samples.append(
            (
                point(r.get("CentroidLat"), r.get("CentroidLng")),
                min(1, minutes / 30) * min(1, max(0, count) / 3),
                "滞在",
                r.get("PlaceCategory"),
                r.get("PlaceLabel"),
            )
        )
    # Do not infer a restaurant from a private base or a moving trace.
    private = False
    for xy, weight, _, category, label in samples:
        if norm(category) in {
            "home",
            "work",
            "office",
            "自宅",
            "会社",
            "職場",
            "勤務先",
        } or norm(label) in {"自宅", "職場", "勤務先"}:
            private = True
        for r in data.get("bases", []):
            radius = number(r.get("Radius_m"))
            if (
                radius
                and 0 < radius <= 2000
                and distance(xy, point(r.get("Latitude"), r.get("Longitude"))) <= radius
            ):
                private = True
    pts = [p for p, w, *_ in samples if p and w >= 0.2]
    moving = any(distance(pts[0], p) > 350 for p in pts[1:]) or any(
        norm(c) in ("移動", "移動中", "moving", "transit") for _, _, _, c, _ in samples
    )
    return samples, private, moving


def shop_key(s):
    return hashlib.sha256(
        repr((s["brand"], s.get("branch"), s.get("lat"), s.get("lng"))).encode()
    ).hexdigest()


def coarse_gps(when, shops, data, gps):
    # Rechecks keep only broad proximity classes, not reversible distances.
    _, private, moving = place(when, data, gps)
    if private or moving or not gps.get("point"):
        return {"suppress": True}
    acc = gps.get("accuracy")
    quality = 1 / (1 + (acc if acc is not None else 60) / 55)
    nearby = {}
    for shop in shops:
        delta = distance(gps["point"], point(shop.get("lat"), shop.get("lng")))
        strength = quality / (1 + delta / 75)
        if strength >= 0.16:
            nearby[shop_key(shop)] = round(strength * 5) / 5
    return {"nearby": nearby, "uncertain": acc is None}


def rank(d, shops, when, basis, data, gps=None):
    when = when.astimezone(JST)
    samples, private, moving = place(when, data, gps)
    quality = {"EXIF": 1, "EXIF/JST": 0.95, "client_modified": 0.65}.get(basis, 0.2)
    ranked = []
    for shop in shops:
        # Only names in a locally vetted public catalog may leave this function.
        brand = shop["brand"]
        branch = shop.get("branch", "")
        if not all(
            re.fullmatch(r"[\wァ-ヶー一-龥ぁ-ん ・]{1,50}", s)
            and not re.search(r"\d{6,}", s)
            for s in [brand, branch]
            if s
        ):
            continue
        names = {
            alias(v)
            for v in [brand, brand + branch, *shop.get("aliases", [])]
            if alias(v)
        }
        logo = bool(alias(d.get("brand")) in names)
        if d.get("brand") and not logo:
            continue
        if norm(d["name"]) not in {norm(v) for v in shop["items"]}:
            continue
        payments = [
            payment(r, when)
            for r in data.get("expenses", [])
            if alias(r.get("Merchant")) in names
        ]
        money, why = max((p for p in payments if p), default=(0, ""))
        if not logo and not money:
            continue
        xy = point(shop.get("lat"), shop.get("lng"))
        proximity = 0
        origin = ""
        meters = None
        if (
            not private
            and not moving
            and not shop.get("multi_floor")
            and not (gps or {}).get("suppress")
        ):
            if gps and gps.get("nearby"):
                proximity = gps["nearby"].get(shop_key(shop), 0)
                origin = "撮影地点・精度不明" if gps.get("uncertain") else "撮影地点"
            for p, w, source, _, label in samples:
                gap = distance(xy, p)
                value = w / (1 + gap / 75)
                if alias(label) in names and value > 0:
                    value *= 1.1
                if value > proximity:
                    proximity, origin, meters = value, source, gap
        score = 1.6 * logo + quality * (money + proximity)
        ranked.append((score, shop, logo, why, origin, meters, proximity))
    if not ranked:
        return None
    ranked.sort(key=lambda x: x[0], reverse=True)
    score, shop, logo, why, origin, meters, prox = ranked[0]
    margin = score - ranked[1][0] if len(ranked) > 1 else score
    if score < 0.30 or margin < 0.16:
        return None
    near = quality * prox >= 0.16
    reasons = [
        x
        for x in (
            "写真のブランド" if logo else "",
            "料理一致",
            why,
            origin if near else "",
            "時刻は暫定" if quality < 0.8 else "",
        )
        if x
    ]
    # Coordinates, private labels, payment details and times never enter the note.
    name = shop["brand"]
    if near or (
        shop.get("branch") and alias(d.get("brand")) == alias(name + shop["branch"])
    ):
        name += " " + shop.get("branch", "")
    return {
        "candidate": name.strip(),
        "status": "candidate",
        "merchant": shop["brand"],
        "reasons": reasons,
        "at_store_hint": near,
        "score": score,
        "margin": margin,
        "distance_m": meters,
        "note": "購入店候補 "
        + name.strip()
        + "（"
        + "・".join(reasons)
        + "） / "
        + ("撮影地点と整合" if near else "飲食場所は未特定"),
    }
