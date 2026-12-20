"""Synthetic transport, local meal records and a disposable journal only."""

import unittest
from datetime import timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from catalog_search import INDEX, MCD, NISSIN
from domain import KEYS, Hold, resolve, total
from history import Products
from intake import Journal, dump, now
from notion import Notion
from pipeline import Pipeline
from public_trial import PublicTrial
from test_meal import CFG, Box, Fake, T, answer, bento, dish, image

TABLE = """<table><th>1食当たり商品名エネルギーkcalたんぱく質g脂質g飽和脂肪酸g炭水化物g糖類g食塩相当量g備考</th>
<tr data-kind='バーガー'><td><a href='/products/123/'>試作バーガー®</a></td>
<td>400</td><td>20</td><td>15</td><td>7</td><td>42</td><td>5</td><td>1</td><td></td></tr></table>"""
LIST = '<a href="/jp/product/items/1234/" class="CardProducts__link"><div class="CardProducts__title">試作麺</div></a>'
DETAIL = """<h1>試作麺</h1>栄養成分表示　[1食 (80g) 当たり]<table class="Table nutrition">
<th> 熱量 </th><td>320kcal</td><th> たんぱく質 </th><td>10g</td></table>"""


def product(**kw):
    return dish(
        "試作バーガー",
        **dict(
            {"brand": "マクドナルド", "country": "JP", "spec": "1個", "unit": "個"},
            **kw,
        ),
    )


def response(html):
    r = MagicMock()
    r.__enter__.return_value = r
    r.headers = {"Content-Type": "text/html"}
    r.raw.read.return_value = html.encode()
    return r


