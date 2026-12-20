"""One private SQLite journal shared by the trial and both modes on one PC."""

import base64
import hashlib
import json
import math
import os
import re
import secrets
import sqlite3
from datetime import date, datetime, timedelta
from pathlib import Path
from urllib.parse import urlencode

import requests
from domain import JST, PROMPT, SCHEMA, Hold, num, require, timestamp, validate


def dump(v):
    return json.dumps(v, ensure_ascii=False, allow_nan=False, separators=(",", ":"))


def now():
    return datetime.now(JST)


def digest(data):
    return hashlib.sha256(data).hexdigest()


def drop_hash(data):
    block = 4 * 1024**2
    return digest(
        b"".join(
            hashlib.sha256(data[i : i + block]).digest()
            for i in range(0, len(data), block)
        )
    )


def request(method, url, *, timeout=(5, 45), **opts):
    try:
        with requests.Session() as session:
            session.trust_env = False
            r = session.request(
                method, url, timeout=timeout, allow_redirects=False, **opts
            )
    except requests.RequestException:
        raise Hold("transport_unknown") from None
    if not 200 <= r.status_code < 300:
        if method == "POST" and url == "https://api.openai.com/v1/responses":
            try:
                body = r.json()
            except ValueError:
                body = None
            error = Hold("http_" + str(r.status_code))
            error.observation = dict(
                body if isinstance(body, dict) else {}, _http=r.status_code
            )
            raise error
        raise Hold("http_" + str(r.status_code))
    return r


TEST_FOLDER = "/pfc_shadow_test"


def guard_source(cfg):
    if cfg["mode"] == "SHADOW":
        require(
            cfg.get("environment") == "test"
            and cfg.get("folder") == TEST_FOLDER
            and re.fullmatch(r"id:[a-zA-Z0-9_-]+", cfg.get("test_folder_id", "")),
            "test_folder",
        )
    else:
        require(
            cfg["mode"] == "LIVE"
            and cfg["environment"] == "production"
            and not cfg.get("test_folder_id")
            and cfg["folder"] == "/{year}_meal",
            "folder",
        )


def pin_path():
    # Windows Known Folder, independent of --config, cwd and LOCALAPPDATA overrides.
    import ctypes

    path = ctypes.create_unicode_buffer(260)
    require(
        os.name == "nt"
        and ctypes.windll.shell32.SHGetFolderPathW(None, 35, None, 0, path) == 0,
        "billing_pc",
    )
    return Path(path.value) / "DailyLogHealthcare" / "state" / "pfc-billing.json"


def trial_guard(cfg):
    require(
        cfg.get("trial") is True
        and cfg.get("paid") is True
        and cfg.get("mode") == "SHADOW"
        and cfg.get("environment") == "test",
        "trial_guard",
    )


def live_requested(cfg):
    return (
        cfg.get("mode") == "LIVE"
        and cfg.get("environment") == "production"
        and cfg.get("paid") is True
        and cfg.get("trial") is False
        and cfg.get("live_ai") is True
    )


def live_source():
    values = [os.getenv("PFC_DROPBOX_ID"), os.getenv("PFC_DROPBOX_REFRESH")]
    return digest(dump(values).encode()) if all(values) else None


def live_scope(cfg):
    require(live_requested(cfg), "live_disabled")
    guard_source(cfg)
    keys = (
        "parent",
        "master_db",
        "master",
        "log_db",
        "log",
        "health_db",
        "health",
        "folder",
        "start_at",
        "cutover",
        "diary_origin",
    )
    if cfg.get("web_search") is True:
        keys += ("web_search", "official_hosts")
    require(all(cfg.get(k) for k in keys), "live_target")
    require(live_source(), "live_source")
    bound = [cfg[k] for k in keys] + [cfg["pricing"]["model"], live_source()]
    if cfg.get("meal_groups") is True:
        bound.append("meal-groups-v1")
    if cfg.get("web_search") is True:
        bound.append(cfg.get("web_brands", {}))
    return digest(dump(bound).encode())


