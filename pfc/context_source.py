"""Narrow, read-only Notion gateway. This adapter never runs in SHADOW."""

import json
import time
from datetime import timedelta
from urllib.parse import unquote, urlencode

from domain import JST, date_for, require
from intake import request
from notion import read, uid

FIELDS = {
    "expenses": {
        "Merchant": "rich_text",
        "Date": "date",
        "Received At": "date",
        "Status": "select",
        "FamilyCard": "checkbox",
        "Source": "select",
    },
    "locations": {
        "Time": "date",
        "Latitude (raw)": "rich_text",
        "Longitude (raw)": "rich_text",
        "PlaceCategory": "select",
        "PlaceLabel": "rich_text",
    },
    "stays": {
        "SessionStart": "date",
        "SessionEnd": "date",
        "DurationMin": "number",
        "LogCount": "rich_text",
        "CentroidLat": "number",
        "CentroidLng": "number",
        "PlaceCategory": "select",
        "PlaceLabel": "select",
    },
    "bases": {
        "Category": "select",
        "Radius_m": "number",
        "Latitude": "number",
        "Longitude": "number",
    },
    "daily": {"Target Date": "date", "Location Evidence JSON": "rich_text"},
}


def window(kind, when):
    local = when.astimezone(JST)

    def clause(field, op, val):
        return {"property": field, "date": {op: val}}

    def between(field, delta):
        return {
            "and": [
                clause(field, "on_or_after", (local - delta).isoformat()),
                clause(field, "on_or_before", (local + delta).isoformat()),
            ]
        }

    if kind == "expenses":
        # Include date-only payments, without interpreting midnight as a payment time.
        return {
            "or": [
                {
                    "and": [
                        clause(
                            "Date",
                            "on_or_after",
                            (local - timedelta(minutes=90)).date().isoformat(),
                        ),
                        clause(
                            "Date",
                            "on_or_before",
                            (local + timedelta(minutes=90)).date().isoformat(),
                        ),
                    ]
                },
                between("Received At", timedelta(minutes=90)),
            ]
        }
    if kind == "locations":
        return between("Time", timedelta(minutes=15))
    if kind == "stays":
        return {
            "and": [
                clause("SessionStart", "on_or_before", local.isoformat()),
                clause("SessionEnd", "on_or_after", local.isoformat()),
            ]
        }
    if kind == "daily":
        return clause("Target Date", "equals", date_for(when))
    return None


def session_facts(rows):
    # Never read tasks, summary prose or payments from the diary. The latter
    # lack the original FamilyCard and status flags.
    if len(rows) != 1:
        return []
    data = json.loads(rows[0]["Location Evidence JSON"])
    if data.get("version") != "location-facts-v2":
        return []
    return [
        {
            "SessionStart": s["start_iso"],
            "SessionEnd": s["end_iso"],
            "PlaceCategory": s["category"],
            "DurationMin": s["duration_min"],
        }
        for s in data["main_sessions"][:32]
    ]


class ContextReader:
    def __init__(self, cfg, headers):
        require(
            cfg["mode"] == "LIVE" and cfg["environment"] == "production", "live_only"
        )
        self.headers = headers
        self.sources = cfg["context"].get("sources", {})
        self.verified = {}
        self.bases = None
        self.remaining = 24

    def fetch(self, path, body=None):
        require(self.remaining > 0, "read_limit")
        self.remaining -= 1
        time.sleep(0.36)
        return request(
            "GET" if body is None else "POST",
            "https://api.notion.com/v1/" + path,
            headers=self.headers,
            json=body,
            timeout=(2, 4),
        ).json()

    def rows(self, kind, when):
        if kind not in self.sources:
            return []
        if kind not in self.verified:
            self.verified[kind] = None
            destination = self.sources[kind]
            db, ds = uid(destination["database"]), uid(destination["data_source"])
            require(db != ds, "context_pair")
            meta = self.fetch("data_sources/" + ds)
            require(
                uid(meta["id"]) == ds and uid(meta["parent"]["database_id"]) == db,
                "context_pair",
            )
            ids = []
            for name, expected in FIELDS[kind].items():
                p = meta["properties"][name]
                require(p["type"] == expected, "context_schema")
                ids.append(("filter_properties", unquote(p["id"])))
            self.verified[kind] = "data_sources/" + ds + "/query?" + urlencode(ids)
        path = self.verified[kind]
        require(path, "context_unavailable")
        body = {"page_size": 100}
        filt = window(kind, when)
        if filt:
            body["filter"] = filt
        out = []
        for _ in range(3):
            page = self.fetch(path, body)
            for r in page["results"]:
                if not (r.get("archived") or r.get("in_trash")):
                    out.append(
                        {name: read(r["properties"][name]) for name in FIELDS[kind]}
                    )
            if not page["has_more"]:
                return out
            require(page.get("next_cursor"), "context_cursor")
            body["start_cursor"] = page["next_cursor"]
        require(False, "context_partial")

    def load(self, when, location):
        out = {}
        for kind in (
            ["expenses", "bases", "locations", "stays", "daily"]
            if location
            else ["expenses"]
        ):
            if kind == "daily" and (out.get("stays") or out.get("locations")):
                continue
            try:
                if kind == "bases" and self.bases is not None:
                    out[kind] = self.bases
                    continue
                rows = self.rows(kind, when)
                if kind == "bases":
                    self.bases = rows
                out[kind] = session_facts(rows) if kind == "daily" else rows
            except Exception:  # noqa: BLE001 - private optional source; don't log payloads
                out[kind] = []
                out.setdefault("_unavailable", []).append(kind)
        return out
