"""Optional post-classification notes. Only existing, owned meal lines qualify."""

import re
from datetime import timedelta
from pathlib import Path

from context_source import ContextReader
from domain import JST, KEYS, require, timestamp
from notion import Notion, equals
from official import approved_page
from products import catalog, proposal
from store_match import coarse_gps, rank
from web_search import brand_of, local_merchant


def chain_hint(d, when, basis, data):
    """A candidate only: the original observation and all nutrition stay untouched."""
    if data.get("_unavailable") or data.get("shared"):
        return
    match = local_merchant({}, d, (when, basis, None), data)
    brand = brand_of(match, {}) if match else None
    if not brand:
        return
    if not d.get("brand"):
        menu = {
            "回転寿司": r"寿司|すし|鮨|握り|にぎり|軍艦|巻き",
            "牛丼・定食": r"牛丼|牛めし|牛皿|定食",
            "ハンバーガー・ピザ": r"バーガー|ピザ",
            "麺・中華": r"ラーメン|らーめん|つけ麺|うどん|そば|餃子",
            "カフェ・パン": r"パン|サンド|コーヒー|ラテ",
            "焼肉・居酒屋": r"焼肉|カルビ|焼き鳥|串焼き",
            "ファミレス": r"ハンバーグ|ドリア|グラタン|ステーキ|オムライス|パスタ",
            "コンビニ": r"おにぎり|おむすび|弁当|サンドイッチ|総菜パン",
        }
        for line in (
            Path(__file__)
            .with_name("chains.tsv")
            .read_text(encoding="utf8")
            .splitlines()
        ):
            if not line or line.startswith("#"):
                continue
            category, _, names = line.split("\t")
            if (
                names.split("/")[0] == brand
                and category in menu
                and re.search(menu[category], d["name"])
            ):
                break
        else:
            return
    return {
        "merchant": brand,
        "candidate": brand,
        "reasons": ["決済", "測位", "写真"],
        "at_store_hint": True,
        "note": "購入店候補 " + brand + "（写真・決済・測位が整合）",
    }


def unchanged(row, line):
    fields = (
        "料理名",
        "明細ID",
        "写真ID",
        "食事日時",
        "集計日",
        "倍率",
        "状態",
        "根拠",
        "規格",
        "Master",
        *("基準" + k for k in KEYS),
    )
    return (
        not row.get("修正保護")
        and not any(row.get("修正" + k) is not None for k in KEYS)
        and all(
            (
                timestamp(row[k]) == timestamp(line[k])
                if k == "食事日時"
                else (row.get(k) or "") == (line.get(k) or "")
                if k in ("規格", "Master")
                else row.get(k) == line.get(k)
            )
            for k in fields
        )
    )


