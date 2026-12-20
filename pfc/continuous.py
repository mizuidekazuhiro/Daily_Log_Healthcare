"""Read-only companion to the morning run. No Notion client or Dropbox credentials."""

import base64
import getpass
import json
import os
import re
import sys
import time
from collections import Counter
from datetime import date, timedelta
from io import BytesIO
from pathlib import Path

from domain import (
    JST,
    KEYS,
    MAX,
    Hold,
    date_for,
    norm,
    num,
    require,
    resolve,
    timestamp,
    total,
)
from intake import Journal, cost, digest, dump, now
from job import exclusive
from meal_batch import complete_series, partitions
from PIL import Image
from serving_identity import comparison_body

PREFIX = "compare:"
VERSION = "new-food-comparison-v1"
TYPES = ("自炊", "外食", "市販", "間食", "飲料", "混合", "不明")
MILLION = 1_000_000


def build_id(cfg):
    root = Path(__file__).resolve().parent
    return (
        cfg["version"]
        + "-"
        + digest(
            b"".join(
                (root / name).read_bytes()
                for name in (
                    "meal_batch.py",
                    "continuous.py",
                    "domain.py",
                    "serving_identity.py",
                )
            )
        )[:10]
    )


def policy(cfg, t):
    require(cfg.get("enabled") is True and cfg.get("scope") == VERSION, "disabled")
    require(timestamp(cfg["since"]) <= t and cfg.get("publish") is False, "scope")
    r = cfg["pricing"]
    require(
        r["model"] == "gpt-5.6-luna"
        and 0
        <= (t.date() - date.fromisoformat(r["as_of"])).days
        < num(r["valid_days"], 31, True)
        and num(r["usd_per_million_input"]) >= 0.20
        and num(r["usd_per_million_output"]) >= 1.20
        and num(r["yen_per_usd"], 1000, True) >= 160
        and num(r["margin"], 10) >= 1.25,
        "rates",
    )
    if cfg.get("budget_policy") == "report-only-new-food-v1":
        require("monthly_yen" not in cfg and cfg["notice_yen"] == 500, "scope")
        return None
    require(cfg.get("budget_policy", "capped") == "capped", "scope")
    return int(num(cfg["monthly_yen"], 500, True) * MILLION)


def account(j, cfg, t):
    j.check_pin()
    limit = policy(cfg, t)
    require(not j.get("halt"), "ledger_halt")
    require(
        not j.db.execute("""select 1 from state where k like 'attempt:%'
        and not exists (select 1 from costs where id=substr(k,9)) limit 1""").fetchone(),
        "ledger_invalid",
    )
    require(
        not j.db.execute(
            """select 1 from costs where typeof(reserved)!='integer' or reserved<=0
        or (paid is not null and (typeof(paid)!='integer' or paid<0 or paid>reserved))
        or month not glob '????-??' or month>? limit 1""",
            (t.strftime("%Y-%m"),),
        ).fetchone(),
        "ledger_invalid",
    )
    pending = j.db.execute(
        "select id,month,reserved from costs where paid is null"
    ).fetchall()
    # The single historical search needs separate explicit approval. It stays unpaid.
    if pending:
        k, m, amt = pending[0]
        require(
            len(pending) == 1
            and re.fullmatch(r"trial:web:[0-9a-f]{64}", k)
            and digest(dump([k, m, amt]).encode()) == cfg.get("held_search_sha256")
            and (j.get("identification:closed") or {}).get("hold_microyen") == amt,
            "unsettled",
        )
    spent, held = j.db.execute(
        """select coalesce(sum(paid),0),
        coalesce(sum(case when paid is null then reserved else 0 end),0)
        from costs where id not like 'mock:%' and month=?""",
        (t.strftime("%Y-%m"),),
    ).fetchone()
    return {
        "month": t.strftime("%Y-%m"),
        "estimated_microyen": spent,
        "reserved_microyen": held,
        "pending_count": len(pending),
        "remaining_microyen": limit - spent - held if limit is not None else None,
        "notice": limit is None and spent + held >= cfg["notice_yen"] * MILLION,
    }


