"""Daily diary bridge. Run only under the Codex photo lock. No mail or publishing."""

import hashlib
import json
import math
import os
import re
import sys
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import quote, unquote

import requests

ROOT = Path(__file__).resolve().parent
LEDGER = ROOT / "diary-state.json"
KEYS = ("Kcal", "Protein", "Fat", "Carb")
CONFIG = json.loads((ROOT / "settings.json").read_text(encoding="utf8"))
H = CONFIG["health"]
D = CONFIG["daily"]
DB = {H: CONFIG["health_db"], D: CONFIG["daily_db"]}
PARENT = CONFIG["health_parent"]
SUMMARY = "Meal summary"
URL = CONFIG["diary_origin"] + "/execute/api/daily_log/ingest_health"
EMPTY = [None] * 4
JST = timezone(timedelta(hours=9))


class Hold(Exception):
    pass


def require(test, error):
    if not test:
        raise Hold(error)


def persist(path, obj):
    pending = path.with_suffix(".new")
    with pending.open("w", encoding="utf8") as f:
        json.dump(obj, f, ensure_ascii=True)
        f.flush()
        os.fsync(f.fileno())
    pending.replace(path)


def send(url, method, token, data=None, params=None, notion=True):
    headers = {"Authorization": "Bearer " + token}
    if notion:
        headers["Notion-Version"] = "2025-09-03"
    r = requests.request(
        method,
        url,
        headers=headers,
        json=data,
        params=params,
        timeout=(6, 35),
        allow_redirects=False,
    )
    require(
        200 <= r.status_code < 300,
        ("notion_" if notion else "ingest_") + str(r.status_code),
    )
    return r.json()


def api(path, method="GET", data=None, params=None):
    return send(
        "https://api.notion.com/v1/" + path,
        method,
        os.environ["PFC_DIARY_NOTION"],
        data,
        params,
    )


class Remote:
    def __init__(self):
        self.params = {}
        for ds, database in DB.items():
            data = api("data_sources/" + ds)
            require(
                data["id"] == ds and data["parent"]["database_id"] == database,
                "schema_db",
            )
            if ds == H:
                p = data["database_parent"]
                require(
                    p["type"] in ("block_id", "page_id") and p[p["type"]] == PARENT,
                    "schema_parent",
                )
            fields = {k: "number" for k in KEYS}
            fields["Date"] = "date"
            fields.update(
                {"Name": "title"}
                if ds == H
                else {"Target Date": "date", SUMMARY: "rich_text", "名前": "title"}
            )
            schema = data["properties"]
            require(
                all(schema[k]["type"] == v for k, v in fields.items()), "schema_columns"
            )
            self.params[ds] = [
                ("filter_properties", unquote(schema[k]["id"]))
                for k, v in fields.items()
                if v != "title"
            ]

    def read(self, ds, day):
        f = {"property": "Date", "date": {"equals": day}}
        if ds == D:
            f = {
                "or": [
                    f,
                    {"property": "Target Date", "date": {"equals": day}},
                    {"property": "名前", "title": {"contains": day}},
                ]
            }
        result = api(
            "data_sources/" + ds + "/query",
            "POST",
            {"filter": f, "page_size": 2},
            self.params[ds],
        )
        pages = result["results"]
        require(
            not result["has_more"] and len(pages) <= 1,
            "duplicate_health" if ds == H else "duplicate_daily",
        )
        if not pages:
            return None, EMPTY, ""
        row = pages[0]
        require(
            row["parent"]["database_id"] == DB[ds]
            and row["parent"]["data_source_id"] == ds
            and not row.get("archived")
            and not row.get("in_trash"),
            "page_parent",
        )
        p = row["properties"]
        for key in ["Date"] if ds == H else ["Target Date", "Date"]:
            d = p[key]["date"]
            if ds == D and key == "Date" and not d:
                continue
            require(d and d["start"] == day and not d.get("end"), "wrong_day")
        summary = (
            "".join(t["plain_text"] for t in p[SUMMARY]["rich_text"]) if ds == D else ""
        )
        return row["id"], [p[k]["number"] for k in KEYS], summary

    def health(self, day, ident, vals):
        fields = {k: {"number": v} for k, v in zip(KEYS, vals)}
        if ident:
            return api("pages/" + ident, "PATCH", {"properties": fields})["id"]
        require(vals != EMPTY, "empty_create")
        fields.update(
            {
                "Name": {"title": [{"text": {"content": f"Daily Log | {day}"}}]},
                "Date": {"date": {"start": day}},
            }
        )
        return api(
            "pages",
            "POST",
            {
                "parent": {"type": "data_source_id", "data_source_id": H},
                "properties": fields,
            },
        )["id"]

    def ingest(self, day, health, daily):
        r = send(
            URL,
            "POST",
            os.environ["PFC_DIARY_WORKER"],
            {"target_date": day},
            notion=False,
        )
        require(
            r.get("ok")
            and r.get("updated")
            and r.get("target_date") == day
            and r.get("health_page_id") == health
            and (not daily or r.get("page_id") == daily),
            "ingest_identity",
        )
        return r["page_id"]

    def clear_owned(self, ident, summary):
        # The legacy route ignores empty input. Only remove this bridge's exact prior values.
        fields = {k: {"number": None} for k in KEYS}
        if summary:
            suffix = summary.rsplit(" | ", 1)[-1]
            fields[SUMMARY] = {
                "rich_text": []
                if suffix == "— kg"
                else [
                    {"text": {"content": "P: —g / F: —g / C: —g | — kcal | " + suffix}}
                ]
            }
        api("pages/" + ident, "PATCH", {"properties": fields})


