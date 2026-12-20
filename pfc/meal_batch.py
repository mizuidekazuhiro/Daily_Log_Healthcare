"""One private vision request per sitting. Money, GPS and stored facts stay local."""

import base64
import json
import os
import re
from datetime import timedelta

from domain import FIELDS, PROMPT, Hold, date_for, norm, obj, prepare, require, validate
from intake import ai, cost, digest, drop_hash, dump, live_requested, trial_guard

WINDOW = timedelta(minutes=45)
GAP = timedelta(minutes=20)
PROMPT_GROUP = (
    PROMPT
    + """
写真は時系列順。番号は1から。各写真を1回ずつ返し、別の皿と再登場を区別する。
各料理は初出ならappearance=new、同じ皿の再登場が明らかならsame、重複疑いはpossible。
同じ料理でも別皿の根拠が見えればdistinct。new以外は比較した前の写真番号priorを指定。初出は0。
自炊、外食、市販品を区別し、包装・栄養表示の接写は商品本体に対応付けて一度だけ計上。
定食やセットは一式か単品内訳の一方のみ。麺・丼のサイズや追加トッピング、別注文の副菜、飲料、デザートも確認。
量は重量g、容量ml、食、杯、包装、個を使い分ける。餃子などは個、寿司は種類別に貫。数える場合は1個または1貫が基準。
visibleは単位が個・貫で提供数が明瞭な場合だけ。皿数から量を決めない。他単位、取り分不明、食べかけはnull。
大皿の取り分、残した量、見えない具材は断定しない。
不確実性はname、quantity、share、other、なければnone。全写真の合計値は出力しない。"""
)

DETAIL = obj(
    {
        **FIELDS,
        "unit": {"type": "string", "enum": [*FIELDS["unit"]["enum"], "貫"]},
        "appearance": {
            "type": "string",
            "enum": ["new", "same", "possible", "distinct"],
        },
        "prior": {"type": "integer"},
        "visible": {"type": ["integer", "null"]},
        "doubt": {
            "type": "string",
            "enum": ["none", "name", "quantity", "share", "other"],
        },
    }
)
BATCH = obj(
    {
        "photos": {
            "type": "array",
            "items": obj(
                {
                    "index": {"type": "integer"},
                    "dishes": {"type": "array", "items": DETAIL},
                }
            ),
        }
    }
)


def partitions(frames):
    """Bound both gaps and total duration. Arrival time alone is not a meal."""
    batch = []
    for shot, h, basis in sorted(frames):
        if batch and (
            len(batch) >= 9
            or shot - batch[0][0] > WINDOW
            or shot - batch[-1][0] > GAP
            or date_for(shot) != date_for(batch[0][0])
            or basis == "server_modified"
        ):
            yield [x[1] for x in batch]
            batch = []
        batch.append((shot, h))
        if basis == "server_modified":
            yield [h]
            batch = []
    if batch:
        yield [x[1] for x in batch]


def same_product(a, b):
    return all(
        norm(a[k]) == norm(b[k])
        for k in ("name", "brand", "spec", "country", "stage", "version", "unit")
    )


