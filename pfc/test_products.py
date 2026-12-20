import unittest
from datetime import timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import MagicMock, patch

from domain import Hold, resolve, total
from holdouts import inputs
from intake import Journal, digest, dump
from official import approved_page
from pipeline import Pipeline
from product_rehearsal import compare, predict
from products import catalog, proposal
from rehearsal import stability
from store_match import rank
from test_meal import Box, Fake, T
from test_trial import shadow


class ProductTest(unittest.TestCase):
    def setUp(self):
        self.j = Journal(":memory:", initialize=True)
        self.addCleanup(self.j.db.close)
        self.network = self.enterContext(
            patch("requests.Session.request", side_effect=AssertionError("external"))
        )
        self.addCleanup(self.network.assert_not_called)
        self.case = inputs()[0]

    def test_paired_inputs(self):
        result = compare()
        for mode, metrics in result["conditions"].items():
            self.assertEqual(metrics["overwrites"], 0)
            self.assertEqual(metrics["sample_counts"]["Kcal"], 7)
            self.assertEqual(metrics["additional_ai_calls"], 0)
            if mode != "official":
                self.assertEqual(metrics["accepted"], 0)
        self.assertEqual(result["conditions"]["official"]["worse"], 0)
        self.assertEqual(result["conditions"]["official"]["improved"], 1)
        self.assertNotEqual(result["decisions"]["wrong_shop"], "exact_product")

    def test_derive_without_manual_registration(self):
        case = self.case
        case["shops"] = []
        self.assertIsNone(predict(case, case["dish"], "official")["merchant"])
        case["data"]["expenses"][0]["Merchant"] = case["masters"][0]["ブランド"]
        result = predict(case, case["dish"], "official")
        self.assertTrue(result["accepted"])
        self.assertEqual(result["after"]["Kcal"], 360)
        self.assertIsNone(result["branch"])
        self.assertFalse(catalog([], case["masters"], []))

    def test_user_and_shared(self):
        ex = self.case
        d = ex["dish"]
        hint = rank(d, ex["shops"], T, "EXIF", ex["data"])
        line = resolve(d, [], [])
        for change in ({"修正保護": True}, {"修正Kcal": 0}, {"Master": "user"}):
            result = proposal(
                d,
                dict(line, **change),
                hint,
                ex["shops"],
                ex["masters"],
                ["example.org"],
            )
            self.assertFalse(result["accepted"])
        self.assertFalse(
            proposal(
                d, line, hint, ex["shops"], ex["masters"], ["example.org"], shared=True
            )["accepted"]
        )
        self.assertFalse(
            proposal(
                d,
                line,
                hint,
                ex["shops"],
                ex["masters"] + [dict(ex["masters"][0], ブランド="別社")],
                ["example.org"],
            )["accepted"]
        )

    def test_shadow_comparison_only_and_cancellation(self):
        # Simulate an existing approved trial response. No trial dispatch.
        ex = self.case
        n = Fake()
        n.m = ex["masters"][0]
        n.context_note = lambda row, before, after: n.rows[0].update(理由=after)
        b = Box()
        cfg = shadow(
            official_hosts=["example.org"],
            context={
                "enabled": True,
                "location": False,
                "shops": ex["shops"],
                "test_by_image": {},
            },
        )

        def run():
            p = Pipeline(self.j, cfg, n, lambda: T)
            self.assertEqual(p.run(b), [])
            self.assertEqual(p.stats["new_inferences"], 0)
            return p

        run()
        b.add()
        h = b.files["a"][0]["content_hash"]
        facts = ex["data"]
        cfg["context"]["test_by_image"][h] = facts
        with self.j.db:
            self.j.db.execute(
                "insert into costs(id,month,trial,paid,reserved,result) values(?,?,?,?,?,?)",
                ("trial:" + h, "2027-01", 1, 1, 2, dump([ex["dish"]])),
            )
        p = run()
        self.assertEqual(p.stats["cache_replays"], 1)
        key = p.key("comparison:" + n.rows[0]["明細ID"])
        self.assertEqual(self.j.get(key)["after"]["Kcal"], 360)
        self.assertEqual(total(n.rows)["Kcal"], 304)
        facts["shared"] = True
        run()
        self.assertFalse(self.j.get(key)["accepted"])
        facts["shared"] = False
        facts["expenses"][0]["Status"] = "Cancelled"
        run()
        self.assertEqual(self.j.get(key)["reason"], "no_store")
        n.rows[0]["修正Kcal"] = 0
        run()
        self.assertEqual(self.j.get(key)["reason"], "manual_or_changed")
        self.assertEqual((len(n.rows), n.calls, n.writes), (1, 0, 0))

    def test_public_document(self):
        cfg = shadow(
            mode="OFF",
            official_hosts=["example.org"],
            context={"official_pages_enabled": True},
        )
        raw = dump(
            {
                **{
                    k: self.case["dish"][k]
                    for k in (
                        "name",
                        "unit",
                        "version",
                        "country",
                        "stage",
                        "spec",
                        "basis",
                    )
                },
                "brand": "架空星港堂",
                "Kcal": 225,
                "type": "nutrition",
                "fixed_portion": True,
            }
        ).encode()
        page = {
            "url": "https://example.org/product.json",
            "sha256": digest(raw),
            "free": True,
            "checked": "2025-01-01",
        }
        response = MagicMock()
        response.headers = {"Content-Type": "application/json"}
        response.raw.read.return_value = raw
        with patch("intake.request") as transport:
            transport.return_value.__enter__.return_value = response
            for bad in (
                {"url": "https://evil.invalid/a"},
                {"url": "https://example.org/p?visit=x"},
                {"free": False},
            ):
                with self.assertRaises(Hold):
                    approved_page(self.j, cfg, dict(page, **bad), fetch=True)
            self.assertIsNone(approved_page(self.j, cfg, page))
            transport.assert_not_called()
            item = approved_page(self.j, cfg, page, fetch=True)
            self.assertEqual(approved_page(self.j, cfg, page), item)
            self.assertIsNone(item["Protein"])
            self.assertEqual(transport.call_count, 1)
            self.assertEqual(transport.call_args.args, ("GET", page["url"]))
            with self.assertRaisesRegex(Hold, "page_digest"):
                approved_page(self.j, cfg, dict(page, sha256="0" * 64), fetch=True)

    def test_stability_is_not_connected_shadow(self):
        mock_day = {"daily": [{"production_writes": 0}] * 7}
        with (
            TemporaryDirectory() as tmp,
            patch("rehearsal.week", return_value=mock_day) as check,
        ):
            for offset, expected in [(0, 1), (0, 1), (1, 2), (3, 1)]:
                result = stability(Path(tmp), lambda d=offset: T + timedelta(days=d))
                self.assertEqual(result["local_consecutive_days"], expected)
                self.assertFalse(result["scheduled_verified"])
                self.assertEqual(result["connected_shadow_days"], 0)
            self.assertEqual(check.call_count, 3)
