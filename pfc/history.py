"""Reuse only attributable per-basis facts. Never reuse a previous meal's portion."""

import json
from datetime import date

from catalog_search import Search
from domain import (
    JST,
    KEYS,
    MAX,
    Hold,
    norm,
    num,
    resolve,
    source_ok,
    stage,
    timestamp,
    unit,
)
from intake import digest, dump
from products import catalog
from public_index import lookup, snapshot
from store_match import rank
from web_search import brand_of, local_merchant, terms

TAG = " / pfc1="
LIFETIME = {"表示": 90, "公式": 30}


def fresh(source, checked, today):
    if source == "本人":
        return True
    if not checked or source not in LIFETIME:
        return False
    return 0 <= (today - date.fromisoformat(checked)).days < LIFETIME[source]


def evidence_dates(fact):
    return fact.get("dates") or dict.fromkeys(KEYS, fact["checked"])


def identity(d):
    fields = [norm(d[k]) for k in ("brand", "name", "spec", "country", "version")]
    return digest(dump(fields + [stage(d["stage"]), unit(d["unit"])]).encode())


def stamp(row, marker):
    facts = [
        row.get(k)
        for k in (
            "料理名",
            "規格",
            "根拠",
            "確認日",
            "出典URL",
            *("基準" + k for k in KEYS),
        )
    ]
    return digest(dump([marker, facts[:5], [float(v) for v in facts[5:]]]).encode())


def remember(row, product, basis, dates=None):
    marker = [product, basis]
    if dates:
        marker.append(dates)
    row["取込情報"] = TAG + dump([marker, stamp(row, marker)])
    return row


def previous(row, product, hosts, today):
    if row["状態"] not in ("採用", "暫定"):
        return
    marker, checksum = json.loads(row["取込情報"].split(TAG, 1)[1])
    if marker[0] != product or checksum != stamp(row, marker):
        return
    checked = row["確認日"]
    dates = marker[2] if len(marker) == 3 else dict.fromkeys(KEYS, checked)
    sources = dict(s.split("=", 1) for s in row["根拠"].split()[:4])
    url = row.get("出典URL")
    values = dict.fromkeys(KEYS)
    for k in KEYS:
        src = sources[k]
        if not fresh(src, dates[k], today):
            continue
        if src == "公式" and not source_ok(url, dates[k], hosts):
            continue
        values[k] = num(row["基準" + k], MAX[k])
    if not any(sources[k] == "公式" and values[k] is not None for k in KEYS):
        url = None
    if any(v is not None for v in values.values()):
        return {
            "values": values,
            "sources": sources,
            "url": url,
            "checked": checked,
            "dates": dates,
            "basis": num(marker[1], positive=True),
        }


def compatible(d, fact):
    return all(
        v is None
        or fact["values"][k] is None
        or abs(v * fact["basis"] - fact["values"][k] * d["basis"]) < 1e-6
        for k, v in d["label"].items()
    )


def agrees(d, fact, hit):
    return compatible(d, hit) and (
        not fact
        or (
            (not fact["url"] or fact["url"] == hit["url"])
            and compatible({"basis": fact["basis"], "label": fact["values"]}, hit)
        )
    )


def combine(fact, hit):
    if not fact:
        return hit
    dates = evidence_dates(hit).copy()
    for k, v in fact["values"].items():
        if v is not None:
            dates[k] = evidence_dates(fact)[k]
            hit["values"][k] = v * hit["basis"] / fact["basis"]
            hit["sources"][k] = fact["sources"][k]
    hit["dates"] = dates
    return hit