def reserve(j, cfg, ids, t):
    """Separate namespace. Existing trial and LIVE switches remain unchanged."""
    require(
        1 <= len(ids) <= 9
        and len(set(ids)) == len(ids)
        and all(re.fullmatch("compare:[0-9a-f]{64}", k) for k in ids),
        "scope",
    )
    require(t.month == (t + timedelta(minutes=3)).month, "month_boundary")
    key = ids[0]
    with j.db:
        j.db.execute("begin immediate")
        remaining = account(j, cfg, t)["remaining_microyen"]
        ceiling = cost(cfg["pricing"], 8192 * len(ids), 2048 * len(ids))
        require(0 < ceiling and (remaining is None or ceiling <= remaining), "budget")
        for k in ids:
            h = k[len(PREFIX) :]
            for other in (k, "live:" + h, "trial:" + h, h):
                j.owner(other)
                require(
                    not j.get("group_owner:" + other)
                    and not j.db.execute(
                        "select 1 from costs where id=?", (other,)
                    ).fetchone(),
                    "already_seen",
                )
            j.db.execute(
                "insert into state values (?,?)", ("group_owner:" + k, dump(key))
            )
        j.db.execute(
            "insert into state values (?,?)", ("group_members:" + key, dump(ids))
        )
        j.db.execute(
            "insert into costs(id,month,trial,reserved,rates) values (?,?,0,?,?)",
            (key, t.strftime("%Y-%m"), ceiling, dump(cfg["pricing"])),
        )
        j.db.execute(
            "insert into state values (?,?)", ("attempt:" + key, dump(t.isoformat()))
        )
        j.db.execute(
            "insert into state values (?,?)",
            ("parallel:inference_version:" + key, dump(build_id(cfg))),
        )
        j.advance_pin()
    j._fresh_reservation = key


def clean(path, x, masks):
    require(
        path.is_file()
        and not path.is_symlink()
        and path.resolve() == path
        and path.stat().st_size <= 4 * 1024**2,
        "staged",
    )
    data = path.read_bytes()
    require(digest(data) == x["staged_sha256"], "changed")
    with Image.open(BytesIO(data), formats=("JPEG",)) as im:
        require(
            max(im.size) <= 1024 and im.mode == "RGB" and not im.getexif(), "metadata"
        )
        for box in masks:
            a, b, c, d = box
            require(
                all(type(v) is int for v in box)
                and 0 <= a < c <= im.width
                and 0 <= b < d <= im.height,
                "mask",
            )
            im.paste((0, 0, 0), box)
        im.info.clear()
        buf = BytesIO()
        im.save(buf, format="JPEG", quality=86)
        return buf.getvalue()


def reference(d):
    result = []
    for item in d["items"]:
        if item.get("state", "暫定") not in ("採用", "暫定"):
            return []
        name = item["name"].strip()
        require(
            0 < len(name) <= 90 and not re.search(r"[\x00-\x1f@:/\\]|\d{8,}", name),
            "name",
        )
        ratio = num(item.get("mult", 1), 100)
        values = {
            k: num(v, MAX[k]) * ratio for k, v in zip(KEYS, item["v"], strict=True)
        }
        # Even a label is only a proxy until the portion has independent confirmation.
        evidence = (
            "master"
            if item.get("master")
            else ("label" if item.get("basis") == "現物表示" else "estimate")
        )
        result.append({"name": name, "values": values, "basis": evidence})
    return result


def prepare(root, cfg, payload, t):
    require((root / "run.lock").is_file(), "no_scan")
    progress = json.loads((root / "progress.json").read_text(encoding="utf8"))
    seen = set(progress["done"])
    batch = payload["batch"]
    until = timestamp(batch["until"])
    since = timestamp(cfg["since"])
    require(t - timedelta(hours=3) <= until <= t and since <= until, "stale")
    ready = {}
    blocked = Counter()
    for i, x in enumerate(batch["photos"], 1):
        h = x["hash"]
        require(re.fullmatch("[0-9a-f]{64}", h), "hash")
        try:
            shot = timestamp(x["time"]).astimezone(JST)
            require(h not in seen, "already_seen")
            seen.add(h)
            require(
                since <= timestamp(x["received"]) < until
                and since <= shot <= until + timedelta(hours=1)
                and date_for(shot) == x["day"]
                and x["source"]
                in ("EXIF", "EXIF/JST", "client_modified", "server_modified"),
                "outside_scope",
            )
            d = payload["decisions"].get(str(i), {})
            require(
                not d.get("skip")
                and d.get("photo") is True
                and d.get("api_safe") is True
                and type(d.get("masks")) is list,
                "privacy_or_skip",
            )
            ref = reference(d)
            require(ref, "no_reference")
            path = root / "work" / (h + ".jpg")
            require(
                path.stat().st_mtime >= (root / "run.lock").stat().st_mtime - 2, "stale"
            )
            ready[h] = {
                "jpeg": clean(path, x, d["masks"]),
                "when": shot,
                "source": x["source"],
                "reference": ref,
                "category": d.get("category") if d.get("category") in TYPES else "不明",
            }
        except Exception as exc:  # noqa: BLE001 - isolate the image and redact provider details
            blocked[str(exc) if isinstance(exc, Hold) else "invalid_stage"] += 1
    return ready, blocked