class Journal:
    def __init__(self, path, *, initialize=False, free_only=False):
        self.costs_available = True
        self._fresh_reservation = None
        existing = Path(path).exists()
        require(existing != initialize, "ledger_state")
        self.path = Path(path).resolve()
        self.db = sqlite3.connect(
            path if initialize else self.path.as_uri() + "?mode=rw",
            timeout=2,
            uri=not initialize,
        )
        if existing:
            try:
                require(
                    self.db.execute("pragma application_id").fetchone() == (734211,),
                    "ledger_id",
                )
                try:
                    self.db.execute(
                        "select id,month,trial,reserved,paid,inputs,outputs,rates,result from costs limit 0"
                    )
                except sqlite3.OperationalError:
                    if not free_only:
                        raise
                    self.costs_available = False
                self.db.execute("select id,meta,raw,stage,reason from photos limit 0")
                self.db.execute("select k,v from state limit 0")
            except Exception:
                self.db.close()
                raise
            return
        self.db.execute("pragma synchronous=FULL")
        self.db.executescript("""
        PRAGMA application_id=734211;
        CREATE TABLE IF NOT EXISTS state(k TEXT PRIMARY KEY,v TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS photos(id TEXT PRIMARY KEY, meta TEXT NOT NULL, raw BLOB, stage TEXT NOT NULL, reason TEXT);
        CREATE TABLE IF NOT EXISTS costs(id TEXT PRIMARY KEY, month TEXT NOT NULL, trial INT, reserved INTEGER,
         paid INTEGER, inputs INT, outputs INT, rates TEXT, result TEXT);
        """)

    def get(self, k, default=None):
        row = self.db.execute("select v from state where k=?", (k,)).fetchone()
        return json.loads(row[0]) if row else default

    def set(self, k, v):
        with self.db:
            self.db.execute("insert or replace into state values (?,?)", (k, dump(v)))

    def keys(self, prefix):
        return [
            r[0]
            for r in self.db.execute(
                "select k from state where k like ?", (prefix + "%",)
            )
        ]

    def mark(self, id, stage, reason=None):
        with self.db:
            self.db.execute(
                "update photos set stage=?,reason=?, raw=case when ?='done' then null else raw end where id=?",
                (stage, reason, stage, id),
            )

    def bind(self):
        # One-time enrolment of this existing ledger; never create/replace it here.
        pin = pin_path()
        require(not pin.exists() and not self.get("billing_id"), "already_bound")
        ident = secrets.token_hex(32)
        with pin.open("x", encoding="utf8") as f:
            f.write(dump([str(self.path), ident]))
        self.set("billing_id", ident)

    def check_pin(self):
        try:
            ident = self.get("billing_id")
            require(
                ident
                and json.loads(pin_path().read_text(encoding="utf8"))
                == [str(self.path), ident],
                "billing_ledger",
            )
        except (OSError, ValueError):
            raise Hold("billing_ledger") from None

    def advance_pin(self):
        # Rotate before committing the reservation. A crash between stores blocks
        # subsequent paid work, as does restoring only the older SQLite file.
        self.check_pin()
        ident = secrets.token_hex(32)
        self.db.execute("update state set v=? where k='billing_id'", (dump(ident),))
        with pin_path().open("r+", encoding="utf8") as f:
            f.write(dump([str(self.path), ident]))
            f.truncate()
            f.flush()
            os.fsync(f.fileno())

    def daily_charges(self, t):
        if not self.costs_available:
            return None
        day = t.astimezone(JST).date().isoformat()
        rows = self.db.execute(
            """select count(*),coalesce(sum(paid),0),
            coalesce(sum(case when paid is null then reserved else 0 end),0)
            from costs join state on state.k='attempt:'||costs.id
            where state.v like ? and (costs.id like 'trial:%' or costs.id like 'live:%' or costs.id like 'compare:%')""",
            ('"' + day + "T%",),
        ).fetchone()
        return {
            "jst_day": day,
            "attempts": rows[0],
            "usage_estimate_microyen": rows[1],
            "pending_microyen": rows[2],
        }

    def charges(self):
        if not self.costs_available:
            return None
        count, paid, pending, n = (
            self.db.execute("""select count(*),coalesce(sum(paid),0),
            coalesce(sum(case when paid is null then reserved else 0 end),0),
            count(*)-count(paid) from costs where id not like 'mock:%'""").fetchone()
        )
        return {
            "attempts": count,
            "usage_estimate_microyen": paid,
            "pending_microyen": pending,
            "unsettled": n,
        }

    def owner(self, id):
        owner = self.get("group_owner:" + id)
        if owner is not None:
            members = self.get("group_members:" + owner, [])
            require(
                members
                and members[0] == owner
                and id in members
                and self.db.execute(
                    "select 1 from costs where id=?", (owner,)
                ).fetchone(),
                "ledger_invalid",
            )
            return owner
        if id.startswith(("live:", "trial:", "compare:")) and ":web:" not in id:
            require(
                self.get("group_result:" + id) is None
                and self.get("group_notes:" + id) is None
                and not self.db.execute(
                    "select 1 from state where k like 'group_members:%' and instr(v,?)>0",
                    (id,),
                ).fetchone(),
                "ledger_invalid",
            )
        return id

    def cached(self, id):
        require(self.costs_available, "ledger_invalid")
        owner = self.owner(id)
        row = self.db.execute(
            "select paid,result from costs where id=?", (owner,)
        ).fetchone()
        if not row:
            require(owner == id, "ledger_invalid")
            return None
        require(row[0] is not None, "unsettled")
        require(row[1] is not None, "invalid_response")
        result = json.loads(row[1])
        if owner != id:
            require(id in self.get("group_members:" + owner, []), "ledger_invalid")
            result = self.get("group_result:" + id)
            require(result is not None, "invalid_response")
        dishes = validate({"dishes": result})
        if self.get("group_owner:" + id):
            notes = self.get("group_notes:" + id)
            require(
                isinstance(notes, dict)
                and type(notes.get("repeat_only")) is bool
                and (not dishes or not notes["repeat_only"])
                and isinstance(notes.get("flags"), list)
                and len(notes["flags"]) == len(dishes)
                and all(
                    isinstance(f, dict)
                    and all(
                        type(f.get(k)) is bool
                        for k in ("repeat", "corrected", "distinct")
                    )
                    for f in notes["flags"]
                ),
                "ledger_invalid",
            )
        return dishes

    def allow_live(self, cfg, t):
        self.check_pin()
        require(not self.get("halt") and not self.charges()["unsettled"], "ledger_halt")
        self.set(
            "live_approval",
            {
                "scope": live_scope(cfg),
                "after": t.isoformat(),
                "limit": num(cfg["monthly_yen"], 500),
            },
        )

    def check_live(self, id, cfg, t):
        require(re.fullmatch("live:[0-9a-f]{64}", id), "live_id")
        self.check_pin()
        approval = self.get("live_approval")
        require(
            approval
            and approval["scope"] == live_scope(cfg)
            and num(cfg["monthly_yen"], 500) <= approval["limit"],
            "live_permission",
        )
        require(
            self.get("budget_denied:" + id, t.strftime("%Y-%m")) == t.strftime("%Y-%m"),
            "prior_budget",
        )
        row = self.db.execute(
            "select meta,stage from photos where id=?", ("LIVE:" + id[5:],)
        ).fetchone()
        require(row and row[1] in ("new", "waiting", "retry"), "live_photo")
        meta = json.loads(row[0])
        arrival = timestamp(meta["server_modified"])
        require(
            meta["content_hash"] == id[5:]
            and meta.get("origin") == live_source()
            and arrival > timestamp(approval["after"])
            and timedelta(0) <= t - arrival <= timedelta(hours=26),
            "outside_approval",
        )
        require(os.getenv("PFC_LIVE_OPENAI_KEY"), "live_key")

    def reserve_catalog(self, action, cfg, t):
        """Only unauthenticated static GETs. Zero is not a valid AI reservation."""
        month = t.astimezone(JST).strftime("%Y-%m")
        with self.db:
            self.db.execute("begin immediate")
            require(self.costs_available and not self.get("halt"), "ledger_halt")
            require(not self.get(action), "already_searched")
            require(
                not self.db.execute("""select 1 from costs where paid is null
                or typeof(paid)!='integer' or paid<0 or typeof(reserved)!='integer'
                or reserved<=0 or paid>reserved limit 1""").fetchone(),
                "unsettled",
            )
            require(
                not self.db.execute("""select 1 from state where k like 'attempt:%'
                and not exists (select 1 from costs where id=substr(k,9)) limit 1""").fetchone(),
                "ledger_invalid",
            )
            monthly, trial = self.db.execute(
                """select
                coalesce(sum(case when month=? then paid else 0 end),0),
                coalesce(sum(case when id not like 'live:%' and id not like 'compare:%' then paid else 0 end),0)
                from costs where id not like 'mock:%'""",
                (month,),
            ).fetchone()
            require(monthly < num(cfg["monthly_yen"], 500) * 1e6, "budget")
            if cfg["mode"] != "LIVE":
                require(
                    cfg.get("trial") is True
                    and trial < num(cfg["trial_yen"], 30) * 1e6,
                    "budget",
                )
            event = {
                "at": t.isoformat(),
                "max_microyen": 0,
                "reserved_microyen": 0,
                "status": "reserved",
            }
            self.db.execute("insert into state values (?,?)", (action, dump(event)))
            return event

    def reserve(self, id, cfg, t, *, web=False, members=()):
        # All amounts are integer micro-yen. No automatic re-dispatch after an ambiguous result.
        r = cfg["pricing"]
        live = id.startswith("live:")
        if members:
            require(
                (live or id.startswith("trial:"))
                and not web
                and cfg.get("meal_groups") is True
                and 1 <= len(members) <= 9
                and members[0] == id
                and len(set(members)) == len(members),
                "meal_scope",
            )
            for member in members:
                require(
                    re.fullmatch(
                        ("live:" if live else "trial:") + "[0-9a-f]{64}", member
                    ),
                    "meal_scope",
                )
                if live and member != id:
                    self.check_live(member, cfg, t)
        require(web == (":web:" in id), "cost_scope")
        if web:
            require(re.fullmatch(r"(?:trial|live):web:[a-f0-9]{64}", id), "web_id")
            require(cfg.get("web_search") is True, "web_off")
        if live:
            self.check_live(id.replace(":web:", ":"), cfg, t)
        else:
            require(cfg.get("paid") is True and cfg.get("trial") is True, "disabled")
            if not id.startswith("mock:"):
                trial_guard(cfg)
                self.check_pin()
        t = t.astimezone(JST)
        require(
            r["model"] == "gpt-5.6-luna"
            and 0 < r["valid_days"] <= 31
            and 0 <= (t.date() - date.fromisoformat(r["as_of"])).days < r["valid_days"],
            "rates",
        )
        require(
            num(r["usd_per_million_input"]) >= 0.2
            and num(r["usd_per_million_output"]) >= 1.2
            and num(r["yen_per_usd"], 1000, True) >= 160
            and num(r["margin"], 10) >= 1.25,
            "rates",
        )
        limit = num(cfg["monthly_yen"], 500) * 1e6
        trial_limit = num(cfg["trial_yen"], 30) * 1e6
        month = t.strftime("%Y-%m")
        require((t + timedelta(minutes=3)).month == t.month, "month_boundary")
        reserve = (
            web_cost(r, WEB_INPUT_LIMIT, WEB_OUTPUT_LIMIT)
            if web
            else cost(r, 8192 * (len(members) or 1), 2048 * (len(members) or 1))
        )
        with self.db:
            self.db.execute("begin immediate")
            require(not self.get("halt"), "ledger_halt")
            require(
                not self.db.execute("""select 1 from state where k like 'attempt:%'
                and not exists (select 1 from costs where id=substr(k,9)) limit 1""").fetchone(),
                "ledger_invalid",
            )
            if web:
                require(
                    not self.db.execute(
                        "select 1 from costs where id=?", (id,)
                    ).fetchone(),
                    "web_attempted",
                )
            else:
                cached = self.cached(id)
                if cached is not None:
                    return cached
            if not web and (live or id.startswith("trial:")):
                for member in members or [id]:
                    comparison = "compare:" + member.split(":")[-1]
                    self.owner(comparison)
                    require(
                        not self.get("group_owner:" + comparison)
                        and not self.db.execute(
                            "select 1 from costs where id=?", (comparison,)
                        ).fetchone(),
                        "other_mode",
                    )
            if members:
                for member in members:
                    h = member.split(":")[-1]
                    opposite = ("trial:" if live else "live:") + h
                    self.owner(member)
                    self.owner(opposite)
                    require(
                        not self.get("group_owner:" + member)
                        and not self.get("group_owner:" + opposite)
                        and not self.db.execute(
                            "select 1 from costs where id in (?,?,?)",
                            (member, opposite, h),
                        ).fetchone(),
                        "group_conflict",
                    )
                    self.db.execute(
                        "insert into state values (?,?)",
                        ("group_owner:" + member, dump(id)),
                    )
                self.db.execute(
                    "insert into state values (?,?)",
                    ("group_members:" + id, dump(members)),
                )
            if live or id.startswith("trial:"):
                h = id.split(":")[-1]
                other = ("trial:" if live else "live:") + h
                self.owner(other)
                require(not self.get("group_owner:" + other), "other_mode")
                require(
                    not self.db.execute(
                        "select 1 from costs where id=?", (other,)
                    ).fetchone(),
                    "other_mode",
                )
                require(
                    not self.db.execute(
                        "select 1 from costs where id=?", (id.split(":")[-1],)
                    ).fetchone(),
                    "legacy_cost",
                )
            require(
                not self.db.execute(
                    "select 1 from costs where paid is null"
                ).fetchone(),
                "unsettled",
            )
            require(
                not self.db.execute("""select 1 from costs where typeof(paid)!='integer'
                or paid<0 or typeof(reserved)!='integer' or reserved<paid or reserved<=0""").fetchone(),
                "ledger_invalid",
            )
            scope = (
                "id like 'mock:%'" if id.startswith("mock:") else "id not like 'mock:%'"
            )
            caps = [("month=?", (month,), limit)]
            if not live:
                caps.append(
                    (
                        "id not like 'live:%' and id not like 'compare:%'",
                        (),
                        trial_limit,
                    )
                )
            for where, args, cap in caps:
                used = self.db.execute(
                    "select coalesce(sum(coalesce(paid,reserved)),0) from costs where "
                    + scope
                    + " and "
                    + where,
                    args,
                ).fetchone()[0]
                require(used + reserve <= cap, "budget")
            self.db.execute(
                "insert into costs(id,month,trial,reserved,rates) values (?,?,?,?,?)",
                (id, month, cfg["trial"], reserve, dump(r)),
            )
            self.db.execute(
                "insert into state values (?,?)", ("attempt:" + id, dump(t.isoformat()))
            )
            if not id.startswith("mock:"):
                self.advance_pin()
        self._fresh_reservation = id
        return None

    def observe_usage(self, id, response):
        """Commit a minimal receipt before parsing text or validating limits."""
        obj = response if isinstance(response, dict) else {}
        usage = obj.get("usage")
        if not isinstance(usage, dict):
            usage = {}
        output = obj.get("output")

        def count(x):
            return x if type(x) is int and -(2**63) < x < 2**63 else None

        inputs = count(usage.get("input_tokens"))
        outputs = count(usage.get("output_tokens"))
        calls = (
            sum(
                isinstance(v, dict) and v.get("type") == "web_search_call"
                for v in output
            )
            if isinstance(output, list)
            else None
        )
        status = obj.get("status")
        receipt = {
            "at": now().isoformat(),
            "status": status
            if status in ("completed", "incomplete", "failed", "cancelled")
            else "unknown",
            "inputs": inputs,
            "outputs": outputs,
            "total": count(usage.get("total_tokens")),
            "search_calls": calls,
        }
        if count(obj.get("_http")):
            receipt["http"] = obj["_http"]
        for k in ("id", "model"):
            value = obj.get(k)
            if isinstance(value, str):
                receipt[k + "_hash"] = digest(value.encode())
        for src, col, field in (
            ("input_tokens_details", "cached_tokens", "cached"),
            ("output_tokens_details", "reasoning_tokens", "reasoning"),
        ):
            info = usage.get(src)
            if isinstance(info, dict):
                receipt[field] = count(info.get(col))
        with self.db:
            require(
                self.db.execute(
                    "update costs set inputs=?,outputs=? where id=? and paid is null",
                    (inputs, outputs, id),
                ).rowcount
                == 1,
                "receipt_reservation",
            )
            self.db.execute(
                "insert into state values (?,?)", ("receipt:" + id, dump(receipt))
            )
        web = ":web:" in id
        size = len(self.get("group_members:" + id, [])) or 1
        errors = []
        if inputs is None or not 0 < inputs <= (
            WEB_INPUT_LIMIT if web else 8192 * size
        ):
            errors.append("inputs")
        if outputs is None or not 0 <= outputs <= WEB_OUTPUT_LIMIT * size:
            errors.append("outputs")
        if calls is None or calls > int(web):
            errors.append("tool_count")
        if "http" in receipt:
            errors.append("http")
        if (
            not errors
            and "total_tokens" in usage
            and receipt["total"] != inputs + outputs
        ):
            errors.append("total")
        for field, limit in (("cached", inputs), ("reasoning", outputs)):
            if (
                field in receipt
                and receipt[field] is not None
                and limit is not None
                and not 0 <= receipt[field] <= limit
            ):
                errors.append(field)
        if errors:
            self.set("usage_error:" + id, errors)
            self.set("halt", True)
            raise Hold("unexpected_usage")
        return inputs, outputs

    def dispatch(self, id, send):
        # A transport must never be retried after losing the response.
        require(self._fresh_reservation == id, "dispatch_denied")
        self._fresh_reservation = None
        with self.db:
            self.db.execute("begin immediate")
            require(
                self.db.execute(
                    "select 1 from costs where id=? and paid is null and reserved>0",
                    (id,),
                ).fetchone()
                and self.get("attempt:" + id)
                and not self.get("dispatch:" + id)
                and not self.get("halt")
                and not self.get("receipt:" + id),
                "dispatch_denied",
            )
            self.db.execute(
                "insert into state values (?,?)",
                ("dispatch:" + id, dump(now().isoformat())),
            )
        try:
            response = send()
        except Exception as exc:
            if isinstance(exc, Hold) and hasattr(exc, "observation"):
                self.observe_usage(id, exc.observation)
            self.set(
                "transport:" + id,
                {
                    "at": now().isoformat(),
                    "reason": str(exc)
                    if isinstance(exc, Hold) and re.fullmatch(r"http_\d{3}", str(exc))
                    else "no_usable_response",
                },
            )
            raise
        i, o = self.observe_usage(id, response)
        return response, i, o

    def infer(self, id, image, cfg, api, clock=None, *, stats=None):
        if api is ai and id.startswith("live:"):
            self.check_live(id, cfg, (clock or now)())
        elif api is ai:
            trial_guard(cfg)
            require(re.fullmatch(r"trial:[a-f0-9]{64}", id), "trial_id")
            self.check_pin()
        else:
            id = "mock:" + cfg["mode"] + ":" + id
        cached = self.cached(id)
        if cached is not None:
            return cached
        body = {
            "model": cfg["pricing"]["model"],
            "store": False,
            "max_output_tokens": 2048,
            "reasoning": {"effort": "none"},
            "input": [
                {
                    "role": "user",
                    "content": [
                        {"type": "input_text", "text": PROMPT},
                        {
                            "type": "input_image",
                            "detail": "high",
                            "image_url": "data:image/jpeg;base64,"
                            + base64.b64encode(image).decode(),
                        },
                    ],
                }
            ],
            "text": {
                "format": {
                    "type": "json_schema",
                    "name": "meal",
                    "strict": True,
                    "schema": SCHEMA,
                }
            },
        }
        require(len(dump([PROMPT, SCHEMA]).encode()) < 5200, "prompt_size")
        cached = self.reserve(id, cfg, (clock or now)())
        if cached is not None:
            return cached
        if stats is not None:
            stats["new_inferences"] += 1
        response, i, o = self.dispatch(
            id, lambda: ai(body, live=True) if id.startswith("live:") else api(body)
        )
        paid = cost(cfg["pricing"], i, o)
        result = None
        try:
            require(response["status"] == "completed", "incomplete")
            texts = [
                v["text"]
                for out in response["output"]
                if out["type"] == "message"
                for v in out["content"]
                if v["type"] == "output_text"
            ]
            require(len(texts) == 1)
            result = validate(json.loads(texts[0]))
        finally:
            with self.db:
                self.db.execute(
                    "update costs set paid=?,inputs=?,outputs=?,result=? where id=?",
                    (paid, i, o, dump(result) if result is not None else None, id),
                )
        return result


