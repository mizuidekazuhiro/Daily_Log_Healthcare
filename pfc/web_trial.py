"""Fixed public inputs, an existing ledger, and isolated rows in the TEST database."""

import uuid
from datetime import date, timedelta

from domain import KEYS, require, resolve, validate
from history import Products
from intake import digest, now
from notion import Notion, equals, uid
from public_index import public_query
from web_search import terms

SAMPLES = {
    "sej": (
        "セブン‐イレブン",
        "手巻おにぎり ツナマヨネーズ",
        "1個",
        "個",
        "手巻おにぎり 辛子明太子",
    ),
    "matsuya": ("松屋", "牛めし", "並盛", "食", "ネギたっぷり旨辛ネギたま牛めし"),
}


class WebTrial:
    ns = "web-trial:"
    context = None
    masters = ()
    clock = staticmethod(now)

    def __init__(self, j, settings, test, sample):
        require(
            settings["mode"] == "OFF"
            and settings["environment"] == "test"
            and settings["trial"] is True
            and settings["paid"] is False,
            "offline_test",
        )
        require(
            test["mode"] == "SHADOW"
            and test["environment"] == "test"
            and test["paid"] is False
            and test["trial"] is True
            and digest(
                "".join(
                    uid(test[k]) for k in ("parent", "master_db", "log_db")
                ).encode()
            )
            == "be40d880aaf673e051d3b5f214de4a128b090004d131f79896db46aad3fdc45c",
            "test_target",
        )
        self.j = j
        self.n = self
        self.db = Notion(test)
        self.db.verify()
        self.c = dict(
            test,
            web_search=True,
            catalog_search=True,
            paid=False,
            official_hosts=["www.sej.co.jp", "www.matsuyafoods.co.jp"],
            monthly_yen=min(settings["monthly_yen"], test["monthly_yen"]),
            trial_yen=min(settings["trial_yen"], test["trial_yen"]),
        )
        brand, name, spec, u, self.other = SAMPLES[sample]
        self.d = {
            "name": name,
            "brand": brand,
            "country": "JP",
            "spec": spec,
            "version": "",
            "unit": u,
            "amount": 1,
            "fraction": 1,
            "basis": 1,
            "stage": "",
            "part_of": "",
            "uncertain": False,
            "label": dict.fromkeys(KEYS),
            "estimate": dict.fromkeys(KEYS, 0),
        }
        validate({"dishes": [self.d]})
        self.key = self.ns + sample
        if not j.get(self.key):
            j.set(self.key, "web-test-" + uuid.uuid4().hex)
        self.ref = j.get(self.key)
        self.h = digest(self.ref.encode())
        self.event = self.ns + "public-search:" + self.h

    def history(self, d):
        if self.initial or not self.j.get(self.ref + "-1"):
            return []
        return self.db.records(
            {
                "and": [
                    equals("明細ID", "rich_text", self.ref + "-1"),
                    equals("料理名", "title", d["name"]),
                    equals("規格", "rich_text", d["spec"]),
                ]
            }
        )

    def known(self, row):
        return (
            self.j.get(self.ref + "-1") == row["id"]
            and row["明細ID"] == self.ref + "-1"
        )

    def classify(self, d, h):
        self.stats = {}
        self.initial = h == self.h
        return Products(self, h, None).line(d, resolve(d, [], []))

    def store(self, line, index):
        lid = self.ref + "-" + str(index)
        at = f"2096-06-{22 + index:02}T12:00:00+09:00"
        line.update(
            食事日時=at,
            写真ID=lid,
            明細ID=lid,
            明細数=1,
            理由="公開名の検索試験・日次集計外",
            修正保護=True,
        )
        line["取込情報"] = "WEB TEST" + line["取込情報"]
        require(self.j.get(lid) != "posting", "creation_unknown")
        if not self.j.get(lid):
            require(
                not self.db.records(equals("明細ID", "rich_text", lid)), "foreign_row"
            )
            self.j.set(lid, "posting")
            created = self.db.insert(line)
            self.j.set(lid, created["id"])
        rows = self.db.records(equals("明細ID", "rich_text", lid))
        require(len(rows) == 1 and rows[0]["id"] == self.j.get(lid), "readback")
        row = rows[0]
        require(
            not row["集計日"]
            and row["食事日時"].startswith(at[:10])
            and all(row[k] == v for k, v in line.items() if k != "食事日時")
            and all(
                row[k] == line["基準" + k] * line["倍率"] and row["修正" + k] is None
                for k in KEYS
            ),
            "test_mismatch",
        )
        return {k: row[k] for k in KEYS}

    def check_history(self):
        """Read the two pre-existing test rows. Only age the reuse decision."""
        require(self.c["web_search"] and self.c["catalog_search"], "search_disabled")
        source = []
        for i in ("1", "2"):
            key = self.ref + "-" + i
            rows = self.db.records(equals("明細ID", "rich_text", key))
            require(
                len(rows) == 1
                and rows[0]["id"] == self.j.get(key)
                and not rows[0]["集計日"]
                and rows[0]["修正保護"]
                and rows[0]["料理名"] == self.d["name"]
                and rows[0]["規格"] == self.d["spec"]
                and rows[0]["状態"] == "採用"
                and rows[0]["倍率"] == (1 if i == "1" else 0.5)
                and all(
                    rows[0]["修正" + k] is None
                    and rows[0][k] == rows[0]["基準" + k] * rows[0]["倍率"]
                    for k in KEYS
                ),
                "test_readback",
            )
            source.append(rows[0])
        first, half = source
        checked = date.fromisoformat(first["確認日"])
        require(all(first[k] / 2 == half[k] for k in KEYS), "test_fraction")
        checks = {}
        for days, changed in [
            (0, False),
            (7, False),
            (29, False),
            (30, False),
            (7, True),
        ]:
            self.history_day = checked + timedelta(days=days)
            label = "spec" if changed else str(days)
            d = dict(self.d, fraction=0.5)
            if changed:
                d["spec"] = "大盛" if d["spec"] == "並盛" else "2個"
            key = digest(
                (
                    self.ref + "-audit-" + label + "-" + self.clock().date().isoformat()
                ).encode()
            )
            row = self.classify(d, key)
            use = days < 30 and not changed
            require(
                self.stats.get("history_hits", 0) == int(use)
                and not self.stats.get("product_skips"),
                "history_mismatch",
            )
            if use:
                require(
                    not self.stats.get("web_requests")
                    and not self.stats.get("catalog_searches")
                    and row["出典URL"] == first["出典URL"]
                    and all(row["基準" + k] * row["倍率"] == half[k] for k in KEYS),
                    "additional_search",
                )
            else:
                require(
                    not self.stats.get("official_snapshot")
                    and (
                        self.stats.get("web_requests") == 1
                        or self.stats.get("previous_web_result")
                        or self.stats.get("web_cached_miss")
                    ),
                    "recheck_missing",
                )
            checks[label] = dict(self.stats, state=row["状態"])
        return {
            "search_enabled": True,
            "checks": checks,
            "half": {k: half[k] for k in KEYS},
            "charges": self.j.charges(),
        }

    def run(self, record, index_query=False, index_text=None):
        if index_query:
            return {
                "query": public_query(terms(self.c, self.d)),
                "mode": "public-index",
            }
        self.index_text = index_text
        agent = self.ns + "agent-index:" + self.h
        if index_text is not None or (record and self.j.get(agent, {}).get("fact")):
            self.event = agent
            self.index_text = index_text or ""
        if record:
            require(self.j.get(self.event, {}).get("fact"), "unverified")
        line = self.classify(self.d, self.h)
        ev = self.j.get(self.event, {})
        result = {k: v for k, v in ev.items() if k not in ("audit", "identity")}
        if self.stats.get("official_snapshot"):
            result = {
                "status": "local_official",
                "source": line["出典URL"],
                "checked": line["確認日"],
                "values": {k: line["基準" + k] for k in KEYS},
            }
        result.update(stats=self.stats, charges=self.j.charges())
        if not record:
            return result
        require(
            line["状態"] == "採用" and line["出典URL"] and "推定" not in line["根拠"],
            "no_official",
        )

        first = self.store(line, 1)
        second = self.classify(
            dict(self.d, fraction=0.5), digest((self.ref + "-2").encode())
        )
        require(
            self.stats.get("history_hits") == 1
            and second["出典URL"] == line["出典URL"]
            and not self.stats.get("web_requests")
            and not self.stats.get("catalog_searches"),
            "history_failure",
        )
        half = self.store(second, 2)
        require(all(half[k] == first[k] / 2 for k in KEYS), "half_failure")
        self.c["web_search"] = False
        self.c["catalog_search"] = False
        other = self.classify(
            dict(self.d, name=self.other), digest((self.ref + "-other").encode())
        )
        require(
            not self.stats.get("history_hits")
            and other["状態"] == "暫定"
            and not other["出典URL"],
            "wrong_product",
        )
        result.update(
            first=first,
            half=half,
            history_hits=1,
            additional_searches=0,
            other_reused=False,
        )
        if not self.j.get(self.ref + "-proof"):
            self.j.set(self.ref + "-proof", result)
        return result