class MealContext:
    def __init__(self, p):
        self.p = p
        self.options = p.c["context"]
        self.location = self.options.get("location") is True
        self.reader = None
        self.facts = {}
        if p.c["mode"] == "LIVE" and isinstance(p.n, Notion) and p.api is None:
            self.reader = ContextReader(p.c, p.n.headers)

    def load(self, when, h):
        if self.reader:
            return self.reader.load(when, self.location)
        # No calls to any live context source in SHADOW, even with a copied config.
        if self.p.c["mode"] != "SHADOW":
            return {}
        if self.p.api is None:
            mock = self.options.get("test_by_image", {}).get(h)
            if not mock:
                return {"_unavailable": ["test_input"]}
        else:
            mock = self.options.get("test_evidence", {})
        return (
            mock
            if self.location
            else {
                "expenses": mock.get("expenses", []),
                "shared": mock.get("shared", False),
                "_unavailable": mock.get("_unavailable"),
            }
        )

    def queue(self, h, lines, dishes, basis, when, gps):
        if not dishes or when < self.p.clock() - timedelta(hours=48):
            return
        ids = [
            i
            for i, r in enumerate(lines)
            if r["状態"] in ("暫定", "採用") and not r.get("理由")
        ]
        if not ids:
            return
        # Keep only the independent observation, never GPS or transaction data.
        key = self.p.key("match:" + when.astimezone(JST).date().isoformat())
        bucket = self.p.j.get(key, {})
        bucket[h] = {
            "dishes": dishes
            if self.p.c["mode"] == "SHADOW"
            else [{"name": d["name"], "brand": d.get("brand", "")} for d in dishes],
            "basis": basis,
            "ids": ids,
            "previous": {},
        }
        self.p.j.set(key, bucket)
        self.facts[h] = gps

    def refresh(self):
        p = self.p
        now = p.clock().astimezone(JST)
        prefix = p.key("match:")
        oldest = (now - timedelta(days=2)).date().isoformat()
        with p.j.db:
            p.j.db.execute(
                "delete from state where k like ? and k < ?",
                (prefix + "%", prefix + oldest),
            )
        for offset in range(3):
            key = p.key("match:" + (now - timedelta(days=offset)).date().isoformat())
            bucket = p.j.get(key, {})
            if not bucket:
                continue
            for h, task in list(bucket.items()):
                try:
                    if self.update(h, task, now):
                        del bucket[h]
                except Exception:  # noqa: BLE001 - never block photo processing
                    p.stats["context_skipped"] += 1
            if bucket:
                p.j.set(key, bucket)
            else:
                with p.j.db:
                    p.j.db.execute("delete from state where k=?", (key,))

    def update(self, h, task, now):
        p = self.p
        lines = p.j.get(p.key("snapshot:" + h))
        if not lines:
            return True
        when = timestamp(lines[0]["食事日時"])
        if now - when > timedelta(hours=48):
            return True
        pid = lines[0]["写真ID"]
        if not p.j.get(p.key("complete:" + pid)):
            return False

        rows = p.n.records(equals("写真ID", "rich_text", pid))
        require(
            len(rows) == len(lines) and all(p.known(r) for r in rows), "context_rows"
        )
        by_id = {r["明細ID"]: r for r in rows}
        data = None
        if p.masters is None:
            p.masters = p.n.masters()
        masters = list(p.masters)
        if self.options.get("official_pages_enabled") is True:
            for page in self.options.get("public_pages", []):
                product = approved_page(p.j, p.c, page)
                if product:
                    masters.append(product)
        shops = catalog(self.options.get("shops", []), masters, p.c["official_hosts"])
        for i in list(task["ids"]):
            line = lines[i]
            lid = line["明細ID"]
            row = by_id[lid]
            previous = task["previous"].get(lid, "")
            if not unchanged(row, line) or (row.get("理由") or "") != previous:
                if p.c["mode"] == "SHADOW":
                    p.j.set(
                        p.key("comparison:" + lid),
                        {"accepted": False, "reason": "manual_or_changed"},
                    )
                task["ids"].remove(i)
                continue
            if data is None:
                data = self.load(when, h)
                if self.location and self.facts.get(h) and not data.get("_unavailable"):
                    task["shot"] = coarse_gps(when, shops, data, self.facts[h])
            if data.get("_unavailable"):
                p.stats["context_skipped"] += 1
                if previous or not data.get("expenses"):
                    continue
            hint = rank(
                task["dishes"][i],
                shops,
                when,
                task["basis"],
                {"expenses": data["expenses"]} if data.get("_unavailable") else data,
                task.get("shot")
                if self.location and not data.get("_unavailable")
                else None,
            )
            if not hint and self.location:
                hint = chain_hint(task["dishes"][i], when, task["basis"], data)
            if p.c["mode"] == "SHADOW":
                result = proposal(
                    task["dishes"][i],
                    line,
                    hint,
                    shops,
                    masters,
                    p.c["official_hosts"],
                    shared=bool(data.get("shared")),
                )
                p.j.set(p.key("comparison:" + lid), result)
            note = hint["note"] if hint else ""
            if note != previous:
                if p.c["mode"] == "LIVE":
                    p.stats["production_writes"] += 1
                p.n.context_note(row, previous, note)
                task["previous"][lid] = note
                p.stats["context_notes"] += 1
        return not task["ids"]
