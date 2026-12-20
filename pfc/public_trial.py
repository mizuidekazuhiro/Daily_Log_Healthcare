"""One public, text-only acceptance run. No Notion, Dropbox or inference."""

import uuid

from catalog_search import MCD, NISSIN
from domain import KEYS, require, resolve, validate
from history import Products
from intake import now


class PublicTrial:
    context = None
    masters = ()
    clock = staticmethod(now)

    def __init__(self, j, cfg):
        require(
            cfg["mode"] in ("OFF", "SHADOW")
            and cfg["environment"] == "test"
            and cfg.get("paid") is False
            and cfg.get("trial") is True,
            "trial_only",
        )
        self.ns = "public-trial:"
        self.j = j
        self.n = self
        self.c = dict(cfg, catalog_search=True, official_hosts=[MCD, NISSIN])
        self.key = self.ns + "meal:" + uuid.uuid4().hex

    def history(self, d):
        return [self.j.get(self.key)] if self.j.get(self.key) else []

    def known(self, row):
        return row.get("明細ID") == self.key

    def meal(self, d, suffix):
        self.stats = {}
        products = Products(self, self.key + suffix, None)
        row = products.line(d, resolve(d, [], []))
        if suffix == "first":
            self.j.set(self.key, dict(row, 明細ID=self.key))
        event = self.j.get(products.search.action)
        return {
            "searches": self.stats.get("catalog_searches", 0),
            "history": self.stats.get("history_hits", 0),
            "cost_microyen": event["paid_microyen"] if event else 0,
            "event": event,
            "cached_miss": self.stats.get("cached_miss"),
            "source": row["根拠"],
            "url": row.get("出典URL"),
            "checked": row.get("確認日"),
            "portion": row["分量"],
            "totals": {k: row["基準" + k] * row["倍率"] for k in KEYS},
        }

    def run(self, sample="burger"):
        d = {
            "name": "ビッグマック",
            "brand": "マクドナルド",
            "country": "JP",
            "spec": "1個",
            "version": "",
            "stage": "調理後",
            "unit": "個",
            "amount": 1,
            "basis": 1,
            "fraction": 1,
            "part_of": "",
            "uncertain": False,
            "label": dict.fromkeys(KEYS),
            "estimate": dict.fromkeys(KEYS, 0),
        }
        variant = "セット"
        if sample == "noodles":
            d.update(
                name="カップヌードル", brand="日清食品", spec="78g", unit="食", stage=""
            )
            variant = "100g"
        validate({"dishes": [d]})
        first = self.meal(d, "first")
        require(
            first["searches"] == 1
            and first["event"]
            and first["event"]["status"] == "hit"
            and first["event"]["fact"]["values"] == first["totals"]
            and first["event"]["pages"][-1]["url"] == first["url"]
            and "推定" not in first["source"],
            "catalog_not_verified",
        )
        half = self.meal(dict(d, fraction=0.5), "second")
        require(
            half["searches"] == 0
            and half["history"] == 1
            and half["event"] is None
            and half["url"] == first["url"]
            and all(half["totals"][k] == first["totals"][k] / 2 for k in KEYS),
            "history_error",
        )
        other = self.meal(dict(d, spec=variant), "variant")
        require(
            (
                (
                    other["event"]
                    and other["event"]["status"] == "miss"
                    and other["event"].get("reason") == "catalog_size"
                )
                or other["cached_miss"] == "catalog_size"
            )
            and not other["history"]
            and not other["url"]
            and "推定" in other["source"],
            "variant_error",
        )
        self.j.set(self.key + ":proof", {"first": first, "half": half, "other": other})
        return {
            "product": d["name"],
            "other_spec": variant,
            "first": first,
            "half": half,
            "variant": {k: v for k, v in other.items() if k != "totals"},
            "charges": self.j.charges(),
        }
