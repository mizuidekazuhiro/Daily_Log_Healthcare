"""Read only public search results. No cookies, alternate hosts or redirect following."""

import json
import re
from datetime import date, timedelta
from html import unescape
from pathlib import Path
from urllib.parse import urlsplit

from domain import KEYS, MAX, Hold, norm, num, require, source_ok, stage, unit
from intake import digest, dump, request
from store_match import alias
from web_search import BRANDS, terms

ENGINE = "https://search.yahoo.co.jp/search"


def clean(text):
    return norm(unescape(re.sub(r"<[^>]*>", " ", text)))


def read(url, **kwargs):
    with request("GET", url, stream=True, timeout=(4, 9), **kwargs) as response:
        require(
            response.headers.get("Content-Type", "").split(";")[0] == "text/html",
            "html_type",
        )
        body = response.raw.read(524289, decode_content=True)
    require(len(body) <= 524288, "html_size")
    return body.decode("utf-8")


def title_matches(title, name):
    return norm(re.split(r"｜|\|| - ", title)[0]).replace(" ", "") == name.replace(
        " ", ""
    )


def official(url, host, checked):
    return (
        source_ok(url, checked, [host])
        and re.fullmatch(r"/[a-zA-Z0-9_./-]{4,180}", urlsplit(url).path)
        and ".." not in url
    )


def shared(query):
    return list(BRANDS.values()).count(query[1]) > 1


def same_chain(query, url, title):
    brand, host, _, _ = query
    if not shared(query):
        return True
    if host == "www.matsuyafoods.co.jp":
        return (
            brand == "松屋"
            and urlsplit(url).path.startswith("/matsuya/")
            or (
                brand != "松屋"
                and not urlsplit(url).path.startswith("/matsuya/")
                and named(title, brand)
            )
        )
    return named(title, brand)


def named(title, brand):
    return any(alias(x) == alias(brand) for x in re.split(r"[｜|]| - ", title)[1:])


def public_query(query):
    _, host, name, spec = query
    return (
        (
            "site:" + host + ("/products/a/item/" if host == "www.sej.co.jp" else "")
            if host
            else ""
        )
        + " "
        + (query[0] + " " if shared(query) and query[0] in BRANDS else "")
        + name
        + (" " + spec if spec not in ("1個", "1食", "単品") else "")
        + " 栄養成分"
    )


def search(query, checked, event, local_name=None):
    _, host, name, _ = query
    html = read(ENGINE, params={"p": public_query(query) + " カロリー"})
    event["index_sha256"] = digest(html.encode())
    results = re.findall(
        r'<li><a href="(https://[^"]+)"[^>]*>(.*?)</a><div>(.*?)</div>', html, re.DOTALL
    )
    if not host:
        # No merchant, branch, transaction detail or location in the query.
        # Only compare in memory. Never follow or adopt an unidentified host.
        matched = any(
            local_name
            and local_name in alias(clean(title))
            and alias(name) in alias(clean(title))
            for _, title, _ in results
        )
        event["local_match"] = matched
        return []
    candidates = {
        url
        for url, title, snippet in results
        if official(url, host, checked)
        and title_matches(clean(title), name)
        and not urlsplit(url).path.endswith(("/index.html", "/index.htm"))
    }
    event["matches"] = len(candidates)
    require(len(candidates) == 1, "no_unique_page")
    url = candidates.pop()
    event["url"] = url
    page = read(url)
    event["page_sha256"] = digest(page.encode())
    titles = re.findall("<title[^>]*>(.*?)</title>", page, re.DOTALL | re.IGNORECASE)
    require(
        len(titles) == 1
        and title_matches(clean(titles[0]), name)
        and same_chain(query, url, clean(titles[0])),
        "page_title",
    )
    return [(url, page)]


def indexed(query, checked, text):
    # The trial host can relay its public search index text instead of fetching
    # the page. Do not dereference URLs here, including URLs that returned 403.
    _, host, name, _ = query
    results = []
    for block in re.split(r"-{30,}", text.lstrip("\ufeff")):
        line, _, body = block.strip().partition("\n")
        title, _, url = line.rpartition(" (https://")
        url = "https://" + url.removesuffix(")")
        if not (
            title_matches(title, name)
            and official(url, host, checked)
            and same_chain(query, url, title)
        ):
            continue
        if not re.search(r"(?m)^# " + re.escape(title.split("｜")[0]) + r"\s*$", body):
            continue
        results.append((url, body))
    return results


