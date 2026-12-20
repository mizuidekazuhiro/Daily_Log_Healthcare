"""CLI and local replay with fabricated photos and a hard network block."""

import json
import os
from datetime import timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

import test_live
from context_rehearsal import nearby, pay
from domain import Hold, date_for, resolve, total
from identify import sanitized
from intake import Journal, digest, drop_hash, dump
from meal_batch import parse_response, partitions, series_trial
from meal_context import chain_hint
from test_meal import T, answer, dish, image
from test_trial import shadow


def item(**opts):
    return dict(
        dict(
            dish("試作握り", (60, 4, 1, 9), unit="貫"),
            visible=2,
            prior=0,
            appearance="new",
            doubt="none",
        ),
        **opts,
    )


def batch(*rows):
    return {"photos": [{"index": i, "dishes": d} for i, d in enumerate(rows, 1)]}


class GroupRules(TestCase):
    def test_no_new_notion_unit_required(self):
        from meal_batch import DETAIL
        from notion import master

        self.assertNotIn(
            "貫", [v["name"] for v in master()["単位"]["select"]["options"]]
        )
        self.assertIn("貫", DETAIL["properties"]["unit"]["enum"])

    def test_window(self):
        dates = [
            (T + timedelta(minutes=k), str(k), "EXIF") for k in (0, 15, 30, 45, 50, 85)
        ]
        self.assertEqual(
            list(partitions(dates[::-1])), [["0", "15", "30", "45"], ["50"], ["85"]]
        )
        self.assertEqual(
            len(list(partitions([(T, str(i), "EXIF") for i in range(10)]))), 2
        )
        self.assertEqual(
            len(list(partitions([(T, "a", "EXIF"), (T, "b", "server_modified")]))), 2
        )
        edge = T.replace(hour=5)
        self.assertEqual(
            len(
                list(
                    partitions(
                        [
                            (edge - timedelta(seconds=1), "a", "EXIF"),
                            (edge, "b", "EXIF"),
                        ]
                    )
                )
            ),
            2,
        )

    def test_duplicate_and_portions(self):
        same = item(appearance="same", prior=1, amount=2)
        other = item(name="スープ", visible=None, unit="杯", fraction=0.5)
        rows = parse_response(batch([item()], [same, other], [same]), 3)
        self.assertEqual(rows[0][0][0]["amount"], 2)
        self.assertEqual([x["name"] for x in rows[1][0]], ["スープ"])
        self.assertTrue(rows[2][1]["repeat_only"])
        for field in (
            {"fraction": 0.5},
            {"amount": 3},
            {"uncertain": True},
            {"spec": "別サイズ"},
        ):
            result = parse_response(batch([item()], [dict(same, **field)]), 2)
            self.assertTrue(result[1][1]["flags"][0]["repeat"])
        for changes in (
            {"unit": "g", "basis": 100, "amount": 150},
            {"fraction": 0.5},
            {"doubt": "quantity"},
        ):
            d = item(**changes)
            self.assertEqual(
                parse_response(batch([d]), 1)[0][0][0]["amount"], d["amount"]
            )
        with self.assertRaises(Hold):
            parse_response(batch([item(visible=True)]), 1)
        with self.assertRaises(Hold):
            parse_response(batch([same]), 1)

    def test_chain_local(self):
        for merchant, food in [
            ("回転寿しトリトン", "試作握り"),
            ("松屋", "牛めし"),
            ("セブンイレブン", "おにぎり"),
            ("丸亀製麺", "うどん"),
            ("ガスト", "ハンバーグ"),
            ("ドトール", "コーヒー"),
            ("牛角", "カルビ"),
            ("モスバーガー", "バーガー"),
        ]:
            facts = {
                "expenses": [pay(Merchant=merchant, Status="posted", Amount=123456)],
                "locations": [dict(nearby(), PlaceLabel=merchant)],
            }
            d = dish(food)
            base = total([resolve(d, [], [])])
            hint = chain_hint(d, T, "EXIF", facts)
            self.assertTrue(hint)
            self.assertNotIn("123456", hint["note"])
            self.assertEqual(base, total([resolve(d, [], [])]))
            self.assertIsNone(chain_hint(dish("紅茶"), T, "EXIF", facts))
            self.assertIsNone(chain_hint(d, T, "EXIF", dict(facts, shared=True)))
            self.assertIsNone(chain_hint(d, T, "EXIF", dict(facts, locations=[])))
            facts["expenses"][0]["FamilyCard"] = True
            self.assertIsNone(chain_hint(d, T, "EXIF", facts))


