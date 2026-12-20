"""Independent, synthetic holdouts. Only the scorer may call answers()."""

from copy import deepcopy
from datetime import timedelta

from test_meal import T, bento, dish


def inputs():
    food = "星粒ひよこ豆ロール"
    name = "架空星港堂"
    shop = {
        "brand": name,
        "branch": "帆船店",
        "items": [food],
        "aliases": ["SKD架空"],
        "sizes": ["160g"],
        "lat": -4.2,
        "lng": -139.4,
        "url": "https://example.org/ships",
        "checked": "2026-08-03",
    }
    sku = {
        **bento(),
        "id": "fixture-roll",
        "料理名": food,
        "ブランド": name,
        "国": "JP",
        "規格": "160g",
        "版": "R7",
        "単位": "g",
        "基準量": 100,
        "根拠": "公式",
        "出典URL": "https://example.org/menu/roll",
        "確認日": "2026-08-03",
        "Kcal": 225,
        "Protein": 9,
        "Fat": 7,
        "Carb": 31,
    }
    expense = {
        "Merchant": "ＳＫＤ架空",
        "Status": "Paid",
        "FamilyCard": False,
        "Date": (T - timedelta(minutes=8)).isoformat(),
        "Source": "fixture",
    }
    facts = {
        "expenses": [expense],
        "locations": [
            {
                "Time": T.isoformat(),
                "Latitude (raw)": "-4.20008",
                "Longitude (raw)": "-139.40004",
            }
        ],
        "stays": [
            {
                "SessionStart": (T - timedelta(minutes=10)).isoformat(),
                "SessionEnd": (T + timedelta(minutes=15)).isoformat(),
                "DurationMin": 25,
                "LogCount": "6",
                "CentroidLat": -4.20008,
                "CentroidLng": -139.40004,
            }
        ],
    }
    roll = dish(
        food,
        (190, 7, 6, 27),
        unit="g",
        amount=160,
        basis=100,
        spec="160g",
        country="JP",
        version="R7",
    )

    def case(tag, observed, shops=(shop,), masters=(sku,), data=facts):
        return deepcopy(
            {
                "tag": tag,
                "dish": observed,
                "shops": list(shops),
                "masters": list(masters),
                "data": data,
            }
        )

    return [
        case("harbour", roll),
        case("wrong_shop", dict(roll, spec="210g", amount=210)),
        case("old_recipe", dict(roll, version="R6")),
        case("loose", roll, shops=[dict(shop, variable=True)]),
        case(
            "readable",
            dict(roll, label={"Kcal": 203, "Protein": 8, "Fat": 6, "Carb": 29}),
        ),
        case("unknown_share", dict(roll, fraction=0.5, uncertain=True)),
        case("cash", roll, data={}),
        case("no_catalog", roll, shops=[]),
        case(
            "void", roll, data=dict(facts, expenses=[dict(expense, Status="Cancelled")])
        ),
        case(
            "unweighed",
            dish("雲色ゼリー", (112, 1, 2, 22), uncertain=True),
            shops=[],
            masters=[],
            data={},
        ),
    ]


def answers():
    # Independent consumed totals. Unknown values are never scored as zero.
    def truth(merchant, branch, values, protected):
        return {
            "merchant": merchant,
            "branch": branch,
            "values": values,
            "protected": protected,
        }

    return {
        "harbour": truth("架空星港堂", "帆船店", [360, 14.4, 11.2, 49.6], False),
        "wrong_shop": truth("架空波止場舎", "気球店", [443, 19, 14, 61], True),
        "old_recipe": truth("架空星港堂", "帆船店", [340, 13, 10, 49], True),
        "loose": truth("架空星港堂", "帆船店", [335, 12, 9, 51], True),
        "readable": truth("架空星港堂", "帆船店", [324.8, 12.8, 9.6, 46.4], True),
        "unknown_share": truth("架空星港堂", "帆船店", None, True),
        "cash": truth("架空波止場舎", None, [307, 11, 11, 41], True),
        "no_catalog": truth("架空星港堂", "帆船店", [360, 14.4, 11.2, 49.6], False),
        "void": truth(None, None, None, True),
        "unweighed": truth(None, None, None, True),
    }
