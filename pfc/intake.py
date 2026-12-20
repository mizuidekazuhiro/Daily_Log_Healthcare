"""One private SQLite journal shared by the trial and both modes on one PC."""

import base64
import hashlib
import json
import math
import os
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


def request(method, url, **opts):
    try:
        with requests.Session() as session:
            session.trust_env = False
            r = session.request(
                method, url, timeout=(5, 45), allow_redirects=False, **opts
            )
    except requests.RequestException:
        raise Hold("transport_unknown") from None
    if not 200 <= r.status_code < 300:
        raise Hold("http_" + str(r.status_code))
    return r


class Journal:
    def __init__(self, path, *, initialize=False):
        existing = Path(path).exists()
        require(existing != initialize, "ledger_state")
        self.db = sqlite3.connect(path, timeout=2)
        if existing:
            try:
                require(
                    self.db.execute("pragma application_id").fetchone() == (734211,),
                    "ledger_id",
                )
                self.db.execute(
                    "select id,month,trial,reserved,paid,inputs,outputs,rates,result from costs limit 0"
                )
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

    def reserve(self, id, cfg, t):
        # All amounts are integer micro-yen. No automatic re-dispatch after an ambiguous result.
        r = cfg["pricing"]
        require(cfg.get("paid") is True and type(cfg["trial"]) is bool, "disabled")
        require(
            r["model"] == "gpt-5.6-luna"
            and 0 < r["valid_days"] <= 31
            and 0 <= (t.date() - date.fromisoformat(r["as_of"])).days < r["valid_days"],
            "rates",
        )
        require(
            num(r["usd_per_million_input"]) >= 0.2
            and num(r["usd_per_million_output"]) >= 1.2
            and num(r["yen_per_usd"], 1000, True)
            and num(r["margin"], 10) >= 1.25,
            "rates",
        )
        limit = num(cfg["monthly_yen"], 500) * 1e6
        trial_limit = num(cfg["trial_yen"], 30) * 1e6
        month = t.strftime("%Y-%m")
        require((t + timedelta(minutes=3)).month == t.month, "month_boundary")
        reserve = cost(r, 8192, 2048)
        with self.db:
            self.db.execute("begin immediate")
            require(not self.get("halt"), "ledger_halt")
            row = self.db.execute(
                "select result from costs where id=?", (id,)
            ).fetchone()
            if row:
                require(row[0], "unsettled")
                return json.loads(row[0])
            for where, args, cap in [
                ("month=?", (month,), limit),
                ("trial=1", (), trial_limit),
            ]:
                if where == "trial=1" and not cfg["trial"]:
                    continue
                used = self.db.execute(
                    "select coalesce(sum(coalesce(paid,reserved)),0) from costs where "
                    + where,
                    args,
                ).fetchone()[0]
                require(used + reserve <= cap, "budget")
            self.db.execute(
                "insert into costs(id,month,trial,reserved,rates) values (?,?,?,?,?)",
                (id, month, cfg["trial"], reserve, dump(r)),
            )
        return None

    def infer(self, id, image, cfg, api, clock=now):
        row = self.db.execute("select result from costs where id=?", (id,)).fetchone()
        if row:
            require(row[0], "unsettled")
            return json.loads(row[0])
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
        cached = self.reserve(id, cfg, clock())
        if cached is not None:
            return cached
        response = api(body)
        i = response["usage"]["input_tokens"]
        o = response["usage"]["output_tokens"]
        if type(i) != int or type(o) != int or not (0 < i <= 8192 and 0 <= o <= 2048):
            self.set("halt", True)
            raise Hold("unexpected_usage")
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
                    (paid, i, o, dump(result) if result else None, id),
                )
        return result


def cost(r, i, o):
    # Charge every input at the higher cache-write price, even on cache hits.
    return math.ceil(
        (1.25 * r["usd_per_million_input"] * i + r["usd_per_million_output"] * o)
        * r["yen_per_usd"]
        * r["margin"]
    )


def ai(body):
    return request(
        "POST",
        "https://api.openai.com/v1/responses",
        json=body,
        headers={"Authorization": "Bearer " + os.environ["PFC_OPENAI_KEY"]},
    ).json()


class Dropbox:
    def __init__(self):
        token = request(
            "POST",
            "https://api.dropboxapi.com/oauth2/token",
            data=urlencode(
                {
                    "grant_type": "refresh_token",
                    "refresh_token": os.environ["PFC_DROPBOX_REFRESH"],
                    "client_id": os.environ["PFC_DROPBOX_ID"],
                    "client_secret": os.environ["PFC_DROPBOX_SECRET"],
                }
            ),
            headers={"Content-Type": "application/x-www-form-urlencoded"},
        ).json()["access_token"]
        self.headers = {"Authorization": "Bearer " + token}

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
                "Dropbox-API-Arg": json.dumps({"path": e["id"], "rev": e["rev"]}),
            },
        )
        meta = json.loads(r.headers["Dropbox-API-Result"])
        require(
            (meta["id"], meta["rev"]) == (e["id"], e["rev"])
            and drop_hash(r.content) == e["content_hash"],
            "revision",
        )
        return r.content


def collect(j, box, cfg, t):
    start = timestamp(cfg["start_at"])
    require(cfg["folder"] == "/{year}_meal" and start <= t, "folder")
    prefix = cfg["mode"] + ":"
    # Arm once. No history is eligible, including the first inventory and cursor resets.
    armed = j.get(prefix + "armed")
    if not armed:
        armed = t.isoformat()
        j.set(prefix + "armed", armed)
    boundary = max(start, timestamp(armed))
    failures = []
    for year in sorted({t.year, (t - timedelta(days=45)).year}, reverse=True):
        folder = cfg["folder"].format(year=year)
        key = prefix + "cursor" + folder
        cursor = j.get(key)
        for _ in range(20):
            try:
                page = box.page(folder, cursor)
            except Hold as exc:
                if str(exc) == "http_409" and cursor:
                    j.set(key, None)
                if str(exc) == "http_409":
                    if cursor or year == t.year:
                        failures.append("folder_or_cursor")
                    break
                raise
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
                h = meta["content_hash"]
                require(isinstance(h, str) and len(h) == 64, "file_hash")
                seen = prefix + "seen:" + digest(dump([f["id"], f["rev"]]).encode())
                if j.get(seen):
                    continue
                identity = prefix + "file:" + digest(f["id"].encode())
                id = prefix + h
                if not j.db.execute(
                    "select 1 from photos where id=?", (id,)
                ).fetchone():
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
                j.set(identity, h)
                j.set(seen, h)
            cursor = page["cursor"]
            j.set(key, cursor)
            if not page["has_more"]:
                break
    if failures:
        raise Hold(failures[0])
