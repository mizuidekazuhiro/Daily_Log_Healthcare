"""Windows meal job. The Notion detail page is authoritative once created."""

import json
import os
from datetime import date, timedelta
from urllib.parse import urlsplit

from domain import (
    KEYS,
    MAX,
    STATES,
    UNITS,
    Hold,
    date_for,
    num,
    prepare,
    require,
    resolve,
    timestamp,
    total,
    unit,
)
from history import Products
from intake import (
    Dropbox,
    ai,
    collect,
    drop_hash,
    dump,
    guard_source,
    live_requested,
    now,
    request,
)
from meal_batch import plan
from meal_context import MealContext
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


def classify_dishes(dishes, masters, hosts, lookup=None):
    rows = []
    for d in dishes:
        try:
            row = resolve(d, masters, hosts, lookup)
        except (Hold, KeyError, TypeError, ValueError):
            # A malformed master must not discard valid estimates or sibling dishes.
            row = resolve(d, [], [])
            row.update(状態="暫定", 理由="invalid_master")
        rows.append(row)
    return rows


class Pipeline:
    def __init__(self, j, c, n=None, clock=None, send=diary, infer=None):
        self.j, self.c, self.n, self.clock, self.send, self.api = (
            j,
            c,
            n,
            clock or now,
            send,
            infer,
        )
        self.ns = ("mock:" if infer else "") + c["mode"] + ":"
        self.stats = {}
        if infer:
            require(
                n is not None and not isinstance(n, Notion) and send is not diary,
                "mock_only",
            )
        self.masters = None
        self.context = None
        self.observed = []
        self.group_errors = {}
        self.fresh = set()
        self.distinct = set()

    def key(self, k):
        return self.ns + k

    def exact_master(self, h):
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
            try:
                require(unit(m["単位"]) in UNITS, "unit")
                num(m["基準量"], positive=True)
                self.observed = [
                    {"name": m["料理名"], "brand": m.get("ブランド") or ""}
                ]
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
            except (Hold, KeyError, TypeError):
                pass

    def classify(self, h, image, meta, shot=None):
        self.distinct = set()
        notes = {}
        exact = self.exact_master(h)
        if exact:
            return exact
        if self.api is not None:
            dishes = self.j.infer(h, image, self.c, self.api, self.clock)
        elif self.c["mode"] == "SHADOW":
            dishes = self.j.cached("trial:" + h)
            require(dishes is not None, self.j.get("blocked:" + h) or "awaiting_trial")
            notes = self.j.get("group_notes:trial:" + h, {})
            self.stats["cache_replays"] += 1
        else:
            key = "live:" + h
            dishes = self.j.cached(key)
            if dishes is None:
                require(live_requested(self.c), "disabled")
                require(self.c.get("meal_groups") is not True, "group_not_ready")
                try:
                    dishes = self.j.infer(
                        key, image, self.c, ai, self.clock, stats=self.stats
                    )
                except Exception as exc:  # noqa: BLE001 - retain the ID and never resubmit an ambiguous request
                    code = reason(exc)
                    row = self.j.db.execute(
                        "select paid from costs where id=?", (key,)
                    ).fetchone()
                    if row is not None and row[0] is not None:
                        raise Hold("invalid_response") from None
                    if code == "budget":
                        self.j.set(
                            "budget_denied:" + key, self.clock().strftime("%Y-%m")
                        )
                    self.j.set("live_blocked:" + h, "unsettled" if row else code)
                    raise Hold("unsettled" if row else code) from None
            else:
                if h not in self.fresh:
                    self.stats["cache_replays"] += 1
                notes = self.j.get("group_notes:" + key, {})
        if notes.get("repeat_only"):
            raise Hold("repeat_plate")
        require(dishes, "non_food")
        self.observed = dishes
        products = Products(self, h, shot)
        lines = classify_dishes(dishes, self.masters, self.c["official_hosts"])
        flags = notes.get("flags", [{} for _ in dishes])
        require(len(flags) == len(dishes), "structure")
        self.distinct = {i for i, f in enumerate(flags) if f.get("distinct")}
        for i, (d, line, f) in enumerate(zip(dishes, lines, flags)):
            if f.get("repeat"):
                line.update(状態="保留", 理由="possible_retake")
                continue
            lines[i] = products.line(d, line)
            if f.get("corrected"):
                lines[i]["分量"] += "（目視個数で補正）"
                self.stats["quantity_corrections"] = (
                    self.stats.get("quantity_corrections", 0) + 1
                )
            if d["uncertain"] and f.get("doubt"):
                lines[i]["分量"] += (
                    "（推定："
                    + {"name": "料理名", "quantity": "量", "share": "取り分"}.get(
                        f["doubt"], "その他"
                    )
                    + "）"
                )
        return lines

    def ingest(self, h, meta, raw, stage, why):
        j = self.j
        cfg = self.c
        photo_id = "shadow-v2-" + h if self.ns == "SHADOW:" else h
        frozen = j.get(self.key("snapshot:" + h))
        require(
            not frozen or all(line.get("写真ID") == photo_id for line in frozen),
            "foreign_snapshot",
        )
        if not frozen:
            self.observed = []
            gps = {} if self.context and self.context.location else None
            when = timestamp(meta["server_modified"])
            basis = "server_modified"
            try:
                if stage == "held":
                    raise Hold(why)
                try:
                    require(drop_hash(raw) == h, "revision")
                    image, when, basis = prepare(raw, meta, local_gps=gps)
                except (OSError, ValueError, TypeError, RuntimeError, SyntaxError):
                    raise Hold("decode") from None
                day = date_for(when)
                require(day >= cfg["cutover"], "pre_cutover")
                require(when <= self.clock() + timedelta(hours=1), "future")
                frozen = self.classify(h, image, meta, (when, basis, gps))
                names = sorted(x["料理名"] for x in frozen)
                candidates = j.get(self.key("recent:" + day), [])
                if any(
                    old != h and n == names and abs(when.timestamp() - ts) < 180
                    for old, n, ts in candidates
                ):
                    for i, item in enumerate(frozen):
                        if i not in self.distinct:
                            item.update(状態="保留", 理由="possible_retake")
                j.set(
                    self.key("recent:" + day),
                    candidates + [[h, names, when.timestamp()]],
                )
            except (Hold, KeyError, ValueError, TypeError) as exc:
                code = reason(exc)
                if code == "transport_unknown":
                    j.mark(self.key(h), "waiting", "unsettled")
                    return
                if code == j.get(
                    ("live_blocked:" if cfg["mode"] == "LIVE" else "blocked:") + h
                ) or code in (
                    "awaiting_trial",
                    "unsettled",
                    "disabled",
                    "ledger_invalid",
                    "group_not_ready",
                ):
                    j.mark(self.key(h), "waiting", code)
                    return
                frozen = [
                    {
                        "料理名": "同じ皿の再登場"
                        if code == "repeat_plate"
                        else "要確認",
                        "理由": code,
                        "状態": "除外"
                        if code in ("non_food", "repeat_plate")
                        else (
                            "失敗"
                            if code
                            in (
                                "decode",
                                "range",
                                "invalid_response",
                                "structure",
                                "invalid",
                            )
                            else "保留"
                        ),
                        "根拠": "未確定",
                    }
                ]
            for i, item in enumerate(frozen):
                item.update(
                    {
                        "写真ID": photo_id,
                        "明細ID": photo_id + "-" + str(i),
                        "明細数": len(frozen),
                        "食事日時": when.isoformat(),
                        "集計日": date_for(when),
                        "非公開参照": meta["id"],
                        "取込情報": basis
                        + " / "
                        + meta["rev"]
                        + " / "
                        + meta["server_modified"]
                        + item.pop("取込情報", ""),
                    }
                )
            j.set(self.key("snapshot:" + h), frozen)
            if self.context:
                try:
                    self.context.queue(h, frozen, self.observed, basis, when, gps)
                except Exception:  # noqa: BLE001 - optional hints must not affect ingestion
                    self.stats["context_skipped"] += 1
        existing = self.n.records(equals("写真ID", "rich_text", photo_id))
        ids = {v["明細ID"] for v in existing}
        require(
            len(ids) == len(existing) and ids <= {v["明細ID"] for v in frozen},
            "unexpected_lines",
        )
        require(all(j.get(self.key("posting:" + lid)) for lid in ids), "foreign_line")
        for line in frozen:
            lid = line["明細ID"]
            if lid in ids:
                continue
            key = self.key("posting:" + lid)
            require(not j.get(key), "creation_unknown")
            j.set(key, True)
            try:
                if self.c["mode"] == "LIVE":
                    self.stats["production_writes"] += 1
                self.n.insert(line)
                self.stats["inserted"] += 1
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
        rows = self.n.records(equals("写真ID", "rich_text", photo_id))
        require(
            len(rows) == len(frozen)
            and {x["明細ID"] for x in rows} == {v["明細ID"] for v in frozen},
            "incomplete",
        )
        j.set(
            self.key("complete:" + photo_id), {row["明細ID"]: row["id"] for row in rows}
        )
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
                self.stats["production_writes"] += 1
                self.send(self.c, day, state["sending"], state.get("daily"))
                state["daily"] = state.pop("sending")
                j.set(key, state)
            if current != values:
                state.update(pending=values)
                j.set(key, state)
                try:
                    self.stats["production_writes"] += 1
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
                self.stats["production_writes"] += 1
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
                if self.c["mode"] == "LIVE":
                    self.stats["production_writes"] += 1
                self.n.annotate(row, health_id, stamp, snapshot)
            state.update(report=report, at=stamp)
            j.set(key, state)
        j.set(self.key("dirty:" + day), False)

    def report(self, errors):
        reasons = self.j.db.execute(
            """select stage,reason,count(*) from photos where id like ?
            and (stage!='done' or reason is not null) group by stage,reason""",
            (self.ns + "%",),
        ).fetchall()
        return dict(
            self.stats,
            errors=errors,
            reasons=reasons,
            charges=self.j.charges(),
            today=self.j.daily_charges(self.clock()),
            simulated=self.api is not None,
        )

    def run(self, box=None):
        cfg = self.c
        if cfg.get("mode", "OFF") == "OFF":
            return []
        require(
            cfg["mode"] in ("SHADOW", "LIVE")
            and date.fromisoformat(cfg["cutover"]).isoformat() == cfg["cutover"]
        )
        self.stats = {
            "at": self.clock().isoformat(),
            "arrivals": 0,
            "duplicates": 0,
            "new": 0,
            "inserted": 0,
            "production_writes": 0,
            "cache_replays": 0,
            "new_inferences": 0,
        }
        require(
            self.ns == ("mock:" if self.api else "") + cfg["mode"] + ":",
            "target_changed",
        )
        guard_source(cfg)
        if not self.api:
            require(cfg.get("paid") is False or live_requested(cfg), "trial_cli_only")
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
        if cfg["mode"] == "SHADOW":
            identity.extend([cfg["test_folder_id"], cfg["master_db"], cfg["log_db"]])
        target = self.key("target")
        require(self.j.get(target, identity) == identity, "target_changed")
        if not self.n:
            self.n = Notion(cfg)
        self.n.verify()
        self.context = None
        self.stats.update(context_skipped=0, context_notes=0)
        opts = cfg.get("context")
        if isinstance(opts, dict) and opts.get("enabled") is True:
            try:
                self.context = MealContext(self)
            except Exception:  # noqa: BLE001
                self.stats["context_skipped"] += 1
        errors = [] if self.j.costs_available else ["ledger_invalid"]
        try:
            source = box or Dropbox(cfg)
            self.j.set(target, identity)
            collect(self.j, source, cfg, self.clock(), self.stats, self.ns)
        except Exception as exc:  # noqa: BLE001 - continue corrections when Dropbox fails
            errors.append(reason(exc))
            if cfg["mode"] == "SHADOW":
                return errors
        pending = self.j.db.execute(
            "select id,meta,stage,reason from photos where stage!='done' and id like ? order by rowid",
            (self.ns + "%",),
        ).fetchall()
        self.fresh.clear()
        self.group_errors.clear()
        try:
            plan(self, pending)
        except Exception as exc:  # noqa: BLE001 - do not submit individually after group failure
            errors.append(reason(exc))
        for id, meta, stage, why in pending:
            try:
                h = id.removeprefix(self.ns)
                if h in self.group_errors:
                    code = self.group_errors[h]
                    owner = self.j.get("group_owner:live:" + h)
                    if owner:
                        costrow = self.j.db.execute(
                            "select paid from costs where id=?", (owner,)
                        ).fetchone()
                        code = (
                            "unsettled"
                            if not costrow or costrow[0] is None
                            else "invalid_response"
                        )
                    if code not in ("invalid_response", "decode", "revision"):
                        self.j.mark(id, "waiting", code)
                        continue
                raw = self.j.db.execute(
                    "select raw from photos where id=?", (id,)
                ).fetchone()[0]
                self.ingest(id.removeprefix(self.ns), json.loads(meta), raw, stage, why)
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
        if self.context:
            try:
                self.context.refresh()
            except Exception:  # noqa: BLE001
                self.stats["context_skipped"] += 1
        return errors
