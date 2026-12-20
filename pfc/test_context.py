"""Fabricated merchants, times and positions. Never query a connected DB."""

import unittest
from datetime import UTC, timedelta
from io import BytesIO
from unittest.mock import Mock, patch

from context_rehearsal import NOODLE, SHOP, comparison, nearby, pay, stay
from context_source import FIELDS, ContextReader, session_facts, window
from domain import Hold, prepare, resolve, total
from intake import Journal, dump
from official import Official
from PIL import Image
from PIL.TiffImagePlugin import IFDRational
from pipeline import Pipeline
from store_match import alias, payment, point, rank
from test_meal import Box, Fake, T, dish, image
from test_trial import shadow


class Matching(unittest.TestCase):
    def test_two_notifications_no_double_count(self):
        facts = {"expenses": [pay()], "locations": [nearby()]}
        hint = rank(dish(), [SHOP], T, "EXIF", facts)
        self.assertAlmostEqual(hint["distance_m"], 30, delta=1)
        self.assertTrue(hint["at_store_hint"])
        facts["expenses"].append(pay())
        self.assertEqual(hint, rank(dish(), [SHOP], T, "EXIF", facts))
        self.assertNotIn("local-only", hint["note"])
        self.assertNotIn(str(SHOP["lng"]), hint["note"])
        facts["bases"] = [
            {"Latitude": SHOP["lat"], "Longitude": SHOP["lng"], "Radius_m": 100}
        ]
        label = dish(brand=SHOP["brand"])
        household = rank(label, [SHOP], T, "EXIF", facts)
        self.assertFalse(household["at_store_hint"])
        self.assertEqual(household["merchant"], SHOP["brand"])

    def test_prepaid_bulk_and_other_food(self):
        facts = {"expenses": [pay(NOODLE, Amount=99999)], "stays": [stay()]}
        d = dish("麺", uncertain=True)
        hint = rank(d, [NOODLE], T, "EXIF", facts)
        self.assertIn("滞在", hint["reasons"])
        self.assertIn("仮決済先", hint["reasons"])
        self.assertIsNone(rank(dish("プリン"), [NOODLE], T, "EXIF", facts))
        self.assertEqual(resolve(d, [], [])["状態"], "暫定")
        self.assertNotIn("99999", hint["note"])
        self.assertEqual(alias("Ｓ　まーと"), alias("sﾏｰﾄ"))
        self.assertEqual(alias("ＴＳ 麺"), alias("ts麺"))

    def test_time_and_rejected_events(self):
        for bad in (
            {"FamilyCard": True},
            {"FamilyCard": None},
            {"Status": "Refunded"},
            {"Status": "取消"},
            {"Source": "チャージ"},
            {"Source": "duplicate"},
            {"Source": "返金"},
        ):
            self.assertIsNone(payment(pay(**bad), T))
        for when in (T.replace(hour=5), T.replace(hour=0)):
            for delta, word in ((-2, "決済先"), (2, "決済後")):
                t = (when + timedelta(minutes=delta)).astimezone(UTC)
                self.assertEqual(
                    payment(pay(Date=t.isoformat(), Status="Settled"), when)[1], word
                )
        self.assertEqual(payment(pay(Date=T.date().isoformat()), T)[1], "日付のみ")
        notify = pay(Date=T.date().isoformat(), **{"Received At": T.isoformat()})
        self.assertEqual(payment(notify, T)[1], "通知のみ")
        self.assertIsNone(payment(pay(Date="bad"), T))
        self.assertIsNone(payment(pay(minutes=92), T))
        self.assertNotIn("05:00:00", dump(window("expenses", T.replace(hour=5))))

    def test_dense_moving_missing_and_upload(self):
        self.assertIsNone(point("nan", 1))
        self.assertIsNone(point(1000, 1))
        facts = {"expenses": [pay(Status="Paid")], "locations": [nearby()]}
        other = dict(SHOP, branch="黄店")
        self.assertIsNone(rank(dish(), [SHOP, other], T, "EXIF", facts))
        self.assertFalse(
            rank(dish(), [dict(SHOP, multi_floor=True)], T, "EXIF", facts)[
                "at_store_hint"
            ]
        )
        self.assertIsNone(
            rank(dish(), [SHOP], T, "server_modified", {"expenses": [pay()]})
        )
        for bad in (
            {"Latitude (raw)": "NaN"},
            {"Longitude (raw)": None},
            {"PlaceCategory": "移動中"},
            {"Time": (T - timedelta(hours=1)).isoformat()},
        ):
            facts["locations"] = [dict(nearby(), **bad)]
            self.assertFalse(rank(dish(), [SHOP], T, "EXIF", facts)["at_store_hint"])
        facts["locations"] = [nearby(), nearby(NOODLE)]
        self.assertFalse(rank(dish(), [SHOP], T, "EXIF", facts)["at_store_hint"])
        gps = {"point": (SHOP["lat"], SHOP["lng"]), "accuracy": 1500}
        self.assertFalse(
            rank(dish(), [SHOP], T, "EXIF", {"expenses": [pay(Status="Paid")]}, gps)[
                "at_store_hint"
            ]
        )
        self.assertIsNone(rank(dish(), [SHOP], T, "EXIF", {"locations": [nearby()]}))

    def test_gps_before_clean(self):
        raw = BytesIO()
        ex = Image.Exif()
        ex[34853] = {
            1: "N",
            2: tuple(map(IFDRational, [0, 30, 0])),
            3: "W",
            4: tuple(map(IFDRational, [120, 0, 0])),
            31: IFDRational(8),
        }
        Image.new("RGB", (64, 64), "red").save(raw, format="JPEG", exif=ex)
        gps = {}
        cleaned, _, _ = prepare(
            raw.getvalue(), {"server_modified": T.isoformat()}, local_gps=gps
        )
        self.assertEqual(gps, {"point": (0.5, -120.0), "accuracy": 8})
        with Image.open(BytesIO(cleaned)) as im:
            self.assertFalse(im.getexif())

    def test_gps_recheck_without_raw_point(self):
        from store_match import coarse_gps

        sample = {"point": (0.500033, -120.0), "accuracy": 12}
        proof = coarse_gps(T, [SHOP], {}, sample)
        self.assertNotIn("0.500033", dump(proof))
        self.assertTrue(
            rank(dish(), [SHOP], T, "EXIF", {"expenses": [pay()]}, proof)[
                "at_store_hint"
            ]
        )

    def test_comparison(self):
        report = comparison()["results"]
        self.assertEqual([v["correct"] for v in report.values()], [1, 2, 3])
        self.assertEqual([v["wrong"] for v in report.values()], [0, 1, 1])
        self.assertTrue(
            all(
                v["unscored"] == 2
                and v["nutrition_n"] == 3
                and v["mae"] == report["photo"]["mae"]
                for v in report.values()
            )
        )


