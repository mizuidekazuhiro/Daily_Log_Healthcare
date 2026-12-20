"""Public vocabulary for web searches. Do not pass raw captions to a provider."""

import re
from pathlib import Path

from domain import norm, stage
from store_match import alias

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
        "ファミチキ",
        "ななチキ",
        "lチキ",
        "からあげクン",
        "レギュラー",
        "レッド",
        "グラタン",
        "ソフトクリーム",
        "炙り",
        "銀しゃけ",
        "銀鮭",
        "チキン南蛮",
        "ロース",
        "ポーク",
        "ヒレ",
        "温玉",
        "とろろ",
        "月見",
        "タルタル",
        "てり",
        "焼き鳥",
        "チキンナゲット",
        "クリスピー",
        "ケンタッキー",
        "オリジナル",
        "ダブル",
        "モス",
        "フライド",
        "ベーグル",
        "クロワッサン",
        "シュークリーム",
        "プリン",
        "ドーナツ",
        "ポン・デ・リング",
        "エンゼル",
        "ワッパー",
        "シロノワール",
        "味噌汁",
        "オムライス",
        "中華そば",
        "こってり",
        "とんこつ",
        "豚骨",
        "担々",
        "餃子",
        "マーボー",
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
        "ピザ",
        "たこ焼",
        "寿司",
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
        "ピリ辛",
        "高菜",
        "醤油",
        "漬け",
        "すじこ",
        "そぼろ",
        "真昆布",
        "仕立て",
        "だし",
        "旨味",
        "北海道産",
        "昆布",
        "紅しゃけ",
        "熟成",
        "おかか",
        "具",
        "たらこ",
        "梅",
        "紀州南高",
        "野沢菜",
        "わさび",
        "焼鮭",
        "豚汁",
        "てりやき",
        "たまご",
        "メンチ",
        "かつ",
        "カツ",
        "カツレツ",
        "かつ丼",
        "うなぎ",
        "うな重",
        "サーモン",
        "まぐろ",
        "いか",
        "ほたて",
        "いくら",
        "玉ねぎ",
        "からあげ",
        "唐揚げ",
        "鶏肉",
        "とり",
        "竜田",
        "生姜",
        "しょうが",
        "親子",
        "海鮮",
        "釜揚げ",
        "かけ",
        "ぶっかけ",
        "ざる",
        "天ぷら",
        "えび天",
        "とろ玉",
        "肉うどん",
        "冷",
        "冷やし",
        "らーめん",
        "中華",
        "ちゃんぽん",
        "焼そば",
        "野菜",
        "炒め",
        "チャーハン",
        "炒飯",
        "麻婆",
        "豆腐",
        "八宝菜",
        "酢豚",
        "ミート",
        "ソース",
        "ピッツァ",
        "マルゲリータ",
        "ドリア",
        "ミラノ風",
        "スパゲッティ",
        "ペペロンチーノ",
        "ステーキ",
        "ビッグ",
        "マック",
        "フィレオ",
        "フィッシュ",
        "フライ",
        "ドポテト",
        "ナゲット",
        "フレンチフライ",
        "ドッグ",
        "パンケーキ",
        "モーニング",
        "カプチーノ",
        "エスプレッソ",
        "ティー",
        "アメリカン",
        "ブレンド",
        "アイスコーヒー",
        "カフェラテ",
        "ロースト",
        "チョコレート",
        "オールドファッション",
        "ポンデリング",
        "バニラ",
        "ストロベリー",
        "の",
        "と",
        "風",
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


def directory():
    brands = {}
    aliases = {}
    for line in (
        Path(__file__).with_name("chains.tsv").read_text(encoding="utf8").splitlines()
    ):
        if not line or line.startswith("#"):
            continue
        _, host, names = line.split("\t")
        brand, *other = names.split("/")
        if brand in brands or not re.fullmatch(r"[a-z0-9-]+(?:\.[a-z0-9-]+)+", host):
            raise ValueError("chain_entry")
        brands[brand] = host
        for name in [brand, *other]:
            if aliases.setdefault(alias(name), brand) != brand:
                raise ValueError("ambiguous_alias")
    return brands, aliases


BRANDS, ALIASES = directory()


def brand_of(value, cfg):
    found = ALIASES.get(alias(value))
    if found:
        return found
    return next(
        (name for name in cfg.get("web_brands", {}) if alias(name) == alias(value)),
        None,
    )


def terms(cfg, d, *, anonymous=False):
    brand = brand_of(d["brand"], cfg)
    if not brand and not anonymous:
        return
    host = (BRANDS.get(brand) or cfg["web_brands"][brand]) if brand else None
    name = norm(d["name"])
    spec = norm(d["spec"])
    if not (
        isinstance(cfg["official_hosts"], list)
        and (
            (anonymous and not host)
            or (
                host in cfg["official_hosts"]
                and re.fullmatch(r"[a-z0-9-]+(?:\.[a-z0-9-]+)+", host)
            )
        )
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
            r"おにぎり|おむすび|丼|めし|定食|カレー|バーガー|パスタ|麺|そば|うどん|ラーメン|サンド|チキン|スープ|サラダ|弁当|パン|ケーキ|パフェ|ドーナツ|ピザ|ライス|牛皿|牛鮭|グラタン|たこ焼|ソフトクリーム|ポテト|ヌードル|寿司|餃子|ハンバーグ|ヨーグルト|牛乳|コーヒー|ラテ|寿司|カツ|かつ|天ぷら|炒飯|チャーハン|パスタ|スパゲッティ|ドリア|ステーキ|ドッグ|フィッシュ|マック|らーめん|ちゃんぽん|ポテト|ピッツァ|うな重|ティー|麻婆豆腐|からあげ|唐揚げ|ポンデリング|オールドファッション|ファミチキ|ななチキ|lチキ|ワッパー|シロノワール|シュークリーム|プリン|ポン・デ・リング|マルゲリータ|クロワッサン|ベーグル|焼き鳥|牛焼肉|豚汁|みそ汁|味噌汁|こってり|エンゼルクリーム",
            name,
        )
    ):
        return
    return brand, host, name, spec


def local_merchant(cfg, d, shot, data):
    """Only public directory names may cross the device boundary."""
    from store_match import payment, place

    when, basis, gps = shot
    if (
        basis not in ("EXIF", "EXIF/JST", "client_modified")
        or data.get("shared")
        or {"expenses", "bases"}.intersection(data.get("_unavailable") or [])
    ):
        return
    samples, private, moving = place(when, data, gps)
    if private or moving:
        return

    def key(raw):
        text = norm(raw)
        public = brand_of(text, cfg)
        if not public and text.endswith("店") and " " in text:
            public = brand_of(text.rsplit(" ", 1)[0], cfg)
        return alias(public or text)

    paid = {
        key(r["Merchant"])
        for r in data.get("expenses", [])
        if r.get("Merchant")
        and (match := payment(r, when))
        and match[1] in ("決済先", "決済後")
    }
    labels = {key(label) for xy, w, _, _, label in samples if xy and w >= 0.2 and label}
    matches = paid & labels
    if len(matches) != 1:
        return
    name = matches.pop()
    if not name or (d["brand"] and key(d["brand"]) != name):
        return
    return name
