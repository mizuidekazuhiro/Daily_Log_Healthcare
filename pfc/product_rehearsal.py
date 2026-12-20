"""Score frozen, independent synthetic examples only after making every prediction."""

from domain import KEYS, resolve, validate
from holdouts import answers, inputs
from products import catalog, proposal
from store_match import rank
from test_meal import T

MODES = ("photo", "expenses", "locations", "official")


def predict(example, d, mode):
    data = example["data"]
    if mode == "photo":
        data = {}
    elif mode == "expenses":
        data = {"expenses": data.get("expenses", [])}
    hosts = ["example.org"]
    masters = example["masters"]
    line = resolve(d, masters, hosts)
    shops = catalog(example["shops"], masters, hosts)
    hint = rank(d, shops, T, "EXIF", data)
    result = proposal(
        d,
        line,
        hint,
        shops,
        masters,
        hosts,
        enabled=mode == "official",
        shared=bool(data.get("shared")),
    )
    result["merchant"] = hint["merchant"] if hint else None
    result["branch"] = (
        hint["candidate"][len(hint["merchant"]) :].strip() or None if hint else None
    )
    return result


def compare():
    predictions = {mode: {} for mode in MODES}
    for example in inputs():
        d = validate({"dishes": [example["dish"]]})[0]
        for mode in MODES:
            predictions[mode][example["tag"]] = predict(example, d, mode)
    truth = answers()
    report = {}
    for mode, results in predictions.items():
        metrics = {
            k: 0 for k in ("improved", "worse", "same", "overwrites", "accepted")
        }
        errors = {k: [] for k in KEYS}
        for field in ("merchant", "branch"):
            count = {"correct": 0, "wrong": 0, "unknown": 0, "unscored": 0}
            for tag, r in results.items():
                if not truth[tag][field]:
                    count["unscored"] += 1
                elif not r[field]:
                    count["unknown"] += 1
                elif (
                    r[field] != truth[tag][field]
                    or r["merchant"] != truth[tag]["merchant"]
                ):
                    count["wrong"] += 1
                else:
                    count["correct"] += 1
            metrics[field] = count
        for tag, r in results.items():
            target = truth[tag]["values"]
            metrics["accepted"] += int(r["accepted"])
            if r["before"] != r["after"] and truth[tag]["protected"]:
                metrics["overwrites"] += 1
            if target is None:
                continue
            differences = []
            for k, v in zip(KEYS, target, strict=True):
                if v is not None:
                    error = abs(r["after"][k] - v)
                    errors[k].append(error)
                    differences.append(error - abs(r["before"][k] - v))
            # Conservative: any nutrient made worse counts as a deterioration.
            if differences:
                metrics[
                    "worse"
                    if max(differences) > 0
                    else "improved"
                    if min(differences) < 0
                    else "same"
                ] += 1
        metrics.update(
            mae={
                k: round(sum(v) / len(v), 4) if v else None for k, v in errors.items()
            },
            sample_counts={k: len(v) for k, v in errors.items()},
            additional_ai_calls=0,
            additional_yen=0,
        )
        report[mode] = metrics
    return {
        "synthetic": True,
        "conditions": report,
        "decisions": {t: r["reason"] for t, r in predictions["official"].items()},
    }
