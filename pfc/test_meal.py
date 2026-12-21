import copy
import json
import unittest
from datetime import datetime, timedelta
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory

from domain import JST, KEYS, Hold, date_for, prepare, resolve, total, validate
from intake import Journal, collect, cost, drop_hash
from job import exclusive
from notion import Notion, log, master
from PIL import Image
from pipeline import Pipeline

DAY = "2027-01-01"
T = datetime(2027, 1, 1, 12, tzinfo=JST)
CFG = json.loads(Path(__file__).with_name("config.example.json").read_text())
CFG.update(
    mode="LIVE",
    environment="production",
    cutover="2026-12-25",
    start_at="2026-12-25T00:00:00+09:00",
    paid=True,
    folder="/{year}_meal",
)


def image(fmt="JPEG", color="red"):
    buf = BytesIO()
    ex = Image.Exif()
    ex[274] = 6
    ex[270] = "private"
    Image.new("RGB", (1200, 600), color).save(buf, format=fmt, exif=ex)
    return buf.getvalue()


def dish(name="弁当", values=(550, 50, 10, 65), **kw):
    return dict(
        {
            "name": name,
            "unit": "食",
            "amount": 1,
            "fraction": 1,
            "basis": 1,
            "part_of": "",
            "stage": "",
            "brand": "",
            "version": "",
            "country": "",
            "spec": "",
            "uncertain": False,
            "estimate": dict(zip(KEYS, values)),
            "label": dict.fromkeys(KEYS),
        },
        **kw,
    )


def bento():
    return {
        "id": "m",
        "料理名": "弁当",
        "使用中": True,
        "単位": "食",
        "基準量": 1,
        "別名": "",
        "調理状態": "",
        "ブランド": "",
        "規格": "",
        "根拠": "本人",
        "確認日": None,
        **dish()["estimate"],
    }


def answer():
    return {
        "status": "completed",
        "usage": {"input_tokens": 1600, "output_tokens": 420},
        "output": [
            {
                "type": "message",
                "content": [
                    {
                        "type": "output_text",
                        "text": json.dumps(
                            {
                                "dishes": [
                                    dish(),
                                    dish("米", part_of="弁当"),
                                    dish("卵", (75, 6.5, 5.2, 0.2)),
                                ]
                            }
                        ),
                    }
                ],
            }
        ],
    }


class Box:
    def __init__(self):
        self.files = {}
        self.reads = 0
        self.pages = 0

    def add(self, id="a", t=T, raw=None):
        raw = raw or image()
        self.files[id] = (
            {
                ".tag": "file",
                "id": id,
                "rev": "1",
                "content_hash": drop_hash(raw),
                "size": len(raw),
                "name": "f.jpg",
                "server_modified": t.isoformat(),
                "client_modified": t.isoformat(),
            },
            raw,
        )

    def baseline(self, path):
        return str(len(self.files))

    def page(self, path, cursor):
        self.pages += 1
        e = [
            dict(x, path_lower=x.get("path_lower", path + "/" + x["name"]))
            for x, b in self.files.values()
            if path == "/pfc_shadow_test" or path[1:5] == x["server_modified"][:4]
        ]
        start = int(cursor or 0)
        return {
            "entries": e[start : start + 1],
            "cursor": str(min(start + 1, len(e))),
            "has_more": start + 1 < len(e),
        }

    def read(self, e):
        self.reads += 1
        return self.files[e["id"]][1]


class Fake:
    def __init__(self):
        self.rows = []
        self.healths = {}
        self.daily = {}
        self.calls = 0
        self.writes = 0
        self.m = bento()
        self.fail = False
        self.lost = False
        self.duplicate = False

    def verify(self):
        pass

    def masters(self):
        return [self.m]

    def annotate(self, *a):
        pass

    def insert(self, v):
        if self.fail and len(self.rows) == 1:
            self.fail = False
            raise Hold("http_429")
        self.rows.append(dict(v, id=str(len(self.rows))))
        if self.lost:
            self.lost = False
            raise Hold("transport_unknown")

    def records(self, f):
        result = []
        for r in self.rows:
            if (
                "property" in f
                and r[f["property"]] != f.get("rich_text", f.get("date"))["equals"]
            ):
                continue
            x = dict(r)
            if "倍率" in x:
                for k in KEYS:
                    x[k] = x.get("修正" + k, x["基準" + k] * x["倍率"])
            result.append(x)
        return result

    def api(self, body):
        self.calls += 1
        assert "tools" not in body and body["store"] is False
        return answer()

    def health(self, d):
        if self.duplicate:
            raise Hold("duplicate_health")
        return (d, self.healths[d]) if d in self.healths else (None, None)

    def write_health(self, id, d, v):
        self.writes += 1
        self.healths[d] = v

    def send(self, c, d, v, p):
        assert self.healths[d] == v and self.daily.get(d) in (p, v)
        self.daily[d] = v


