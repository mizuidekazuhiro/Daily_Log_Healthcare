import unittest
from unittest.mock import patch

import diary_sync as m

DAY = m.CONFIG["first_day"]
FULL = [625, 56.5, 15.2, 65.2]
HALF = [350, 31.5, 10.2, 32.7]


class Fake:
    def __init__(self):
        self.rows = {m.H: (None, m.EMPTY, ""), m.D: ("d", m.EMPTY, "")}
        self.writes = []
        self.lost = False

    def read(self, ds, day):
        return self.rows[ds]

    def health(self, day, ident, vals):
        self.rows[m.H] = ("h", vals, "")
        self.writes.append("health")
        return "h"

    def ingest(self, day, health, daily):
        vals = self.rows[m.H][1]
        self.rows[m.D] = ("d", vals, m.prefix(vals) + "— kg")
        self.writes.append("ingest")
        if self.lost:
            raise TimeoutError()
        return "d"

    def clear_owned(self, ident, summary):
        self.rows[m.D] = ("d", m.EMPTY, "")
        self.writes.append("clear")


class Bridge(unittest.TestCase):
    def test_adopt_matching_day_read_only(self):
        self.send()
        prior = self.state.copy()
        self.state.clear()
        self.fake.writes.clear()
        with self.assertRaises(m.Hold):
            m.sync(self.fake, self.state, lambda: None, DAY, HALF, False, True)
        self.assertFalse(self.state)
        m.sync(self.fake, self.state, lambda: None, DAY, FULL, False, True)
        self.assertEqual(self.state, prior)
        self.assertFalse(self.fake.writes)

    def setUp(self):
        self.fake = Fake()
        self.state = {}

    def send(self, v=FULL, apply=True, day=DAY):
        return m.sync(self.fake, self.state, lambda: None, day, v, apply)

    def test_replay_and_correction(self):
        self.assertEqual(self.send(apply=False), "ready")
        self.assertEqual(self.fake.writes, [])
        self.assertEqual(self.send(), "synced")
        self.assertEqual(self.send(), "verified")
        self.assertEqual(self.fake.writes, ["health", "ingest"])
        for v in [HALF, [0, 0, 0, 0]]:
            self.send(v)
            self.assertEqual(self.fake.rows[m.D][1], v)
        self.assertEqual(self.send(m.EMPTY), "cleared")
        self.assertEqual(self.send(m.EMPTY), "verified")

    def test_unknown_timeout(self):
        self.fake.lost = True
        with self.assertRaises(TimeoutError):
            self.send()
        self.assertEqual(self.send(), "verified")
        self.assertEqual(self.fake.writes, ["health", "ingest"])

    def test_foreign_values_and_user_edit(self):
        for ds in (m.H, m.D):
            self.setUp()
            self.fake.rows[ds] = ("id", HALF, "")
            with self.assertRaisesRegex(m.Hold, "value_conflict"):
                self.send()
            self.assertEqual(self.fake.writes, [])
        self.setUp()
        self.send()
        self.fake.rows[m.D] = ("d", FULL, "本人メモ")
        with self.assertRaisesRegex(m.Hold, "summary_conflict"):
            self.send(HALF)
        self.assertEqual(self.fake.writes, ["health", "ingest"])

    def test_invalid_input_and_missing(self):
        self.assertEqual(self.send(m.EMPTY), "untracked")
        with self.assertRaisesRegex(m.Hold, "cutover"):
            self.send(day="1900-01-01")
        for bad in [[0, 1, 2, None], [-1, 10, 15, 20], [20000, 0, 0, 0]]:
            with self.assertRaises(m.Hold):
                self.send(bad)
        self.assertEqual(self.fake.writes, [])

    def test_identity(self):
        r = m.Remote.__new__(m.Remote)
        r.params = {m.D: [], m.H: []}
        for ds in (m.H, m.D):
            with (
                patch.object(
                    m, "api", return_value={"results": [{}, {}], "has_more": False}
                ),
                self.assertRaisesRegex(m.Hold, "duplicate"),
            ):
                r.read(ds, DAY)
            with (
                patch.object(
                    m,
                    "api",
                    return_value={
                        "results": [{"parent": {"database_id": "foreign"}}],
                        "has_more": False,
                    },
                ),
                self.assertRaisesRegex(m.Hold, "page_parent"),
            ):
                r.read(ds, DAY)

    def test_writes_are_scoped(self):
        r = m.Remote.__new__(m.Remote)
        with patch.object(m, "api", return_value={"id": "h"}) as api:
            r.health(DAY, None, FULL)
            self.assertEqual(
                set(api.call_args.args[2]["properties"]), set(m.KEYS) | {"Date", "Name"}
            )
            r.health(DAY, "h", HALF)
            self.assertEqual(set(api.call_args.args[2]["properties"]), set(m.KEYS))
            r.clear_owned("d", m.prefix(FULL) + "— kg")
            self.assertEqual(
                set(api.call_args.args[2]["properties"]), set(m.KEYS) | {m.SUMMARY}
            )
        with (
            patch.dict(m.os.environ, {"PFC_DIARY_WORKER": "mock"}),
            patch.object(
                m,
                "send",
                return_value={
                    "ok": True,
                    "updated": True,
                    "health_page_id": "h",
                    "page_id": "d",
                    "target_date": DAY,
                },
            ) as send,
        ):
            r.ingest(DAY, "h", "d")
            self.assertTrue(
                send.call_args.args[0].endswith("/execute/api/daily_log/ingest_health")
            )
            self.assertEqual(send.call_args.args[3], {"target_date": DAY})
