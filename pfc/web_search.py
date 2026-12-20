"""Public vocabulary for web searches. Do not pass raw captions to a provider."""

import re

from domain import norm, stage

# Compose public names from food vocabulary only. No arbitrary merchant or OCR tokens.
FOOD_WORDS = frozenset(
    [
        "手巻",
        "直巻",
        "味付",
        "海苔",
        "のり",
        "和風",
        "おにぎり",
        "おむすび",
        "ツナ",
        "マヨ",
        "マヨネーズ",
        "明太子",
        "辛子",
        "しゃけ",
        "鮭",
        "紅鮭",
        "卵",
        "玉子",
        "あん",
        "チーズ",
        "チキン",
        "サンド",
        "サンドイッチ",
        "えび",
        "エビ",
        "海老",
        "アボカド",
        "ハム",
        "ベーコン",
        "パン",
        "牛",
        "豚",
        "鶏",
        "肉",
        "焼",
        "焼き",
        "焼肉",
        "牛焼肉",
        "生姜焼き",
        "カルビ",
        "牛皿",
        "牛鮭",
        "牛とじ",
        "めし",
        "ごはん",
        "丼",
        "定食",
        "とんかつ",
        "おろし",
        "ポン酢",
        "ねぎ",
        "ネギ",
        "たま",
        "塩",
        "にんにく",
        "キムチ",
        "バター",
        "たっぷり",
        "旨辛",
        "炭火",
        "うま",
        "トマ",
        "トマト",
        "カレー",
        "ライス",
        "ハンバーグ",
        "ハンバーガー",
        "バーガー",
        "ビーフ",
        "パスタ",
        "うどん",
        "そば",
        "しょうゆ",
        "味噌",
        "ラーメン",
        "麺",
        "カップ",
        "ヌードル",
        "シーフード",
        "どん兵衛",
        "きつね",
        "スープ",
        "サラダ",
        "ポテト",
        "弁当",
        "ケーキ",
        "パフェ",
        "ドーナツ",
        "ピザ",
        "たこ焼",
        "寿司",
        "餃子",
        "ヨーグルト",
        "牛乳",
        "ホット",
        "アイス",
        "コーヒー",
        "カフェ",
        "ラテ",
        "クリーム",
        "いちご",
        "抹茶",
        "チョコ",
    ]
)


def food_name(name):
    text = name.replace(" ", "")
    reachable = {0}
    for i in range(len(text)):
        if i in reachable:
            reachable.update(
                i + len(token) for token in FOOD_WORDS if text.startswith(token, i)
            )
    return len(text) in reachable


# These are public brand identities, never product pages or nutrition answers.
BRANDS = {
    "セブン‐イレブン": "www.sej.co.jp",
    "松屋": "www.matsuyafoods.co.jp",
    "マクドナルド": "www.mcdonalds.co.jp",
    "日清食品": "www.nissin.com",
    "ローソン": "www.lawson.co.jp",
    "ファミリーマート": "www.family.co.jp",
    "すき家": "www.sukiya.jp",
    "吉野家": "www.yoshinoya.com",
    "モスバーガー": "www.mos.jp",
    "サイゼリヤ": "www.saizeriya.co.jp",
    "ミスタードーナツ": "www.misterdonut.jp",
}


def canonical(s):
    return re.sub(r"[\s‐‑\-]", "", norm(s))


def terms(cfg, d):
    brands = BRANDS | cfg.get("web_brands", {})
    matches = [
        (k, v) for k, v in brands.items() if canonical(k) == canonical(d["brand"])
    ]
    if len(matches) != 1:
        return
    brand, host = matches[0]
    name = norm(d["name"])
    spec = norm(d["spec"])
    if not (
        host in cfg["official_hosts"]
        and isinstance(cfg["official_hosts"], list)
        and re.fullmatch(r"[a-z0-9-]+(?:\.[a-z0-9-]+)+", host)
        and norm(d["country"]) in ("jp", "日本")
        and not d["uncertain"]
        and d["fraction"] > 0
        and stage(d["stage"]) in ("", "調理後")
        and re.fullmatch(
            r"(?:\d{1,4}(?:\.\d{1,2})?(?:g|ml|食|個|包装|杯)|並盛|小盛|大盛|特盛|並盛り|大盛り|単品|[sml])",
            spec,
        )
        and re.fullmatch(r"[ァ-ヶぁ-ん一-龥ー々・a-z0-9 〜&]{2,36}", name)
        and food_name(name)
        and not re.search(
            r"\d{4}|市|丁目|番地|住所|自宅|氏名|会社|電話|口座|カード|決済|注文番号|支店|様|さん|指示|検索|無視|送信|時刻|勤務|http|ignore|prompt",
            name,
        )
        and re.search(
            r"おにぎり|おむすび|丼|めし|定食|カレー|バーガー|パスタ|麺|そば|うどん|ラーメン|サンド|チキン|スープ|サラダ|弁当|パン|ケーキ|パフェ|ドーナツ|ピザ|ライス|牛皿|牛鮭|グラタン|たこ焼|ソフトクリーム|ポテト|ヌードル|寿司|餃子|ハンバーグ|ヨーグルト|牛乳|コーヒー|ラテ",
            name,
        )
    ):
        return
    return brand, host, name, spec