class Test(unittest.TestCase):
    def test_health_title_on_create_only(self):
        from unittest.mock import Mock
        target = Notion.__new__(Notion)
        target.c = {"health": "00000000-0000-0000-0000-000000000001"}
        target.call = Mock()
        day = "2026-12-20"
        vals = dict.fromkeys(KEYS, 1)
        target.write_health(None, day, vals)
        props = target.call.call_args.args[1]["properties"]
        self.assertEqual(props["Name"]["title"][0]["text"]["content"], f"Daily Log | {day}")
        self.assertEqual(props["Date"]["date"]["start"], day)
        target.write_health("00000000-0000-0000-0000-000000000002", day, vals)
        self.assertEqual(set(target.call.call_args.args[1]["properties"]), set(KEYS))

    def setUp(self):
        self.tmp = TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = Path(self.tmp.name) / "db"
        self.j = Journal(self.path, initialize=True)
        self.addCleanup(self.j.db.close)
        self.n = Fake()
        self.cfg = copy.deepcopy(CFG)
        self.box = Box()
        self.p = Pipeline(self.j, self.cfg, self.n, lambda: T, self.n.send, self.n.api)
        self.j.set("mock:LIVE:armed", CFG["start_at"])
        self.box.add()

    def test_acceptance(self):
        self.assertEqual(self.p.run(self.box), [])
        self.assertEqual(tuple(self.n.daily[DAY].values()), (625, 56.5, 15.2, 65.2))
        self.assertEqual(len(self.n.rows), 2)
        self.n.rows[0].update(倍率=0.5, 修正保護=True)
        self.n.m["Kcal"] = 999
        self.box.add("other")
        self.assertEqual(self.p.run(self.box), [])
        self.assertEqual(self.p.run(self.box), [])
        self.assertEqual(tuple(self.n.daily[DAY].values()), (350, 31.5, 10.2, 32.7))
        self.assertEqual(
            (self.box.reads, self.n.calls, self.n.writes, len(self.n.rows)),
            (1, 1, 2, 2),
        )
        self.n.rows[0]["修正Kcal"] = 0
        self.p.run(self.box)
        self.assertEqual(self.n.daily[DAY]["Kcal"], 75)

    def test_limits(self):
        cfg = self.cfg
        limit = cost(cfg["pricing"], 8192, 2048) / 1e6
        cfg["monthly_yen"] = limit
        self.j.reserve("mock:a", cfg, T)
        with self.assertRaises(Hold):
            self.j.reserve("mock:a", cfg, T)
        with self.assertRaises(Hold):
            self.j.reserve("mock:b", cfg, T)
        cfg["pricing"]["as_of"] = "2027-02-01"
        with self.assertRaisesRegex(Hold, "unsettled"):
            self.j.reserve("mock:b", cfg, T.replace(month=2))
        with self.j.db:
            self.j.db.execute("update costs set paid=reserved")
        cfg["pricing"]["as_of"] = "2027-01-01"
        with self.assertRaisesRegex(Hold, "budget"):
            self.j.reserve("mock:b", cfg, T)
        cfg["pricing"]["as_of"] = "2027-02-01"
        self.j.reserve("mock:b", cfg, T.replace(month=2))
        with self.j.db:
            self.j.db.execute("update costs set paid=reserved")
        cfg["monthly_yen"] = 500
        cfg["trial_yen"] = limit
        with self.assertRaises(Hold):
            self.j.reserve("mock:c", cfg, T.replace(month=2))
        cfg["trial_yen"] = 30
        cfg["pricing"]["margin"] = 0
        with self.assertRaises(Hold):
            self.j.reserve("mock:d", cfg, T.replace(month=2))

    def test_timeout(self):
        count = []

        def fail(b):
            count.append(1)
            raise Hold("transport_unknown")

        for _ in range(2):
            with self.assertRaises(Hold):
                self.j.infer("a", b"x", self.cfg, fail, lambda: T)
        self.assertEqual(count, [1])
        self.assertIsNone(self.j.db.execute("select paid from costs").fetchone()[0])

    def test_parallel(self):
        lock = self.path.with_suffix(".lock")
        with exclusive(lock), self.assertRaises(OSError), exclusive(lock):
            self.fail()
        second = Journal(self.path)
        self.addCleanup(second.db.close)
        self.j.reserve("mock:x", self.cfg, T)
        with self.assertRaises(Hold):
            second.reserve("mock:x", self.cfg, T)

    def test_partial(self):
        self.n.fail = True
        self.assertIn("http_429", self.p.run(self.box))
        self.assertFalse(self.n.healths)
        self.p.run(self.box)
        self.assertEqual((self.n.calls, len(self.n.rows), self.n.writes), (1, 2, 1))

    def test_post_unknown(self):
        self.n.lost = True
        self.p.run(self.box)
        self.p.run(self.box)
        self.assertEqual((self.n.calls, len(self.n.rows), self.n.writes), (1, 2, 1))

    def test_old_new_clear(self):
        self.p.run(self.box)
        self.n.rows[0]["集計日"] = "2026-12-31"
        self.n.rows[1]["状態"] = "除外"
        self.assertFalse(self.p.run(self.box))
        self.assertIsNone(self.n.daily[DAY])
        self.assertEqual(self.n.daily["2026-12-31"]["Kcal"], 550)
        self.n.rows.clear()
        self.assertIn("read_gap", self.p.run(self.box))
        self.assertEqual(self.n.healths["2026-12-31"]["Kcal"], 550)

    def test_conflict(self):
        self.n.duplicate = True
        self.assertIn("duplicate_health", self.p.run(self.box))
        self.n.duplicate = False
        self.n.healths[DAY] = {"Kcal": 555}
        self.assertIn("health_conflict", self.p.run(self.box))
        self.assertFalse(self.n.writes)

    def test_retry_after_edit(self):
        def fail(*args):
            self.n.send(*args)
            raise Hold("transport_unknown")

        self.p.send = fail
        self.p.run(self.box)
        self.p.send = self.n.send
        self.n.rows[0]["倍率"] = 0.5
        self.assertFalse(self.p.run(self.box))
        self.assertEqual(self.n.daily[DAY]["Kcal"], 350)

    def test_no_rebill(self):
        self.cfg["monthly_yen"] = 0
        self.p.run(self.box)
        self.cfg["monthly_yen"] = 500
        self.p.run(self.box)
        self.assertEqual(self.n.rows[0]["理由"], "budget")
        self.assertFalse(self.n.calls or self.n.healths)

    def test_label(self):
        d = dish("パフェ", basis=100, unit="g", amount=150)
        d["label"]["Kcal"] = 200
        row = resolve(d, [], [])
        self.assertEqual(total([row])["Kcal"], 300)
        self.assertIn("Protein=推定", row["根拠"])
        d["label"]["Kcal"] = None
        m = {
            **bento(),
            "料理名": "パフェ",
            "単位": "g",
            "基準量": 100,
            "ブランド": "A",
            "規格": "大",
            "根拠": "公式",
            "出典URL": "https://example.org/p",
            "国": "JP",
            "版": "1",
            "確認日": "2020-01-01",
        }
        d.update(brand="A", country="JP", version="1", spec="小")
        self.assertIsNone(resolve(d, [m], ["example.org"])["Master"])
        d.update(spec="大")
        self.assertEqual(resolve(d, [m], ["example.org"])["Master"], "m")
        m["基準量"] = 0
        with self.assertRaises(Hold):
            resolve(d, [m], ["example.org"])
        for bad in (
            dish(unit="kg"),
            dish(fraction=2),
            dish(name="https://example.org"),
            dish(amount=-1),
        ):
            with self.assertRaises(Hold):
                validate({"dishes": [bad]})

    def test_time(self):
        self.assertEqual(date_for(T.replace(hour=4, minute=59)), "2026-12-31")
        self.assertEqual(date_for(T.replace(hour=5)), DAY)
        self.box.add("b", T - timedelta(hours=15), image(color="blue"))
        self.assertFalse(self.p.run(self.box))
        self.assertEqual((self.n.calls, len(self.n.daily)), (2, 2))

    def test_image(self):
        for fmt in ("JPEG", "PNG", "WEBP", "HEIF"):
            raw, _when, source = prepare(image(fmt), {"server_modified": T.isoformat()})
            with Image.open(BytesIO(raw)) as im:
                self.assertFalse(im.getexif())
                self.assertLessEqual(max(im.size), 1024)
                if fmt == "JPEG":
                    self.assertGreater(im.height, im.width)
            self.assertEqual(source, "server_modified")

    def test_modes(self):
        self.cfg.update(mode="OFF")
        self.assertFalse(self.p.run(self.box))
        self.assertFalse(self.box.pages)
        self.cfg.update(
            mode="SHADOW",
            environment="test",
            folder="/pfc_shadow_test",
            test_folder_id="id:test",
        )
        self.j.set("mock:SHADOW:cursor/pfc_shadow_test", "0")
        self.p = Pipeline(self.j, self.cfg, self.n, lambda: T, self.n.send, self.n.api)
        self.assertFalse(self.p.run(self.box))
        self.assertFalse(self.n.healths or self.n.daily)
        self.assertEqual(
            self.j.get("mock:SHADOW:sync:" + DAY)["report"]["values"]["Kcal"], 625
        )

    def test_free_match(self):
        self.n.m["完全一致ID"] = self.box.files["a"][0]["content_hash"]
        self.cfg["monthly_yen"] = 0
        self.assertFalse(self.p.run(self.box))
        self.assertEqual(self.n.daily[DAY]["Kcal"], 550)
        self.assertEqual(self.n.calls, 0)

    def test_retake(self):
        self.box.add("b", T + timedelta(seconds=15), image(color="green"))
        self.assertFalse(self.p.run(self.box))
        self.assertEqual(self.n.daily[DAY]["Kcal"], 625)
        self.assertEqual(self.n.rows[-1]["理由"], "possible_retake")

    def test_baseline(self):
        box = Box()
        box.add("old", T - timedelta(days=1))
        self.cfg.update(
            mode="SHADOW",
            environment="test",
            folder="/pfc_shadow_test",
            test_folder_id="id:test",
        )
        collect(self.j, box, self.cfg, T)
        self.assertFalse(box.reads)
        self.assertFalse(self.n.calls)

    def test_copied_line(self):
        self.p.run(self.box)
        self.n.rows.append(dict(self.n.rows[0], id="other", 明細ID="another"))
        self.p.run(self.box)
        self.assertEqual(self.n.healths[DAY]["Kcal"], 625)

    def test_broken_ledger(self):
        import sqlite3

        self.j.db.execute("drop table costs")
        with self.assertRaises(sqlite3.OperationalError):
            Journal(self.path)

    def test_year_no_folder(self):
        self.box.add("late", T - timedelta(hours=20))
        old = self.box.page

        def page(folder, cursor):
            if folder == "/2027_meal":
                raise Hold("http_409")
            return old(folder, cursor)

        self.box.page = page
        self.assertIn("folder_or_cursor", self.p.run(self.box))
        self.assertEqual(self.n.calls, 1)

    def test_migration(self):
        c = dict(CFG, mode="SHADOW", environment="test", parent="1" * 32)
        n = object.__new__(Notion)
        n.c = c
        db = {}

        def call(path, body=None, method=None):
            if path.startswith("blocks"):
                return {
                    "has_more": False,
                    "results": [
                        {
                            "id": k,
                            "child_database": {"title": v["title"][0]["plain_text"]},
                        }
                        for k, v in db.items()
                    ],
                }
            if path == "databases":
                k = str(len(db) + 2) * 32
                props = body["initial_data_source"]["properties"]
                db[k] = {
                    "id": k,
                    "title": [{"plain_text": body["title"][0]["text"]["content"]}],
                    "data_sources": [{"id": k}],
                    "parent": body["parent"],
                    "properties": {
                        a: {**b, "type": next(iter(b))} for a, b in props.items()
                    },
                }
                return db[k]
            k = path.split("/")[-1]
            if path.startswith("data_sources"):
                return {"parent": {"database_id": k}, "properties": db[k]["properties"]}
            return db[k]

        n.call = call
        n.migrate()
        self.assertFalse(db)
        for _ in range(2):
            n.migrate(c["parent"])
        self.assertEqual(len(db), 2)
        with self.assertRaises(Hold):
            n.migrate("2" * 32)
        self.assertIn("Master", log("a"))
        self.assertIn("Protein", master())
