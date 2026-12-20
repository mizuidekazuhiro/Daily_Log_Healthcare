"""Opt-in identification trial. No reference data is accepted by the send path."""

import json
import os
import re
from io import BytesIO

from domain import KEYS, norm, prepare, require, unit
from evaluate import evaluate, validate_reference
from intake import ai, digest, drop_hash, now, trial_guard
from PIL import Image


def approved(j):
    j.check_pin()
    doc = json.loads(
        j.path.with_suffix(".identify.json").read_text(encoding="utf-8-sig")
    )
    rows = doc["images"]
    require(
        doc["scope"] == "openai-image-identification-once"
        and len(rows) == 9
        and len({r["image_id"] for r in rows}) == 9
        and all(
            re.fullmatch("[a-f0-9]{64}", r["image_id"]) and r["approved"] is True
            for r in rows
        ),
        "approval",
    )
    return rows


def sanitized(raw, boxes):
    data = prepare(raw, {"server_modified": now().isoformat()})[0]
    if not boxes:
        return data
    with Image.open(BytesIO(data)) as image:
        for x, y, x2, y2 in boxes:
            require(
                0 <= x < x2 <= image.width and 0 <= y < y2 <= image.height, "redaction"
            )
            image.paste((0, 0, 0), (x, y, x2, y2))
        image.info.clear()
        out = BytesIO()
        image.save(out, format="JPEG", quality=86)
    return out.getvalue()


def identify(j, cfg, fixture):
    trial_guard(cfg)
    rows = approved(j)
    require(
        fixture and fixture.is_file() and fixture.stat().st_size <= 25 * 1024**2,
        "fixture",
    )
    raw = fixture.read_bytes()
    h = drop_hash(raw)
    entry = next((r for r in rows if r["image_id"] == h), None)
    require(entry, "unapproved_image")
    key = "trial:" + h
    result = j.cached(key)
    cached = result is not None
    if not cached:
        require(not j.get("identification:closed"), "comparison_closed")
        require(not j.get("halt"), "unsettled")
        require(not j.charges()["unsettled"], "unsettled")
        image = sanitized(raw, entry.get("masks"))
        require(entry.get("privacy_checked_sha256") == digest(image), "privacy_review")
        require(os.getenv("PFC_OPENAI_KEY"), "no_key")
        result = j.infer(key, image, cfg, ai)
    return {
        "new_inferences": int(not cached),
        "cache_replays": int(cached),
        "dishes": len(result),
        "charges": j.charges(),
    }


def count(item, truth):
    """Compare provided amounts in the same unit, never infer weight from pieces."""
    value = item["amount"]
    expected = unit(truth["unit"])
    observed = unit(item["unit"])
    if not value or (item.get("uncertain") and not item.get("count_visible")):
        return None
    if observed != expected and not (
        truth.get("kind") == "sushi" and {expected, observed} == {"個", "貫"}
    ):
        return None
    if observed in {"g", "ml", "食", "杯", "包装"}:
        return value
    if observed in {"個", "貫"} and int(value) == value:
        return int(value)
    return None


def key(name):
    return norm(name).replace(" ", "")


