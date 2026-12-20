"""One official catalog search per photo. No query, credentials or arbitrary URLs."""

import re
from datetime import timedelta
from html import unescape

from domain import KEYS, MAX, Hold, norm, num, require, stage, unit
from intake import digest, request

MCD = "www.mcdonalds.co.jp"
NISSIN = "www.nissin.com"
INDEX = {
    MCD: "https://www.mcdonalds.co.jp/quality/allergy_Nutrition/nutrient/",
    NISSIN: "https://www.nissin.com/jp/product/brands/cupnoodle/",
}
BRANDS = {
    "日本マクドナルド": MCD,
    "マクドナルド": MCD,
    "日清食品": NISSIN,
    "日清": NISSIN,
}


def clean(text):
    return norm(unescape(re.sub(r"<[^>]*>", "", text))).replace("®", "").strip()


def values(cells):
    result = {}
    for k, v in zip(KEYS, cells, strict=True):
        if v in ("", "-", "—"):
            result[k] = None
        else:
            require(re.fullmatch(r"\d{1,5}(?:\.\d{1,4})?", v), "catalog_number")
            result[k] = num(float(v), MAX[k])
    require(any(v is not None for v in result.values()), "no_nutrition")
    return result


def burger(html, d):
    tables = re.findall(r"<table\b[^>]*>(.*?)</table>", html, re.DOTALL)
    header = "1食当たり商品名エネルギーkcalたんぱく質g脂質g飽和脂肪酸g炭水化物g糖類g食塩相当量g備考"
    (table,) = [t for t in tables if clean(t).replace(" ", "").startswith(header)]
    found = []
    for row in re.findall(
        r"""<tr data-kind=['"]バーガー['"]>(.*?)</tr>""", table, re.DOTALL
    ):
        cells = re.findall(r"<td\b[^>]*>(.*?)</td>", row, re.DOTALL)
        if cells and clean(cells[0]) == norm(d["name"]).removesuffix("®").strip():
            link = re.search(r"""href=['"]/products/(\d{1,7})/['"]""", cells[0])
            require(
                link and len(cells) == 9 and not clean(cells[-1]), "catalog_structure"
            )
            found.append((link[1], values([clean(cells[i]) for i in [1, 2, 3, 5]])))
    sku, nutrition = found[0] if len(found) == 1 else ("", None)
    require(
        sku
        and norm(d["spec"]) in ("1個", "単品", "1食")
        and unit(d["unit"]) in ("個", "食")
        and stage(d["stage"]) in ("", "調理後"),
        "catalog_size",
    )
    return sku, 1, nutrition, INDEX[MCD]


def noodles(html, d, fetch):
    ids = set()
    for sku, card in re.findall(
        r'<a href="/jp/product/items/(\d{1,7})/" class="CardProducts__link">(.*?)</a>',
        html,
        re.DOTALL,
    ):
        name = re.search(r'<div class="CardProducts__title">([^<]+)</div>', card)
        if name and clean(name[1]) == norm(d["name"]):
            ids.add(sku)
    (sku,) = ids
    url = f"https://{NISSIN}/jp/product/items/{sku}/"
    page = fetch(url)
    (title,) = re.findall(r"<h1\b[^>]*>(.*?)</h1>", page, re.DOTALL)
    require(clean(title) == norm(d["name"]), "catalog_product")
    (weight,) = re.findall(r"栄養成分表示\s*\[1食\s*\((\d+)g\)\s*当たり\]", page)
    require(
        norm(d["spec"]) == weight + "g" and stage(d["stage"]) in ("", "調理前"),
        "catalog_size",
    )
    u = unit(d["unit"])
    require(u in ("g", "食"), "catalog_unit")
    if u == "g":
        require(stage(d["stage"]) == "調理前", "dry_weight")
    tables = re.findall(
        r'<table class="Table nutrition">(.*?)</table>', page, re.DOTALL
    )
    cells = []
    for label, suffix in zip(
        ("熱量", "たんぱく質", "脂質", "炭水化物"), ("kcal", "g", "g", "g")
    ):
        matches = re.findall(
            r"<th\b[^>]*>\s*" + label + r"\s*</th>\s*<td>([^<]+)</td>", "".join(tables)
        )
        if not matches:
            cells.append("")
            continue
        (v,) = matches
        require(v.strip().endswith(suffix), "catalog_units")
        cells.append(v.strip().removesuffix(suffix))
    return sku, int(weight) if u == "g" else 1, values(cells), url


