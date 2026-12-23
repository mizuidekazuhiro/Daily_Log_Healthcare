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
            self.assertEqual(
                api.call_args.args[2]["properties"]["Name"]["title"][0]["text"][
                    "content"
                ],
                f"Daily Log | {DAY}",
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


class PrivateLinks(unittest.TestCase):
    url = "https://www.dropbox.com/preview/2001_meal/"

    def setUp(self):
        self.links = []
        self.writes = 0
        self.day = DAY
        self.more = False
        self.lost = False
        self.book = {DAY: {"d": "d", "values": FULL}}
        self.index = {
            DAY: [self.url + "a.jpg", self.url + "a.jpg", self.url + "b%23.png"]
        }
        self.enterContext(patch.object(m, "api", self.api))
        self.persist = self.enterContext(patch.object(m, "persist"))

    def api(self, path, method="GET", data=None, params=None):
        if method == "PATCH":
            self.assertEqual(path, "pages/d")
            self.assertEqual(list(data), ["properties"])
            self.assertEqual(list(data["properties"]), [m.LINKS])
            self.links = [
                {
                    **item,
                    "plain_text": item["text"]["content"],
                    "href": item["text"]["link"]["url"],
                }
                for item in data["properties"][m.LINKS]["rich_text"]
            ]
            self.writes += 1
            if self.lost:
                raise TimeoutError()
            return {}
        if path == "pages/d/properties/photo":
            return {
                "has_more": False,
                "results": [{"rich_text": v} for v in self.links],
            }
        if method == "GET":
            self.assertEqual(path, "data_sources/" + m.D)
            return {
                "id": m.D,
                "parent": {"database_id": m.DB[m.D]},
                "properties": {
                    m.LINKS: {"id": "photo", "type": "rich_text"},
                    "Target Date": {"id": "day", "type": "date"},
                },
            }
        self.assertEqual(path, "data_sources/" + m.D + "/query")
        self.assertEqual(
            params, [("filter_properties", "day"), ("filter_properties", "photo")]
        )
        row = {
            "id": "d",
            "parent": {"database_id": m.DB[m.D], "data_source_id": m.D},
            "properties": {
                "Target Date": {"date": {"start": self.day}},
                m.LINKS: {"id": "photo", "rich_text": self.links[:25]},
            },
        }
        return {"results": [row], "has_more": self.more}

    def send(self, status="synced"):
        return m.link_days(self.book, {DAY: status}, self.index, None)

    def test_dedup_and_append(self):
        self.assertEqual(self.send(), {DAY: "linked"})
        self.assertEqual([x["plain_text"] for x in self.links], ["写真1", "　写真2"])
        self.assertEqual(self.send("unchanged"), {})
        self.index[DAY].append(self.url + "c.heic")
        self.assertEqual(self.send("verified"), {DAY: "linked"})
        self.assertEqual(len(self.links), 3)
        self.assertEqual(self.writes, 2)
        self.assertNotIn("https", str(self.book))

    def test_lost_response(self):
        self.lost = True
        self.assertEqual(self.send(), {DAY: "link_pending"})
        self.assertEqual(self.send(), {DAY: "verified"})
        self.assertEqual(self.writes, 1)

    def test_manual_and_wrong_date(self):
        self.assertEqual(self.send("conflict"), {DAY: "nutrition_pending"})
        self.more = True
        self.assertEqual(self.send(), {DAY: "link_day_ambiguous"})
        self.more = False
        self.day = "1999-11-01"
        self.assertEqual(self.send(), {DAY: "link_day_changed"})
        self.day = DAY
        self.links = [{"type": "text", "plain_text": "manual"}]
        self.assertEqual(self.send(), {DAY: "link_user_edit"})
        self.assertEqual(self.writes, 0)

    def test_only_private_previews(self):
        import stage

        valid = stage.private_preview("/2001_meal/試料 #1%.JPG")
        self.assertEqual(
            m.preview(valid), self.url + "%E8%A9%A6%E6%96%99%20%231%25.JPG"
        )
        for path in ["/other/a.jpg", "/2001_meal/a/b.jpg", "/2001_meal/a.exe"]:
            with self.assertRaises(stage.Hold):
                stage.private_preview(path)
        for value in [
            "https://www.dropbox.com/s/example",
            "https://example.invalid/a.jpg",
            self.url + "a.jpg?dl=1",
            self.url + "%2Fbad.jpg",
            self.url + "a.jpg#signed",
        ]:
            self.index[DAY] = [value]
            self.assertEqual(self.send(), {DAY: "preview_invalid"})
        self.assertEqual(self.writes, 0)

    def test_private_transport(self):
        import json
        import tempfile
        from pathlib import Path

        import stage

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            lock = root / "run.lock"
            lock.touch()
            files = [{"hash": str(i) * 64, "url": "private-input"} for i in range(9)]
            batch = [
                {"hash": x["hash"], "preview": self.url + x["hash"] + ".jpg"}
                for x in files
            ]
            with (
                patch.object(stage, "lock", lock),
                patch.object(stage, "cache", root),
                patch.object(stage, "photo", side_effect=batch),
                patch.object(
                    stage.getpass,
                    "getpass",
                    side_effect=[
                        json.dumps({"action": "download", "list": files}),
                        json.dumps({"action": "link_index", "days": self.index}),
                    ],
                ),
            ):
                self.assertEqual(stage.main("io"), {"ok": True})
                self.assertNotIn(
                    "private-input", (root / "photo-result.json").read_text()
                )
                self.assertEqual(stage.main("result"), batch)
                self.assertFalse((root / "photo-result.json").exists())
                self.assertEqual(stage.main("io"), {"ok": True})
                self.assertEqual(
                    json.loads((root / "meal-links.json").read_text()), self.index
                )
                stage.main("stop")
                self.assertEqual(list(root.iterdir()), [])

    def test_long_day(self):
        self.index[DAY] = [self.url + str(i) + ".jpg" for i in range(31)]
        self.assertEqual(self.send(), {DAY: "linked"})
        self.index[DAY].append(self.url + "more.jpg")
        self.assertEqual(self.send(), {DAY: "linked"})
        self.assertEqual(len(self.links), 32)

    def test_download_failure_continues_and_retries(self):
        import json
        import tempfile
        from pathlib import Path

        import stage

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cache = root / "work"
            cache.mkdir()
            lock = root / "run.lock"
            lock.touch()
            ids = [str(i) * 64 for i in (1, 2, 3)]
            inputs = [{"hash": h} for h in ids]
            payload = json.dumps({"action": "download", "list": inputs})
            ok = lambda h: {"hash": h, "preview": self.url + "a.jpg"}
            with (
                patch.object(stage, "root", root),
                patch.object(stage, "cache", cache),
                patch.object(stage, "lock", lock),
                patch.object(stage.getpass, "getpass", return_value=payload),
                patch.object(
                    stage,
                    "photo",
                    side_effect=[ok(ids[0]), stage.Hold("changed"), ok(ids[2])],
                ),
            ):
                self.assertEqual(stage.main("io"), {"ok": True})
                results = stage.main("result")
                self.assertEqual(
                    results,
                    [ok(ids[0]), {"hash": ids[1], "error": "changed"}, ok(ids[2])],
                )
                errors = json.loads((root / "intake-errors.json").read_text())
                self.assertEqual(errors[ids[1]]["reason"], "changed")
                self.assertNotIn("https", json.dumps(errors))
                self.assertEqual(
                    stage.failure_reason(
                        stage.Hold("private https://invalid.example/?secret=private")
                    ),
                    "validation",
                )
                self.assertEqual(
                    stage.failure_reason(ValueError("private")), "image_read"
                )
                stage.record_errors([{"hash": ids[1], "error": "changed"}])
                self.assertEqual(
                    json.loads((root / "intake-errors.json").read_text())[ids[1]][
                        "attempts"
                    ],
                    2,
                )
                stage.record_errors([ok(ids[1])])
                self.assertEqual(
                    json.loads((root / "intake-errors.json").read_text()), {}
                )
                stage.main("stop")
                self.assertFalse(lock.exists())

    def test_large_image_and_network_failures_are_isolated(self):
        import json
        import tempfile
        from pathlib import Path

        import stage

        for failure, code in [
            (stage.Image.DecompressionBombError("private"), "image_size"),
            (stage.RequestException("https://private.example/secret"), "image_read"),
        ]:
            with tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                cache = root / "work"
                cache.mkdir()
                lock = root / "run.lock"
                lock.touch()
                inputs = [{"hash": "1" * 64}, {"hash": "2" * 64}]
                with (
                    patch.object(stage, "root", root),
                    patch.object(stage, "cache", cache),
                    patch.object(stage, "lock", lock),
                    patch.object(
                        stage.getpass,
                        "getpass",
                        return_value=json.dumps({"action": "download", "list": inputs}),
                    ),
                    patch.object(
                        stage,
                        "photo",
                        side_effect=[
                            failure,
                            {"hash": "2" * 64, "preview": self.url + "ok.jpg"},
                        ],
                    ),
                ):
                    stage.main("io")
                    out = stage.main("result")
                    self.assertEqual(out[0]["error"], code)
                    self.assertNotIn("error", out[1])
                    self.assertNotIn(
                        "private", (root / "intake-errors.json").read_text()
                    )