class History(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(TemporaryDirectory()))
        self.j = Journal(root / "db", initialize=True)
        self.addCleanup(self.j.db.close)
        self.t = now()
        self.cfg = dict(
            CFG,
            mode="SHADOW",
            environment="test",
            trial=True,
            paid=False,
            catalog_search=True,
            official_hosts=[MCD, NISSIN],
        )
        self.p = PublicTrial(self.j, self.cfg)
        self.p.c = self.cfg
        self.p.clock = lambda: self.t
        self.p.stats = {}
        self.get = self.enterContext(
            patch("catalog_search.request", return_value=response(TABLE))
        )
        block = self.enterContext(
            patch("requests.Session.request", side_effect=AssertionError)
        )
        self.addCleanup(block.assert_not_called)

    def line(self, d, h="a"):
        return Products(self.p, h, (self.t, "EXIF", {})).line(
            d, resolve(d, self.p.masters, self.cfg["official_hosts"])
        )

    def save(self, row):
        self.j.set(self.p.key, dict(row, 明細ID=self.p.key))

    def test_before_call_and_privacy(self):
        def inspect(method, url, **opts):
            self.assertEqual((method, url), ("GET", INDEX[MCD]))
            self.assertEqual(set(opts), {"timeout", "stream"})
            event = self.j.get(self.j.keys("catalog-action:")[0])
            self.assertEqual((event["status"], event["max_microyen"]), ("reserved", 0))
            return response(TABLE)

        self.get.side_effect = inspect
        self.assertEqual(self.line(product())["基準Carb"], 42)
        self.line(product(), "a")
        self.assertEqual(self.get.call_count, 1)

    def test_history_not_previous_correction(self):
        row = self.line(product(fraction=0.25))
        self.save(dict(row, 倍率=0, 修正Kcal=0, 修正Protein=80, 修正保護=True))
        got = self.line(product(amount=2, fraction=0.5), "b")
        self.assertEqual(tuple(total([got]).values()), (400, 20, 15, 42))
        self.assertEqual(self.get.call_count, 1)
        self.assertEqual(self.p.stats["history_hits"], 1)
        self.save(dict(row, 基準Kcal=321))
        self.line(product(), "c")
        self.assertEqual(self.get.call_count, 2)

    def test_label_scaling_and_estimate_excluded(self):
        d = product(
            brand="架空",
            unit="g",
            spec="150g",
            basis=100,
            amount=150,
            label=dict.fromkeys(KEYS) | {"Kcal": 200, "Fat": 0},
        )
        self.save(self.line(d))
        got = self.line(
            dict(
                d,
                basis=150,
                label=dict.fromkeys(KEYS),
                estimate=dict.fromkeys(KEYS, 11),
            )
        )
        self.assertEqual(tuple(total([got]).values()), (300, 11, 0, 11))
        self.assertIn("Protein=推定", got["根拠"])
        self.get.assert_not_called()

    def test_full_label_no_search_and_expiry(self):
        label = dict.fromkeys(KEYS, 1)
        row = self.line(product(label=label))
        self.save(row)
        self.assertEqual(self.line(product())["基準Kcal"], 1)
        self.get.assert_not_called()
        for step in (7, 23, 59):
            self.t += timedelta(days=step)
            self.assertEqual(self.line(product())["基準Kcal"], 1)
        self.get.assert_not_called()
        self.t += timedelta(days=1)
        self.assertEqual(self.line(product())["基準Kcal"], 400)

    def test_changed_pack_miss_and_recovery(self):
        self.save(self.line(product()))
        for h in ("b", "c"):
            self.assertEqual(self.line(product(spec="セット"), h)["状態"], "暫定")
        self.assertEqual(self.get.call_count, 2)
        self.t += timedelta(hours=25)
        self.line(product(spec="セット"), "d")
        self.assertEqual(self.get.call_count, 3)

    def test_renewal_blocks_previous(self):
        self.save(self.line(product()))
        self.assertEqual(
            self.line(product(version="改訂疑い", unit="食", stage="調理済み"), "b")[
                "状態"
            ],
            "暫定",
        )
        self.cfg["catalog_search"] = False
        self.assertEqual(self.line(product(), "c")["状態"], "暫定")
        self.assertEqual(self.get.call_count, 2)

    def test_partial_label_conflict_and_no_budget(self):
        self.p.masters = [
            dict(
                bento(),
                料理名="試作バーガー",
                ブランド="マクドナルド",
                規格="1個",
                単位="個",
                版="123",
                国="JP",
                根拠="公式",
                出典URL=INDEX[MCD],
                確認日=self.t.date().isoformat(),
            )
        ]
        self.cfg["trial_yen"] = 0
        got = self.line(
            product(version="123", label=dict.fromkeys(KEYS) | {"Kcal": 300})
        )
        self.assertEqual(got["状態"], "暫定")
        self.assertEqual(got["基準Kcal"], 300)
        self.assertNotIn("公式", got["根拠"])
        self.assertIn("取込情報", got)
        self.get.assert_not_called()

    def test_partial_history_survives_conflict_and_limits(self):
        self.cfg["catalog_search"] = False
        self.save(self.line(product(label=dict.fromkeys(KEYS) | {"Fat": 1})))
        self.cfg["catalog_search"] = True
        self.assertEqual(self.line(product(), "b")["基準Fat"], 1)
        self.cfg["monthly_yen"] = 0
        self.assertEqual(self.line(product(), "c")["基準Fat"], 1)
        self.assertEqual(self.get.call_count, 1)

    def test_pending_trial_and_month_limit(self):
        with self.j.db:
            self.j.db.execute(
                "insert into costs(id,month,reserved) values('trial:old','2020-01',30000000)"
            )
        self.assertEqual(self.line(product())["状態"], "暫定")
        with self.j.db:
            self.j.db.execute("update costs set paid=reserved")
        self.assertEqual(self.line(product())["状態"], "暫定")
        self.cfg.update(mode="LIVE", monthly_yen=5)
        with self.j.db:
            self.j.db.execute("update costs set month=?", (self.t.strftime("%Y-%m"),))
        self.assertEqual(self.line(product())["状態"], "暫定")
        self.get.assert_not_called()

    def test_invalid_page_never_promoted(self):
        for i, html in enumerate(
            (
                TABLE * 2,
                TABLE.replace("炭水化物", "糖質"),
                TABLE.replace("400", "-100"),
                "<h1>試作バーガー</h1>",
            )
        ):
            self.get.return_value = response(html)
            self.assertEqual(self.line(product(version=str(i)), str(i))["状態"], "暫定")

    def test_noodles_and_pack(self):
        d = dish(
            "試作麺",
            brand="日清食品",
            spec="80g",
            country="JP",
            unit="g",
            amount=40,
            basis=40,
            stage="調理前",
        )
        self.get.side_effect = [response(x) for x in [LIST, DETAIL] * 3]
        got = self.line(d)
        self.assertEqual(total([got])["Kcal"], 160)
        self.assertIn("Fat=推定", got["根拠"])
        for u in ("包装", "個"):
            self.assertFalse(
                self.line(dict(d, unit=u, amount=1, basis=1), u)["出典URL"]
            )

    def test_context_requires_independent_sku(self):
        self.p.context = SimpleNamespace(
            options={"shops": [{"brand": "マクドナルド", "items": ["試作バーガー"]}]},
            load=lambda *_: {
                "expenses": [
                    {
                        "Merchant": "マクドナルド",
                        "Date": self.t.isoformat(),
                        "FamilyCard": False,
                        "Status": "paid",
                    }
                ]
            },
        )
        self.assertEqual(self.line(product(brand=""))["状態"], "暫定")
        self.assertEqual(
            self.line(product(brand="", version="456"), "b")["状態"], "暫定"
        )
        self.assertEqual(
            self.line(product(brand="", version="123"), "c")["状態"], "採用"
        )
        self.assertEqual(self.get.call_count, 2)

    def test_scoped_notion_query(self):
        n = Notion.__new__(Notion)
        n.c = {"log": "a" * 32}
        n.call = MagicMock(return_value={"results": []})
        self.assertEqual(n.history(product()), [])
        path, body = n.call.call_args.args
        self.assertEqual(path, "data_sources/" + "a" * 32 + "/query")
        self.assertEqual(body["page_size"], 20)
        self.assertEqual(
            [x["property"] for x in body["filter"]["and"]], ["料理名", "規格"]
        )

    def test_pipeline_write_resume_and_new_photo(self):
        n = Fake()
        n.history = lambda _: n.rows
        box = Box()
        cfg = dict(CFG, catalog_search=True, official_hosts=[MCD])
        t = T

        def infer(_):
            result = answer()
            result["output"][0]["content"][0]["text"] = dump(
                {"dishes": [product(fraction=0.5 if n.rows else 1)]}
            )
            return result

        p = Pipeline(self.j, cfg, n, lambda: t, n.send, infer)
        self.j.set("mock:LIVE:armed", CFG["start_at"])
        box.add()
        self.assertEqual(p.run(box), [])
        self.assertIn(" / pfc1=", n.rows[0]["取込情報"])
        n.rows[0].update(倍率=0.2, 修正Kcal=0)
        t += timedelta(hours=2)
        box.add("next", t, image(color="blue"))
        with patch("domain.datetime", wraps=type(t)) as dt:
            dt.now.return_value = t
            self.assertEqual(p.run(box), [])
        self.assertEqual(self.get.call_count, 1)
        self.assertEqual(len(n.rows), 2)
        self.assertEqual(total([n.rows[1]])["Kcal"], 200)

    def test_legacy_label_requires_snapshot_and_observation(self):
        d = product(label=dict.fromkeys(KEYS, 8))
        row = dict(
            resolve(d, [], []),
            写真ID="legacy",
            明細ID="legacy-0",
            食事日時=self.t.isoformat(),
            取込情報="EXIF",
        )
        self.p.ns = "LIVE:"
        self.j.set("LIVE:snapshot:legacy", [row])
        self.p.known = lambda _: True
        self.p.history = lambda _: [dict(row, 修正Kcal=0, 倍率=0.1)]
        self.cfg["catalog_search"] = False
        self.assertEqual(self.line(product())["状態"], "暫定")
        with patch.object(self.j, "cached", return_value=[d]) as cached:
            self.assertEqual(self.line(product())["基準Kcal"], 8)
            cached.assert_called_once_with("live:legacy")
        self.get.assert_not_called()

    def test_conflict_only_suppresses_identical_evidence(self):
        bad = product(label=dict.fromkeys(KEYS) | {"Kcal": 321})
        self.assertEqual(self.line(bad)["状態"], "暫定")
        self.assertEqual(self.line(bad, "b")["基準Kcal"], 321)
        self.assertEqual(self.get.call_count, 1)
        self.assertEqual(self.line(product(), "c")["状態"], "採用")
        self.assertEqual(self.get.call_count, 2)

    def test_public_trial_forbidden_with_paid_or_live(self):
        for cfg in (
            dict(self.cfg, paid=True),
            dict(self.cfg, mode="LIVE"),
            dict(self.cfg, trial=False),
        ):
            with self.assertRaises(Hold):
                PublicTrial(self.j, cfg)
        self.get.assert_not_called()

    def test_mixed_observation_dates_survive_reuse(self):
        t = self.t
        row = self.line(product(label=dict.fromkeys(KEYS) | {"Fat": 15}))
        self.save(row)
        self.t = t + timedelta(days=29)
        keep = self.line(product(), "second")
        self.assertEqual(self.get.call_count, 1)
        self.assertEqual(keep["確認日"], t.date().isoformat())
        self.save(keep)
        self.t = t + timedelta(days=30)
        self.cfg["catalog_search"] = False
        mixed = self.line(product(), "third")
        self.assertIn("Kcal=推定", mixed["根拠"])
        self.assertIn("Fat=表示", mixed["根拠"])
        self.assertIsNone(mixed["出典URL"])
        self.save(mixed)
        self.t = t + timedelta(days=90)
        self.assertNotIn("表示", self.line(product(), "fourth")["根拠"])
        self.cfg["catalog_search"] = True
        self.assertEqual(self.line(product())["状態"], "暫定")

    def test_full_conflict_invalidates_earlier_generation(self):
        self.save(self.line(product()))
        self.line(product(brand="マック", label=dict.fromkeys(KEYS, 1)), "new")
        self.cfg["catalog_search"] = False
        self.assertEqual(self.line(product(), "retry")["状態"], "暫定")

    def test_unlimited_personal_master_after_renewal(self):
        self.p.masters = [
            dict(
                bento(),
                料理名="試作バーガー",
                ブランド="マクドナルド",
                規格="1個",
                単位="個",
                版="123",
                国="JP",
                確認日="2000-01-01",
            )
        ]
        self.cfg["catalog_search"] = False
        self.line(product(version="改訂疑い"))
        own = self.line(product(version="123"), "a2")
        self.assertIn("Kcal=本人", own["根拠"])
        self.assertEqual(own["基準Kcal"], 550)
        self.save(dict(own, 倍率=0.1, 修正Kcal=0, 修正保護=True))
        saved, self.p.masters = self.p.masters, []
        self.t += timedelta(days=400)
        replay = self.line(product(version="123", fraction=0.5), "next")
        self.assertEqual(total([replay])["Kcal"], 275)
        self.assertIn("Kcal=本人", replay["根拠"])
        self.assertNotIn("Kcal=本人", self.line(product(version="124"))["根拠"])
        self.p.masters = saved
        self.j.set(self.p.key, None)
        self.p.masters[0].update(根拠="公式", 出典URL=INDEX[MCD])
        self.assertEqual(self.line(product(version="123"), "a3")["状態"], "暫定")
