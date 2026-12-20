"""Entirely synthetic morning run. Never needs an API key, private photos or Notion."""

import base64
import json
import os
from collections import Counter
from datetime import timedelta
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from continuous import VERSION, account, checkpoint, compare, prepare, score, summary
from domain import Hold, date_for
from domain import prepare as shrink
from intake import Journal, digest, drop_hash, dump
from PIL import Image
from test_meal import CFG, T, answer, dish, image
from test_meal_batch import batch, item


class Comparison(TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory())).resolve()
        self.enterContext(
            patch.dict(os.environ, {"PFC_OPENAI_KEY": "fixture"}, clear=True)
        )
        self.enterContext(patch("intake.pin_path", return_value=self.root / "pin"))
        self.net = self.enterContext(
            patch("requests.Session.request", side_effect=AssertionError)
        )
        self.addCleanup(self.net.assert_not_called)
        self.api = self.enterContext(patch("intake.request"))
        self.j = Journal(self.root / "meal.sqlite3", initialize=True)
        self.addCleanup(self.j.db.close)
        self.j.bind()
        self.t = T.replace(month=4)
        self.cfg = {
            "scope": VERSION,
            "version": "test",
            "enabled": True,
            "publish": False,
            "since": (self.t - timedelta(days=1)).isoformat(),
            "monthly_yen": 500,
            "pricing": dict(CFG["pricing"], as_of=self.t.date().isoformat()),
        }
        self.progress = self.root / "progress.json"
        self.progress.write_text('{"done":[]}')
        (self.root / "run.lock").touch()
        (self.root / "work").mkdir()
        photos = []
        decisions = {}
        for i, color in enumerate(("red", "green"), 1):
            raw = image(color=color)
            h = drop_hash(raw)
            shot = (self.t - timedelta(minutes=10 - i)).isoformat()
            jpeg = shrink(raw, {"server_modified": shot})[0]
            (self.root / "work" / (h + ".jpg")).write_bytes(jpeg)
            photos.append(
                {
                    "hash": h,
                    "time": shot,
                    "received": shot,
                    "day": date_for(self.t),
                    "source": "EXIF",
                    "staged_sha256": digest(jpeg),
                }
            )
            decisions[str(i)] = {
                "photo": True,
                "api_safe": True,
                "category": "自炊",
                "masks": [[0, 0, 50, 50]],
                "items": [
                    {
                        "name": "private food",
                        "v": [200, 5, 0, 10],
                        "mult": 0.5,
                        "basis": "現物表示",
                    }
                ],
            }
        self.data = {
            "batch": {"photos": photos, "until": self.t.isoformat()},
            "decisions": decisions,
        }
        self.ids = [x["hash"] for x in photos]
        self.reply(2)

    def reply(self, n):
        resp = answer()
        resp["output"][0]["content"][0]["text"] = dump(
            batch(
                *[
                    [
                        item(
                            **dish("試作", (100, 2, 0, 5)),
                            visible=None,
                            identity={
                                "outline": "unknown",
                                "surface": "unknown",
                                "pattern": "unknown",
                                "view": "unknown",
                            },
                        )
                    ]
                    for _ in range(n)
                ]
            )
        )
        self.api.return_value.json.return_value = resp

    def run_batch(self, **opts):
        cfg = dict(self.cfg, **opts)
        ready, blocked = prepare(self.root, cfg, self.data, self.t)
        return compare(self.j, cfg, ready, blocked, [], lambda: self.t)

    def legacy(self):
        self.old = "trial:web:" + "a" * 64
        self.j.db.execute(
            "insert into costs(id,month,trial,reserved) values (?,'2026-12',1,9500000)",
            (self.old,),
        )
        self.j.set("identification:closed", {"hold_microyen": 9500000})
        self.cfg["held_search_sha256"] = digest(
            dump([self.old, "2026-12", 9500000]).encode()
        )

    def test_same_meal_no_private_context_and_resend(self):
        self.legacy()
        self.assertEqual(
            self.run_batch(held_search_sha256=None)["skipped"], {"unsettled": 2}
        )
        result = self.run_batch()
        self.assertEqual((result["calls"], result["scored"]), (1, 2))
        body = self.api.call_args.kwargs["json"]
        self.assertNotIn("private food", dump(body))
        self.assertNotIn(self.ids[0], dump(body))
        self.assertNotIn("tools", body)
        for f in body["input"][0]["content"][1:]:
            with Image.open(
                BytesIO(base64.b64decode(f["image_url"].split(",")[1]))
            ) as im:
                self.assertFalse(im.getexif())
                self.assertLess(max(im.getpixel((10, 10))), 10)
        self.assertEqual(self.run_batch()["calls"], 0)
        self.assertEqual(self.api.call_count, 1)
        self.assertEqual(self.j.charges()["pending_microyen"], 9500000)
        self.assertEqual(summary(self.j)["all"]["mape"]["Fat"]["n"], 0)
        self.assertEqual(summary(self.j)["all"]["missing"], 2)
        self.assertFalse(summary(self.j)["auto_publish"])
        self.assertIsNone(self.j.cached("live:" + self.ids[0]))
        self.assertIsNone(self.j.cached("trial:" + self.ids[0]))

    def test_uncertain_charge_never_retried(self):
        self.legacy()
        self.api.side_effect = TimeoutError
        self.run_batch()
        self.assertEqual(self.run_batch()["calls"], 0)
        self.assertEqual(self.api.call_count, 1)
        with self.assertRaisesRegex(Hold, "unsettled"):
            account(self.j, self.cfg, self.t)
        self.assertEqual(self.j.charges()["unsettled"], 2)

    def test_only_explicit_reporting_scope_above_notice(self):
        self.j.db.execute(
            "insert into costs(id,month,paid,reserved) values ('live:other','2027-04',500000001,500000001)"
        )
        self.j.db.commit()
        self.assertEqual(self.run_batch()["calls"], 0)
        self.cfg.update(budget_policy="report-only-new-food-v1", notice_yen=500)
        self.assertEqual(self.run_batch()["calls"], 0)
        self.cfg.pop("monthly_yen")
        self.assertTrue(account(self.j, self.cfg, self.t)["notice"])
        self.assertEqual(self.run_batch()["scored"], 2)
        self.assertEqual(self.run_batch()["calls"], 0)
        self.assertEqual(self.api.call_count, 1)

    def test_scope_and_expiry(self):
        for opts in (
            {"enabled": False},
            {"monthly_yen": 501},
            {"publish": True},
            {"pricing": dict(self.cfg["pricing"], as_of="2001-01-01")},
            {"monthly_yen": 1},
        ):
            self.assertEqual(self.run_batch(**opts)["calls"], 0)
        self.api.assert_not_called()

    def test_shared_cap_and_exception_identity(self):
        self.t = T - timedelta(days=1)
        self.cfg.update(
            since=(self.t - timedelta(days=1)).isoformat(),
            pricing=dict(self.cfg["pricing"], as_of=self.t.date().isoformat()),
        )
        self.legacy()
        self.j.db.execute(
            "insert into costs(id,month,paid,reserved) values ('live:other','2026-12',489000000,489000000)"
        )
        self.j.db.commit()
        self.assertEqual(
            account(self.j, self.cfg, self.t)["remaining_microyen"], 1500000
        )
        from continuous import reserve

        with self.assertRaisesRegex(Hold, "budget"):
            reserve(self.j, self.cfg, ["compare:" + h for h in self.ids], self.t)
        self.assertEqual(account(self.j, self.cfg, T)["remaining_microyen"], 500000000)
        self.j.db.execute("update costs set reserved=9499999 where paid is null")
        with self.assertRaisesRegex(Hold, "unsettled"):
            account(self.j, self.cfg, T)

    def test_old_unapproved_tamper_and_zero(self):
        self.data["decisions"]["1"]["api_safe"] = False
        self.data["batch"]["photos"][1]["received"] = (
            self.cfg["since"][:4].replace("2027", "2001") + "-01-01T00:00:00+09:00"
        )
        self.assertEqual(
            self.run_batch()["skipped"], {"privacy_or_skip": 1, "outside_scope": 1}
        )
        self.data["decisions"]["1"]["api_safe"] = True
        self.data["batch"]["photos"][0]["staged_sha256"] = "a" * 64
        self.assertEqual(self.run_batch()["skipped"]["changed"], 1)
        self.data["batch"]["photos"].clear()
        self.assertEqual(self.run_batch()["scored"], 0)
        self.api.assert_not_called()

    def test_checkpoint_and_incomplete(self):
        ready, blocked = prepare(self.root, self.cfg, self.data, self.t)
        (self.root / "run.lock").unlink()
        self.progress.write_text(json.dumps({"done": self.ids[:1]}))
        checkpoint(self.root, ready, blocked)
        self.assertEqual(list(ready), self.ids[:1])
        self.assertEqual(blocked, Counter(no_checkpoint=1))
        result = compare(self.j, self.cfg, ready, blocked, [], lambda: self.t)
        self.assertEqual(result["scored"], 0)
        self.assertEqual(self.j.charges()["unsettled"], 0)
        self.assertTrue(self.j.get("receipt:compare:" + self.ids[0]))
        self.assertEqual(
            compare(self.j, self.cfg, ready, blocked, [], lambda: self.t)["calls"], 0
        )

    def test_group_corruption_and_other_scope(self):
        from continuous import reserve
        from test_trial import shadow

        self.run_batch()
        h = self.ids[1]
        cfg = shadow(paid=True)
        cfg["pricing"] = self.cfg["pricing"]
        with self.assertRaisesRegex(Hold, "other_mode"):
            self.j.reserve("trial:" + h, cfg, self.t)
        self.j.db.execute("delete from state where k=?", ("group_owner:compare:" + h,))
        self.j.db.commit()
        with self.assertRaisesRegex(Hold, "ledger_invalid"):
            reserve(self.j, self.cfg, ["compare:" + h], self.t)
        self.assertEqual(self.api.call_count, 1)

    def test_repeat_is_not_an_empty_detection(self):
        # Legacy flags are sufficient to separate recognition and the serving decision.
        self.run_batch()
        h = self.ids[1]
        notes = self.j.get("group_notes:compare:" + h)
        notes["flags"][0].update(repeat=True, doubt="quantity")
        self.j.set("group_notes:compare:" + h, notes)
        from continuous import assess

        actual = assess(
            self.j,
            h,
            {
                "when": self.t,
                "category": "自炊",
                "reference": [
                    {"name": "試作", "values": dish()["estimate"], "basis": "estimate"}
                ],
            },
            [],
            "test",
        )
        self.assertEqual(actual["api"], [])
        self.assertEqual(actual["stats"]["missing"], 1)
        self.assertEqual(actual["servings"]["held"], 1)
        self.assertEqual(actual["servings"]["recognized"], 1)

    def serving_case(
        self,
        appearance,
        outline,
        surface,
        pattern,
        view="whole",
        name="焼きパン",
        doubt="quantity",
    ):
        first = item(
            **dish(name, unit="個"),
            visible=None,
            identity={
                "outline": "unknown",
                "surface": "unknown",
                "pattern": "unknown",
                "view": "unknown",
            },
        )
        second = dict(
            first,
            prior=1,
            appearance=appearance,
            identity={
                "outline": outline,
                "surface": surface,
                "pattern": pattern,
                "view": view,
            },
            uncertain=doubt != "none",
            doubt=doubt,
        )
        self.api.return_value.json.return_value["output"][0]["content"][0]["text"] = (
            dump(batch([first], [second]))
        )
        result = self.run_batch()
        self.assertEqual(result["scored"], 2)
        self.assertEqual(self.run_batch()["calls"], 0)
        self.assertEqual(self.api.call_count, 1)
        row = self.j.get("parallel:comparison:" + self.ids[1])
        self.assertTrue(row)
        return row

    def test_separate_whole_servings_uncertain_weight(self):
        r = self.serving_case("distinct", "different", "different", "unknown")
        self.assertEqual(len(r["api"]), 1)
        self.assertTrue(r["review"])
        self.assertEqual(r["servings"]["distinct"], 1)
        self.assertEqual(summary(self.j)["servings"]["recognized"], 2)

    def test_repeat_conflict_is_held_not_credited(self):
        r = self.serving_case(
            "distinct", "different", "same", "different", name="ハンバーグ"
        )
        self.assertFalse(r["api"])
        self.assertEqual(summary(self.j)["servings"]["held"], 1)

    def test_partial_view_cannot_prove_new_serving(self):
        r = self.serving_case(
            "distinct",
            "different",
            "different",
            "unknown",
            "partial",
            name="お好み焼き",
        )
        self.assertEqual(r["servings"]["held"], 1)
        self.assertFalse(r["api"])

    def test_possible_pair_not_promoted_by_amount(self):
        r = self.serving_case(
            "possible", "unknown", "unknown", "unknown", name="サンドイッチ"
        )
        self.assertFalse(r["api"])
        self.assertEqual(r["servings"]["held"], 1)
        self.assertEqual(r["stats"]["missing"], 1)

    def test_confirmed_retake_counted_once(self):
        r = self.serving_case(
            "same", "same", "same", "unknown", name="焼き餃子", doubt="none"
        )
        self.assertFalse(r["api"])
        self.assertEqual(r["servings"]["duplicates"], 1)
        self.assertEqual(r["servings"]["held"], 0)

    def test_cached_group_uses_original_inference_version(self):
        from continuous import build_id

        self.run_batch()
        original = build_id(self.cfg)
        key = "parallel:comparison:" + self.ids[1]
        self.j.db.execute("delete from state where k=?", (key,))
        self.j.db.commit()
        self.assertEqual(self.run_batch(version="later")["calls"], 0)
        self.assertEqual(self.j.get(key)["version"], original)
        self.j.db.execute(
            "delete from state where k in (?,?)",
            (key, "parallel:inference_version:compare:" + self.ids[0]),
        )
        self.j.db.commit()
        self.assertEqual(self.run_batch(version="later")["calls"], 0)
        self.assertEqual(self.j.get(key)["version"], "legacy-unknown")
        self.assertEqual(self.api.call_count, 1)

    def test_prior_must_identify_one_matching_serving(self):
        from meal_batch import parse_response

        first = item(
            **dish("パン"),
            visible=None,
            identity={
                "outline": "unknown",
                "surface": "unknown",
                "pattern": "unknown",
                "view": "whole",
            },
        )
        drink = dict(first, name="ミルク", unit="杯")
        extra = dict(
            first,
            appearance="distinct",
            prior=2,
            identity={
                "outline": "different",
                "surface": "different",
                "pattern": "unknown",
                "view": "whole",
            },
        )

        def flags(*frames):
            return parse_response(batch(*frames), len(frames), compare_identity=True)[
                -1
            ][1]["flags"]

        self.assertTrue(flags([first], [drink], [extra])[0]["repeat"])
        self.assertTrue(flags([drink], [first, first], [extra])[0]["repeat"])
        self.assertTrue(flags([first], [drink], [dict(extra, prior=1)])[0]["distinct"])
        repeated, other = flags([first], [first, drink])
        self.assertTrue(repeated["repeat"])
        self.assertFalse(other["repeat"])
        with self.assertRaisesRegex(Hold, "meal_identity"):
            flags([dict(first, identity=dict(first["identity"], view="bogus"))])

    def test_group_schema_isolated_from_live_and_trial(self):
        from meal_batch import BATCH, PROMPT_GROUP, series_body
        from serving_identity import comparison_body

        before = dump(BATCH)
        body = comparison_body(self.cfg, [{}, {}])
        self.assertIn("identity", body["input"][0]["content"][0]["text"])
        self.assertEqual(body["max_output_tokens"], 4096)
        self.assertEqual(body["text"]["format"]["name"], "meal_comparison")
        self.assertEqual(dump(BATCH), before)
        original = series_body(
            self.cfg, [{"type": "input_text", "text": PROMPT_GROUP}], 2
        )
        self.assertNotIn("identity", dump(original))
        self.assertEqual(original["text"]["format"]["name"], "meal_series")

    def test_legacy_report_preserves_frozen_scores(self):
        self.run_batch()
        key = "parallel:comparison:" + self.ids[1]
        row = self.j.get(key)
        row.pop("servings")
        self.j.set(key, row)
        note_key = "group_notes:compare:" + self.ids[1]
        notes = self.j.get(note_key)
        notes.pop("confirmed_repeats")
        self.j.set(note_key, notes)
        report = summary(self.j)
        self.assertEqual(report["servings"]["legacy_photos"], 1)
        self.assertEqual(report["servings"]["held"], 1)
        self.assertEqual(self.j.get(key), row)
        self.assertEqual(self.api.call_count, 1)

    def test_quantity_vs_identity(self):
        a = {"name": "卵", "values": dish()["estimate"]}
        b = dict(a, values=dish("卵", (275, 25, 5, 32.5))["estimate"])
        self.assertEqual(score([a], [b])["match"], 1)
        self.assertEqual(score([a], [b])["percent"]["Protein"], 50)
        self.assertEqual(score([a], [b, b])["extra"], 1)