def prefix(vals):
    k, p, f, c = [math.floor(x + 0.5) for x in vals]
    return f"P: {p}g / F: {f}g / C: {c}g | {k} kcal | "


def matches(summary, vals):
    return (
        summary.startswith(prefix(vals))
        and re.fullmatch(r"(?:—|\d+(?:\.\d+)?) kg", summary[len(prefix(vals)) :])
        is not None
    )


def sync(remote, book, save, day, values, apply, adopt=False):
    require(
        date.fromisoformat(day).isoformat() == day
        and CONFIG["first_day"] <= day <= datetime.now(JST).date().isoformat(),
        "cutover",
    )
    require(
        values == EMPTY
        or len(values) == 4
        and all(
            type(v) in (int, float) and 0 <= v <= limit
            for v, limit in zip(values, [15000, 1000, 1000, 3000])
        ),
        "numbers",
    )
    old = book.get(day, {})
    base = old.get("values", EMPTY)
    if values == EMPTY and not old:
        return "untracked"
    h, hv, _ = remote.read(H, day)
    d, dv, sm = remote.read(D, day)
    if adopt:
        # Explicit recovery of known managed days only. Never send a write remotely.
        require(
            not apply
            and not old
            and h
            and d
            and hv == dv == values
            and values != EMPTY
            and matches(sm, values),
            "review_ownership",
        )
        book[day] = {"values": values, "h": h, "d": d}
        save()
        return "verified"
    require(not old.get("h") or h == old["h"], "health_replaced")
    require(not old.get("d") or d == old["d"], "daily_replaced")
    pending = old.get("pending", base)
    require(hv in (base, pending) and dv in (base, pending), "value_conflict")
    require(
        not sm
        or (dv != EMPTY and matches(sm, dv))
        or (dv == EMPTY and sm.startswith("P: —g / F: —g / C: —g | — kcal | ")),
        "summary_conflict",
    )
    if dv == hv == values and (values == EMPTY or matches(sm, values)):
        if apply and "pending" in old:
            book[day] = {"values": values, "h": h, "d": d}
            save()
        return "verified"
    if not apply:
        return "ready"
    require("pending" not in old or values == pending, "pending_changed")
    require(not (old.get("creating") and not h), "creation_uncertain")
    require(not (old.get("ingesting") and not d), "daily_creation_uncertain")
    require(values != EMPTY or (h and d and base != EMPTY), "clear_not_owned")
    entry = book[day] = {"values": base, "pending": values, "h": h, "d": d}
    if hv != values:
        require(remote.read(H, day)[:2] == (h, hv), "health_changed")
        entry["creating"] = not h
        save()
        h = remote.health(day, h, values)
        entry.update(h=h, creating=False)
        save()
    require(remote.read(H, day)[:2] == (h, values), "health_readback")
    if dv != values or (values != EMPTY and not matches(sm, values)):
        require(remote.read(D, day) == (d, dv, sm), "daily_changed")
        entry["ingesting"] = not d
        save()
        if values == EMPTY:
            remote.clear_owned(d, sm)
        else:
            d = remote.ingest(day, h, d)
        entry.update(d=d, ingesting=False)
        save()
    did, back, summary = remote.read(D, day)
    require(
        did == d
        and back == values
        and (
            matches(summary, values)
            if values != EMPTY
            else not summary or summary.startswith("P: —g / F: —g / C: —g | — kcal | ")
        ),
        "daily_readback",
    )
    book[day] = {"values": values, "h": h, "d": d}
    save()
    return "synced" if values != EMPTY else "cleared"