def structured(page, d, url, checked):
    # Explicit single-product schema.org markup only. Do not infer a serving
    # size from a price, a picture, a package count or a different variant.
    items = []
    for raw in re.findall(
        r"""<script[^>]*type=["']application/ld\+json["'][^>]*>(.*?)</script>""",
        page,
        re.IGNORECASE | re.DOTALL,
    ):
        doc = json.loads(raw)
        nodes = doc if isinstance(doc, list) else doc.get("@graph", [doc])
        for obj in nodes:
            if (
                isinstance(obj, dict)
                and obj.get("@type") in ("Product", "MenuItem")
                and norm(obj.get("name")) == norm(d["name"])
                and "nutrition" in obj
            ):
                items.append(obj)
    if not items:
        return
    require(len(items) == 1, "multiple_products")
    item = items[0]
    nutrition = item["nutrition"]
    spec = norm(d["spec"])
    u = unit(d["unit"])
    require(
        nutrition.get("@type") == "NutritionInformation"
        and norm(item.get("size")) == spec
        and (not item.get("url") or item["url"] == url),
        "structured_product",
    )
    serving = norm(nutrition["servingSize"]).replace(" ", "")
    if u in ("g", "ml"):
        require(
            re.fullmatch(r"\d+(?:\.\d+)?" + u, spec) and serving in (spec, "100" + u),
            "weight",
        )
        basis = num(float(serving.removesuffix(u)), positive=True)
    else:
        require(
            u in ("個", "食", "包装", "杯")
            and serving == "1" + u
            and (
                spec == serving
                or (u == "食" and spec in ("並盛", "大盛", "小盛", "特盛", "単品"))
            ),
            "serving",
        )
        basis = 1
    values = {}
    for k, field in zip(
        KEYS, ("calories", "proteinContent", "fatContent", "carbohydrateContent")
    ):
        raw = nutrition.get(field)
        values[k] = None
        if raw is not None:
            suffix = "kcal" if k == "Kcal" else "g"
            match = re.fullmatch(r"(\d+(?:\.\d+)?)\s*" + suffix, norm(raw))
            require(match, "nutrition_unit")
            values[k] = num(float(match[1]), MAX[k])
    require(any(v is not None for v in values.values()), "no_values")
    return {
        "basis": basis,
        "values": values,
        "url": url,
        "checked": checked,
        "sources": dict.fromkeys(KEYS, "公式"),
    }


def extract(page, url, d, checked):
    spec = norm(d["spec"])
    require(
        not d["version"] and stage(d["stage"]) in ("", "調理後"), "unknown_revision"
    )
    data = structured(page, d, url, checked)
    if data:
        return data
    if spec in ("1個", "1包装") and unit(d["unit"]) in ("個", "包装"):
        # A single packaged product page, not a launch announcement, menu or article.
        require(
            re.fullmatch(r"/products/a/item/\d+/?", urlsplit(url).path)
            and urlsplit(url).hostname == "www.sej.co.jp"
            and "おにぎり" in d["name"]
            and spec == "1個"
            and unit(d["unit"]) == "個",
            "package",
        )
        rows = [r for r in page.splitlines() if re.match(r"^\s*栄養成分\s*\|", r)]
        rows.extend(
            clean(block)
            for block in re.findall(
                r"<tr\b[^>]*>(.*?)</tr>", page, re.DOTALL | re.IGNORECASE
            )
            if clean(block).startswith("栄養成分 ")
        )
        require(len(rows) == 1, "nutrition_panel")
        panel = clean(rows[0])
    else:
        require(
            unit(d["unit"]) == "食"
            and spec in ("小盛", "並盛", "大盛", "特盛", "単品", "並盛り", "大盛り"),
            "portion",
        )
        panels = []
        for block in re.findall(
            r"<li\b[^>]*>(.*?)</li>", page, re.DOTALL | re.IGNORECASE
        ):
            m = re.match(
                r"\s*<h[2-5]\b[^>]*>([^<]+)</h[2-5]>\s*<p\b[^>]*>(.*?)</p>\s*$",
                block,
                re.DOTALL,
            )
            if m and norm(m[1]) == spec and "kcal" in norm(m[2]):
                panels.append(clean(m[2]))
        require(len(panels) == 1, "portion")
        panel = panels[0]
    values = {}
    for k, label in zip(
        KEYS, ("カロリー|熱量|エネルギー", "たんぱく質|タンパク質", "脂質", "炭水化物")
    ):
        matches = re.findall(
            r"(?:" + label + r")[\s/:]*([0-9.]+)\s*" + ("kcal" if k == "Kcal" else "g"),
            panel,
        )
        require(len(matches) <= 1, "multiple_portions")
        values[k] = num(float(matches[0]), MAX[k]) if matches else None
    require(any(v is not None for v in values.values()), "no_values")
    return {
        "basis": 1,
        "values": values,
        "url": url,
        "checked": checked,
        "sources": dict.fromkeys(KEYS, "公式"),
    }


