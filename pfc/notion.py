"""Pinned Notion API. Never infer a DB by global title or follow redirects."""

import os
import time
from uuid import UUID

from domain import KEYS, STATES, UNITS, require
from intake import request

VERSION = "2025-09-03"


def uid(v):
    return UUID(v).hex


def rich(s):
    return [{"type": "text", "text": {"content": s}}] if s else []


def cols(**kinds):
    return {s: {k: {}} for k, names in kinds.items() for s in names.split()}


def options(names):
    return {"select": {"options": [{"name": k} for k in names]}}


def link(ds):
    return {
        "relation": {
            "data_source_id": ds,
            "type": "single_property",
            "single_property": {},
        }
    }


def master():
    return {
        **cols(
            title="料理名",
            rich_text="ブランド 別名 内容 食材 規格 国 版 調理状態 完全一致ID",
            files="参考写真",
            number="基準量 Kcal Protein Fat Carb",
            url="出典URL",
            date="確認日",
            checkbox="使用中",
        ),
        "単位": options(UNITS),
        "根拠": options(("本人", "公式", "表示", "推定")),
    }


def log(master_id, health=None):
    schema = {
        **cols(
            title="料理名",
            rich_text="写真ID 明細ID 非公開参照 根拠 取込情報 規格 分量 理由 日次集計",
            number="倍率 明細数",
            date="食事日時 集計日 確認日 最終同期",
            checkbox="修正保護 取込完了",
            url="出典URL",
            files="写真",
        ),
        "Master": link(master_id),
        "状態": options(STATES),
    }
    if health:
        schema["Health condition"] = link(health)
    for k in KEYS:
        schema["基準" + k] = {"number": {}}
        schema["修正" + k] = {"number": {}}
        schema[k] = {
            "formula": {
                "expression": f'if(format(prop("修正{k}")) == "", prop("基準{k}") * prop("倍率"), prop("修正{k}"))'
            }
        }
    return schema


def encode(spec, v):
    t = next(iter(spec))
    if t in ("title", "rich_text"):
        v = rich(v)
    elif t == "date":
        v = {"start": v} if v else None
    elif t == "select":
        v = {"name": v}
    elif t == "relation":
        v = [{"id": v}] if v else []
    return {t: v}


def read(p):
    t = p["type"]
    v = p[t]
    if t in ("title", "rich_text"):
        return "".join(x["plain_text"] for x in v)
    if t == "select":
        return v and v["name"]
    if t == "date":
        return v and v["start"]
    if t == "relation":
        return v[0]["id"] if v else None
    if t == "formula":
        return v.get("number")
    return v


def decode(row, schema):
    return {
        "id": row["id"],
        **{k: read(row["properties"][k]) for k in schema if "files" not in schema[k]},
    }


def equals(k, t, v):
    return {"property": k, t: {"equals": v}}


def title(o):
    return "".join(r["plain_text"] for r in o["title"])


def check(spec, props):
    for k, p in spec.items():
        t = next(iter(p))
        require(k in props and props[k]["type"] == t, "schema")
        if t == "relation":
            require(
                uid(props[k][t]["data_source_id"]) == uid(p[t]["data_source_id"]),
                "relation",
            )
        if t == "select":
            require(
                {o["name"] for o in p[t]["options"]}
                <= {o["name"] for o in props[k][t]["options"]},
                "options",
            )


