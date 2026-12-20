"""No network or personal inputs. A simulated week is not a live observation."""

import copy
import unittest
from datetime import timedelta

from domain import Hold, date_for
from intake import Journal
from notion import Notion
from pipeline import Pipeline
from test_meal import CFG, Box, Fake, T, image


class ParentTest(unittest.TestCase):
    def test_exact_parent_and_source(self):
        parent, db, ds, other = [str(i) * 32 for i in range(1, 5)]
        n = object.__new__(Notion)
        n.c = {"parent": parent}
        info = {
            "title": [{"plain_text": "Health condition"}],
            "data_sources": [{"id": ds}],
        }
        data = {"parent": {"database_id": db}, "properties": {}}
        n.call = lambda path: {"databases/" + db: info, "data_sources/" + ds: data}[
            path
        ]
        for kind in ("page_id", "block_id"):
            info["parent"] = {"type": kind, kind: parent}
            self.assertEqual(n.props(db, ds, "Health condition"), {})
        for bad in (
            {"type": "block_id", "block_id": other},
            {"type": "workspace", "workspace": True},
            {"type": "page_id", "page_id": parent, "block_id": other},
            {"type": "database_id", "database_id": parent},
        ):
            info["parent"] = bad
            with self.assertRaises(Hold):
                n.props(db, ds, "Health condition")
        info["parent"] = {"type": "block_id", "block_id": parent}
        data["parent"]["database_id"] = other
        with self.assertRaises(Hold):
            n.props(db, ds, "Health condition")


class ShadowTest(unittest.TestCase):
    def test_seven_simulated_mornings(self):
        cfg = copy.deepcopy(CFG)
        cfg.update(
            mode="SHADOW",
            environment="test",
            trial=True,
            folder="/pfc_shadow_test",
            test_folder_id="id:test",
        )
        j = Journal(":memory:", initialize=True)
        self.addCleanup(j.db.close)
        n = Fake()
        box = Box()
        box.add("history", T - timedelta(days=2))

        def forbidden(*args):
            self.fail("Production access during SHADOW")

        n.health = n.write_health = n.send = forbidden
        morning = T.replace(hour=5, minute=21)
        run = Pipeline(j, cfg, n, lambda: morning, forbidden, n.api)
        self.assertEqual(run.run(box), [])
        self.assertEqual((box.reads, n.calls), (0, 0))
        for day in range(7):
            meal = morning + timedelta(hours=7)
            raw = image(color=(25 + 27 * day, 120, 20))
            box.add(f"fixture-{day}", meal, raw)
            box.add(f"duplicate-{day}", meal, raw)
            morning += timedelta(days=1)
            self.assertEqual(run.run(box), [])
            self.assertEqual(run.run(box), [])
            report = j.get("mock:SHADOW:sync:" + date_for(meal))["report"]
            self.assertEqual(report["values"]["Kcal"], 625)
            self.assertEqual(report["estimated"]["Kcal"], 75)
            self.assertEqual(len(report["ids"]), 2)
        n.rows[0]["倍率"] = 0.5
        self.assertEqual(run.run(box), [])
        self.assertEqual(
            j.get("mock:SHADOW:sync:" + date_for(T))["report"]["values"]["Kcal"], 350
        )
        self.assertEqual((n.calls, box.reads, len(n.rows)), (7, 7, 14))
        self.assertFalse(n.healths or n.daily)
        self.assertEqual(
            j.db.execute("select count(*) from costs where paid is null").fetchone()[0],
            0,
        )
