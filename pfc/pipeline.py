"""Windows meal job. The Notion detail page is authoritative once created."""

import json
import os
from datetime import date, timedelta
from urllib.parse import urlsplit

from domain import (
    KEYS,
    STATES,
    Hold,
    date_for,
    prepare,
    require,
    resolve,
    timestamp,
    total,
)
from intake import Dropbox, ai, collect, dump, now, request
from notion import Notion, equals


def reason(exc):
    return str(exc) if isinstance(exc, Hold) else "local_failure"


def diary(c, day, values, previous):
    base = c["diary_origin"]
    url = urlsplit(base)
    require(
        url.scheme == "https"
        and url.hostname == url.netloc
        and base == "https://" + url.hostname,
        "origin",
    )
    res = request(
        "POST",
        base + "/execute/api/daily_log/sync_meal_pfc",
        headers={"Authorization": "Bearer " + os.environ["PFC_SYNC_TOKEN"]},
        json={"target_date": day, "values": values, "previous": previous},
    ).json()
    require(res["ok"] is True and res["values"] == values, "diary_mismatch")


class Pipeline:
    def __init__(self, j, c, n=None, clock=now, send=diary, infer=ai):
        self.j, self.c, self.n, self.clock, self.send, self.api = (
            j,
            c,
            n,
            clock,
            send,
            infer,
        )
        self.ns = c["mode"] + ":"
        self.masters = None

    def key(self, k):
        return self.ns + k

    def classify(self, h, image, meta):
        # A confirmed complete one-serving photo may be registered explicitly.
        # Similarity alone never authorizes reuse.
        if self.masters is None:
            try:
                self.masters = self.n.masters()
            except (Hold, KeyError, TypeError, ValueError) as exc:
                raise RuntimeError("master_unavailable") from exc
        exact = [
            m
            for m in self.masters
            if m["使用中"] and m["根拠"] == "本人" and m.get("完全一致ID") == h
        ]
        if len(exact) == 1:
            m = exact[0]
            require(all(m[k] is not None for k in KEYS), "missing_master_values")
            from domain import MAX, UNITS, num

            require(m["単位"] in UNITS, "unit")
            num(m["基準量"], positive=True)
            return [
                {
                    "料理名": m["料理名"],
                    "倍率": 1,
                    "状態": "採用",
                    "根拠": "本人・完全一致",
                    "Master": m["id"],
                    "分量": str(m["基準量"]) + m["単位"],
                    **{"基準" + k: num(m[k], MAX[k]) for k in KEYS},
                }
            ]
        if not self.j.db.execute("select 1 from costs where id=?", (h,)).fetchone():
            arrival = timestamp(meta["server_modified"])
            require(
                arrival.astimezone(self.clock().tzinfo).strftime("%Y%m")
                == self.clock().strftime("%Y%m")
                or self.clock() - arrival <= timedelta(hours=26),
                "prior_month",
            )
            require(self.api is not ai or os.getenv("PFC_OPENAI_KEY"), "no_key")
        dishes = self.j.infer(h, image, self.c, self.api, self.clock)
        return [resolve(d, self.masters, self.c["official_hosts"]) for d in dishes]

    def ingest(self, h, meta, raw, stage, why):
        j = self.j
        cfg = self.c
        frozen = j.get(self.key("snapshot:" + h))
        if not frozen:
            when = timestamp(meta["server_modified"])
            basis = "server_modified"
            try:
                if stage == "held":
                    raise Hold(why)
                try:
                    image, when, basis = prepare(raw, meta)
                except (OSError, ValueError, TypeError, RuntimeError, SyntaxError):
                    raise Hold("decode") from None
                day = date_for(when)
                require(day >= cfg["cutover"], "pre_cutover")
                require(when <= self.clock() + timedelta(hours=1), "future")
                frozen = self.classify(h, image, meta)
                names = sorted(x["料理名"] for x in frozen)
                candidates = j.get(self.key("recent:" + day), [])
                if any(
                    old != h and n == names and abs(when.timestamp() - ts) < 180
                    for old, n, ts in candidates
                ):
                    for item in frozen:
                        item.update(状態="保留", 理由="possible_retake")
                j.set(
                    self.key("recent:" + day),
                    candidates + [[h, names, when.timestamp()]],
                )
            except (Hold, KeyError, ValueError, TypeError) as exc:
                code = reason(exc)
                frozen = [
                    {
                        "料理名": "要確認",
                        "理由": code,
                        "状態": "失敗" if code in ("decode", "range") else "保留",
                        "根拠": "未確定",
                    }
                ]
            for i, item in enumerate(frozen):
                item.update(
                    {
                        "写真ID": h,
                        "明細ID": h + "-" + str(i),
                        "明細数": len(frozen),
                        "食事日時": when.isoformat(),
                        "集計日": date_for(when),
                        "非公開参照": meta["id"],
                        "取込情報": basis
                        + " / "
                        + meta["rev"]
                        + " / "
                        + meta["server_modified"],
                    }
                )
            j.set(self.key("snapshot:" + h), frozen)
        existing = self.n.records(equals("写真ID", "rich_text", h))
        ids = {v["明細ID"] for v in existing}
        require(
            len(ids) == len(existing) and ids <= {v["明細ID"] for v in frozen},
            "unexpected_lines",
        )
        for line in frozen:
            lid = line["明細ID"]
            if lid in ids:
                continue
            key = self.key("posting:" + lid)
            require(not j.get(key), "creation_unknown")
            j.set(key, True)
            try:
                self.n.insert(line)
            except Hold as exc:
                if str(exc) in (
                    "http_400",
                    "http_401",
                    "http_403",
                    "http_404",
                    "http_429",
                ):
                    j.set(key, False)
                raise
        rows = self.n.records(equals("写真ID", "rich_text", h))
        require(
            len(rows) == len(frozen)
            and {x["明細ID"] for x in rows} == {v["明細ID"] for v in frozen},
            "incomplete",
        )
        j.set(self.key("complete:" + h), {row["明細ID"]: row["id"] for row in rows})
        for row in rows:
            self.track(row)
        j.mark(self.key(h), "done", frozen[0].get("理由"))

    def known(self, row):
        manifest = self.j.get(self.key("complete:" + row["写真ID"]))
        return bool(manifest and manifest.get(row["明細ID"]) == row["id"])

    def track(self, row):
        j = self.j
        key = self.key("date:" + row["明細ID"])
        day = row["集計日"]
        require(date.fromisoformat(day).isoformat() == day, "bad_day")
        for d in {day, j.get(key, day)}:
            if d >= self.c["cutover"]:
                j.set(self.key("dirty:" + d), True)
        j.set(key, day)

    def changes(self):
        key = self.key("watermark")
        end = self.clock()
        since = self.j.get(key, self.j.get(self.key("armed"), self.c["start_at"]))
        f = {
            "timestamp": "last_edited_time",
            "last_edited_time": {"on_or_after": since},
        }
        for row in self.n.records(f):
            if self.known(row):
                self.track(row)
        self.j.set(key, (end - timedelta(minutes=2)).isoformat())
        for offset in (0, 1):
            d = date_for(end - timedelta(days=offset))
            if d >= self.c["cutover"]:
                self.j.set(self.key("dirty:" + d), True)

    def sync(self, day):
        j = self.j
        require(day >= self.c["cutover"], "cutover")
        rows = self.n.records(equals("集計日", "date", day))
        rows = [row for row in rows if self.known(row)]
        seen = set()
        for r in rows:
            h = r["写真ID"]
            require(
                j.get(self.key("complete:" + h))
                and r["状態"] in STATES
                and r["明細ID"] not in seen,
                "incomplete",
            )
            seen.add(r["明細ID"])
            require(j.get(self.key("date:" + r["明細ID"])) == day, "untracked")
        expected = {
            k.split("date:", 1)[1] for k in j.keys(self.key("date:")) if j.get(k) == day
        }
        require(seen == expected, "read_gap")
        active = [r for r in rows if r["状態"] in ("採用", "暫定")]
        values = total(active)
        for r in active:
            for k in KEYS:
                value = (
                    r["修正" + k]
                    if r.get("修正" + k) is not None
                    else r["基準" + k] * r["倍率"]
                )
                require(abs(r[k] - value) < 0.0001, "formula_mismatch")
        key = self.key("sync:" + day)
        state = j.get(key, {})
        health_id = None
        if self.c["mode"] == "LIVE" and (
            values
            or state.get("health")
            or state.get("daily")
            or "pending" in state
            or "sending" in state
        ):
            health_id, current = self.n.health(day)
            require(
                not state.get("page") or state["page"] == health_id, "health_replaced"
            )
            if "pending" in state:
                if current == state["pending"]:
                    state.update(health=current, page=health_id)
                    del state["pending"]
                    j.set(key, state)
                else:
                    raise Hold("health_write_unknown")
            require(current == state.get("health"), "health_conflict")
            if "sending" in state:
                self.send(self.c, day, state["sending"], state.get("daily"))
                state["daily"] = state.pop("sending")
                j.set(key, state)
            if current != values:
                state.update(pending=values)
                j.set(key, state)
                try:
                    self.n.write_health(health_id, day, values)
                except Hold as exc:
                    if str(exc) == "http_429":
                        del state["pending"]
                        j.set(key, state)
                    raise
                page, back = self.n.health(day)
                require(
                    page and (not health_id or health_id == page) and back == values,
                    "readback",
                )
                health_id = page
                state.update(health=values, page=page)
                del state["pending"]
                j.set(key, state)
            if state.get("daily") != values:
                state.update(sending=values)
                j.set(key, state)
                self.send(self.c, day, values, state.get("daily"))
                state["daily"] = state.pop("sending")
                j.set(key, state)
        before = state.get("report", {})
        report = {
            "values": values,
            "estimated": total([x for x in active if x["状態"] == "暫定"]),
            "held": sum(x["状態"] in ("処理中", "保留", "失敗") for x in rows),
            "ids": sorted(seen),
        }
        if report != before or any(not row.get("日次集計") for row in rows):
            stamp = self.clock().isoformat()
            snapshot = dump(
                {
                    "day": day,
                    "last_sync": stamp,
                    "count": len(rows),
                    "held": report["held"],
                    "values": values,
                    "estimated": report["estimated"],
                }
            )
            for row in rows:
                self.n.annotate(row, health_id, stamp, snapshot)
            state.update(report=report, at=stamp)
            j.set(key, state)
        j.set(self.key("dirty:" + day), False)

    def run(self, box=None):
        cfg = self.c
        if cfg.get("mode", "OFF") == "OFF":
            return []
        require(
            cfg["mode"] in ("SHADOW", "LIVE")
            and date.fromisoformat(cfg["cutover"]).isoformat() == cfg["cutover"]
        )
        if not self.n:
            self.n = Notion(cfg)
        self.n.verify()
        identity = [
            cfg[k]
            for k in (
                "parent",
                "master",
                "log",
                "health",
                "cutover",
                "folder",
                "start_at",
            )
        ]
        target = self.key("target")
        require(self.j.get(target, identity) == identity, "target_changed")
        self.j.set(target, identity)
        errors = []
        try:
            collect(self.j, box or Dropbox(), cfg, self.clock())
        except Exception as exc:  # noqa: BLE001 - continue corrections when Dropbox fails
            errors.append(reason(exc))
        pending = self.j.db.execute(
            "select id,meta,stage,reason from photos where stage!='done' and id like ? order by rowid",
            (self.ns + "%",),
        ).fetchall()
        for id, meta, stage, why in pending:
            try:
                raw = self.j.db.execute(
                    "select raw from photos where id=?", (id,)
                ).fetchone()[0]
                self.ingest(id.split(":")[1], json.loads(meta), raw, stage, why)
            except Exception as exc:  # noqa: BLE001 - isolate photos and suppress private payloads
                errors.append(reason(exc))
                if stage != "held":
                    self.j.mark(id, "retry", reason(exc))
                if reason(exc) == "http_429":
                    break
        try:
            self.changes()
        except Exception as exc:  # noqa: BLE001 - no clears on incomplete change feed
            return errors + [reason(exc)]
        for key in self.j.keys(self.key("dirty:")):
            if not self.j.get(key):
                continue
            try:
                self.sync(key[-10:])
            except Exception as exc:  # noqa: BLE001 - block only the affected day
                errors.append(reason(exc))
        return errors