def score(ref, observed):
    names = lambda items: Counter(norm(x["name"]).replace(" ", "") for x in items)
    a, b = names(ref), names(observed)
    hits = sum((a & b).values())
    left = {k: sum(x["values"][k] for x in ref) for k in KEYS}
    right = {k: sum(x["values"][k] for x in observed) for k in KEYS}
    return {
        "match": hits,
        "missing": len(ref) - hits,
        "extra": len(observed) - hits,
        "absolute": {k: round(abs(left[k] - right[k]), 4) for k in KEYS},
        "percent": {
            k: round(100 * abs(left[k] - right[k]) / left[k], 3)
            if left[k] > 0
            else None
            for k in KEYS
        },
    }


def serving_stats(notes):
    flags = notes["flags"]
    # Older responses did not retain an exact count of removed duplicates.
    return {
        "recognized": len(flags),
        "accepted": sum(not f["repeat"] for f in flags),
        "held": sum(f["repeat"] for f in flags),
        "distinct": sum(f["distinct"] for f in flags),
        "duplicates": notes.get("confirmed_repeats", 0),
        "legacy_photos": int("confirmed_repeats" not in notes),
    }


def assess(j, h, frame, masters, version):
    key = PREFIX + h
    dishes = j.cached(key)
    notes = j.get("group_notes:" + key)
    flags = notes["flags"]
    observed = []
    for d, f in zip(dishes, flags, strict=True):
        if f["repeat"]:
            continue
        try:
            line = resolve(d, masters, [])
        except (Hold, ValueError, KeyError, TypeError):
            line = resolve(d, [], [])
        observed.append(
            {"name": d["name"], "values": total([line]), "basis": line["根拠"]}
        )
    ref = frame["reference"]
    return {
        "day": date_for(frame["when"]),
        "version": version,
        "category": frame["category"],
        "reference": ref,
        "api": observed,
        "stats": score(ref, observed),
        "servings": serving_stats(notes),
        "review": any(f["repeat"] or f["doubt"] != "none" for f in flags),
    }


def summary(j):
    rows = []
    servings = Counter()
    for k in j.keys("parallel:comparison:"):
        row = j.get(k)
        rows.append(row)
        if "servings" in row:
            servings.update(row["servings"])
        else:
            notes = j.get("group_notes:compare:" + k.split(":")[-1])
            if notes is not None:
                servings.update(serving_stats(notes))
            else:
                servings["unknown_photos"] += 1

    def metrics(items):
        hit = sum(x["stats"]["match"] for x in items)
        missed = sum(x["stats"]["missing"] for x in items)
        extra = sum(x["stats"]["extra"] for x in items)

        def mean(key, col):
            vals = [
                x["stats"][key][col] for x in items if x["stats"][key][col] is not None
            ]
            return {
                "n": len(vals),
                "mean": round(sum(vals) / len(vals), 2) if vals else None,
            }

        return {
            "photos": len(items),
            "meal_days": len({x["day"] for x in items}),
            "matched": hit,
            "missing": missed,
            "extra": extra,
            "agreement_percent": round(100 * hit / (hit + missed + extra), 2)
            if hit + missed + extra
            else None,
            "mae": {k: mean("absolute", k) for k in KEYS},
            "mape": {k: mean("percent", k) for k in KEYS},
        }

    grouped = {
        c: metrics([r for r in rows if r["category"] == c])
        for c in TYPES
        if any(r["category"] == c for r in rows)
    }
    versions = sorted({x["version"] for x in rows})
    runs = [j.get(k) for k in j.keys("parallel:run:")]
    reasons = Counter()
    for run in runs:
        reasons.update(run["skipped"])
    basis = Counter(x["basis"] for row in rows for x in row["reference"])
    return {
        "runs": len(runs),
        "servings": dict(servings),
        "calls": sum(x["calls"] for x in runs),
        "skipped": dict(reasons),
        "review_photos": sum(x["review"] for x in rows),
        "reference_basis": dict(basis),
        "gpt_comparison_only": True,
        "all": metrics(rows),
        "by_category": grouped,
        "by_version": {
            v: metrics([x for x in rows if x["version"] == v]) for v in versions
        },
        "auto_publish": False,
    }