class Notion:
    def __init__(self, c):
        self.c = c
        self.headers = {
            "Authorization": "Bearer " + os.environ["PFC_NOTION_TOKEN"],
            "Notion-Version": VERSION,
        }
        self.schema = log(c["master"], c["health"] if c["mode"] == "LIVE" else None)

    def call(self, path, body=None, method=None):
        time.sleep(0.36)
        return request(
            method or ("POST" if body else "GET"),
            "https://api.notion.com/v1/" + path,
            headers=self.headers,
            json=body,
        ).json()

    def pages(self, path, body=None):
        cursor = None
        while True:
            args = {"start_cursor": cursor} if cursor else {}
            page = self.call(
                path + ("?start_cursor=" + cursor if cursor and body is None else ""),
                None if body is None else {**body, **args},
            )
            yield from page["results"]
            if not page["has_more"]:
                break
            cursor = page["next_cursor"]
            require(cursor, "pagination")

    def props(self, db, ds, name):
        info = self.call("databases/" + uid(db))
        # A database embedded directly in a page can identify that same page
        # as a block. Never walk up to a different ancestor or match by title.
        parent = info["parent"]
        kind = parent.get("type")
        require(
            kind in ("page_id", "block_id")
            and set(parent).intersection({"page_id", "block_id"}) == {kind}
            and uid(parent[kind]) == uid(self.c["parent"])
            and title(info) == name
            and [uid(i["id"]) for i in info["data_sources"]] == [uid(ds)],
            "wrong_database",
        )
        data = self.call("data_sources/" + uid(ds))
        require(uid(data["parent"]["database_id"]) == uid(db), "wrong_source")
        return data["properties"]

    def verify(self):
        c = self.c
        shadow = c["mode"] == "SHADOW"
        require(shadow or c["mode"] == "LIVE", "mode")
        require(c["environment"] == ("test" if shadow else "production"), "environment")
        for key, name, spec in [
            ("master", "Meal Master", master()),
            ("log", "Meal Log", self.schema),
        ]:
            check(
                spec,
                self.props(
                    c[key + "_db"], c[key], name + (" [TEST]" if shadow else "")
                ),
            )
        if not shadow:
            check(
                cols(date="Date", number="Kcal Protein Fat Carb", title="Name"),
                self.props(c["health_db"], c["health"], "Health condition"),
            )

    def migrate(self, apply_parent=None):
        c = self.c
        test = c["environment"] == "test"
        if apply_parent:
            require(
                test
                and c["mode"] == "SHADOW"
                and uid(c["parent"]) == uid(apply_parent),
                "test_only",
            )
        children = list(self.pages("blocks/" + uid(c["parent"]) + "/children"))
        plan = {}
        for key, name in (("master", "Meal Master"), ("log", "Meal Log")):
            name += " [TEST]" if test else ""
            found = [
                i["id"]
                for i in children
                if i.get("child_database", {}).get("title") == name
            ]
            require(len(found) <= 1, "ambiguous")
            spec = (
                master()
                if key == "master"
                else log(c["master"] or "<Master>", None if test else c["health"])
            )
            if not found:
                require(not c[key + "_db"] and not c[key], "configured_missing")
                plan[name] = {"create": spec}
                if not apply_parent:
                    continue
                obj = self.call(
                    "databases",
                    {
                        "parent": {"type": "page_id", "page_id": c["parent"]},
                        "title": rich(name),
                        "initial_data_source": {"properties": spec},
                    },
                )
            else:
                obj = self.call("databases/" + uid(found[0]))
            db = obj["id"]
            (ds,) = obj["data_sources"]
            for field, v in [(key + "_db", db), (key, ds["id"])]:
                require(not c[field] or uid(c[field]) == uid(v), "configured_mismatch")
                c[field] = v
            props = self.props(db, c[key], name)
            missing = {k: p for k, p in spec.items() if k not in props}
            check({k: p for k, p in spec.items() if k in props}, props)
            plan[name] = {"db": db, "source": c[key], "add": missing}
            if missing and apply_parent:
                self.call(
                    "data_sources/" + uid(c[key]), {"properties": missing}, "PATCH"
                )
                check(spec, self.props(db, c[key], name))
        return plan

    def query(self, key, f):
        return self.pages("data_sources/" + uid(self.c[key]) + "/query", {"filter": f})

    def records(self, f):
        return [decode(r, self.schema) for r in self.query("log", f)]

    def history(self, d):
        result = self.call(
            "data_sources/" + uid(self.c["log"]) + "/query",
            {
                "filter": {
                    "and": [
                        equals("料理名", "title", d["name"]),
                        equals("規格", "rich_text", d["spec"]),
                    ]
                },
                "sorts": [{"property": "食事日時", "direction": "descending"}],
                "page_size": 20,
            },
        )
        return [decode(r, self.schema) for r in result["results"]]

    def masters(self):
        return [
            decode(r, master())
            for r in self.query("master", equals("使用中", "checkbox", True))
        ]

    def insert(self, data):
        return self.call(
            "pages",
            {
                "parent": {"type": "data_source_id", "data_source_id": self.c["log"]},
                "properties": {k: encode(self.schema[k], v) for k, v in data.items()},
                "children": [
                    {
                        "object": "block",
                        "type": "paragraph",
                        "paragraph": {"rich_text": rich(data["根拠"])},
                    }
                ],
            },
        )

    def annotate(self, row, health_id, when, snapshot):
        values = {"最終同期": when, "日次集計": snapshot, "取込完了": True}
        if health_id and not row["修正保護"]:
            values["Health condition"] = health_id
        self.call(
            "pages/" + uid(row["id"]),
            {"properties": {k: encode(self.schema[k], v) for k, v in values.items()}},
            "PATCH",
        )

    def context_note(self, row, previous, note):
        from meal_context import unchanged

        path = "pages/" + uid(row["id"])
        current = self.call(path)
        require(
            not current.get("in_trash")
            and uid(current["parent"]["data_source_id"]) == uid(self.c["log"]),
            "context_parent",
        )
        fresh = decode(current, self.schema)
        require(unchanged(fresh, row) and fresh["理由"] == previous, "context_edit")
        self.call(path, {"properties": {"理由": {"rich_text": rich(note)}}}, "PATCH")
        require(read(self.call(path)["properties"]["理由"]) == note, "context_readback")

    def health(self, day):
        found = list(self.query("health", equals("Date", "date", day)))
        require(len(found) <= 1, "duplicate_health")
        if not found:
            return None, None
        page = found[0]
        p = page["properties"]
        require(
            not page.get("archived")
            and not page.get("in_trash")
            and uid(page["parent"]["database_id"]) == uid(self.c["health_db"])
            and uid(page["parent"]["data_source_id"]) == uid(self.c["health"])
            and p["Date"]["type"] == "date"
            and p["Date"]["date"]["start"] == day
            and not p["Date"]["date"].get("end")
            and all(p[k]["type"] == "number" for k in KEYS),
            "health_identity",
        )
        data = {k: read(p[k]) for k in KEYS}
        return found[0]["id"], data if any(
            x is not None for x in data.values()
        ) else None

    def write_health(self, id, day, values):
        props = {k: {"number": values[k] if values else None} for k in KEYS}
        if id:
            self.call("pages/" + uid(id), {"properties": props}, "PATCH")
        else:
            require(values, "no_create_empty")
            self.call(
                "pages",
                {
                    "parent": {
                        "type": "data_source_id",
                        "data_source_id": self.c["health"],
                    },
                    "properties": {
                        **props,
                        "Date": {"date": {"start": day}},
                        "Name": {"title": rich(f"Daily Log | {day}")},
                    },
                },
            )