def current(checked, today):
    return 0 <= (today - date.fromisoformat(checked)).days < 30


def snapshot(query, d, today):
    if (
        query[1] != "www.sej.co.jp"
        or query[3] != "1個"
        or unit(d["unit"]) != "個"
        or d["version"]
    ):
        return
    pack = json.loads(Path(__file__).with_name("sej.json").read_text(encoding="utf8"))
    checked = pack["checked"]
    if not current(checked, today) or query[3] != pack["spec"]:
        return
    items = [
        x
        for x in pack["items"]
        if norm(x["name"]).replace(" ", "") == query[2].replace(" ", "")
    ]
    if not items or any(
        x["values"] != items[0]["values"]
        or not official(x["url"], query[1], checked)
        or not re.fullmatch(r"/products/a/item/[0-9]+/", urlsplit(x["url"]).path)
        for x in items
    ):
        return
    return {
        "basis": 1,
        "values": {
            k: num(v, MAX[k]) for k, v in zip(KEYS, items[0]["values"], strict=True)
        },
        "checked": checked,
        "url": items[0]["url"],
        "sources": dict.fromkeys(KEYS, "公式"),
    }


def lookup(p, h, d, identity, accept, *, local_name=None, revision=False):
    if not (p.c.get("web_search") is True and p.ns in ("LIVE:", "web-trial:")):
        return
    query = terms(p.c, d, anonymous=bool(local_name))
    if not query:
        return
    trial = p.ns == "web-trial:"
    if trial:
        require(
            p.c["mode"] == "SHADOW"
            and p.c["environment"] == "test"
            and p.c["trial"] is True
            and p.c["paid"] is False,
            "web_trial",
        )
    else:
        require(p.api is None and p.c.get("environment") == "production", "web_scope")
        p.j.check_live("live:" + h, p.c, p.clock())
    agent = trial and getattr(p, "index_text", None) is not None
    today = getattr(p, "history_day", p.clock().date())
    if not agent and not revision:
        fact = snapshot(query, d, today)
        if fact and accept(fact):
            p.stats["official_snapshot"] = p.stats.get("official_snapshot", 0) + 1
            return fact
    prefix = p.ns + ("agent-index:" if agent else "public-search:")
    action = prefix + h
    old = p.j.get(action)
    if old:
        if old.get("identity") == identity:
            p.stats["previous_web_result"] = old.get("status")
        if (
            old.get("identity") == identity
            and old.get("fact")
            and current(old["fact"]["checked"], p.clock().date())
            and source_ok(old["fact"]["url"], old["fact"]["checked"], [query[1]])
            and accept(old["fact"])
        ):
            return old["fact"]
        return
    at = p.clock()
    day = at.date().isoformat()
    miss = prefix + "miss:" + identity
    if p.j.get(miss, "") > at.isoformat():
        p.stats["web_cached_miss"] = True
        return
    event = {
        "identity": identity,
        "at": at.isoformat(),
        "reserved_microyen": 0,
        "paid_microyen": 0,
        "status": "started",
    }
    with p.j.db:
        p.j.db.execute("insert into state values (?,?)", (action, dump(event)))
    p.stats["web_requests"] = p.stats.get("web_requests", 0) + 1
    try:
        if agent:
            event["index_sha256"] = digest(p.index_text.encode())
            results = indexed(query, day, p.index_text)
        else:
            results = search(query, day, event, local_name)
            if not query[1]:
                p.stats["unverified_store_match"] = event["local_match"]
                raise Hold("unverified_store")
        hits = [extract(text, url, d, day) for url, text in results]
        require(
            hits and all(x["values"] == hits[0]["values"] for x in hits), "ambiguous"
        )
        hit = hits[0]
        require(accept(hit), "conflict")
        event.update(status="hit", fact=hit)
        return hit
    except (Hold, KeyError, TypeError, OSError, ValueError, AttributeError) as exc:
        event["status"] = str(exc) if isinstance(exc, Hold) else "index_failed"
        p.j.set(miss, (at + timedelta(hours=24)).isoformat())
    finally:
        p.stats["web_reason"] = event["status"]
        p.j.set(action, event)
