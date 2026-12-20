"""Opt-in, zero-cost provider contract. No network provider is installed."""

from datetime import timedelta

from domain import KEYS, MAX, Hold, num, require, trusted, unit
from intake import digest, dump, now


class Official:
    """One instance per photo. Cache only validated public fields or a miss."""

    def __init__(self, journal, provider, *, enabled=False, clock=now):
        self.j = journal
        self.provider = provider
        self.enabled = enabled
        self.clock = clock
        self.called = False

    def __call__(self, d, hosts):
        keys = ("name", "brand", "spec", "country", "version", "unit", "stage")
        product = {k: d[k] for k in keys}
        if (
            not self.enabled
            or not hosts
            or d["uncertain"]
            or not all(v.strip() for k, v in product.items() if k != "stage")
            or self.provider.max_yen != 0
            or self.provider.max_actions != 1
        ):
            return None
        key = "mock-official:" + digest(dump([product, sorted(hosts)]).encode())
        try:
            at = self.clock()
            cache = self.j.get(key)
            if cache and cache["expires"] > at.isoformat():
                hit = cache["hit"]
                return hit if hit and trusted(hit, d, hosts) else None
            if self.called:
                return None
            self.called = True
            item = self.provider.lookup(product, tuple(hosts))
            hit = None
            if item:
                # Require the provider to supply evidence of the exact SKU and basis.
                require(all(item[k] == v for k, v in product.items() if k != "unit"))
                require(unit(item["unit"]) == unit(d["unit"]))
                values = {
                    k: num(item[k], MAX[k]) if item.get(k) is not None else None
                    for k in KEYS
                }
                if any(v is not None for v in values.values()):
                    hit = dict(
                        料理名=item["name"],
                        ブランド=item["brand"],
                        規格=item["spec"],
                        国=item["country"],
                        版=item["version"],
                        単位=item["unit"],
                        調理状態=item["stage"],
                        基準量=num(item["basis"], positive=True),
                        使用中=True,
                        別名="",
                        根拠="公式",
                        出典URL=item["url"],
                        確認日=item["checked"],
                        **values,
                    )
                    require(trusted(hit, d, hosts))
            self.j.set(
                key,
                {
                    "hit": hit,
                    "expires": (at + timedelta(days=7 if hit else 1)).isoformat(),
                },
            )
            return hit
        except (Hold, KeyError, ValueError, TypeError, OSError):
            return None