def parse_response(data, n, *, compare_identity=False):
    require(
        type(data) is dict
        and set(data) == {"photos"}
        and type(data["photos"]) is list
        and len(data["photos"]) == n,
        "meal_structure",
    )
    photos = {}
    for photo in data["photos"]:
        require(
            type(photo) is dict
            and set(photo) == {"index", "dishes"}
            and type(photo["index"]) is int
            and photo["index"] not in photos
            and 1 <= photo["index"] <= n
            and type(photo["dishes"]) is list
            and len(photo["dishes"]) <= 12,
            "meal_structure",
        )
        photos[photo["index"]] = photo["dishes"]
    out = []
    expected = set(DETAIL["properties"])
    if compare_identity:
        expected.add("identity")
    for ix in range(1, n + 1):
        items = photos[ix]
        dishes = []
        for raw in items:
            require(type(raw) is dict and set(raw) == expected, "structure")
            dishes.append({k: raw[k] for k in FIELDS})
        validate({"dishes": dishes})
        notes = []
        kept = []
        confirmed = 0
        for d, raw in zip(dishes, items):
            if d["part_of"]:
                continue
            kind, prior, visible, doubt = (
                raw[k] for k in ("appearance", "prior", "visible", "doubt")
            )
            require(
                kind in DETAIL["properties"]["appearance"]["enum"]
                and doubt in DETAIL["properties"]["doubt"]["enum"]
                and type(prior) is int
                and (prior == 0 if kind == "new" else 0 < prior < ix)
                and (visible is None or type(visible) is int and 1 <= visible <= 100),
                "meal_detail",
            )
            previous = (
                [
                    (x, f)
                    for x, f in zip(out[prior - 1][0], out[prior - 1][1]["flags"])
                    if same_product(x, d)
                ]
                if prior
                else []
            )
            flag = {
                "doubt": doubt,
                "count_visible": visible is not None
                and d["unit"] in ("個", "貫")
                and d["fraction"] == 1
                and d["basis"] == 1
                and doubt in ("none", "name")
                and (not d["uncertain"] or doubt == "name"),
                "repeat": False,
                "distinct": False,
                "corrected": False,
            }
            if compare_identity:
                from serving_identity import reconcile

                kind, evidence = reconcile(
                    kind,
                    raw["identity"],
                    prior,
                    unique_prior=len(previous) == 1 and not previous[0][1]["repeat"],
                    seen_before=kind == "new"
                    and any(same_product(x, d) for earlier, _ in out for x in earlier),
                )
                flag.update(evidence)
            if (
                kind == "same"
                and len(previous) == 1
                and doubt == "none"
                and not d["uncertain"]
                and not previous[0][1]["repeat"]
                and not previous[0][0]["uncertain"]
                and all(
                    previous[0][0][k] == d[k]
                    for k in ("label", "amount", "basis", "fraction")
                )
                and visible in (None, d["amount"])
            ):
                confirmed += 1
                continue
            if kind in ("same", "possible"):
                flag["repeat"] = True
            if kind == "distinct" and (
                compare_identity
                or (previous and doubt == "none" and not d["uncertain"])
            ):
                flag["distinct"] = True
            if doubt != "none":
                d["uncertain"] = True
            if flag["count_visible"]:
                flag["corrected"] = d["amount"] != visible
                d["amount"] = visible
            kept.append(d)
            notes.append(flag)
        out.append(
            (
                validate({"dishes": kept}),
                {
                    "flags": notes,
                    "repeat_only": bool(items and not kept),
                    **({"confirmed_repeats": confirmed} if compare_identity else {}),
                },
            )
        )
    return out


def approved_series(j, cfg, folder):
    from identify import sanitized

    trial_guard(cfg)
    j.check_pin()
    require(cfg.get("meal_groups") is True and folder.is_dir(), "series_disabled")
    doc = json.loads(j.path.with_suffix(".series.json").read_text(encoding="utf-8-sig"))
    require(
        doc["scope"] == "one-approved-test-meal-v1" and 1 <= len(doc["images"]) <= 9,
        "series_scope",
    )
    result = {}
    for index, x in enumerate(doc["images"], 1):
        h = x["image_id"]
        require(
            x["approved"] is True
            and re.fullmatch("[a-f0-9]{64}", h)
            and h not in result,
            "approval",
        )
        f = folder / (str(index) + ".image")
        require(
            f.is_file() and not f.is_symlink() and f.stat().st_size <= 25 * 1024**2,
            "fixture",
        )
        raw = f.read_bytes()
        require(drop_hash(raw) == h, "revision")
        image = sanitized(raw, x["masks"])
        require(x["privacy_checked_sha256"] == digest(image), "privacy_review")
        result[h] = image
    return result


def series_trial(j, cfg, folder, clock):
    photos = approved_series(j, cfg, folder)
    ids = ["trial:" + h for h in photos]
    cached = [j.cached(key) for key in ids]
    if any(x is not None for x in cached):
        require(
            all(x is not None for x in cached)
            and j.get("group_members:" + ids[0]) == ids,
            "prior_series",
        )
        return {"new_inferences": 0, "cache_replays": len(ids), "charges": j.charges()}
    require(os.getenv("PFC_OPENAI_KEY"), "no_key")
    stats = {"new_inferences": 0, "cache_replays": 0}
    infer(j, cfg, list(photos), clock, stats, folder=folder)
    return dict(stats, charges=j.charges())


def infer(j, cfg, hashes, clock, stats, *, folder=None):
    live = folder is None
    photos = {} if live else approved_series(j, cfg, folder)
    ids = [("live:" if live else "trial:") + h for h in hashes]
    require(
        1 <= len(ids) <= 9
        and cfg.get("meal_groups") is True
        and (live_requested(cfg) if live else list(photos) == hashes),
        "meal_scope",
    )
    key = ids[0]
    content = [{"type": "input_text", "text": PROMPT_GROUP}]
    times = []
    for h in hashes:
        if not live:
            content.append(
                {
                    "type": "input_image",
                    "detail": "high",
                    "image_url": "data:image/jpeg;base64,"
                    + base64.b64encode(photos[h]).decode(),
                }
            )
            continue
        raw, meta = j.db.execute(
            "select raw,meta from photos where id=?", ("LIVE:" + h,)
        ).fetchone()
        require(drop_hash(raw) == h, "revision")
        image, when, basis = prepare(raw, json.loads(meta))
        require(
            date_for(when) >= cfg["cutover"] and when <= clock() + timedelta(hours=1),
            "outside_approval",
        )
        times.append((when, h, basis))
        content.append(
            {
                "type": "input_image",
                "detail": "high",
                "image_url": "data:image/jpeg;base64,"
                + base64.b64encode(image).decode(),
            }
        )
    require(not live or list(partitions(times)) == [hashes], "meal_scope")
    body = series_body(cfg, content, len(ids))
    require(j.reserve(key, cfg, clock(), members=ids) is None, "group_conflict")
    stats["new_inferences"] += 1
    stats["group_images"] = stats.get("group_images", 0) + len(ids)
    complete_series(j, cfg, ids, body, live=live)