def cost(r, i, o):
    # Charge every input at the higher cache-write price, even on cache hits.
    return math.ceil(
        (1.25 * r["usd_per_million_input"] * i + r["usd_per_million_output"] * o)
        * r["yen_per_usd"]
        * r["margin"]
    )


# Hosted search has a 128k context ceiling. Also reserve a separate input allowance.
WEB_INPUT_LIMIT = 131072 + 8192
WEB_OUTPUT_LIMIT = 2048


def web_cost(r, i, o):
    fee = num(r["usd_per_thousand_searches"])
    require(fee >= 10, "web_rates")
    return cost(r, i, o) + math.ceil(fee * 1000 * r["yen_per_usd"] * r["margin"])


def ai(body, *, live=False):
    return request(
        "POST",
        "https://api.openai.com/v1/responses",
        json=body,
        headers={
            "Authorization": "Bearer "
            + os.environ["PFC_LIVE_OPENAI_KEY" if live else "PFC_OPENAI_KEY"]
        },
    ).json()


class Dropbox:
    def __init__(self, cfg):
        guard_source(cfg)
        shadow = cfg["mode"] == "SHADOW"
        prefix = "PFC_TEST_DROPBOX_" if shadow else "PFC_DROPBOX_"
        token = request(
            "POST",
            "https://api.dropboxapi.com/oauth2/token",
            data=urlencode(
                {
                    "grant_type": "refresh_token",
                    "refresh_token": os.environ[prefix + "REFRESH"],
                    "client_id": os.environ[prefix + "ID"],
                    "client_secret": os.environ[prefix + "SECRET"],
                }
            ),
            headers={"Content-Type": "application/x-www-form-urlencoded"},
        ).json()["access_token"]
        self.headers = {"Authorization": "Bearer " + token}
        if shadow:
            info = request(
                "POST",
                "https://api.dropboxapi.com/2/files/get_metadata",
                headers=self.headers,
                json={"path": TEST_FOLDER},
            ).json()
            require(
                info[".tag"] == "folder"
                and info["id"] == cfg["test_folder_id"]
                and info["path_lower"] == TEST_FOLDER
                and not info.get("sharing_info"),
                "test_folder",
            )

    def baseline(self, folder):
        return request(
            "POST",
            "https://api.dropboxapi.com/2/files/list_folder/get_latest_cursor",
            headers=self.headers,
            json={"path": folder, "recursive": False},
        ).json()["cursor"]

    def page(self, folder, cursor):
        return request(
            "POST",
            "https://api.dropboxapi.com/2/files/list_folder"
            + ("/continue" if cursor else ""),
            headers=self.headers,
            json={"cursor": cursor} if cursor else {"path": folder, "limit": 100},
        ).json()

    def read(self, e):
        r = request(
            "POST",
            "https://content.dropboxapi.com/2/files/download",
            headers={
                **self.headers,
                "Dropbox-API-Arg": json.dumps(
                    {"path": e.get("path_lower") or e["id"], "rev": e["rev"]}
                ),
            },
        )
        meta = json.loads(r.headers["Dropbox-API-Result"])
        require(
            (meta["id"], meta["rev"]) == (e["id"], e["rev"])
            and meta.get("path_lower") == e.get("path_lower")
            and drop_hash(r.content) == e["content_hash"],
            "revision",
        )
        return r.content


