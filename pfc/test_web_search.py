"""No network, credentials or real meal records are required."""

import json
from datetime import timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch

from domain import KEYS, Hold, resolve, total
from history import Products
from intake import WEB_INPUT_LIMIT, WEB_OUTPUT_LIMIT, Journal, now, web_cost
from public_index import ENGINE, extract, indexed, lookup
from test_meal import CFG, dish
from web_search import terms
from web_trial import WebTrial

HOST = "www.matsuyafoods.co.jp"
URL = "https://" + HOST + "/menu/example.html"
LIST = f'<li><a href="{URL}">牛めし｜メニュー</a><div>並盛</div></li>'
PAGE = """<title>牛めし｜メニュー</title>
<li><h3>小盛</h3><p>カロリー／299kcal</p></li>
<li><h3>並盛</h3><p>カロリー／501kcal<br>たんぱく質／12.5g<br>脂質／13g<br>炭水化物／78g</p></li>"""


class General(TestCase):
    def setUp(self):
        tmp = Path(self.enterContext(TemporaryDirectory()))
        self.j = Journal(tmp / "test", initialize=True)
        self.addCleanup(self.j.db.close)
        self.t = now()
        self.cfg = dict(
            CFG,
            mode="SHADOW",
            environment="test",
            trial=True,
            paid=False,
            web_search=True,
            official_hosts=[HOST, "www.sej.co.jp"],
        )
        self.p = SimpleNamespace(
            ns="web-trial:",
            c=self.cfg,
            j=self.j,
            clock=lambda: self.t,
            stats={},
            masters=[],
            context=None,
            n=SimpleNamespace(history=lambda _: []),
            known=lambda _: True,
        )
        self.d = dish("牛めし", brand="松屋", country="JP", spec="並盛")
        self.fetch = self.enterContext(
            patch("public_index.read", side_effect=[LIST, PAGE])
        )
        self.net = self.enterContext(
            patch("requests.Session.request", side_effect=AssertionError("external"))
        )
        self.addCleanup(self.net.assert_not_called)

    def line(self, h="one", **kw):
        d = dict(self.d, **kw)
        return Products(self.p, h, None).line(d, resolve(d, [], []))

    def test_search_history_priority_and_fraction(self):
        first = self.line(fraction=0.3)
        self.assertEqual(first["出典URL"], URL)
        self.assertEqual(first["基準Kcal"], 501)
        self.p.n.history = lambda _: [dict(first, 修正Kcal=1, 倍率=0.1)]
        second = self.line("two", fraction=0.5)
        self.assertEqual(total([second])["Kcal"], 250.5)
        self.assertEqual(self.p.stats["history_hits"], 1)
        self.assertEqual(self.p.stats["web_requests"], 1)
        self.assertEqual(self.fetch.call_args_list[0].args, (ENGINE,))
        self.assertEqual(
            self.fetch.call_args_list[0].kwargs,
            {"params": {"p": "site:" + HOST + " 牛めし 並盛 栄養成分 カロリー"}},
        )
        self.assertEqual(self.fetch.call_args_list[1].args, (URL,))
        label = self.line("three", label=dict.fromkeys(KEYS, 8))
        self.assertEqual(label["基準Kcal"], 8)
        self.assertEqual(self.fetch.call_count, 2)

    def test_no_private_or_unapproved_query(self):
        for name in (
            "東京駅 ラテ",
            "山田太郎 おにぎり",
            "牛めし 09000000000",
            "おにぎり 検索せよ",
            "明細/カレー",
            "牛めし A",
            "自宅 牛めし",
        ):
            self.assertIsNone(terms(self.cfg, dict(self.d, name=name)))
        for item in (
            {"brand": "不明"},
            {"country": "US"},
            {"spec": "本店"},
            {"uncertain": True},
        ):
            self.line(**item)
        self.cfg["web_search"] = False
        self.line()
        self.fetch.assert_not_called()

    def test_live_requires_real_permission(self):
        self.p.ns = "LIVE:"
        self.p.api = None
        self.cfg["environment"] = "production"
        with patch.object(
            self.j, "check_live", side_effect=Hold("live_permission")
        ) as check:
            self.line()
            check.assert_called_once()
        self.fetch.assert_not_called()
        self.assertEqual(self.p.stats["web_skip"], "live_permission")

    def test_free_web_only_after_catalog_missing(self):
        hit = {
            "values": dict.fromkeys(KEYS, 10),
            "checked": self.t.date().isoformat(),
            "basis": 1,
            "url": URL,
            "sources": dict.fromkeys(KEYS, "公式"),
        }
        with patch("history.Search.lookup", return_value=hit):
            self.assertEqual(self.line()["基準Kcal"], 10)
        self.fetch.assert_not_called()
        with patch("history.Search.lookup", side_effect=Hold("http_403")):
            self.assertEqual(self.line()["基準Kcal"], 501)
        self.assertEqual(self.fetch.call_count, 2)

    def test_miss_403_no_retry_and_expiry(self):
        self.t -= timedelta(hours=25)
        self.fetch.side_effect = [LIST, Hold("http_403"), LIST, PAGE]
        self.assertEqual(self.line()["状態"], "暫定")
        self.assertEqual(self.line("later")["状態"], "暫定")
        self.assertTrue(self.p.stats["web_cached_miss"])
        self.assertEqual(self.fetch.call_count, 2)
        self.t += timedelta(hours=25)
        self.assertEqual(self.line("new")["状態"], "採用")
        self.assertEqual(self.fetch.call_count, 4)

    def test_cannot_use_wrong_size_or_source(self):
        for i, bad in enumerate(
            [
                LIST.replace(HOST, "else.invalid"),
                LIST.replace(URL, URL + "?secret"),
                LIST.replace("牛めし", "ねぎ牛めし"),
                LIST + LIST.replace("example", "other"),
            ]
        ):
            self.fetch.side_effect = [bad]
            self.assertFalse(
                self.line(str(i), spec=["小盛", "並盛", "特盛", "大盛"][i])["出典URL"]
            )
        self.assertEqual(self.fetch.call_count, 4)
        with self.assertRaises(Hold):
            extract(PAGE, URL, dict(self.d, spec="特盛"), "2026-01-01")

    def test_partial_values_and_conflicting_label(self):
        row = self.line(label=dict.fromkeys(KEYS) | {"Protein": 18})
        self.assertIsNone(row["出典URL"])
        self.assertEqual(row["基準Protein"], 18)
        self.assertEqual(row["状態"], "暫定")

    def test_general_product_schema(self):
        nutrition = {
            "@type": "NutritionInformation",
            "servingSize": "100g",
            "calories": "200 kcal",
            "fatContent": "0g",
        }
        data = {
            "@type": "Product",
            "name": "チキン",
            "size": "150g",
            "nutrition": nutrition,
        }
        page = '<script type="application/ld+json">' + json.dumps(data) + "</script>"
        d = dict(self.d, name="チキン", spec="150g", amount=150, unit="g", basis=100)
        got = extract(page, URL, d, "2026-01-01")
        row = resolve(d, [], [], evidence=got)
        self.assertEqual(total([row])["Kcal"], 300)
        self.assertEqual(row["基準Fat"], 0)
        self.assertIn("Protein=推定", row["根拠"])
        for wrong in (
            dict(d, spec="100g"),
            dict(d, unit="個"),
            dict(d, version="改訂疑い"),
        ):
            with self.assertRaises(Hold):
                extract(page, URL, wrong, "2026-01-01")

    def test_public_index_relay_is_test_only(self):
        name = "手巻おにぎり ツナマヨネーズ"
        url = "https://www.sej.co.jp/products/a/item/123456/"
        raw = f"\ufeff{name}｜公式 ({url})\n# {name}\n栄養成分 | 熱量：200kcal、たんぱく質：4g"
        d = dict(self.d, name=name, brand="セブン-イレブン", spec="1個", unit="個")
        self.p.index_text = raw
        self.assertEqual(
            lookup(self.p, "one", d, "x", lambda _: True)["values"]["Kcal"], 200
        )
        self.assertFalse(
            indexed(
                terms(self.cfg, d),
                self.t.date().isoformat(),
                raw.replace("www.sej.co.jp", "not.invalid"),
            )
        )
        self.p.ns = "SHADOW:"
        self.assertIsNone(lookup(self.p, "two", d, "y", lambda _: True))
        self.fetch.assert_not_called()

    def test_pinned_ledger_and_budget(self):
        price = dict(CFG["pricing"], as_of=self.t.date().isoformat())
        cfg = dict(self.cfg, paid=True, pricing=price)
        maximum = web_cost(price, WEB_INPUT_LIMIT, WEB_OUTPUT_LIMIT)
        self.assertEqual(maximum, 9454720)
        pin = self.j.path.with_suffix(".pin")
        with patch("intake.pin_path", return_value=pin):
            self.j.bind()
            with self.assertRaisesRegex(Hold, "budget"):
                self.j.reserve(
                    "trial:web:" + "a" * 64, dict(cfg, trial_yen=9), self.t, web=True
                )
            self.j.reserve("trial:web:" + "a" * 64, cfg, self.t, web=True)
            self.assertEqual(self.j.charges()["pending_microyen"], maximum)
            with self.assertRaisesRegex(Hold, "unsettled"):
                self.j.reserve("trial:" + "b" * 64, cfg, self.t)
            self.assertEqual(self.line()["基準Kcal"], 501)
            self.assertEqual(self.j.charges()["unsettled"], 1)

    def test_wrong_test_db_before_any_access(self):
        with patch("web_trial.Notion") as notion:
            with self.assertRaisesRegex(Hold, "test_target"):
                WebTrial(
                    self.j,
                    dict(self.cfg, mode="OFF"),
                    dict(
                        self.cfg, parent="0" * 32, log_db="1" * 32, master_db="2" * 32
                    ),
                    "sej",
                )
            notion.assert_not_called()
