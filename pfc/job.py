"""Only the Windows wrapper runs 'run'. No daemon or task registration."""

import argparse
import json
import os
import re
import sys
from contextlib import contextmanager
from pathlib import Path

from domain import prepare, require
from evaluate import replay, validate_reference
from intake import Journal, ai, drop_hash, dump, live_requested, now, trial_guard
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


def trial(j, cfg, fixture, ref):
    trial_guard(cfg)
    j.check_pin()
    validate_reference(ref, paid=True)
    require(
        fixture and fixture.is_file() and fixture.stat().st_size <= 25 * 1024**2,
        "fixture",
    )
    raw = fixture.read_bytes()
    h = drop_hash(raw)
    require(h == ref["image_id"], "wrong_fixture")
    key = "trial:" + h
    try:
        cached = j.cached(key)
        replayed = cached is not None
        if cached is None:
            require(os.getenv("PFC_OPENAI_KEY"), "no_key")
            image, _, _ = prepare(raw, {"server_modified": now().isoformat()})
            # Neither the reference, local paths nor anything from Notion enters the request.
            cached = j.infer(key, image, cfg, ai)
        else:
            j.set("trial_replays:" + h, j.get("trial_replays:" + h, 0) + 1)
    except Exception as exc:
        j.set("blocked:" + h, reason(exc))
        raise
    j.set("blocked:" + h, None)
    return {
        "dishes": len(cached),
        "charges": j.charges(),
        "new_inferences": int(not replayed),
        "cache_replays": int(replayed),
        "resends": j.get("trial_replays:" + h, 0),
    }


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "action",
        choices=[
            "run",
            "init",
            "schema",
            "migrate",
            "trial",
            "identify-trial",
            "series-trial",
            "compare-identification",
            "compare-series",
            "status",
            "bind-billing",
            "authorize-live",
            "revoke-live",
            "evaluate",
            "image-id",
            "rehearse",
            "stability",
            "compare-context",
            "compare-products",
            "public-search",
            "web-trial",
            "shadow-result",
            "import-public-page",
        ],
    )
    parser.add_argument("--config", type=Path)
    parser.add_argument("--test-config", type=Path)
    parser.add_argument("--product", choices=["sej", "matsuya"])
    parser.add_argument("--record-test", action="store_true")
    parser.add_argument("--history-check", action="store_true")
    parser.add_argument("--index-query", action="store_true")
    parser.add_argument("--index-result", action="store_true")
    parser.add_argument("--apply-test-parent")
    parser.add_argument("--approved-fixture", type=Path)
    parser.add_argument("--truth", type=Path)
    parser.add_argument("--image-id")
    parser.add_argument("--sample", choices=["burger", "noodles"], default="burger")
    parser.add_argument("--legacy", action="store_true")
    parser.add_argument("--with-test-masters", action="store_true")
    parser.add_argument("--approve-new-photos", action="store_true")
    parser.add_argument("--stability-dir", type=Path)
    opts = parser.parse_args()
    if opts.action == "compare-products":
        from product_rehearsal import compare

        print(dump(compare()))
        return 0
    if opts.action == "compare-context":
        from context_rehearsal import comparison

        print(dump(comparison()))
        return 0
    if opts.action == "stability":
        from rehearsal import stability

        print(dump(stability(opts.stability_dir)))
        return 0
    if opts.action == "rehearse":
        from rehearsal import week

        print(dump(week()))
        return 0
    if opts.action == "image-id":
        print(dump({"image_id": drop_hash(opts.approved_fixture.read_bytes())}))
        return 0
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
        j = Journal(db, free_only=opts.action == "run")
        try:
            require(
                j.db.execute("pragma quick_check").fetchone() == ("ok",),
                "ledger_invalid",
            )
            if opts.action == "web-trial":
                from web_trial import WebTrial

                require(opts.product and opts.test_config, "test_input")
                test = json.loads(opts.test_config.read_text(encoding="utf-8-sig"))
                if opts.history_check:
                    require(
                        not (opts.record_test or opts.index_query or opts.index_result)
                        and j.get("web-trial:" + opts.product),
                        "existing_test_only",
                    )
                    print(dump(WebTrial(j, cfg, test, opts.product).check_history()))
                    return 0
                print(
                    dump(
                        WebTrial(j, cfg, test, opts.product).run(
                            opts.record_test,
                            opts.index_query,
                            sys.stdin.read(100000) if opts.index_result else None,
                        )
                    )
                )
                return 0
            if opts.action == "public-search":
                from public_trial import PublicTrial

                print(dump(PublicTrial(j, cfg).run(opts.sample)))
                return 0
            if opts.action == "authorize-live":
                require(
                    opts.approve_new_photos and live_requested(cfg), "live_permission"
                )
                j.allow_live(cfg, now())
                return 0
            if opts.action == "revoke-live":
                j.set("live_approval", None)
                return 0
            if opts.action == "import-public-page":
                from official import approved_page

                pages = cfg["context"]["public_pages"]
                require(cfg["mode"] == "OFF" and len(pages) == 1, "offline_only")
                approved_page(j, cfg, pages[0], fetch=True)
                return 0
            if opts.action == "shadow-result":
                require(
                    cfg["mode"] == "SHADOW"
                    and cfg["environment"] == "test"
                    and re.fullmatch(r"[a-f0-9]{64}", opts.image_id or ""),
                    "shadow_only",
                )
                keys = j.keys("SHADOW:comparison:shadow-v2-" + opts.image_id + "-")
                print(dump({"comparisons": [j.get(key) for key in sorted(keys)]}))
                return 0
            if opts.action == "status":
                print(
                    dump(
                        {
                            "charges": j.charges(),
                            "today": j.daily_charges(now()),
                            "last_run": j.get("last_run"),
                            "months": j.db.execute(
                                "select month,count(*),sum(paid),sum(case when paid is null then reserved else 0 end) from costs where id not like 'mock:%' group by month"
                            ).fetchall(),
                            "photos": j.db.execute(
                                "select stage,reason,count(*) from photos group by stage,reason"
                            ).fetchall(),
                            "halt": bool(j.get("halt")),
                        }
                    )
                )
                return 0
            if opts.action == "series-trial":
                from meal_batch import series_trial

                require(not opts.truth and opts.approved_fixture, "fixture_only")
                print(dump(series_trial(j, cfg, opts.approved_fixture, now)))
                return 0
            if opts.action == "identify-trial":
                from identify import identify

                require(not opts.truth and opts.approved_fixture, "fixture_only")
                print(dump(identify(j, cfg, opts.approved_fixture)))
                return 0
            if opts.action in ("compare-identification", "compare-series"):
                from identify import compare_saved

                require(
                    cfg["environment"] == "test"
                    and cfg["mode"] in ("OFF", "SHADOW")
                    and cfg["trial"] is True
                    and cfg["paid"] is False
                    and opts.truth
                    and not opts.approved_fixture,
                    "offline_only",
                )
                print(
                    dump(
                        compare_saved(
                            j,
                            json.loads(opts.truth.read_text(encoding="utf-8-sig")),
                            series=opts.action == "compare-series",
                        )
                    )
                )
                return 0
            if opts.action in ("trial", "evaluate", "bind-billing"):
                require(
                    cfg["mode"] == "SHADOW"
                    and cfg["environment"] == "test"
                    and cfg["trial"] is True,
                    "trial_guard",
                )
                if opts.action == "bind-billing":
                    require(cfg["paid"] is False, "bind_offline")
                    j.bind()
                    print(dump(j.charges()))
                    return 0
                ref = (
                    json.loads(opts.truth.read_text(encoding="utf-8-sig"))
                    if opts.truth
                    else {
                        "image_id": opts.image_id,
                        "kind": "functional",
                        "allow_external": False,
                        "truth": None,
                    }
                )
                if opts.action == "trial":
                    print(dump(trial(j, cfg, opts.approved_fixture, ref)))
                    return 0
                masters = []
                if opts.with_test_masters:
                    n = Notion(cfg)
                    n.verify()
                    masters = n.masters()
                print(
                    dump(
                        replay(
                            j, ref, masters, cfg["official_hosts"], legacy=opts.legacy
                        )
                    )
                )
                return 0
            require(cfg.get("paid") is False or live_requested(cfg), "trial_cli_only")
            p = Pipeline(j, cfg)
            errors = p.run()
            report = p.report(errors)
            j.set("last_run", report)
            j.set(p.key("run:" + report["at"]), report)
            print(dump(report))
            return 20 if errors else 0
        finally:
            j.db.close()


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception as exc:  # noqa: BLE001 - never log request data or private paths
        print(dump({"error": reason(exc)}))
        sys.exit(20)