def compare(j, cfg, ready, blocked, masters, clock=now):
    """Called after checkpoint. No additional reads, inference or paid retries on replay."""
    j.check_pin()
    frames = []
    fresh = set()
    cached = set()
    for h, frame in ready.items():
        if j.get("parallel:comparison:" + h):
            blocked["already_scored"] += 1
            continue
        try:
            if j.cached(PREFIX + h) is None:
                frames.append((frame["when"], h, frame["source"]))
            else:
                cached.add(h)
        except Hold as exc:
            blocked[str(exc)] += 1
    calls = 0
    for group in partitions(frames):
        try:
            require(os.getenv("PFC_OPENAI_KEY"), "no_key")
            ids = [PREFIX + h for h in group]
            content = []
            for h in group:
                content.append(
                    {
                        "type": "input_image",
                        "detail": "high",
                        "image_url": "data:image/jpeg;base64,"
                        + base64.b64encode(ready[h]["jpeg"]).decode(),
                    }
                )
            body = comparison_body(cfg, content)
            reserve(j, cfg, ids, clock())
            calls += 1
            complete_series(j, cfg, ids, body, live=False)
            fresh.update(group)
        except Exception as exc:  # noqa: BLE001 - isolate the image and redact provider details
            code = str(exc) if isinstance(exc, Hold) else "api_or_storage"
            for h in group:
                j.set(
                    "parallel:blocked:" + h,
                    {"reason": code, "day": date_for(ready[h]["when"])},
                )
                blocked[code] += 1
    compared = 0
    for h, frame in ready.items():
        if h not in fresh | cached or j.get("parallel:comparison:" + h):
            continue
        try:
            if j.cached(PREFIX + h) is None:
                continue
            owner = j.owner(PREFIX + h)
            version = j.get("parallel:inference_version:" + owner, "legacy-unknown")
            row = assess(j, h, frame, masters, version)
            j.set("parallel:comparison:" + h, row)
            compared += 1
        except Exception:  # noqa: BLE001 - leave the paid result intact
            blocked["score_failed"] += 1
    return {
        "scored": compared,
        "fresh_images": len(fresh),
        "calls": calls,
        "skipped": dict(blocked),
        "charges": j.charges(),
    }


def checkpoint(root, ready, blocked):
    # The only copy of a prepared image lives in memory. Never delay the writer.
    for _ in range(900):
        if not (root / "run.lock").exists():
            break
        time.sleep(1)
    require(not (root / "run.lock").exists(), "checkpoint_timeout")
    done = set(json.loads((root / "progress.json").read_text(encoding="utf8"))["done"])
    for h in list(ready):
        if h not in done:
            del ready[h]
            blocked["no_checkpoint"] += 1


def run(cfgfile, action):
    cfg = json.loads(cfgfile.read_text(encoding="utf-8-sig"))
    db = cfgfile.with_name("meal.sqlite3")
    root = Path(cfg["stage_root"]).resolve()
    ready = {}
    blocked = Counter()
    masters = []
    if action == "morning":
        require(sys.stdin.isatty(), "private_input")
        payload = json.loads(getpass.getpass("\nCOMPARE_PRIVATE_INPUT:"))
        ready, blocked = prepare(root, cfg, payload, now())
        masters = [
            dict(m, id="local", 使用中=True)
            for m in payload.get("masters", [])
            if m.get("根拠") == "本人" and not m.get("ブランド") and not m.get("規格")
        ]
        print("PFC_READY", flush=True)
        checkpoint(root, ready, blocked)
    with exclusive(db.with_suffix(".lock")):
        j = Journal(db)
        try:
            j.check_pin()
            if action == "status":
                return {
                    "budget": account(j, cfg, now()),
                    "credential": bool(os.getenv("PFC_OPENAI_KEY")),
                    "version": build_id(cfg),
                }
            if action == "report":
                return summary(j)
            require(action == "morning", "action")
            result = compare(j, cfg, ready, blocked, masters)
            try:
                result["budget"] = account(j, cfg, now())
            except Hold as exc:
                result["budget_error"] = str(exc)
            j.set("parallel:run:" + now().isoformat(), result)
            return result
        finally:
            j.db.close()


if __name__ == "__main__":
    try:
        print(
            "PFC_RESULT "
            + json.dumps(
                run(Path(sys.argv[1]), sys.argv[2]),
                ensure_ascii=True,
                separators=(",", ":"),
            ),
            flush=True,
        )
    except Exception as e:  # noqa: BLE001 - never emit credentials or a private path
        print(
            "PFC_ERROR "
            + (
                str(e)
                if isinstance(e, Hold) and re.fullmatch("[a-z_]+", str(e))
                else "local_failure"
            ),
            flush=True,
        )
        sys.exit(1)