class SeriesTrial(TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.enterContext(patch("intake.pin_path", return_value=self.root / "pin"))
        self.enterContext(
            patch.dict(os.environ, {"PFC_OPENAI_KEY": "dummy"}, clear=True)
        )
        self.j = Journal(self.root / "meal.sqlite3", initialize=True)
        self.addCleanup(self.j.db.close)
        self.j.bind()
        self.cfg = shadow(meal_groups=True, paid=True)
        self.cfg["pricing"]["as_of"] = T.date().isoformat()
        self.manifest = self.root / "meal.series.json"
        self.images = []
        for i, c in enumerate(["red", "green"], 1):
            raw = image(color=c)
            (self.root / f"{i}.image").write_bytes(raw)
            self.images.append(
                {
                    "image_id": drop_hash(raw),
                    "approved": True,
                    "masks": [],
                    "privacy_checked_sha256": digest(sanitized(raw, [])),
                }
            )
        self.api = self.enterContext(patch("intake.request"))
        self.enterContext(patch("requests.Session.request", side_effect=AssertionError))
        resp = answer()
        resp["output"][0]["content"][0]["text"] = dump(
            batch([item()], [item(appearance="distinct", prior=1)])
        )
        self.api.return_value.json.return_value = resp

    def send(self, **changes):
        self.manifest.write_text(
            dump({"scope": "one-approved-test-meal-v1", "images": self.images})
        )
        return series_trial(self.j, dict(self.cfg, **changes), self.root, lambda: T)

    def test_trial_budget_privacy_and_replay(self):
        with self.assertRaisesRegex(Hold, "budget"):
            self.send(trial_yen=1)
        with self.assertRaisesRegex(Hold, "trial_guard"):
            self.send(trial=False)
        self.images[-1]["approved"] = False
        with self.assertRaisesRegex(Hold, "approval"):
            self.send()
        self.api.assert_not_called()
        self.images[-1]["approved"] = True
        self.assertEqual(self.send()["new_inferences"], 1)
        self.assertEqual(self.send()["cache_replays"], 2)
        self.assertEqual(self.api.call_count, 1)
        self.assertEqual(self.j.charges()["unsettled"], 0)
        self.assertNotIn(
            self.images[0]["image_id"], dump(self.api.call_args.kwargs["json"])
        )
        for x in self.images:
            self.assertIsNone(self.j.cached("live:" + x["image_id"]))
            self.assertEqual(self.j.cached("trial:" + x["image_id"])[0]["amount"], 2)

    def test_prior_mode_or_blocked(self):
        self.j.reserve("trial:other", self.cfg, T)
        with self.assertRaisesRegex(Hold, "unsettled"):
            self.send()
        self.api.assert_not_called()

    def test_series_accounting_recovery_and_ownership(self):
        from types import SimpleNamespace

        from domain import KEYS
        from evaluate import replay
        from identify import compare_saved
        from meal_batch import plan

        self.send()
        truth = dict(
            name="試作握り",
            evidence="test",
            kind="sushi",
            amount=2,
            unit="個",
            **dict.fromkeys(KEYS),
        )
        refs = [
            {
                "image_id": x["image_id"],
                "kind": "functional",
                "allow_external": False,
                "truth": [truth],
            }
            for x in self.images
        ]
        result = compare_saved(self.j, refs, series=True)["photos"]
        self.assertEqual([r["attempts"] for r in result], [1, 0])
        self.assertEqual(
            sum(x["estimate_microyen"] for x in result),
            self.j.charges()["usage_estimate_microyen"],
        )
        self.assertTrue(replay(self.j, refs[1], [], [])["series_shared_cost"])
        pending = [
            ("SHADOW:" + x["image_id"], None, None, None) for x in reversed(self.images)
        ]
        plan(SimpleNamespace(api=None, c=self.cfg, ns="SHADOW:", j=self.j), pending)
        self.assertEqual(pending[0][0], "SHADOW:" + refs[0]["image_id"])
        second = "trial:" + refs[1]["image_id"]
        self.j.set("group_notes:" + second, None)
        with self.assertRaisesRegex(Hold, "ledger_invalid"):
            self.j.cached(second)
        self.assertEqual(self.api.call_count, 1)


class GroupCLI(TestCase):
    setUp = test_live.LiveEntry.setUp
    entry = test_live.LiveEntry.entry
    authorize = test_live.LiveEntry.authorize
    diary = test_live.LiveEntry.diary

    def transport(self, *args, **kwargs):
        response = test_live.LiveEntry.transport(self, *args, **kwargs)
        body = kwargs["json"]
        n = len(body["input"][0]["content"]) - 1
        self.assertEqual(body["max_output_tokens"], 2048 * n)
        self.assertEqual(body["text"]["format"]["name"], "meal_series")
        self.assertNotIn("private", body["input"][0]["content"][0]["text"])
        result = response.json.return_value
        result["usage"] = {"input_tokens": 3800 * n, "output_tokens": 500 * n}
        result["output"][0]["content"][0]["text"] = json.dumps(self.answer)
        return response

    def setup_meal(self, n=2):
        self.c["meal_groups"] = True
        self.authorize()
        for i in reversed(range(n)):
            self.box.add(str(i), self.t, image(color=(30 * i, 0, 0)))
            self.box.files[str(i)][0]["client_modified"] = (
                self.t - timedelta(minutes=n - i)
            ).isoformat()
        self.answer = batch(
            [item()], *[[item(appearance="distinct", prior=1)] for _ in range(n - 1)]
        )

    def test_home_bento_sides_and_retake(self):
        self.setup_meal(2)
        bento = item(**dish("弁当", (400, 20, 8, 45), fraction=0.5), visible=None)
        self.answer = batch(
            [bento, item(**dish("ご飯", part_of="弁当"), visible=None)],
            [
                dict(bento, appearance="same", prior=1),
                item(**dish("卵", (75, 6.5, 5.2, 0.2), unit="個"), visible=1),
            ],
        )
        self.assertEqual(self.entry("run")["new_inferences"], 1)
        self.assertEqual([r["料理名"] for r in self.n.rows], ["弁当", "卵"])
        self.assertEqual(
            self.n.daily[date_for(self.t)],
            {"Kcal": 350, "Protein": 31.5, "Fat": 10.2, "Carb": 32.7},
        )

    def test_noodles_extra_order_and_shared_side(self):
        self.setup_meal(3)
        side = item(**dish("餃子", (50, 2, 2, 6), unit="個"), visible=3)
        self.answer = batch(
            [item(**dish("うどん", (400, 10, 4, 80), unit="杯"), visible=None), side],
            [dict(side, appearance="distinct", prior=1)],
            [
                item(
                    **dish("大皿サラダ", (200, 4, 8, 28), fraction=0.25),
                    visible=None,
                    doubt="share",
                )
            ],
        )
        self.assertEqual(self.entry("run")["quantity_corrections"], 2)
        self.assertEqual(self.n.daily[date_for(self.t)]["Kcal"], 750)
        self.assertEqual(self.n.rows[-1]["状態"], "暫定")
        self.assertEqual(self.entry("run")["new_inferences"], 0)
        self.assertEqual(len(self.n.rows), 4)

    def test_product_weight_drink_volume_and_pack(self):
        self.setup_meal(3)

        def labeled(name, kcal, unit, amount, basis, fraction):
            label = dish(name, (kcal, 1, 2, 3))["estimate"]
            return item(
                **dish(
                    name,
                    unit=unit,
                    amount=amount,
                    basis=basis,
                    fraction=fraction,
                    label=label,
                ),
                visible=None,
            )

        self.answer = batch(
            [labeled("ヨーグルト", 200, "g", 150, 100, 1)],
            [labeled("ジュース", 40, "ml", 250, 100, 0.5)],
            [labeled("お菓子", 120, "包装", 1, 1, 0.5)],
        )
        self.assertEqual(self.entry("run")["new_inferences"], 1)
        self.assertEqual(self.n.daily[date_for(self.t)]["Kcal"], 410)
        self.assertEqual([r["倍率"] for r in self.n.rows], [1.5, 1.25, 0.5])

    def test_nine_in_one_and_restart(self):
        self.setup_meal(9)
        a = self.entry("run")
        self.assertEqual(
            (a["new_inferences"], a["group_images"], a["cache_replays"]), (1, 9, 0)
        )
        self.assertEqual(a["quantity_corrections"], 9)
        self.assertEqual(len(self.n.rows), 9)
        self.assertEqual(self.n.daily[date_for(self.t)]["Kcal"], 1080)
        self.box.add("copy", self.t, self.box.files["1"][1])
        self.assertEqual(self.entry("run")["new_inferences"], 0)
        self.assertEqual(self.ai.call_count, 1)
        j = Journal(self.db)
        self.addCleanup(j.db.close)
        self.assertEqual(j.db.execute("select count(*) from costs").fetchone()[0], 1)
        k = "live:" + drop_hash(self.box.files["1"][1])
        self.assertEqual(j.cached(k)[0]["amount"], 2)
        j.db.execute("delete from state where k=?", ("group_owner:" + k,))
        with self.assertRaisesRegex(Hold, "ledger_invalid"):
            j.cached(k)

    def test_resend_after_write_interruption(self):
        self.setup_meal()
        self.n.fail = True
        self.entry("run", exit_code=20)
        self.assertEqual(self.entry("run")["new_inferences"], 0)
        self.assertEqual((len(self.n.rows), self.ai.call_count), (2, 1))

    def test_reverse_arrival_after_crash(self):
        self.setup_meal()
        with patch("pipeline.Pipeline.ingest", side_effect=RuntimeError):
            self.entry("run", exit_code=20)
        a = self.entry("run")
        self.assertEqual(a["cache_replays"], 2)
        self.assertEqual(
            (self.n.daily[date_for(self.t)]["Kcal"], self.ai.call_count), (240, 1)
        )

    def test_broken_master_does_not_block_detection(self):
        self.setup_meal()
        self.n.m.update(完全一致ID=drop_hash(self.box.files["0"][1]), 基準量=0)
        self.assertEqual(self.entry("run")["group_images"], 2)
        self.assertEqual(len(self.n.rows), 2)

    def test_no_fallthrough(self):
        self.setup_meal()
        self.c["monthly_yen"] = 1
        self.assertIn(["waiting", "budget", 2], self.entry("run")["reasons"])
        self.ai.assert_not_called()

    def test_ambiguous_request(self):
        self.setup_meal()
        self.ai.side_effect = TimeoutError
        for _ in range(2):
            self.assertIn(["waiting", "unsettled", 2], self.entry("run")["reasons"])
        self.assertEqual(self.ai.call_count, 1)

    def test_duplicate_only(self):
        self.setup_meal()
        self.answer = batch([item()], [item(appearance="same", prior=1, amount=2)])
        self.entry("run")
        self.assertEqual(self.n.rows[1]["状態"], "除外")
        self.assertEqual(self.n.daily[date_for(self.t)]["Kcal"], 120)

    def test_partial_response_not_rebilled(self):
        self.setup_meal()
        self.answer = batch([item()])
        first = self.entry("run")
        self.assertEqual(first["charges"]["unsettled"], 0)
        self.entry("run")
        self.assertEqual(self.ai.call_count, 1)
        self.assertFalse(self.n.daily)
        self.assertEqual([r["状態"] for r in self.n.rows], ["失敗", "失敗"])

    def test_separate_authorization(self):
        self.authorize()
        self.c["meal_groups"] = True
        self.box.add(t=self.t)
        self.assertIn(["waiting", "live_permission", 1], self.entry("run")["reasons"])
        self.ai.assert_not_called()

    def test_prior_trial_member_does_not_block_other_food(self):
        self.setup_meal()
        trial = "trial:" + drop_hash(self.box.files["1"][1])
        j = Journal(self.db)
        try:
            owner = "trial:" + "a" * 64
            c = shadow(paid=True, meal_groups=True)
            c["pricing"] = self.c["pricing"]
            j.reserve(owner, c, self.t, members=[owner, trial])
            with j.db:
                j.db.execute("update costs set paid=1,result='[]' where id=?", (owner,))
        finally:
            j.db.close()
        self.answer = batch([item()])
        a = self.entry("run")
        self.assertIn(["waiting", "other_mode", 1], a["reasons"])
        self.assertEqual((a["group_images"], self.ai.call_count), (1, 1))