LINKS = "食事写真リンク"


def preview(value):
    match = re.fullmatch(
        r"https://www\.dropbox\.com/preview/[0-9]{4}_meal/([^/]+)", value
    )
    require(match and len(value) <= 2000, "preview_invalid")
    name = unquote(match[1], errors="strict")
    require(
        not re.search(r"[/\\\x00-\x1f\x7f]", name)
        and re.search(r"\.(?:jpe?g|heic|heif|png|webp)$", name, re.IGNORECASE)
        and quote(name, safe="") == match[1],
        "preview_invalid",
    )
    return value


def read_links(day, ident, params):
    result = api(
        "data_sources/" + D + "/query",
        "POST",
        {
            "filter": {"property": "Target Date", "date": {"equals": day}},
            "page_size": 2,
        },
        params,
    )
    require(
        not result["has_more"] and len(result["results"]) == 1, "link_day_ambiguous"
    )
    row = result["results"][0]
    props = row["properties"]
    target = props["Target Date"]["date"]
    require(
        row["id"] == ident
        and row["parent"]["database_id"] == DB[D]
        and row["parent"]["data_source_id"] == D
        and not row.get("archived")
        and not row.get("in_trash")
        and target
        and target["start"] == day
        and not target.get("end"),
        "link_day_changed",
    )
    spans = props[LINKS]["rich_text"]
    if len(spans) >= 25 or props[LINKS].get("has_more"):
        # Large inline properties may be truncated. Verify the full field first.
        prop = quote(unquote(props[LINKS]["id"]), safe="")
        page = api(f"pages/{ident}/properties/{prop}", params={"page_size": 100})
        require(not page["has_more"], "link_capacity")
        complete = [item["rich_text"] for item in page["results"]]
        require(complete[: len(spans)] == spans, "link_concurrent_edit")
        spans = complete
    saved = []
    for i, item in enumerate(spans, 1):
        expected = ("　" if i > 1 else "") + "写真" + str(i)
        require(
            item["type"] == "text"
            and item["plain_text"] == expected
            and item.get("href")
            and item["text"]["link"]["url"] == item["href"]
            and not any(
                v not in (False, "default")
                for v in item.get("annotations", {}).values()
            ),
            "link_user_edit",
        )
        saved.append(preview(item["href"]))
    return saved


def append_links(day, ident, wanted, params):
    """Append missing links only. Reject edits and never touch Meal Photos or page content."""
    old = read_links(day, ident, params)
    merged = list(dict.fromkeys([*old, *map(preview, wanted)]))
    require(len(set(old)) == len(old) and len(merged) <= 100, "link_capacity")
    if old == merged:
        return "verified"
    require(read_links(day, ident, params) == old, "link_concurrent_edit")
    spans = [
        {
            "type": "text",
            "text": {
                "content": ("　" if i > 1 else "") + "写真" + str(i),
                "link": {"url": url},
            },
        }
        for i, url in enumerate(merged, 1)
    ]
    api("pages/" + ident, "PATCH", {"properties": {LINKS: {"rich_text": spans}}})
    require(read_links(day, ident, params) == merged, "link_readback")
    return "linked"


