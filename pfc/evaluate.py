"""Local evaluation of a single saved response. Never send reference values."""

import re

from domain import KEYS, MAX, norm, num, require, unit
from pipeline import classify_dishes


def validate_reference(ref, *, paid=False):
    require(
        isinstance(ref, dict)
        and re.fullmatch("[0-9a-f]{64}", ref["image_id"])
        and ref["kind"] in ("label", "weighed", "functional", "non_food")
        and type(ref["allow_external"]) is bool,
        "reference",
    )
    truth = ref.get("truth")
    if paid:
        require(ref["allow_external"] and truth is not None, "approval")
    if truth is None:
        return
    require(
        isinstance(truth, list) and (bool(truth) != (ref["kind"] == "non_food")),
        "reference",
    )
    for t in truth:
        require(
            norm(t["name"])
            and t["evidence"]
            and t["unit"]
            and all(isinstance(v, str) for v in t.get("aliases", [])),
            "reference",
        )
        if t["amount"] is not None:
            num(t["amount"], positive=True)
        for k in KEYS:
            if t[k] is not None:
                num(t[k], MAX[k])
        if paid:
            require(any(t[k] is not None for k in KEYS), "missing_truth")


def compatible(d, t):
    return norm(d["name"]) in {
        norm(v) for v in [t["name"], *t.get("aliases", [])]
    } and all(
        not t.get(k) or norm(d[k]) == norm(t[k])
        for k in ("brand", "spec", "country", "version", "stage")
    )


def compare(dishes, rows, truth, *, raw=False):
    details = []
    unused = set(range(len(truth or [])))
    master_n = missed_master = wrong_master = 0
    errors = {k: [] for k in KEYS}
    for i, (d, r) in enumerate(zip(dishes, rows, strict=True)):
        # AI baseline uses only the visible label or the model's own estimate.
        frac = 1 if raw else d["fraction"]
        values = {k: r["基準" + k] * r["倍率"] for k in KEYS}
        amount = d["amount"] * frac
        result = {
            "index": i,
            "amount": amount,
            "unit": d["unit"],
            "fraction": frac,
            "values": values,
            "evidence": r["根拠"],
            "provisional": r["状態"] == "暫定",
            "master": bool(r.get("Master")),
        }
        if raw:
            result["label"] = d["label"]
            result["label_basis"] = d["basis"]
        details.append(result)
        if truth is None:
            continue
        candidates = [x for x in unused if compatible(d, truth[x])]
        if len(candidates) != 1:
            result["match"] = "ambiguous" if candidates else "extra"
            continue
        pos = candidates[0]
        t = truth[pos]
        unused.remove(pos)
        result["truth_index"] = pos
        result["match"] = "matched"
        if not raw and "master_id" in t:
            master_n += 1
        if not raw and "master_id" in t and t["master_id"] != r.get("Master"):
            if r.get("Master"):
                wrong_master += 1
            else:
                missed_master += 1
        result["amount_delta"] = (
            amount - t["amount"]
            if t["amount"] is not None and unit(t["unit"]) == unit(d["unit"])
            else None
        )
        if raw and t.get("label"):
            comparable = t.get("label_basis") == d["basis"] and unit(t["unit"]) == unit(
                d["unit"]
            )
            result["label_match"] = {
                k: bool(comparable and d["label"][k] == num(v, MAX[k]))
                for k, v in t["label"].items()
                if v is not None
            }
        delta = {k: values[k] - t[k] for k in KEYS if t[k] is not None}
        result["delta"] = delta
        result["abs_kcal"] = abs(delta["Kcal"]) if "Kcal" in delta else None
        result["percent"] = {k: 100 * v / t[k] for k, v in delta.items() if t[k] != 0}
        for k, v in delta.items():
            errors[k].append(abs(v))
    out = {"detected": len(dishes), "details": details}
    if truth is not None:
        out.update(
            missed=len(unused),
            unmatched=len(dishes) - len(truth) + len(unused),
            matched=len(truth) - len(unused),
            master_count=master_n,
            wrong_master=wrong_master if master_n else None,
            missed_master=missed_master if master_n else None,
            sample_counts={k: len(v) for k, v in errors.items()},
            mean_absolute_error={
                k: sum(v) / len(v) if v else None for k, v in errors.items()
            },
        )
    return out


def evaluate(dishes, masters, hosts, ref):
    validate_reference(ref)
    truth = ref.get("truth")
    baseline = classify_dishes([dict(d, fraction=1) for d in dishes], [], [])
    final = classify_dishes(dishes, masters, hosts)
    return {
        "kind": ref["kind"],
        "images": 1,
        "ground_truth": truth is not None,
        "ai": compare(dishes, baseline, truth, raw=True),
        "final": compare(dishes, final, truth),
        "additional_api_calls": 0,
    }


def replay(j, ref, masters, hosts, *, legacy=False):
    validate_reference(ref)
    h = ref["image_id"]
    key = h if legacy else "trial:" + h
    dishes = j.cached(key)
    require(dishes is not None, "no_saved_response")
    result = evaluate(dishes, masters, hosts, ref)
    owner = j.owner(key)
    paid = j.db.execute("select paid from costs where id=?", (owner,)).fetchone()[0]
    result.update(
        origin="unverified_legacy" if legacy else "trial",
        usage_estimate_microyen=paid if owner == key else 0,
        series_shared_cost=owner != key,
        observation_flags=j.get("group_notes:" + key, {}),
        ledger=j.charges(),
        resends=j.get("trial_replays:" + h, 0),
    )
    return result
