"""Codex-only local photo staging. Links travel by hidden stdin, never via argv."""

import getpass
import hashlib
import json
import re
import sys
import time
from datetime import timedelta
from io import BytesIO
from pathlib import Path
from urllib.parse import urlsplit

root = Path(__file__).resolve().parent
sys.path.insert(0, str(root / "lib"))
from domain import JST, Hold, date_for, prepare, require
from intake import drop_hash, now, request
from PIL import Image

cache = root / "work"
cache.mkdir(exist_ok=True)
assert cache.resolve() == root / "work"
state = root / "progress.json"
lock = root / "run.lock"


def load():
    return json.loads(state.read_text(encoding="utf8"))


def write(obj):
    temp = state.with_suffix(".tmp")
    temp.write_text(json.dumps(obj, ensure_ascii=False), encoding="utf8")
    temp.replace(state)


def tidy():
    for f in cache.glob("*.jpg"):
        if re.fullmatch("[a-f0-9]{64}.jpg", f.name) and f.resolve().parent == cache:
            f.unlink()


def file(h):
    require(re.fullmatch("[a-f0-9]{64}", h), "hash")
    return cache / (h + ".jpg")


def allowed(url):
    u = urlsplit(url)
    require(
        u.scheme == "https"
        and u.hostname
        and not u.username
        and not u.password
        and not u.port,
        "destination",
    )
    return u.hostname


def photo(data):
    h = data["hash"]
    path = file(h)
    require(
        allowed(data["url"]).endswith((".dropboxusercontent.com", ".dropbox.com")),
        "source",
    )
    with request("GET", data["url"], stream=True, timeout=(6, 30)) as res:
        raw = res.raw.read(25 * 1024**2 + 1, decode_content=True)
    require(drop_hash(raw) == h, "changed")
    img, t, why = prepare(
        raw, {"client_modified": data["client"], "server_modified": data["server"]}
    )
    require(t <= now() + timedelta(hours=1), "future")
    path.write_bytes(img)
    return {
        "hash": h,
        "received": data["server"],
        "staged_sha256": hashlib.sha256(img).hexdigest(),
        "time": t.astimezone(JST).isoformat(timespec="seconds"),
        "source": why,
        "day": date_for(t),
    }


def upload(data):
    p = file(data["hash"])
    u = data["url"]
    host = allowed(u)
    require(
        host
        in (
            "api.notion.com",
            "api.notion.so",
            "mcp.notion.com",
            "www.notion.so",
            "www.notion.com",
            "mcp.notion.so",
        )
        or host.endswith(".notion.com"),
        "upload_host",
    )
    with Image.open(p) as im:
        require(not im.getexif(), "metadata")
        for a, b, x, y in data.get("masks", []):
            require(0 <= a < x <= im.width and 0 <= b < y <= im.height, "mask")
            im.paste((0, 0, 0), (a, b, x, y))
        im.info.clear()
        buf = BytesIO()
        im.save(buf, format="JPEG", quality=85)
    request(
        "POST",
        u,
        headers=data["headers"],
        files={"file": ("meal.jpg", buf.getvalue(), "image/jpeg")},
    )
    return {"ok": True}


def main(action):
    if action == "start":
        if lock.exists() and time.time() - lock.stat().st_mtime > 10800:
            lock.unlink()
        lock.touch(exist_ok=False)
        tidy()
        try:
            s = load()
        except (OSError, ValueError):
            lock.unlink(missing_ok=True)
            raise
        return {**s, "until": now().isoformat(timespec="seconds")}
    if action == "stop":
        tidy()
        lock.unlink(missing_ok=True)
        return {"ok": True}
    if action == "io":
        obj = json.loads(getpass.getpass("private-input:"))
        if obj["action"] == "upload":
            return upload(obj)
        out = []
        for x in obj["list"]:
            try:
                out.append(photo(x))
            except (Hold, OSError, ValueError, KeyError, TypeError) as e:
                out.append({"error": type(e).__name__, "hash": x["hash"]})
        return out
    if action == "checkpoint":
        require(lock.exists(), "inactive")
        updates = json.loads(sys.stdin.read())
        s = load()
        s["done"] = sorted(set(s["done"]) | set(updates["hashes"]))
        require(all(re.fullmatch("[a-f0-9]{64}", v) for v in s["done"]), "hash")
        if updates.get("until"):
            s["last"] = updates["until"]
        write(s)
        return {"ok": True}
    raise ValueError()


if __name__ == "__main__":
    try:
        print(
            "PFC_RESULT " + json.dumps(main(sys.argv[1]), separators=(",", ":")),
            flush=True,
        )
    except Exception as exc:  # noqa: BLE001 - never disclose temporary URLs or image metadata
        print("PFC_ERROR " + type(exc).__name__, flush=True)
        sys.exit(1)