class ReaderTest(unittest.TestCase):
    def test_read_only_projection(self):
        with self.assertRaises(Hold):
            ContextReader(shadow(), {})
        db, ds = "1" * 32, "2" * 32
        cfg = {
            "mode": "LIVE",
            "environment": "production",
            "context": {"sources": {"expenses": {"database": db, "data_source": ds}}},
        }
        reader = ContextReader(cfg, {})
        meta = {
            "id": ds,
            "parent": {"database_id": db},
            "properties": {
                k: {"type": v, "id": k} for k, v in FIELDS["expenses"].items()
            },
        }
        reader.fetch = Mock(
            side_effect=[
                meta,
                {"results": [], "has_more": True, "next_cursor": "more"},
                {"results": [], "has_more": False},
            ]
        )
        reader.load(T, False)
        self.assertEqual(reader.fetch.call_count, 3)
        url, body = reader.fetch.call_args.args
        self.assertIn("data_sources/" + ds + "/query?", url)
        for col in ["Raw", "Email", "Amount", "Currency", "Latitude"]:
            self.assertNotIn(col, url)
        self.assertIn("FamilyCard", url)
        self.assertIn("Received+At", url)
        self.assertEqual(body["start_cursor"], "more")
        for bad in [dict(meta, parent={"database_id": ds}), PermissionError()]:
            reader = ContextReader(cfg, {})
            reader.fetch = Mock(side_effect=[bad])
            self.assertEqual(reader.load(T, False)["expenses"], [])
            self.assertEqual(reader.fetch.call_count, 1)

    def test_notion_note_rechecks_protection_and_readback(self):
        from notion import Notion

        db = "2" * 32
        n = object.__new__(Notion)
        n.c = {"log": db}
        n.schema = {
            "食事日時": {"date": {}},
            "理由": {"rich_text": {}},
            "修正保護": {"checkbox": {}},
        }

        def page(reason="", locked=False):
            return {
                "id": "1" * 32,
                "parent": {"data_source_id": db},
                "properties": {
                    "食事日時": {"type": "date", "date": {"start": T.isoformat()}},
                    "理由": {
                        "type": "rich_text",
                        "rich_text": [{"plain_text": reason}],
                    },
                    "修正保護": {"type": "checkbox", "checkbox": locked},
                },
            }

        row = {"id": "1" * 32, "食事日時": T.isoformat()}
        for prior in (
            page("個人メモ"),
            page(locked=True),
            dict(page(), parent={"data_source_id": "3" * 32}),
        ):
            n.call = Mock(return_value=prior)
            with self.assertRaises(Hold):
                n.context_note(row, "", "試験")
            self.assertEqual(n.call.call_count, 1)
        n.call = Mock(side_effect=[page(), {}, page("試験")])
        n.context_note(row, "", "試験")
        self.assertEqual(n.call.call_count, 3)
        self.assertEqual(list(n.call.call_args_list[1].args[1]["properties"]), ["理由"])

    def test_diary_excludes_text_and_duplicate_sources(self):
        payload = {
            "version": "location-facts-v2",
            "expenses": [pay()],
            "events": ["private"],
            "main_sessions": [
                {
                    "start_iso": T.isoformat(),
                    "end_iso": T.isoformat(),
                    "location": "private",
                    "category": "Home",
                    "duration_min": 1,
                }
            ],
        }
        facts = session_facts([{"Location Evidence JSON": dump(payload)}])
        self.assertNotIn("private", dump(facts))
        self.assertNotIn("Merchant", dump(facts))
        reader = ContextReader(
            {"mode": "LIVE", "environment": "production", "context": {}}, {}
        )
        reader.rows = Mock(side_effect=lambda k, _: [stay()] if k == "stays" else [])
        reader.load(T, True)
        self.assertNotIn("daily", [c.args[0] for c in reader.rows.call_args_list])


