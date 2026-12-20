"""Synthetic data only. Never send real requests."""

import os
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from domain import KEYS, Hold
from evaluate import validate_reference
from identify import compare_saved, identify, sanitized, score
from intake import Journal, digest, drop_hash, dump
from test_meal import T, answer, dish, image
from test_trial import shadow


class Identification(TestCase):
    def setUp(self):
        root = Path(self.enterContext(TemporaryDirectory()))
        self.enterContext(patch("intake.pin_path", return_value=root / "pin"))
        self.enterContext(patch("intake.now", return_value=T))
        self.enterContext(patch.dict(os.environ, PFC_OPENAI_KEY="mock"))
        self.j = Journal(root / "meal.sqlite3", initialize=True)
        self.addCleanup(self.j.db.close)
        self.j.bind()
        self.api = self.enterContext(patch("intake.request"))
        self.api.return_value.json.return_value = answer()
        self.f = root / "a"
        self.f.write_bytes(image())
        self.h = drop_hash(image())
        self.ids = [self.h] + [digest(bytes([i])) for i in range(8)]
        self.doc = {
            "scope": "openai-image-identification-once",
            "images": [
                {
                    "image_id": x,
                    "approved": True,
                    "privacy_checked_sha256": digest(sanitized(image(), [])),
                }
                for x in self.ids
            ],
        }
        self.file = root / "meal.identify.json"
        self.file.write_text(dump(self.doc))
        self.cfg = shadow(paid=True)
        self.pending = "trial:web:" + "c" * 64
        self.item = dict(
            name="試験",
            amount=2,
            unit="個",
            kind="sushi",
            evidence="秘密",
            **dict.fromkeys(KEYS),
        )

    def test_approval(self):
        self.f.write_bytes(image(color="green"))
        with self.assertRaisesRegex(Hold, "unapproved_image"):
            identify(self.j, self.cfg, self.f)
        self.f.write_bytes(image())
        self.doc["images"][0]["approved"] = False
        self.file.write_text(dump(self.doc))
        with self.assertRaisesRegex(Hold, "approval"):
            identify(self.j, self.cfg, self.f)
        self.api.assert_not_called()

    def test_uncleared(self):
        self.doc["images"][0]["masks"] = [[0, 1, 20, 50]]
        self.file.write_text(dump(self.doc))
        with self.assertRaisesRegex(Hold, "privacy_review"):
            identify(self.j, self.cfg, self.f)
        self.api.assert_not_called()

    def test_provisional(self):
        j = self.j
        j.reserve(self.pending, dict(self.cfg, web_search=True), T, web=True)
        with self.assertRaisesRegex(Hold, "unsettled"):
            identify(j, self.cfg, self.f)
        self.api.assert_not_called()
        self.assertEqual(j.charges()["unsettled"], 1)

    def test_fresh_and_replay(self):
        j = self.j
        with self.assertRaisesRegex(Hold, "budget"):
            identify(j, dict(self.cfg, trial_yen=0), self.f)
        self.assertEqual(identify(j, self.cfg, self.f)["new_inferences"], 1)
        self.assertEqual(identify(j, self.cfg, self.f)["cache_replays"], 1)
        self.assertEqual(self.api.call_count, 1)
        self.assertNotIn("秘密", dump(self.api.call_args.kwargs["json"]))
        self.assertEqual(j.charges()["pending_microyen"], 0)
        refs = [
            {
                "image_id": x,
                "truth": [self.item],
                "kind": "functional",
                "allow_external": False,
            }
            for x in self.ids
        ]
        with self.assertRaisesRegex(Hold, "missing_truth"):
            validate_reference(dict(refs[0], allow_external=True), paid=True)
        self.assertEqual(
            [p["status"] for p in compare_saved(j, refs)["photos"]],
            ["saved"] + ["not_run"] * 8,
        )
        self.assertEqual(self.api.call_count, 1)

    def test_counting(self):
        d = dish("試験", unit="貫", amount=2)
        check = lambda ds: score([self.item], ds)
        self.assertEqual(check([])["rows"][0]["match"], "miss")
        self.assertEqual(check([d, d])["extra"], [1])
        self.assertTrue(check([d])["rows"][0]["quantity_match"])
        self.assertFalse(check([dict(d, amount=1)])["rows"][0]["quantity_match"])
        for bad in [dict(d, unit="皿"), dict(d, uncertain=True)]:
            self.assertIsNone(check([bad])["rows"][0]["quantity_match"])
        parts = score(
            [dict(self.item, parts=[["A"], ["B"]])],
            [dish("A", amount=1, unit="個"), dish("B", amount=1, unit="個")],
        )
        self.assertEqual(parts["rows"][0]["match"], "split")
        self.assertTrue(parts["rows"][0]["quantity_match"])

    def test_comparable_units(self):
        for expected, observed, amount, match in (
            ("g", "グラム", 150.5, True),
            ("ml", "ml", 250, True),
            ("杯", "個", 1, None),
            ("食", "人前", 0.5, True),
            ("包装", "包装", 1, True),
            ("個", "貫", 2, None),
            ("g", "ml", 200, None),
        ):
            truth = {"name": "食品", "unit": expected, "amount": amount}
            result = score([truth], [dish("食品", amount=amount, unit=observed)])
            self.assertIs(result["rows"][0]["quantity_match"], match)

    def test_group_and_close(self):
        t = dict(self.item, distinct_group=["A", "B", "C"])
        a, b = [dish(x, unit="個") for x in ("A", "B")]
        self.assertEqual(score([t], [a, b])["rows"][0]["match"], "split")
        self.assertEqual(score([t], [a, a])["rows"][0]["match"], "ambiguous")
        self.j.set("identification:closed", True)
        with self.assertRaisesRegex(Hold, "comparison_closed"):
            identify(self.j, self.cfg, self.f)
        self.api.assert_not_called()
