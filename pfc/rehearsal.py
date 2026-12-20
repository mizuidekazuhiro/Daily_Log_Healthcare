"""Run a synthetic week in a disposable local journal. No external services."""

from datetime import timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid4

from domain import Hold, date_for, require
from intake import Journal, now
from pipeline import Pipeline
from test_meal import CFG, Box, Fake, T, image


def week():
    def forbidden(*_):
        raise AssertionError("production_access")

    def timeout(_):
        raise Hold("transport_unknown")

    start = T.replace(hour=5, minute=21)
    cfg = dict(
        CFG,
        mode="SHADOW",
        environment="test",
        trial=True,
        folder="/pfc_shadow_test",
        test_folder_id="id:fixture",
    )
    box = Box()
    n = Fake()
    n.send = n.health = n.write_health = forbidden
    tag = uuid4().hex
    box.add(tag + "prior", start - timedelta(hours=1))
    daily = []
    with TemporaryDirectory() as tmp:
        path = Path(tmp) / "mock.sqlite3"
        for day in range(7):
            clock = start + timedelta(days=day)

            def tick(t=clock):
                return t

            j = Journal(path, initialize=day == 0)
            try:
                if day == 1:
                    box.add(
                        tag + "meal",
                        clock - timedelta(minutes=22),
                        image(color="green"),
                    )
                    box.add(
                        tag + "resend",
                        clock - timedelta(minutes=22),
                        image(color="green"),
                    )
                    n.fail = True
                if day == 3:
                    n.rows[0]["倍率"] = 0.5
                    box.add(
                        tag + "boundary",
                        clock - timedelta(minutes=21),
                        image(color="blue"),
                    )
                if day in (4, 5):
                    box.add(
                        tag + str(day),
                        clock,
                        image(color=("purple" if day == 4 else "orange")),
                    )
                if day == 6:
                    n.rows[0]["修正Kcal"] = 0
                p = Pipeline(j, cfg, n, tick, forbidden, timeout if day == 4 else n.api)
                errors = p.run(box)
                require(errors == {1: ["http_429"]}.get(day, []), "rehearsal")
                report = p.report(errors)
                report["mock_unsettled"] = j.db.execute(
                    "select count(*) from costs where paid is null"
                ).fetchone()[0]
                report["executed_at"] = now().isoformat()
                first = date_for(start)
                report["first_day_kcal"] = (
                    j.get(p.key("sync:" + first), {}).get("report", {}).get("values")
                    or {}
                ).get("Kcal")
                require(
                    report["first_day_kcal"]
                    == [None, None, 625, 350, 350, 350, 75][day],
                    "rehearsal_totals",
                )
                require(
                    not n.healths and not n.daily and not n.writes, "production_access"
                )
                daily.append(report)
            finally:
                j.db.close()
    return {"simulated_days": 7, "observed_days": 0, "paid_calls": 0, "daily": daily}