def series_body(cfg, content, size):
    require(len(dump([PROMPT_GROUP, BATCH]).encode()) < 6000, "prompt_size")
    return {
        "model": cfg["pricing"]["model"],
        "store": False,
        "max_output_tokens": 2048 * size,
        "reasoning": {"effort": "none"},
        "input": [{"role": "user", "content": content}],
        "text": {
            "format": {
                "type": "json_schema",
                "name": "meal_series",
                "strict": True,
                "schema": BATCH,
            }
        },
    }


def complete_series(j, cfg, ids, body, *, live):
    key = ids[0]
    response, i, o = j.dispatch(key, lambda: ai(body, live=live))
    paid = cost(cfg["pricing"], i, o)
    parsed = None
    try:
        require(response["status"] == "completed", "incomplete")
        texts = [
            v["text"]
            for msg in response["output"]
            if msg["type"] == "message"
            for v in msg["content"]
            if v["type"] == "output_text"
        ]
        require(len(texts) == 1, "structure")
        parsed = parse_response(
            json.loads(texts[0]), len(ids), compare_identity=key.startswith("compare:")
        )
    finally:
        with j.db:
            j.db.execute(
                "update costs set paid=?,inputs=?,outputs=?,result=? where id=?",
                (paid, i, o, dump(parsed[0][0]) if parsed is not None else None, key),
            )
            if parsed is not None:
                for member, (dishes, notes) in zip(ids, parsed):
                    if member != key:
                        j.db.execute(
                            "insert into state values (?,?)",
                            ("group_result:" + member, dump(dishes)),
                        )
                    j.db.execute(
                        "insert into state values (?,?)",
                        ("group_notes:" + member, dump(notes)),
                    )


def plan(p, pending):
    """Prepare only eligible photos. Never fall through to an unbudgeted single retry."""
    if p.c["mode"] == "SHADOW" and not p.api:

        def series_position(row):
            key = "trial:" + row[0].removeprefix(p.ns)
            owner = p.j.get("group_owner:" + key)
            if not owner:
                return ("", 0)
            members = p.j.get("group_members:" + owner, [])
            return (owner, members.index(key) if key in members else 0)

        pending.sort(key=series_position)
        return
    if p.api or not live_requested(p.c) or p.c.get("meal_groups") is not True:
        return
    if not pending:
        return
    p.masters = p.n.masters()
    frames = []
    order = []
    for id, meta, stage, _ in pending:
        h = id.removeprefix(p.ns)
        if stage == "held" or p.exact_master(h) or p.j.get(p.key("snapshot:" + h)):
            continue
        try:
            if p.j.cached("live:" + h) is not None:
                _, when, basis = clean(p, h, json.loads(meta))
                order.append((when, h, basis))
                continue
            require(
                p.j.owner("trial:" + h) == "trial:" + h
                and not p.j.db.execute(
                    "select 1 from costs where id in (?,?)", ("trial:" + h, h)
                ).fetchone(),
                "other_mode",
            )
            p.j.check_live("live:" + h, p.c, p.clock())
            _, when, basis = clean(p, h, json.loads(meta))
            if date_for(when) >= p.c["cutover"] and when <= p.clock() + timedelta(
                hours=1
            ):
                frames.append((when, h, basis))
        except (
            Hold,
            ValueError,
            KeyError,
            TypeError,
            OSError,
            RuntimeError,
            SyntaxError,
        ) as exc:
            p.group_errors[h] = str(exc) if isinstance(exc, Hold) else "decode"
    positions = {h: i for i, (_, h, _) in enumerate(sorted(frames + order))}
    pending.sort(
        key=lambda row: positions.get(row[0].removeprefix(p.ns), len(positions))
    )
    for hashes in partitions(frames):
        try:
            infer(p.j, p.c, hashes, p.clock, p.stats)
            p.fresh.update(hashes)
        except Exception as exc:  # noqa: BLE001 - preserve blocked IDs; no fallback inference
            code = str(exc) if isinstance(exc, Hold) else "local_failure"
            for h in hashes:
                if code == "budget":
                    p.j.set("budget_denied:live:" + h, p.clock().strftime("%Y-%m"))
                p.group_errors[h] = code


def clean(p, h, meta):
    raw = p.j.db.execute("select raw from photos where id=?", (p.key(h),)).fetchone()[0]
    require(drop_hash(raw) == h, "revision")
    return prepare(raw, meta)
