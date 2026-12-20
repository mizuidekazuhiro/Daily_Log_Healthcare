"""No personal data, provider or Windows credentials; even the paid entry uses a stub."""

import os
import unittest
from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from domain import KEYS, Hold, resolve, total, validate
from evaluate import evaluate, replay
from intake import TEST_FOLDER, Journal, cost, drop_hash, dump
from job import trial
from official import Official
from pipeline import Pipeline, classify_dishes
from rehearsal import week
from test_meal import CFG, Box, Fake, T, answer, bento, dish, image


def shadow(**kwargs):
    c = deepcopy(CFG)
    c.update(
        mode="SHADOW",
        environment="test",
        trial=True,
        paid=False,
        folder=TEST_FOLDER,
        test_folder_id="id:fixture",
    )
    c.update(kwargs)
    return c


def reference(name="弁当", values=(275, 25, 5, 32.5), **kw):
    t = {
        "name": name,
        "evidence": "local-only-secret",
        "unit": "食",
        "amount": 0.5,
        **dict(zip(KEYS, values)),
    }
    t.update(kw)
    return {
        "image_id": "a" * 64,
        "kind": "weighed",
        "allow_external": True,
        "truth": [t],
    }


class TrialTest(unittest.TestCase):
    def setUp(self):
        self.tmp = TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.enterContext(patch("intake.pin_path", return_value=self.root / "pin"))
        self.enterContext(
            patch("intake.request", side_effect=AssertionError("network forbidden"))
        )
        self.j = Journal(self.root / "db", initialize=True)
        self.addCleanup(self.j.db.close)
        self.j.bind()
        self.cfg = shadow(paid=True)

    def test_no_normal_charging(self):
        for mode in ("SHADOW", "LIVE"):
            cfg = self.cfg if mode == "SHADOW" else CFG
            for flag in (False, True):
                c = dict(cfg, trial=flag)
                with self.assertRaisesRegex(Hold, "trial_cli_only"):
                    Pipeline(self.j, c, Fake()).run(Box())
                if mode == "LIVE" or not flag:
                    with self.assertRaisesRegex(Hold, "trial_guard"):
                        trial(self.j, c, None, None)
        self.assertEqual(self.j.charges()["attempts"], 0)

    def test_paid_route_with_mock_transport_and_replay(self):
        cfg = self.cfg
        fixture = self.root / "fixture.jpg"
        fixture.write_bytes(image())
        ref = reference()
        self.enterContext(patch.dict(os.environ, PFC_OPENAI_KEY="mock"))
        self.enterContext(patch("intake.now", return_value=T))
        mock = self.enterContext(patch("intake.request"))
        mock.return_value.json.return_value = answer()
        with self.assertRaisesRegex(Hold, "wrong_fixture"):
            trial(self.j, cfg, fixture, ref)
        ref["image_id"] = drop_hash(fixture.read_bytes())
        for bad in ({"allow_external": False}, {"truth": None}):
            with self.assertRaisesRegex(Hold, "approval"):
                trial(self.j, cfg, fixture, dict(ref, **bad))
        self.assertFalse(mock.called)
        # Isolate the rate validity window from the runner's current date.

        self.assertEqual(trial(self.j, cfg, fixture, ref)["dishes"], 2)
        self.assertEqual(trial(self.j, cfg, fixture, ref)["resends"], 1)
        self.assertNotIn("local-only-secret", dump(mock.call_args.kwargs))
        result = replay(self.j, ref, [bento()], [])
        self.assertEqual(
            (mock.call_count, result["additional_api_calls"], result["resends"]),
            (1, 0, 1),
        )
        self.assertGreater(result["usage_estimate_microyen"], 0)
        self.assertEqual(result["ledger"]["unsettled"], 0)
        self.assertEqual(self.j.daily_charges(T)["attempts"], 1)

    def test_pin_and_legacy_cost(self):
        other = Journal(self.root / "other", initialize=True)
        self.addCleanup(other.db.close)
        with self.assertRaisesRegex(Hold, "already_bound"):
            other.bind()
        with self.assertRaisesRegex(Hold, "billing_ledger"):
            other.reserve("trial:x", self.cfg, T)
        self.j.db.execute(
            "insert into costs(id,month,trial,reserved,paid) values(?,?,?,?,?)",
            ("x", "2026-12", 0, 29999999, 29999999),
        )
        self.j.db.commit()
        with self.assertRaisesRegex(Hold, "legacy_cost"):
            self.j.reserve("trial:x", self.cfg, T)
        with self.assertRaisesRegex(Hold, "budget"):
            self.j.reserve("trial:y", self.cfg, T)
        with self.assertRaisesRegex(Hold, "rates"):
            self.j.reserve("trial:y", self.cfg, T.replace(month=3))

    def test_precise_ceiling_and_pending(self):
        maximum = cost(self.cfg["pricing"], 8192, 2048)
        self.cfg["trial_yen"] = (maximum - 1) / 1e6
        with self.assertRaisesRegex(Hold, "budget"):
            self.j.reserve("trial:a", self.cfg, T)
        self.cfg["trial_yen"] = 30
        self.j.reserve("trial:a", self.cfg, T)
        self.assertEqual(self.j.charges()["pending_microyen"], maximum)
        self.cfg["pricing"]["as_of"] = "2027-02-01"
        with self.assertRaisesRegex(Hold, "unsettled"):
            self.j.reserve("trial:b", self.cfg, T.replace(month=2))
        self.assertEqual(self.j.daily_charges(T)["pending_microyen"], maximum)

    def test_wrong_input_and_target(self):
        box = Box()
        n = Fake()
        for wrong in (
            {"folder": "/{year}_meal"},
            {"environment": "production"},
            {"test_folder_id": ""},
        ):
            with self.assertRaisesRegex(Hold, "test_folder"):
                Pipeline(self.j, shadow(**wrong), n, lambda: T).run(box)
        box.add("history", T)
        p = Pipeline(self.j, shadow(), n, lambda: T)
        with patch("pipeline.Dropbox", side_effect=Hold("test_folder")):
            self.assertEqual(p.run(), ["test_folder"])
            self.assertIsNone(self.j.get("SHADOW:target"))
        self.assertFalse(p.run(box))
        self.assertEqual((box.reads, box.pages), (0, 0))
        with self.assertRaisesRegex(Hold, "target_changed"):
            Pipeline(self.j, shadow(test_folder_id="id:changed"), n, lambda: T).run(box)
        box.add("bad")
        box.files["bad"][0]["path_lower"] = "/2027_meal/f.jpg"
        self.assertEqual(p.run(box), ["test_entry"])
        self.assertEqual(box.reads, 0)

    def test_only_matching_trial_cache(self):
        box = Box()
        n = Fake()
        p = Pipeline(self.j, shadow(), n, lambda: T)
        self.assertFalse(p.run(box))
        box.add()
        h = box.files["a"][0]["content_hash"]
        self.j.infer(h, b"x", self.cfg, n.api, lambda: T)
        self.assertFalse(p.run(box))
        self.assertEqual(
            self.j.db.execute(
                "select reason from photos where id=?", ("SHADOW:" + h,)
            ).fetchone(),
            ("awaiting_trial",),
        )
        self.assertFalse(n.rows)
        self.j.db.execute(
            "insert into costs(id,month,trial,reserved,paid,result) values(?,?,?,?,?,?)",
            ("trial:" + h, "2027-01", 1, 100, 100, dump([dish()])),
        )
        self.j.db.commit()
        n.m.update(完全一致ID=h, 基準量=0)
        self.assertFalse(p.run(box))
        self.assertTrue(n.rows[0]["写真ID"].startswith("shadow-v2-"))
        self.assertEqual(n.rows[0]["状態"], "暫定")
        self.assertFalse(p.run(box))
        self.assertEqual((len(n.rows), n.calls, box.reads), (1, 1, 1))
        self.assertFalse(n.writes or n.daily)

    def test_foreign_line(self):
        box = Box()
        n = Fake()
        p = Pipeline(self.j, shadow(), n, lambda: T)
        p.run(box)
        box.add()
        h = box.files["a"][0]["content_hash"]
        n.m["完全一致ID"] = h
        pid = "shadow-v2-" + h
        n.rows.append(
            {
                "id": "unknown",
                "明細ID": pid + "-0",
                "写真ID": pid,
                "集計日": "2027-01-01",
            }
        )
        self.assertEqual(p.run(box), ["foreign_line"])
        self.assertIsNone(self.j.get(p.key("complete:" + pid)))

    def test_ledger_fault_still_records_free_work(self):
        self.j.db.execute("drop table costs")
        db = Journal(self.root / "db", free_only=True)
        self.addCleanup(db.db.close)
        b = Box()
        n = Fake()
        p = Pipeline(db, shadow(), n, lambda: T)
        self.assertEqual(p.run(b), ["ledger_invalid"])
        b.add("known")
        n.m["完全一致ID"] = b.files["known"][0]["content_hash"]
        b.add("unknown", raw=image(color="blue"))
        errors = p.run(b)
        self.assertEqual(errors, ["ledger_invalid"])
        self.assertIsNone(p.report(errors)["charges"])
        self.assertEqual(len(n.rows), 1)
        self.assertIn(("waiting", "ledger_invalid", 1), p.report(errors)["reasons"])

    def test_real_adapter_guard(self):
        from intake import Dropbox

        with (
            patch.dict(
                os.environ,
                {"PFC_TEST_DROPBOX_" + k: "mock" for k in ("ID", "SECRET", "REFRESH")},
            ),
            patch("intake.request") as http,
        ):
            with self.assertRaisesRegex(Hold, "test_folder"):
                Dropbox(shadow(folder="/2026_meal"))
            self.assertEqual(http.call_count, 0)
            info = {".tag": "folder", "id": "id:other", "path_lower": TEST_FOLDER}
            http.return_value.json.side_effect = [{"access_token": "mock"}, info]
            with self.assertRaisesRegex(Hold, "test_folder"):
                Dropbox(shadow())
            self.assertEqual(http.call_count, 2)
            self.assertTrue(http.call_args.args[1].endswith("/get_metadata"))
            self.assertEqual(http.call_args.kwargs["json"], {"path": TEST_FOLDER})

    def test_no_replay_if_lost_or_invalid(self):
        self.j.reserve("trial:x", self.cfg, T)
        with self.j.db:
            self.j.db.execute("delete from costs")
        with self.assertRaisesRegex(Hold, "ledger_invalid"):
            self.j.reserve("trial:y", self.cfg, T)

    def test_older_ledger_at_same_path(self):
        before = self.j.get("billing_id")
        self.j.reserve("trial:x", self.cfg, T)
        self.assertNotEqual(before, self.j.get("billing_id"))
        self.j.set("billing_id", before)
        with self.assertRaisesRegex(Hold, "billing_ledger"):
            self.j.reserve("trial:y", self.cfg, T)

    def test_non_food_reuse(self):
        calls = []

        def api(_):
            calls.append(1)
            response = answer()
            response["output"][0]["content"][0]["text"] = '{"dishes":[]}'
            return response

        for _ in range(2):
            self.assertEqual(self.j.infer("nonfood", b"", self.cfg, api, lambda: T), [])
        self.assertEqual(len(calls), 1)

    def test_rehearsal(self):
        result = week()
        self.assertEqual(result["observed_days"], 0)
        self.assertEqual(sum(d["duplicates"] for d in result["daily"]), 1)
        self.assertTrue(all(d["production_writes"] == 0 for d in result["daily"]))
        self.assertEqual(result["daily"][-1]["mock_unsettled"], 1)
        self.assertEqual(result["daily"][-1]["charges"]["pending_microyen"], 0)


