"""Exercise the CLI, normal classifier, reservation, transport and readback offline."""

import base64
import json
import os
import sys
import unittest
from contextlib import redirect_stdout
from copy import deepcopy
from datetime import timedelta
from io import BytesIO, StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch

import job
from domain import Hold, date_for
from intake import Journal, drop_hash, dump
from PIL import Image
from test_meal import CFG, Box, Fake, T, answer, image
from test_trial import shadow


class LiveEntry(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.box = Box()
        self.n = Fake()
        self.t = T.replace(month=5)
        self.c = deepcopy(CFG)
        self.c.update(
            trial=False, paid=True, live_ai=True, diary_origin="https://diary.invalid"
        )
        self.c["pricing"]["as_of"] = self.t.date().isoformat()
        for k in (
            "parent",
            "master_db",
            "master",
            "log_db",
            "log",
            "health_db",
            "health",
        ):
            self.c[k] = "fixture-" + k
        self.path = self.root / "pfc.json"
        self.db = self.root / "meal.sqlite3"
        self.enterContext(
            patch.dict(
                os.environ,
                {
                    "PFC_LIVE_OPENAI_KEY": "fixture-live",
                    "PFC_DROPBOX_ID": "fixture-app",
                    "PFC_DROPBOX_REFRESH": "fixture-refresh",
                    "PFC_SYNC_TOKEN": "fixture-diary",
                },
                clear=True,
            )
        )
        self.enterContext(
            patch("intake.pin_path", return_value=self.root / "billing.json")
        )
        self.enterContext(patch("job.now", side_effect=lambda: self.t))
        self.enterContext(patch("pipeline.now", side_effect=lambda: self.t))
        self.enterContext(patch("pipeline.Notion", return_value=self.n))
        self.enterContext(patch("pipeline.Dropbox", return_value=self.box))
        self.block = self.enterContext(
            patch(
                "requests.Session.request",
                side_effect=AssertionError("external connection"),
            )
        )
        self.addCleanup(self.block.assert_not_called)
        self.ai = self.enterContext(patch("intake.request", side_effect=self.transport))
        self.delivery = self.enterContext(
            patch("pipeline.request", side_effect=self.diary)
        )
        self.entry("init")
        self.entry("bind-billing", cfg=shadow())
        self.entry("run")  # cursor before any eligible photo

    def transport(self, method, url, **kwargs):
        self.assertEqual((method, url), ("POST", "https://api.openai.com/v1/responses"))
        self.assertEqual(kwargs["headers"]["Authorization"], "Bearer fixture-live")
        body = kwargs["json"]
        self.assertNotIn("tools", body)
        self.assertNotIn("fixture-", dump(body))
        blob = base64.b64decode(
            body["input"][0]["content"][1]["image_url"].split(",")[1]
        )
        with Image.open(BytesIO(blob)) as im:
            self.assertFalse(im.getexif())
            self.assertLessEqual(max(im.size), 1024)
        resp = Mock()
        resp.json.return_value = answer()
        return resp

    def diary(self, method, url, **kwargs):
        self.assertEqual(
            url, "https://diary.invalid/execute/api/daily_log/sync_meal_pfc"
        )
        body = kwargs["json"]
        self.n.send(self.c, body["target_date"], body["values"], body["previous"])
        r = Mock()
        r.json.return_value = {"ok": True, "values": body["values"]}
        return r

    def entry(self, action, *flags, cfg=None, exit_code=0):
        self.path.write_text(dump(cfg or self.c), encoding="utf8")
        out = StringIO()
        with (
            patch.object(
                sys, "argv", ["job.py", action, "--config", str(self.path), *flags]
            ),
            redirect_stdout(out),
        ):
            self.assertEqual(job.main(), exit_code, out.getvalue())
        return json.loads(out.getvalue() or "{}")

    def authorize(self):
        self.entry("authorize-live", "--approve-new-photos")
        self.t += timedelta(minutes=1)

    def test_first_photo_and_resend(self):
        self.authorize()
        self.box.add(t=self.t)
        result = self.entry("run")
        self.assertEqual(
            (result["new_inferences"], result["cache_replays"], result["inserted"]),
            (1, 0, 2),
        )
        self.assertEqual(len(self.n.rows), 2)
        self.assertEqual(self.n.rows[0]["Master"], "m")
        expected = {"Kcal": 625, "Protein": 56.5, "Fat": 15.2, "Carb": 65.2}
        self.assertEqual(self.n.health(date_for(self.t))[1], expected)
        self.assertEqual(self.n.daily[date_for(self.t)], expected)
        self.box.add("same", t=self.t)
        repeated = self.entry("run")
        self.assertEqual(
            (repeated["new_inferences"], repeated["duplicates"], repeated["inserted"]),
            (0, 1, 0),
        )
        self.assertEqual(
            (self.ai.call_count, self.delivery.call_count, len(self.n.rows)), (1, 1, 2)
        )
        self.t += timedelta(days=1)
        self.box.add("new", self.t, image(color="blue"))
        self.assertEqual(self.entry("run")["new_inferences"], 1)
        self.assertEqual(self.n.health(date_for(self.t))[1], expected)
        self.assertEqual((self.ai.call_count, len(self.n.rows)), (2, 4))

    def test_general_web_at_photo_entry(self):
        from test_meal import dish
        from test_web_search import HOST, LIST, PAGE

        self.c.update(web_search=True, official_hosts=[HOST])
        self.n.history = lambda _: self.n.rows
        self.authorize()

        def reply(*args, **kwargs):
            response = self.transport(*args, **kwargs)
            observation = dish(
                "牛めし",
                brand="松屋",
                country="JP",
                spec="並盛",
                fraction=0.5 if self.n.rows else 1,
            )
            response.json.return_value["output"][0]["content"][0]["text"] = dump(
                {"dishes": [observation]}
            )
            return response

        self.ai.side_effect = reply
        with (
            patch("public_index.read", side_effect=[LIST, PAGE]) as web,
            patch("domain.datetime", wraps=type(self.t)) as dt,
        ):
            dt.now.side_effect = lambda *_: self.t
            self.box.add(t=self.t)
            self.assertEqual(self.entry("run")["web_requests"], 1)
            self.assertEqual(self.n.daily[date_for(self.t)]["Kcal"], 501)
            self.t += timedelta(days=1)
            self.box.add("next", self.t, image(color="blue"))
            result = self.entry("run")
            self.assertEqual(result["history_hits"], 1)
            self.assertNotIn("web_requests", result)
            self.assertEqual(self.n.daily[date_for(self.t)]["Kcal"], 250.5)
            self.assertEqual(web.call_count, 2)
            self.assertEqual(self.ai.call_count, 2)

    def test_permission_and_old_queue(self):
        self.box.add(t=self.t)
        self.assertIn(["waiting", "live_permission", 1], self.entry("run")["reasons"])
        self.authorize()
        self.assertIn(["waiting", "outside_approval", 1], self.entry("run")["reasons"])
        self.entry("revoke-live")
        self.box.add("new", self.t, image(color="blue"))
        self.entry("run")
        self.ai.assert_not_called()
        self.assertFalse(self.n.rows)

    def test_timeout_retained(self):
        self.authorize()
        self.box.add(t=self.t)
        self.ai.side_effect = Hold("transport_unknown")
        self.assertEqual(self.entry("run")["charges"]["unsettled"], 1)
        self.box.add("new", self.t, image(color="blue"))
        self.assertIn(["waiting", "unsettled", 2], self.entry("run")["reasons"])
        self.assertEqual(self.ai.call_count, 1)

    def test_no_trial_or_mock_reuse(self):
        self.authorize()
        self.box.add(t=self.t)
        h = drop_hash(self.box.files["a"][1])
        j = Journal(self.db)
        with j.db:
            for scope in ("trial:", "mock:LIVE:"):
                j.db.execute(
                    "insert into costs(id,month,trial,paid,reserved,result) values(?,?,?,?,?,?)",
                    (scope + h, "2027-05", 1, 1, 2, "[]"),
                )
        j.db.close()
        self.assertIn(["waiting", "other_mode", 1], self.entry("run")["reasons"])
        self.assertFalse(self.n.rows)
        self.ai.assert_not_called()

    def test_live_limits_fail_closed(self):
        self.authorize()
        self.box.add(t=self.t)
        self.c["monthly_yen"] = 0
        self.assertIn(["waiting", "budget", 1], self.entry("run")["reasons"])
        self.c["monthly_yen"] = 500
        self.c["pricing"]["as_of"] = "2025-01-01"
        self.assertIn(["waiting", "rates", 1], self.entry("run")["reasons"])
        self.ai.assert_not_called()

    def test_year_rollover(self):
        self.t = self.t.replace(month=12, day=31, hour=23)
        self.c["pricing"]["as_of"] = self.t.date().isoformat()
        self.authorize()
        self.t += timedelta(hours=2)
        self.box.add(t=self.t)
        self.assertEqual(self.entry("run")["new_inferences"], 1)
        self.assertEqual(len(self.n.rows), 2)

    def test_no_month_catchup(self):
        self.t = self.t.replace(day=31, hour=23)
        self.c["pricing"]["as_of"] = self.t.date().isoformat()
        self.authorize()
        self.c["monthly_yen"] = 0
        self.box.add(t=self.t)
        self.assertIn(["waiting", "budget", 1], self.entry("run")["reasons"])
        self.t += timedelta(hours=3)
        self.c["monthly_yen"] = 500
        self.assertIn(["waiting", "prior_budget", 1], self.entry("run")["reasons"])
        self.ai.assert_not_called()

    def test_cache_after_interrupted_analysis(self):
        self.authorize()
        self.box.add(t=self.t)
        h = drop_hash(self.box.files["a"][1])
        from domain import validate

        result = validate(json.loads(answer()["output"][0]["content"][0]["text"]))
        j = Journal(self.db)
        with j.db:
            j.db.execute(
                "insert into costs(id,month,trial,paid,reserved,result) values(?,?,?,?,?,?)",
                ("live:" + h, "2027-05", 0, 1, 2, dump(result)),
            )
        j.db.close()
        report = self.entry("run")
        self.assertEqual((report["cache_replays"], report["new_inferences"]), (1, 0))
        self.ai.assert_not_called()
        self.assertEqual(self.n.daily[date_for(self.t)]["Kcal"], 625)

    def test_origin_scope(self):
        self.authorize()
        self.box.add(t=self.t)
        self.box.files["a"][0]["path_lower"] = "/another/file.jpg"
        self.assertIn("live_entry", self.entry("run", exit_code=20)["errors"])
        self.assertEqual(self.box.reads, 0)
        del self.box.files["a"][0]["path_lower"]
        os.environ["PFC_DROPBOX_REFRESH"] = "changed"
        self.assertIn(["waiting", "live_permission", 1], self.entry("run")["reasons"])
        self.ai.assert_not_called()

    def test_shared_ledger_limits(self):
        self.c["monthly_yen"] = 2
        self.authorize()
        self.c["monthly_yen"] = 3
        self.box.add(t=self.t)
        self.assertIn(["waiting", "live_permission", 1], self.entry("run")["reasons"])
        self.c["monthly_yen"] = 2
        self.assertEqual(self.entry("run")["new_inferences"], 1)
        j = Journal(self.db)
        self.addCleanup(j.db.close)
        cfg = shadow(paid=True)
        cfg["pricing"] = self.c["pricing"]
        cfg["monthly_yen"] = 0.91
        cfg["trial_yen"] = 0.91
        with self.assertRaisesRegex(Hold, "budget"):
            j.reserve("trial:other", cfg, self.t)
        cfg["monthly_yen"] = 2
        self.assertIsNone(j.reserve("trial:other", cfg, self.t))

    def test_pin_scope_and_key(self):
        self.authorize()
        self.box.add(t=self.t)
        del os.environ["PFC_LIVE_OPENAI_KEY"]
        self.assertIn(["waiting", "live_key", 1], self.entry("run")["reasons"])
        self.c["diary_origin"] = "https://changed.invalid"
        self.assertIn(["waiting", "live_permission", 1], self.entry("run")["reasons"])
        self.ai.assert_not_called()