def link_days(book, statuses, index, ledger):
    params = None
    output = {}
    for day, urls in index.items():
        if day not in statuses:
            continue
        try:
            require(
                statuses[day] in ("synced", "verified", "unchanged"),
                "nutrition_pending",
            )
            entry = book.get(day, {})
            require(entry.get("d") and not entry.get("pending"), "link_untracked")
            require(isinstance(urls, list) and 0 < len(urls) <= 100, "link_count")
            wanted = list(dict.fromkeys(preview(x) for x in urls))
            stamp = hashlib.sha256(json.dumps(sorted(wanted)).encode()).hexdigest()
            if entry.get("link_stamp") == stamp:
                continue
            if params is None:
                data = api("data_sources/" + D)
                fields = data["properties"]
                require(
                    data["id"] == D
                    and data["parent"]["database_id"] == DB[D]
                    and fields[LINKS]["type"] == "rich_text"
                    and fields["Target Date"]["type"] == "date",
                    "link_schema",
                )
                params = [
                    ("filter_properties", unquote(fields[k]["id"]))
                    for k in ("Target Date", LINKS)
                ]
            output[day] = append_links(day, entry["d"], wanted, params)
            entry["link_stamp"] = stamp
            persist(ledger, book)
        except Hold as e:
            output[day] = str(e)
        except (OSError, ValueError, KeyError, TypeError, requests.RequestException):
            output[day] = "link_pending"
    return output


def sync_links(book, result):
    path = ROOT / "work" / "meal-links.json"
    if not path.is_file():
        return
    try:
        require(
            path.resolve() == path and path.stat().st_size <= 2_000_000, "link_file"
        )
        index = json.loads(path.read_text(encoding="utf8"))
        require(isinstance(index, dict), "link_file")
        result["_links"] = link_days(book, result, index, LEDGER)
    except (Hold, OSError, ValueError, KeyError, TypeError):
        result["_links"] = {"error": "link_index"}


def main():
    apply = sys.argv[1] == "publish"
    adopt = sys.argv[1] == "adopt"
    require(
        not adopt
        or (not (ROOT / "enabled").exists() and (ROOT / "run.lock").is_file()),
        "recovery_only",
    )
    require(not apply or (ROOT / "enabled").is_file(), "disabled")
    require(not apply or (ROOT / "run.lock").is_file(), "lock")
    book = json.loads(LEDGER.read_text(encoding="utf8"))
    todo = json.load(sys.stdin)
    result = {}
    # Verify recent records, re-open older days only on a change or pending write.
    cutoff = (datetime.now(JST).date() - timedelta(days=7)).isoformat()
    for day, values in list(todo.items()):
        state = book.get(day, {})
        if day < cutoff and state.get("values") == values and "pending" not in state:
            result[day] = "unchanged"
            del todo[day]
    remote = Remote() if todo else None
    for day, values in todo.items():
        try:
            result[day] = sync(
                remote, book, lambda: persist(LEDGER, book), day, values, apply, adopt
            )
        except Hold as e:
            result[day] = str(e)
        except (
            OSError,
            ValueError,
            KeyError,
            TypeError,
            requests.RequestException,
        ) as e:
            result[day] = type(e).__name__
    if apply:
        sync_links(book, result)
    return result


if __name__ == "__main__":
    try:
        output = main()
    except (
        Hold,
        OSError,
        ValueError,
        KeyError,
        TypeError,
        requests.RequestException,
    ) as e:
        output = {"error": str(e) if isinstance(e, Hold) else type(e).__name__}
    print("PFC_RESULT " + json.dumps(output))
