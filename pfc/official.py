"""Opt-in, zero-cost provider contract. No network provider is installed."""

import re
from datetime import timedelta

from domain import KEYS, MAX, Hold, num, require, source_ok, trusted, unit
from intake import digest, dump, now


class Official:
    """One instance per photo. Cache only validated public fields or a miss."""

    def __init__(self, journal, provider, *, enabled=False, clock=now):
        self.j = journal
        self.provider = provider
        self.enabled = enabled
        self.clock = clock
        self.called = False

    def for_store(self, d, hosts, hint, shop, photo_key):
        """Mock-only. No transaction or observed free text crosses this boundary."""
        if (
            not self.enabled
            or not hint
            or not photo_key
            or shop.get("variable")
            or not shop.get("branch")
            or not source_ok(shop.get("url"), shop.get("checked"), hosts)
            or not any(v is None for v in d["label"].values())
        ):
            return None
        if (
            hint["candidate"] != shop["brand"] + " " + shop["branch"]
            or d["brand"] != shop["brand"]
        ):
            return None
        if d["name"] not in shop["items"] or d["spec"] not in shop.get("sizes", []):
            return None
        # Send only reviewed public strings, never OCR, GPS, amount or image ID.
        public = {
            k: v
            for k, v in (
                ("brand", shop["brand"]),
                ("branch", shop["branch"]),
                ("name", next(x for x in shop["items"] if x == d["name"])),
                ("spec", next(x for x in shop["sizes"] if x == d["spec"])),
            )
        }
        if not all(
            re.fullmatch(r"[\wァ-ヶー一-龥ぁ-ん ]{1,50}", v)
            and not re.search(r"\d{6,}", v)
            for v in public.values()
        ):
            return None
        return self._lookup(d, hosts, public, photo_key, shop["url"])

    def __call__(self, d, hosts):
        return self._lookup(d, hosts, None, None)

    def _lookup(self, d, hosts, public, photo_key, store_url=None):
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
        key = "mock-official:" + digest(
            dump([product, public, store_url, sorted(hosts)]).encode()
        )
        try:
            at = self.clock()
            cache = self.j.get(key)
            if cache and cache["expires"] > at.isoformat():
                hit = cache["hit"]
                return (
                    hit
                    if hit
                    and trusted(hit, d, hosts)
                    and (not public or hit["基準量"] == d["basis"])
                    else None
                )
            if self.called:
                return None
            if public:
                action = "mock-menu-action:" + digest(photo_key.encode())
                if self.j.get(action):
                    return None
                self.j.set(action, True)
            self.called = True
            item = self.provider.lookup(public or product, tuple(hosts))
            hit = None
            if item and public and not any(item.get(k) is not None for k in KEYS):
                item = None
            if item and public:
                require(
                    item.get("store_url") == store_url and item.get("url") != store_url
                )
                require(
                    item["branch"] == public["branch"] and item["basis"] == d["basis"]
                )
                require(
                    item.get("variable") is False and item.get("customized") is False
                )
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
                    if public:
                        hit["店舗URL"] = store_url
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