class PipelineTest(unittest.TestCase):
    def setUp(self):
        self.j = Journal(":memory:", initialize=True)
        self.addCleanup(self.j.db.close)
        self.n = Fake()
        self.box = Box()
        self.facts = {"expenses": [pay(Status="Paid")], "locations": [nearby()]}
        self.cfg = shadow(
            paid=True,
            context={
                "enabled": True,
                "location": True,
                "shops": [SHOP],
                "sources": {"expenses": {"database": "must-not-use"}},
                "test_evidence": self.facts,
            },
        )
        self.enterContext(
            patch("intake.request", side_effect=AssertionError("no network"))
        )
        self.reader = self.enterContext(
            patch(
                "meal_context.ContextReader",
                side_effect=AssertionError("no production"),
            )
        )
        self.clock = T

        def note(row, previous, value):
            self.assertEqual(self.n.rows[int(row["id"])].get("理由", ""), previous)
            self.n.rows[int(row["id"])]["理由"] = value

        self.n.context_note = Mock(side_effect=note)
        self.run_once()
        self.assertEqual((self.n.rows, self.n.calls), ([], 0))

    def run_once(self):
        p = Pipeline(
            self.j, self.cfg, self.n, lambda: self.clock, self.n.send, self.n.api
        )
        self.assertFalse(p.run(self.box))
        self.assertFalse(self.reader.called)
        return p

    def test_late_recheck_no_duplicate_or_rebill(self):
        data = self.facts.copy()
        self.facts.clear()
        self.box.add()
        self.run_once()
        ids = [r["明細ID"] for r in self.n.rows]
        self.assertFalse(self.n.context_note.called)
        self.facts.update(data)
        self.clock += timedelta(hours=24)
        p = self.run_once()
        self.run_once()
        self.assertEqual(self.n.context_note.call_count, 1)
        self.assertEqual(ids, [r["明細ID"] for r in self.n.rows])
        self.assertEqual(self.n.calls, 1)
        self.assertIn("撮影地点と整合", self.n.rows[0]["理由"])
        self.assertEqual(total(self.n.rows)["Kcal"], 625)
        self.assertNotIn(
            "local-only", dump(self.j.db.execute("select v from state").fetchall())
        )
        self.assertEqual(p.stats["production_writes"], 0)

    def test_pending_withdrawn_not_on_outage(self):
        self.box.add()
        self.facts["expenses"] = [pay()]
        self.run_once()
        note = self.n.rows[0]["理由"]
        self.assertIn("候補", note)
        self.facts.clear()
        self.facts["_unavailable"] = ["expenses"]
        self.run_once()
        self.assertEqual(self.n.rows[0]["理由"], note)
        self.facts.clear()
        self.facts["expenses"] = [pay(FamilyCard=True)]
        self.run_once()
        self.assertEqual(self.n.rows[0]["理由"], "")
        self.assertEqual(self.n.calls, 1)

    def test_no_mock_evidence_for_real_cache(self):
        self.cfg["paid"] = False
        p = Pipeline(self.j, self.cfg, self.n, lambda: T)
        p.run(self.box)
        self.assertNotIn("expenses", p.context.load(T, "real"))
        self.cfg["context"]["test_by_image"] = {"real": {"expenses": [pay()]}}
        self.assertIn("expenses", p.context.load(T, "real"))
        self.assertFalse(self.reader.called)

    def test_user_edits(self):
        self.facts.clear()
        self.box.add()
        self.run_once()
        self.n.rows[0].update(理由="手動メモ", 修正保護=True, 修正Kcal=0)
        self.facts["expenses"] = [pay(Status="Paid")]
        self.run_once()
        self.assertEqual(self.n.rows[0]["理由"], "手動メモ")
        self.assertFalse(self.n.context_note.called)
        self.assertEqual(total(self.n.rows)["Kcal"], 75)

    def test_same_receipt_different_photos(self):
        self.box.add()
        self.box.add("other", T + timedelta(minutes=6), image(color="purple"))
        self.run_once()
        self.run_once()
        self.assertEqual(len(self.n.rows), 4)
        self.assertEqual(self.n.calls, 2)
        self.assertEqual(self.n.context_note.call_count, 2)
        self.assertEqual(total(self.n.rows)["Kcal"], 1250)

    def test_base_outage_uses_no_locations(self):
        self.facts["_unavailable"] = ["bases"]
        self.box.add()
        self.run_once()
        self.assertNotIn("撮影地点と整合", self.n.rows[0]["理由"])
        self.assertNotIn(SHOP["branch"], self.n.rows[0]["理由"])
        self.clock += timedelta(days=5)
        self.run_once()
        self.assertFalse(self.j.keys("mock:SHADOW:match:"))

    def test_location_permission_and_age(self):
        self.facts.clear()
        self.box.add()
        self.run_once()
        self.clock += timedelta(hours=49)
        self.facts.update(expenses=[pay(Status="Paid")])
        self.run_once()
        self.assertFalse(self.n.context_note.called)

    def test_disabled_or_missing(self):
        self.cfg["context"]["enabled"] = False
        self.box.add()
        self.run_once()
        self.assertFalse(self.n.context_note.called)
        self.assertEqual(total(self.n.rows)["Kcal"], 625)
        self.cfg["context"]["enabled"] = True
        self.cfg["context"]["location"] = False
        self.box.add("next", T + timedelta(minutes=10), image(color="blue"))
        self.run_once()
        self.assertEqual(self.n.context_note.call_count, 1)
        self.assertNotIn("撮影地点と整合", self.n.rows[2]["理由"])
        self.assertEqual(total(self.n.rows)["Kcal"], 1250)

    def test_official_menu(self):
        calls = []

        class Provider:
            max_actions = 1
            max_yen = 0

            def lookup(self, query, hosts):
                calls.append(query)
                return {
                    **query,
                    "stage": "",
                    "unit": "g",
                    "country": "JP",
                    "version": "1",
                    "basis": 100,
                    "url": "https://example.org/nutrition",
                    "store_url": "https://example.org/shop",
                    "Kcal": 200,
                    "checked": "2025-01-01",
                    "variable": False,
                    "customized": False,
                }

        shop = dict(
            SHOP, sizes=["150g"], url="https://example.org/shop", checked="2025-01-01"
        )
        d = dish(
            brand=SHOP["brand"],
            spec="150g",
            unit="g",
            amount=150,
            basis=100,
            country="JP",
            version="1",
        )
        hint = rank(d, [shop], T, "EXIF", self.facts)

        def lookup(item, shop=shop):
            return Official(
                self.j, Provider(), enabled=True, clock=lambda: T
            ).for_store(item, ["example.org"], hint, shop, "internal")

        self.assertIsNone(lookup(d, dict(shop, url="https://elsewhere.org/store")))
        self.assertIsNone(lookup(d, dict(shop, variable=True)))
        self.assertIsNone(lookup(dict(d, spec="200g")))
        self.assertIsNone(lookup(dict(d, brand="")))
        for _ in range(2):
            row = resolve(d, [], ["example.org"], lambda item, _: lookup(item))
            self.assertEqual(row["出典URL"], "https://example.org/nutrition")
            self.assertEqual(total([row])["Kcal"], 300)
            self.assertIn("Fat=推定", row["根拠"])
        self.assertIsNone(lookup(dict(d, version="2")))
        self.assertEqual(len(calls), 1)
        self.assertEqual(set(calls[0]), {"brand", "branch", "name", "spec"})
        self.assertEqual(lookup(d)["店舗URL"], shop["url"])
        miss = Mock(max_actions=1, max_yen=0)
        miss.lookup.return_value = {"materials": ["wheat"]}
        for pid in ("next-1", "next-2"):
            search = Official(self.j, miss, enabled=True, clock=lambda: T)
            self.assertIsNone(
                search.for_store(dict(d, version="2"), ["example.org"], hint, shop, pid)
            )
        self.assertEqual(miss.lookup.call_count, 1)
        provider = Provider()
        bad = Mock(max_actions=1, max_yen=0)
        bad.lookup.return_value = dict(
            provider.lookup(calls[0], []),
            store_url="https://example.org/other",
            version="3",
        )
        self.assertIsNone(
            Official(self.j, bad, enabled=True, clock=lambda: T).for_store(
                dict(d, version="3"), ["example.org"], hint, shop, "other"
            )
        )
        self.assertTrue(bad.lookup.called)