def score(truth, dishes):
    """Assign within one photo. Ambiguous candidates never become correct by elimination."""
    remaining = set(range(len(dishes)))
    rows = []
    for t in truth:
        names = {key(x) for x in [t["name"], *t.get("aliases", [])]}
        exact = [i for i in sorted(remaining) if key(dishes[i]["name"]) in names]
        indices = exact[:1]
        status = (
            "exact"
            if indices and key(dishes[indices[0]]["name"]) == key(t["name"])
            else "alias"
        )
        if not indices and t.get("parts"):
            groups = t["parts"]
            seen = set()
            for group in groups:
                candidates = [
                    i
                    for i in sorted(remaining)
                    if key(dishes[i]["name"]) in {key(x) for x in group}
                ]
                if len(candidates) != 1 or candidates[0] in seen:
                    break
                seen.add(candidates[0])
            if len(seen) == len(groups):
                indices = sorted(seen)
                status = "split"
        if not indices and t.get("distinct_group") and unit(t["unit"]) in {"個", "貫"}:
            # A mixed plate requires different components, each explicitly one piece.
            kinds = {key(x) for x in t["distinct_group"]}
            found = [i for i in sorted(remaining) if key(dishes[i]["name"]) in kinds]
            if (
                len(found) == t["amount"]
                and len({key(dishes[i]["name"]) for i in found}) == len(found)
                and all(count(dishes[i], t) == 1 for i in found)
            ):
                indices = found
                status = "split"
        if not indices:
            possible = {key(x) for x in t.get("ambiguous", [])}
            possible.update(key(x) for group in t.get("parts", []) for x in group)
            possible.update(key(x) for x in t.get("distinct_group", []))
            status = (
                "ambiguous"
                if any(key(dishes[i]["name"]) in possible for i in remaining)
                else "miss"
            )
        remaining.difference_update(indices)
        values = [count(dishes[i], t) for i in indices]
        actual = sum(values) if values and None not in values else None
        rows.append(
            {
                "name": t["name"],
                "kind": t.get("kind", "food"),
                "match": status,
                "items": indices,
                "reported": [
                    str(dishes[i]["amount"]) + dishes[i]["unit"] for i in indices
                ],
                "quantity": actual,
                "quantity_match": actual == t["amount"] if actual is not None else None,
            }
        )
    return {
        "rows": rows,
        "extra": [
            i
            for i in sorted(remaining)
            if not any(
                key(dishes[i]["name"])
                in {
                    key(x) for x in t.get("ambiguous", []) + t.get("distinct_group", [])
                }
                or any(
                    key(dishes[i]["name"]) in {key(x) for x in group}
                    for group in t.get("parts", [])
                )
                for t in truth
            )
        ],
        "unassigned": sorted(remaining),
    }


def compare_saved(j, refs, *, series=False):
    if series:
        j.check_pin()
        keys = ["trial:" + x["image_id"] for x in refs]
        require(keys and keys == j.get("group_members:" + keys[0]), "comparison_scope")
    else:
        require(
            [x["image_id"] for x in refs] == [x["image_id"] for x in approved(j)],
            "comparison_scope",
        )
    photos = []
    for ref in refs:
        validate_reference(ref)
        require(
            ref["kind"] == "functional"
            and ref["allow_external"] is False
            and ref["truth"]
            and all(
                t["amount"] is not None and all(t[k] is None for k in KEYS)
                for t in ref["truth"]
            ),
            "identification_only",
        )
        key_id = "trial:" + ref["image_id"]
        owner = j.owner(key_id)
        shared = owner != key_id
        row = j.db.execute(
            "select paid,inputs,outputs,result is not null from costs where id=?",
            (owner,),
        ).fetchone()
        if row is None or row[0] is None or not row[3]:
            photos.append(
                {
                    "status": "not_run"
                    if row is None
                    else ("unsettled" if row[0] is None else "invalid_response"),
                    "attempts": int(row is not None and not shared),
                    "estimate_microyen": 0 if shared else row and row[0],
                    "series_shared_cost": shared,
                }
            )
            continue
        dishes = j.cached(key_id)
        flags = j.get("group_notes:" + key_id, {}).get("flags", [])
        scoring = (
            [
                dict(d, count_visible=f.get("count_visible", False))
                for d, f in zip(dishes, flags)
            ]
            if flags
            else dishes
        )
        estimates = evaluate(dishes, [], [], ref)["ai"]["details"]
        photos.append(
            dict(
                score(ref["truth"], scoring),
                status="saved",
                attempts=int(not shared),
                inputs=0 if shared else row[1],
                outputs=0 if shared else row[2],
                estimate_microyen=0 if shared else row[0],
                series_shared_cost=shared,
                flags=flags,
                dishes=[
                    {
                        k: d[k]
                        for k in (
                            "name",
                            "brand",
                            "amount",
                            "unit",
                            "fraction",
                            "uncertain",
                        )
                    }
                    for d in dishes
                ],
                values={k: sum(x["values"][k] for x in estimates) for k in KEYS},
            )
        )
    return {"photos": photos, "additional_api_calls": 0, "charges": j.charges()}