def collect(j, box, cfg, t, stats=None, namespace=None):
    guard_source(cfg)
    stats = stats if stats is not None else {}
    shadow = cfg["mode"] == "SHADOW"
    start = timestamp(cfg["start_at"])
    require(start <= t, "folder")
    prefix = namespace or cfg["mode"] + ":"
    # Arm once. No history is eligible, including the first inventory and cursor resets.
    armed = j.get(prefix + "armed")
    if not armed:
        armed = t.isoformat()
        j.set(prefix + "armed", armed)
    boundary = max(start, timestamp(armed))
    failures = []
    for year in (
        [t.year]
        if shadow
        else sorted({t.year, (t - timedelta(days=45)).year}, reverse=True)
    ):
        folder = cfg["folder"].format(year=year)
        key = prefix + "cursor" + folder
        cursor = j.get(key)
        if not cursor:
            require(not j.get(key + ":lost"), "cursor_lost")
        if not cursor and (
            shadow
            or (live_requested(cfg) and year <= timestamp(armed).astimezone(JST).year)
        ):
            try:
                cursor = box.baseline(folder)
            except Hold as exc:
                if not shadow and str(exc) == "http_409" and year < t.year:
                    continue
                raise
            require(isinstance(cursor, str) and cursor, "cursor")
            j.set(key, cursor)
            continue
        for _ in range(20):
            try:
                page = box.page(folder, cursor)
            except Hold as exc:
                if str(exc) == "http_409" and cursor:
                    if shadow or live_requested(cfg):
                        j.set(key + ":lost", True)
                    j.set(key, None)
                if str(exc) == "http_409":
                    if cursor or year == t.year:
                        failures.append("folder_or_cursor")
                    break
                raise
            if shadow or live_requested(cfg):
                for entry in page["entries"]:
                    require(
                        entry.get("path_lower") == folder + "/" + entry["name"].lower()
                        and not re.search(r"[/\\]", entry["name"])
                        and not entry.get("sharing_info"),
                        "test_entry" if shadow else "live_entry",
                    )
            for f in page["entries"]:
                if f[".tag"] != "file" or Path(f["name"]).suffix.lower() not in (
                    ".jpg",
                    ".jpeg",
                    ".heic",
                    ".heif",
                    ".png",
                    ".webp",
                ):
                    continue
                if shadow:
                    require(f.get("id") and f.get("rev"), "test_entry")
                arrival = timestamp(f["server_modified"])
                if arrival < boundary:
                    continue
                meta = {
                    k: f.get(k)
                    for k in (
                        "id",
                        "rev",
                        "client_modified",
                        "server_modified",
                        "content_hash",
                    )
                }
                if live_requested(cfg):
                    meta["origin"] = live_source()
                h = meta["content_hash"]
                require(
                    isinstance(h, str) and re.fullmatch("[0-9a-f]{64}", h), "file_hash"
                )
                seen = prefix + "seen:" + digest(dump([f["id"], f["rev"]]).encode())
                stats["arrivals"] = stats.get("arrivals", 0) + 1
                if j.get(seen):
                    stats["duplicates"] = stats.get("duplicates", 0) + 1
                    continue
                identity = prefix + "file:" + digest(f["id"].encode())
                id = prefix + h
                if not j.db.execute(
                    "select 1 from photos where id=?", (id,)
                ).fetchone():
                    stats["new"] = stats.get("new", 0) + 1
                    stage = "new"
                    reason = None
                    raw = None
                    if j.get(identity, h) != h:
                        stage, reason = "held", "replacement"
                    elif f["size"] > 25 * 1024**2:
                        stage, reason = "held", "size"
                    else:
                        try:
                            raw = box.read(f)
                        except Hold as exc:
                            if str(exc) not in ("revision", "http_409"):
                                raise
                            stage, reason = "held", "revision_lost"
                    if arrival.astimezone(JST).strftime("%Y%m") != t.strftime(
                        "%Y%m"
                    ) and t - arrival > timedelta(hours=26):
                        stage, reason = "held", "prior_month"
                    with j.db:
                        j.db.execute(
                            "insert or ignore into photos values(?,?,?,?,?)",
                            (id, dump(meta), raw, stage, reason),
                        )
                else:
                    stats["duplicates"] = stats.get("duplicates", 0) + 1
                j.set(identity, h)
                j.set(seen, h)
            cursor = page["cursor"]
            j.set(key, cursor)
            if not page["has_more"]:
                break
    if failures:
        raise Hold(failures[0])
