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
from public_index import lookup
from store_match import rank

TAG = " / pfc1="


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


def remember(row, product, basis):
    marker = [product, basis]
    row["取込情報"] = TAG + dump([marker, stamp(row, marker)])
    return row


def previous(row, product, hosts, today):
    if row["状態"] not in ("採用", "暫定"):
        return
    marker, checksum = json.loads(row["取込情報"].split(TAG, 1)[1])
    if marker[0] != product or checksum != stamp(row, marker):
        return
    checked = row["確認日"]
    if not 0 <= (today - date.fromisoformat(checked)).days < 7:
        return
    sources = dict(s.split("=", 1) for s in row["根拠"].split()[:4])
    url = row.get("出典URL")
    if "公式" in sources.values() and not source_ok(url, checked, hosts):
        return
    values = {
        k: num(row["基準" + k], MAX[k]) if sources[k] in ("公式", "表示") else None
        for k in KEYS
    }
    if any(v is not None for v in values.values()):
        return {
            "values": values,
            "sources": sources,
            "url": url,
            "checked": checked,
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
    for k, v in fact["values"].items():
        if v is not None:
            hit["values"][k] = v * hit["basis"] / fact["basis"]
            hit["sources"][k] = fact["sources"][k]
    hit["checked"] = min(hit["checked"], fact["checked"])
    return hit


class Products:
    def __init__(self, p, h, shot):
        self.p, self.h, self.shot = p, h, shot
        self.hosts = p.c["official_hosts"]
        self.search = Search(p.j, p.c, p.ns, h, p.clock, p.stats)
        self.data = None

    def candidate(self, d):
        # A merchant alone can never identify an item. Require a printed SKU,
        # a unique reviewed catalog entry and an independent payment match.
        context = self.p.context
        if not (context and self.shot and d["version"].isdigit() and not d["brand"]):
            return d
        when, basis, _ = self.shot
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
            return self.choose(self.candidate(d), baseline)
        except Exception:  # noqa: BLE001 - fail back to current evidence only
            self.p.stats["product_skips"] = self.p.stats.get("product_skips", 0) + 1
            return resolve(d, [], []) if d["brand"] else baseline

    def choose(self, d, baseline):
        if not norm(d["brand"]):
            return baseline
        product = identity(d)
        today = self.p.clock().date()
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
        if missing and not renewal:
            fact = self.find(d, product, today)
            if fact and not compatible(d, fact):
                fact = None
            elif not fact and not generation and baseline.get("Master"):
                master = next(
                    m for m in self.p.masters if m.get("id") == baseline["Master"]
                )
                if compatible(d, {"values": master, "basis": master["基準量"]}):
                    if master["根拠"] == "本人":
                        return baseline
                    if 0 <= (today - date.fromisoformat(master["確認日"])).days < 7:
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
                    self.p, self.h, d, product, lambda result: agrees(d, fact, result)
                )
                if web_hit:
                    fact = combine(fact, web_hit)
            except Exception as exc:  # noqa: BLE001 - do not lose the photo or previously validated facts
                self.p.stats["web_skip"] = (
                    str(exc) if isinstance(exc, Hold) else "web_failed"
                )
        row = resolve(d, [], [], evidence=fact)
        if fact:
            row["Master"] = fact.get("id")
            return remember(row, product, fact["basis"])
        if any(v is not None for v in d["label"].values()):
            row["確認日"] = today.isoformat()
            return remember(row, product, d["basis"])
        return row