class EvaluationTest(unittest.TestCase):
    def test_recipe_in_other_containers(self):
        m = dict(bento(), 別名="手製, お弁当　，弁当Ａ", 調理状態="調理済み")
        for alias in ("お弁当", " 弁当a "):
            d = dish(alias, (500, 40, 8, 60), unit="人前", stage="調理後", fraction=0.5)
            report = evaluate([d], [m], [], reference(aliases=[alias], master_id="m"))
            self.assertEqual(report["ai"]["details"][0]["abs_kcal"], 225)
            self.assertEqual(report["final"]["details"][0]["abs_kcal"], 0)
            self.assertEqual(report["final"]["details"][0]["delta"]["Protein"], 0)
            self.assertEqual(report["final"]["wrong_master"], 0)
            for change in (
                {"unit": "個"},
                {"stage": "調理前"},
                {"brand": "X"},
                {"uncertain": True},
            ):
                row = resolve(dict(d, **change), [m], [])
                self.assertIsNone(row["Master"])
                self.assertEqual(row["状態"], "暫定")

    def test_unknown_non_food_and_partial(self):
        d = dish("パフェ", uncertain=True, fraction=0.25)
        ref = reference("パフェ", (None, None, None, None), amount=None)
        ref["kind"] = "functional"
        res = evaluate([d], [], [], ref)
        self.assertIsNone(res["final"]["mean_absolute_error"]["Kcal"])
        self.assertIsNone(res["final"]["wrong_master"])
        self.assertTrue(res["final"]["details"][0]["provisional"])
        self.assertNotIn(
            "matched", evaluate([d], [], [], dict(ref, truth=None))["final"]
        )
        self.assertEqual(
            evaluate([], [], [], dict(ref, kind="non_food", truth=[]))["ai"][
                "unmatched"
            ],
            0,
        )
        self.assertEqual(evaluate([], [], [], ref)["ai"]["missed"], 1)
        self.assertEqual(
            evaluate([d], [], [], dict(ref, kind="non_food", truth=[]))["ai"][
                "unmatched"
            ],
            1,
        )
        self.assertEqual(validate({"dishes": []}), [])
        with self.assertRaises(Hold):
            validate({"dishes": None})

    def test_label_score_and_size(self):
        d = dish("商品", unit="ｇ", amount=150, basis=100)
        d["label"]["Kcal"] = 200
        d["estimate"]["Fat"] = 0
        ref = reference(
            "商品",
            (300, None, 0, None),
            amount=150,
            unit="g",
            label_basis=100,
            label={"Kcal": 200, "Fat": 0},
        )
        ref["kind"] = "label"
        res = evaluate([d], [], [], ref)
        item = res["ai"]["details"][0]
        self.assertEqual(item["label_match"], {"Kcal": True, "Fat": False})
        self.assertEqual(item["values"]["Kcal"], 300)
        self.assertNotIn("Fat", item["percent"])
        self.assertIsNone(res["ai"]["mean_absolute_error"]["Protein"])
        ref["truth"][0]["spec"] = "別容量"
        self.assertEqual(evaluate([d], [], [], ref)["final"]["missed"], 1)

    def test_dishes_and_master_mismatch(self):
        items = validate(
            {
                "dishes": [
                    dish(),
                    dish("米", part_of=" 弁当 "),
                    dish("卵", (75, 6.5, 5.2, 0.2)),
                ]
            }
        )
        lines = classify_dishes(items, [bento()], [])
        self.assertEqual(total(lines)["Kcal"], 625)
        report = evaluate(items, [bento()], [], reference(master_id="other"))
        self.assertEqual(report["final"]["wrong_master"], 1)
        self.assertEqual(report["ai"]["unmatched"], 1)
        self.assertEqual(report["final"]["master_count"], 1)
        items[1]["uncertain"] = True
        self.assertEqual(
            [x["状態"] for x in classify_dishes(items, [bento()], [])], ["採用", "暫定"]
        )

    def test_official_contract(self):
        j = Journal(":memory:", initialize=True)
        self.addCleanup(j.db.close)
        hosts = ["example.org"]
        d = dish(
            "商品",
            brand="A",
            spec="150g",
            unit="g",
            country="JP",
            version="V1",
            basis=100,
            amount=150,
        )

        class Provider:
            calls = 0
            max_yen = 0
            max_actions = 1

            def __init__(self):
                self.data = {
                    "url": "https://example.org/p",
                    "checked": "2025-01-01",
                    "basis": 100,
                    "Kcal": 200,
                }

            def lookup(self, product, allowed):
                self.calls += 1
                return dict(product, **self.data)

        p = Provider()

        def fetch(x, enabled=True):
            return resolve(
                x, [], hosts, Official(j, p, enabled=enabled, clock=lambda: T)
            )

        fetch(d, False)
        fetch(dict(d, spec=""))
        fetch(dict(d, label=d["estimate"]))
        p.max_actions = 2
        fetch(d)
        p.max_actions = 1
        p.max_yen = 1
        fetch(d)
        p.max_yen = 0
        self.assertFalse(p.calls)
        for _ in range(2):
            row = fetch(d)
            self.assertEqual(total([row])["Kcal"], 300)
            self.assertEqual(row["出典URL"], p.data["url"])
            self.assertIn("Protein=推定", row["根拠"])
        self.assertEqual(p.calls, 1)
        initial = p.data
        p.data = {"materials": "only"}
        for _ in range(2):
            self.assertIn("Kcal=推定", fetch(dict(d, spec="180g"))["根拠"])
        self.assertEqual(p.calls, 2)
        for change in (
            {"spec": "150g"},
            {"unit": "包装"},
            {"url": "https://other.org/p"},
            {"url": "https://example.org/p?private=value"},
            {"checked": "2999-01-01"},
            {"basis": 0},
        ):
            p.data = dict(initial, **change)
            self.assertIsNone(fetch(dict(d, spec="200g"))["出典URL"])
        self.assertEqual(p.calls, 8)
