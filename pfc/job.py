"""Only the Windows wrapper runs 'run'. No daemon or task registration."""

import argparse
import json
import os
import sys
from contextlib import contextmanager
from pathlib import Path

from domain import prepare, require
from intake import Journal, ai, drop_hash, dump, now
from notion import Notion, log, master
from pipeline import Pipeline, reason


@contextmanager
def exclusive(path):
    with path.open("a+b") as f:
        f.seek(0)
        if os.name == "nt":
            import msvcrt

            msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl

            fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "action", choices=["run", "init", "schema", "migrate", "trial", "status"]
    )
    parser.add_argument("--config", type=Path)
    parser.add_argument("--apply-test-parent")
    parser.add_argument("--approved-fixture", type=Path)
    opts = parser.parse_args()
    if opts.action == "schema":
        print(dump({"Meal Master": master(), "Meal Log": log("<master>", "<health>")}))
        return 0
    path = opts.config.resolve(strict=True)
    cfg = json.loads(path.read_text(encoding="utf-8-sig"))
    if opts.action == "run" and cfg.get("mode", "OFF") == "OFF":
        return 0
    db = path.with_name("meal.sqlite3")
    with exclusive(db.with_suffix(".lock")):
        if opts.action == "migrate":
            print(dump(Notion(cfg).migrate(opts.apply_test_parent)))
            return 0
        if opts.action == "init":
            require(
                not db.exists() and not db.with_suffix(".armed").exists(),
                "already_initialized",
            )
            Journal(db, initialize=True).db.close()
            db.with_suffix(".armed").touch(exist_ok=False)
            return 0
        require(
            db.is_file()
            and db.stat().st_size > 0
            and db.with_suffix(".armed").is_file(),
            "ledger_missing",
        )
        j = Journal(db)
        try:
            require(
                j.db.execute("pragma quick_check").fetchone() == ("ok",),
                "ledger_invalid",
            )
            if opts.action == "status":
                print(
                    dump(
                        {
                            "months": j.db.execute(
                                "select month,count(*),sum(paid),sum(case when paid is null then reserved else 0 end) from costs group by month"
                            ).fetchall(),
                            "photos": j.db.execute(
                                "select stage,reason,count(*) from photos group by stage,reason"
                            ).fetchall(),
                            "halt": bool(j.get("halt")),
                        }
                    )
                )
                return 0
            if opts.action == "trial":
                require(
                    cfg["mode"] == "SHADOW"
                    and cfg["trial"] is True
                    and cfg["environment"] == "test"
                    and opts.approved_fixture
                    and os.getenv("PFC_OPENAI_KEY"),
                    "trial_guard",
                )
                raw = opts.approved_fixture.read_bytes()
                image, _, _ = prepare(raw, {"server_modified": now().isoformat()})
                print(dump({"dishes": len(j.infer(drop_hash(raw), image, cfg, ai))}))
                return 0
            require(
                cfg.get("trial") is False or cfg.get("paid") is False, "trial_cli_only"
            )
            errors = Pipeline(j, cfg).run()
            j.set("last_run", {"at": now().isoformat(), "errors": errors})
            print(dump({"errors": errors}))
            return 20 if errors else 0
        finally:
            j.db.close()


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception as exc:  # noqa: BLE001 - never log request data or private paths
        print(dump({"error": reason(exc)}))
        sys.exit(20)
