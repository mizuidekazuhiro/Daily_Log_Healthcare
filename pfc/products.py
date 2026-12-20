"""Counterfactual product selection. Never mutate a Notion meal or the photo response."""

import re

from domain import KEYS, norm, resolve, source_ok, total, trusted, unit
from store_match import alias


def catalog(shops, masters, hosts):
    # Do not invent aliases or branch coordinates from private merchant strings.
    result = list(shops)
    derived = {}
    for m in masters:
        brand = m.get("ブランド")
        if not (
            m.get("使用中")
            and brand
            and m.get("根拠") == "公式"
            and source_ok(m.get("出典URL"), m.get("確認日"), hosts)
        ):
            continue
        if any(
            alias(brand) == alias(s["brand"]) and m["料理名"] in s["items"]
            for s in shops
        ):
            continue
        item = derived.setdefault(
            alias(brand), {"brand": brand, "items": [], "derived": True}
        )
        item["items"].append(m["料理名"])
    return result + list(derived.values())


def proposal(d, line, hint, shops, masters, hosts, *, enabled=True, shared=False):
    baseline = total([line])

    def keep(reason):
        return {
            "before": baseline,
            "after": baseline,
            "accepted": False,
            "reason": reason,
        }

    if not enabled:
        return keep("display_only")
    if line.get("修正保護") or any(line.get("修正" + k) is not None for k in KEYS):
        return keep("manual")
    if line.get("Master") or "本人" in line["根拠"]:
        return keep("registered")
    if not hint:
        return keep("no_store")
    if "estimate" not in d or shared or d["uncertain"] or not d["fraction"]:
        return keep("uncertain_portion")
    if all(v is not None for v in d["label"].values()):
        return keep("label")
    shops = [
        s
        for s in shops
        if s["brand"] == hint["merchant"]
        and norm(d["name"]) in {norm(x) for x in s["items"]}
    ]
    if not shops or any(
        s.get("variable") or s.get("customized") or s.get("shared") for s in shops
    ):
        return keep("variable")
    if d["brand"] and norm(d["brand"]) != norm(hint["merchant"]):
        return keep("brand_conflict")
    if not d["brand"] and not (
        "決済先" in hint["reasons"] or "決済後" in hint["reasons"]
    ):
        return keep("weak_evidence")
    # An exact printed pack size, revision and country are independent of the payment.
    size = re.fullmatch(r"(\d+(?:\.\d+)?)\s*(g|ml|個|包装)", norm(d["spec"]))
    if not size or unit(d["unit"]) != size[2] or d["amount"] != float(size[1]):
        return keep("unverified_size")
    # Never pick between identical SKUs of competing brands by payment alone.
    pool = [
        m
        for m in masters
        if m.get("ブランド")
        and norm(m["料理名"]) == norm(d["name"])
        and trusted(m, dict(d, brand=m["ブランド"]), hosts)
        and m["基準量"] == d["basis"]
    ]
    if not d["brand"] and len({norm(m["ブランド"]) for m in pool}) != 1:
        return keep("ambiguous_product")
    match = [m for m in pool if norm(m["ブランド"]) == norm(hint["merchant"])]
    own = [m for m in match if m["根拠"] == "本人"]
    match = own or match
    if len(match) != 1:
        return keep("no_unique_product")
    m = match[0]
    if any(
        d["label"][k] is not None and m[k] is not None and d["label"][k] != m[k]
        for k in KEYS
    ):
        return keep("label_conflict")
    if not any(m[k] is not None and d["label"][k] is None for k in KEYS):
        return keep("no_missing_value")
    chosen = resolve(dict(d, brand=hint["merchant"]), match, hosts)
    return {
        "before": baseline,
        "after": total([chosen]),
        "accepted": True,
        "reason": "exact_product",
        "sources": chosen["根拠"],
    }
