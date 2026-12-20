"""Paired synthetic comparison. No Notion, image inference or search calls."""

from datetime import timedelta

from domain import KEYS, resolve, total, validate
from store_match import rank
from test_meal import T, dish

# Imaginary offshore fixtures. Nothing here comes from personal logs.
SHOP = {
    "brand": "サンプルマート",
    "branch": "青店",
    "aliases": ["ＳＭ青"],
    "items": ["弁当"],
    "lat": 0.50,
    "lng": -120.0,
}
NOODLE = {
    "brand": "試作製麺",
    "branch": "空店",
    "aliases": ["TS麺"],
    "items": ["麺"],
    "lat": 0.51,
    "lng": -120.0,
    "variable": True,
}


def pay(shop=SHOP, minutes=-1, **kwargs):
    return {
        "Merchant": shop["aliases"][0],
        "FamilyCard": False,
        "Status": "Pending",
        "Source": "fixture",
        "Date": (T + timedelta(minutes=minutes)).isoformat(),
        **kwargs,
    }


def nearby(shop=SHOP):
    return {
        "Time": T.isoformat(),
        "Latitude (raw)": str(shop["lat"] + 0.00027),
        "Longitude (raw)": str(shop["lng"]),
        "PlaceLabel": "local-only",
        "PlaceCategory": "other",
    }


def stay(shop=NOODLE):
    return {
        "SessionStart": T.isoformat(),
        "SessionEnd": (T + timedelta(minutes=30)).isoformat(),
        "DurationMin": 30,
        "LogCount": "5",
        "CentroidLat": shop["lat"],
        "CentroidLng": shop["lng"],
    }


def cases():
    label = dish(brand=SHOP["brand"], label=dict(zip(KEYS, [550, 50, 10, 65])))
    return [
        (
            "at_home",
            label,
            {
                "expenses": [pay(), pay()],
                "locations": [nearby()],
                "bases": [
                    {
                        "Latitude": 0.50,
                        "Longitude": -120,
                        "Radius_m": 90,
                        "Category": "home",
                    }
                ],
            },
            SHOP["brand"],
            [550, 50, 10, 65],
        ),
        (
            "prepaid",
            dish("麺", (405, 14, 9, 65), uncertain=True),
            {"expenses": [pay(NOODLE)], "stays": [stay()]},
            NOODLE["brand"],
            [420, 15, 10, 66],
        ),
        (
            "notification",
            dish(),
            {
                "expenses": [
                    pay(Date=T.date().isoformat(), **{"Received At": T.isoformat()})
                ],
                "locations": [nearby()],
            },
            SHOP["brand"],
            [540, 48, 11, 65],
        ),
        (
            "other_genre",
            dish("果物"),
            {"expenses": [pay(NOODLE)], "stays": [stay()]},
            None,
            None,
        ),
        ("cash", dish(), {}, SHOP["brand"], None),
        (
            "family",
            dish(),
            {"expenses": [pay(FamilyCard=True)], "locations": [nearby()]},
            None,
            None,
        ),
        (
            "unrelated_payment",
            dish(),
            {"expenses": [pay(Status="Paid")]},
            NOODLE["brand"],
            None,
        ),
    ]


def comparison():
    obs = [
        (tag, validate({"dishes": [d]})[0], facts, store, truth)
        for tag, d, facts, store, truth in cases()
    ]
    report = {}
    for mode in ("photo", "expenses", "locations"):
        counts = {
            "correct": 0,
            "wrong": 0,
            "unknown": 0,
            "unscored": 0,
            "false_confirmations": 0,
        }
        errors = {k: [] for k in KEYS}
        for _, d, facts, store, truth in obs:
            data = {
                "photo": {},
                "expenses": {"expenses": facts.get("expenses", [])},
                "locations": facts,
            }[mode]
            hint = rank(d, [SHOP, NOODLE], T, "EXIF", data)
            if (
                store
                and hint
                and hint["status"] == "confirmed"
                and hint["merchant"] != store
            ):
                counts["false_confirmations"] += 1
            if not store:
                counts["unscored"] += 1
            elif not hint:
                counts["unknown"] += 1
            else:
                counts["correct" if hint["merchant"] == store else "wrong"] += 1
            values = total([resolve(d, [], [])])
            if truth is not None:
                for k, v in zip(KEYS, truth, strict=True):
                    errors[k].append(abs(values[k] - v))
        report[mode] = {
            **counts,
            "nutrition_n": len(errors["Kcal"]),
            "mae": {k: round(sum(v) / len(v), 3) for k, v in errors.items()},
            "extra_yen": 0,
            "searches": 0,
        }
    return {"synthetic": True, "images_per_condition": len(obs), "results": report}