class Products:
    def __init__(self, p, h, shot):
        self.p, self.h, self.shot = p, h, shot
        self.hosts = p.c["official_hosts"]
        self.search = Search(p.j, p.c, p.ns, h, p.clock, p.stats)
        self.data = None

    def candidate(self, d):
        # Without a printed SKU, require both location and payment in addition to the photo.
        context = self.p.context
        if not (context and self.shot):
            return d
        when, basis, _ = self.shot
        cfg = self.p.c
        if (
            cfg.get("web_search") is True
            and getattr(context, "location", False)
            and self.p.ns in ("LIVE:", "web-trial:")
            and not brand_of(d["brand"], cfg)
            and any(v is None for v in d["label"].values())
            and terms(cfg, d, anonymous=True)
        ):
            if self.data is None:
                self.data = context.load(when, self.h)
            match = local_merchant(cfg, d, self.shot, self.data)
            if match:
                brand = brand_of(match, cfg)
                if brand:
                    if any(
                        brand_of(shop.get("brand"), cfg) == brand
                        and any(
                            shop.get(key)
                            for key in ("variable", "shared", "customized")
                        )
                        for shop in context.options.get("shops", [])
                    ):
                        return d
                    return dict(d, brand=brand)
                self.local_name = match
        if not d["version"].isdigit() or d["brand"]:
            return d
        shops = catalog(context.options.get("shops", []), self.p.masters, self.hosts)
        if self.data is None:
            self.data = context.load(when, self.h)
        hint = rank(d, shops, when, basis, self.data)
        if (
            not hint
            or self.data.get("shared")
            or not {"決済先", "決済後"}.intersection(hint["reasons"])
        ):
            return d
        matches = [s for s in shops if norm(d["name"]) in {norm(v) for v in s["items"]}]
        if {s["brand"] for s in matches} == {hint["merchant"]} and not any(
            s.get(k) for s in matches for k in ("variable", "shared", "customized")
        ):
            return dict(d, brand=hint["merchant"])
        return d

    def original(self, row, product):
        # Before pfc1, identity was absent in Notion. Only the matching, settled
        # observation and unchanged local snapshot together can prove the basis.
        if TAG in (row.get("取込情報") or "") or self.p.ns not in ("LIVE:", "SHADOW:"):
            return row
        shadow = self.p.ns == "SHADOW:"
        photo = row["写真ID"].removeprefix("shadow-v2-") if shadow else row["写真ID"]
        i = int(row["明細ID"].rsplit("-", 1)[1])
        frozen = self.p.j.get(self.p.ns + "snapshot:" + photo)[i]
        if frozen["明細ID"] != row["明細ID"] or stamp(row, []) != stamp(frozen, []):
            return row
        observed = self.p.j.cached(("trial:" if shadow else "live:") + photo)[i]
        if observed["uncertain"] or identity(observed) != product:
            return row
        # Old Master baselines could differ from the photo's label basis.
        # Parse the frozen denominator only, never the editable multiplier.
        denominator = frozen["分量"].split(" / ", 1)[1].split(observed["unit"], 1)[0]
        basis = num(float(denominator), positive=True)
        result = dict(row)
        if not result.get("確認日") and "公式" not in result["根拠"]:
            result["確認日"] = (
                timestamp(frozen["食事日時"]).astimezone(JST).date().isoformat()
            )
        return remember(result, product, basis)

    def find(self, d, product, today):
        try:
            rows = self.p.n.history(d)
        except Exception:  # noqa: BLE001 - optional read, retain the photo
            return
        for row in rows:
            try:
                if self.p.known(row):
                    hit = previous(
                        self.original(row, product), product, self.hosts, today
                    )
                    if hit:
                        return hit
            except (KeyError, IndexError, ValueError, TypeError, Hold):
                continue

    def line(self, d, baseline):
        if not norm(d["spec"]) or not norm(d["country"]) or d["uncertain"]:
            return baseline
        try:
            self.local_name = None
            self.p.stats.pop("unverified_store_match", None)
            item = self.candidate(d)
            brand = brand_of(item["brand"], self.p.c)
            if brand:
                item = dict(item, brand=brand)
            return self.choose(item, baseline)
        except Exception:  # noqa: BLE001 - fail back to current evidence only
            self.p.stats["product_skips"] = self.p.stats.get("product_skips", 0) + 1
            return resolve(d, [], []) if d["brand"] else baseline

    def choose(self, d, baseline):
        if self.local_name and not norm(d["brand"]):
            # Private evidence is never a product ID or an official source.
            key = digest((identity(d) + self.local_name).encode())
            lookup(self.p, self.h, d, key, lambda _: False, local_name=self.local_name)
            if self.p.stats.pop("unverified_store_match", False):
                baseline["根拠"] += " 店舗候補あり・公式未確認"
                self.p.stats["unverified_stores"] = (
                    self.p.stats.get("unverified_stores", 0) + 1
                )
            return baseline
        if not norm(d["brand"]):
            return baseline
        product = identity(d)
        today = getattr(self.p, "history_day", self.p.clock().date())
        missing = any(v is None for v in d["label"].values())
        renewal = norm(d["version"]) in ("改訂疑い", "リニューアル", "改訂", "新版")
        # Once a change is observed, older unversioned rows cannot reappear on a later photo.
        family = (
            self.p.ns + "revision:" + identity(dict(d, version="", stage="", unit=""))
        )
        generation = self.p.j.get(family, "")
        if renewal:
            generation = digest(self.h.encode())
            self.p.j.set(family, generation)
        if generation and not renewal:
            product = digest((product + generation).encode())
        fact = None
        if not renewal:
            master = next(
                (
                    m
                    for m in self.p.masters
                    if m.get("id") and m["id"] == baseline.get("Master")
                ),
                None,
            )
            if (
                master
                and master["根拠"] == "本人"
                and compatible(d, {"values": master, "basis": master["基準量"]})
            ):
                return remember(baseline, product, num(master["基準量"], positive=True))
            fact = self.find(d, product, today)
            conflict = fact and not compatible(d, fact)
            if not generation and any(v is not None for v in d["label"].values()):
                if (
                    master
                    and master["根拠"] == "公式"
                    and not compatible(d, {"values": master, "basis": master["基準量"]})
                ):
                    conflict = True
                if self.p.c.get("web_search") is True and (query := terms(self.p.c, d)):
                    known = snapshot(query, d, today)
                    if known and not compatible(d, known):
                        conflict = True
            if conflict:
                fact = None
                generation = digest(self.h.encode())
                self.p.j.set(family, generation)
                product = digest((identity(d) + generation).encode())
            elif not missing:
                fact = None
            elif (
                not fact
                and not generation
                and master
                and master["根拠"] == "公式"
                and fresh("公式", master["確認日"], today)
                and compatible(d, {"values": master, "basis": master["基準量"]})
            ):
                fact = {
                    "basis": master["基準量"],
                    "values": {k: master[k] for k in KEYS},
                    "sources": dict.fromkeys(KEYS, "公式"),
                    "url": master["出典URL"],
                    "checked": master["確認日"],
                    "id": master["id"],
                }
            if fact and "id" not in fact:
                self.p.stats["history_hits"] = self.p.stats.get("history_hits", 0) + 1
        if any(
            d["label"][k] is None and (not fact or fact["values"][k] is None)
            for k in KEYS
        ):
            try:
                signature = digest(
                    dump(
                        [
                            d["basis"],
                            [d["label"][k] for k in KEYS],
                            fact and fact["values"],
                        ]
                    ).encode()
                )
                hit = self.search.lookup(
                    d, product, signature, lambda result: agrees(d, fact, result)
                )
            except Exception:  # noqa: BLE001 - retain validated facts even if the ledger is unavailable
                self.p.stats["catalog_skips"] = self.p.stats.get("catalog_skips", 0) + 1
                hit = None
            if hit and agrees(d, fact, hit):
                fact = combine(fact, hit)
        if self.p.c.get("web_search") is True and any(
            d["label"][k] is None and (not fact or fact["values"][k] is None)
            for k in KEYS
        ):
            try:
                web_hit = lookup(
                    self.p,
                    self.h,
                    d,
                    product,
                    lambda result: agrees(d, fact, result),
                    revision=bool(generation),
                    local_name=self.local_name,
                )
                if web_hit:
                    fact = combine(fact, web_hit)
            except Exception as exc:  # noqa: BLE001 - do not lose the photo or previously validated facts
                self.p.stats["web_skip"] = (
                    str(exc) if isinstance(exc, Hold) else "web_failed"
                )
        row = resolve(d, [], [], evidence=fact)
        if self.p.stats.pop("unverified_store_match", False):
            row["根拠"] += " 店舗候補あり・公式未確認"
            self.p.stats["unverified_stores"] = (
                self.p.stats.get("unverified_stores", 0) + 1
            )
        if fact:
            row["Master"] = fact.get("id")
            dates = evidence_dates(fact).copy()
            for k, value in d["label"].items():
                if value is not None:
                    dates[k] = today.isoformat()
            valid = [
                dates[k]
                for k in KEYS
                if d["label"][k] is not None or fact["values"][k] is not None
            ]
            official = [
                dates[k]
                for k in KEYS
                if d["label"][k] is None
                and fact["values"][k] is not None
                and fact["sources"][k] == "公式"
            ]
            row["確認日"] = min((v for v in (official or valid) if v), default=None)
            return remember(row, product, fact["basis"], dates)
        if any(v is not None for v in d["label"].values()):
            row["確認日"] = today.isoformat()
            return remember(row, product, d["basis"])
        return row