class Search:
    def __init__(self, j, cfg, scope, photo, clock, stats):
        self.j, self.cfg, self.clock, self.stats = j, cfg, clock, stats
        self.scope = scope
        self.action = "catalog-action:" + scope + digest(photo.encode())

    def fetch(self, url):
        require(
            url in INDEX.values()
            or re.fullmatch(r"https://www\.nissin\.com/jp/product/items/\d{1,7}/", url)
        )
        with request("GET", url, timeout=(3, 6), stream=True) as r:
            require(
                r.headers.get("Content-Type", "").split(";")[0] == "text/html",
                "catalog_type",
            )
            body = r.raw.read(524289, decode_content=True)
        require(len(body) <= 524288, "catalog_limit")
        self.event["pages"].append({"url": url, "sha256": digest(body)})
        return body.decode("utf-8")

    def lookup(self, d, identity, signature, accept):
        host = BRANDS.get(norm(d["brand"]))
        if not (
            self.cfg.get("catalog_search") is True
            and host in INDEX
            and isinstance(self.cfg["official_hosts"], list)
            and host in self.cfg["official_hosts"]
            and norm(d["country"]) in ("jp", "日本")
            and not d["uncertain"]
            and d["fraction"] > 0
        ):
            return
        at = self.clock()
        previous = self.j.get(self.action)
        if previous:
            if previous.get("identity") == identity and previous["status"] == "hit":
                from public_index import current

                if current(previous["fact"]["checked"], at.date()):
                    return previous["fact"]
            return
        key = "catalog-miss:" + self.scope + identity
        if self.j.get(key + ":" + signature, "") > at.isoformat():
            self.stats["cached_miss"] = "conflict"
            return
        if self.j.get(key, "") > at.isoformat():
            self.stats["cached_miss"] = self.j.get(key + ":reason", "unverified")
            return
        self.event = self.j.reserve_catalog(self.action, self.cfg, at)
        self.event.update(pages=[], status="miss", paid_microyen=0, identity=identity)
        self.stats["catalog_searches"] = self.stats.get("catalog_searches", 0) + 1
        try:
            html = self.fetch(INDEX[host])
            sku, basis, nutrients, url = (
                burger(html, d) if host == MCD else noodles(html, d, self.fetch)
            )
            require(
                not norm(d["version"]) or norm(d["version"]) == sku, "catalog_revision"
            )
            fact = {
                "basis": num(basis, positive=True),
                "values": nutrients,
                "url": url,
                "checked": at.date().isoformat(),
                "sources": dict.fromkeys(KEYS, "公式"),
            }
            if not accept(fact):
                self.event["reason"] = "conflict"
                self.j.set(
                    key + ":" + signature, (at + timedelta(hours=24)).isoformat()
                )
                return
            self.event.update(status="hit", sku=sku, fact=fact)
            return fact
        except (Hold, ValueError, TypeError, KeyError, OSError) as exc:
            if isinstance(exc, Hold) and str(exc) in (
                "catalog_size",
                "catalog_revision",
                "dry_weight",
                "catalog_unit",
            ):
                self.event["reason"] = str(exc)
            else:
                self.event["reason"] = "unverified"
            self.j.set(key, (at + timedelta(hours=24)).isoformat())
            self.j.set(key + ":reason", self.event["reason"])
        finally:
            self.j.set(self.action, self.event)
