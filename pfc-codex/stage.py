"""Codex-only local photo staging. Links travel by hidden stdin, never via argv."""

import getpass
import hashlib
import json
import re
import sys
import time
from datetime import timedelta
from pathlib import Path
from urllib.parse import quote, urlsplit

from PIL import Image
from requests.exceptions import RequestException

root = Path(__file__).resolve().parent
sys.path.insert(0, str(root / "lib"))
from domain import JST, Hold, date_for, prepare, require
from intake import drop_hash, now, request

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
    (cache / "photo-result.json").unlink(missing_ok=True)
    (cache / "meal-links.json").unlink(missing_ok=True)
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
        "preview": private_preview(data["path"]),
        "staged_sha256": hashlib.sha256(img).hexdigest(),
        "time": t.astimezone(JST).isoformat(timespec="seconds"),
        "source": why,
        "day": date_for(t),
    }


def private_preview(path):
    """Use the account web viewer. Never persist a temporary or shared URL."""
    match = re.fullmatch(r"/([0-9]{4}_meal)/([^/\\\x00-\x1f\x7f]+)", path, re.ASCII)
    require(
        match and re.search(r"\.(?:jpe?g|heic|heif|png|webp)$", path, re.IGNORECASE),
        "path",
    )
    url = "https://www.dropbox.com/preview/" + match[1] + "/" + quote(match[2], safe="")
    require(len(url) <= 2000, "preview_length")
    return url


def stage_links(days):
    require(lock.is_file() and isinstance(days, dict), "inactive")
    with (cache / "meal-links.json").open("x", encoding="utf8") as f:
        json.dump(days, f, ensure_ascii=True)
    return {"ok": True}


ERROR_REASONS = frozenset(
    {
        "size",
        "image",
        "missing_time",
        "timezone",
        "future",
        "changed",
        "source",
        "destination",
        "path",
        "preview_length",
        "transport_unknown",
        "hash",
    }
)


def failure_reason(exc):
    if isinstance(exc, Hold):
        if re.fullmatch(r"http_[45][0-9]{2}", str(exc)):
            return "rate_limit" if str(exc) == "http_429" else "http"
        return str(exc) if str(exc) in ERROR_REASONS else "validation"
    return {
        "UnidentifiedImageError": "image_format",
        "DecompressionBombError": "image_size",
        "ConnectionError": "connection",
        "ConnectTimeout": "timeout",
        "ReadTimeout": "timeout",
        "Timeout": "timeout",
        "HTTPError": "http",
    }.get(type(exc).__name__, "image_read")


def record_errors(results):
    """Store only hashes and fixed reason codes. Never persist URL or exception text."""
    path = root / "intake-errors.json"
    errors = json.loads(path.read_text("utf8")) if path.exists() else {}
    require(isinstance(errors, dict), "error_ledger")
    for item in results:
        h = item["hash"]
        require(re.fullmatch("[a-f0-9]{64}", h), "hash")
        if item.get("error"):
            prior = errors.get(h, {})
            errors[h] = {
                "reason": item["error"],
                "at": now().isoformat(),
                "attempts": prior.get("attempts", 0) + 1,
            }
        else:
            errors.pop(h, None)
    pending = path.with_suffix(".tmp")
    pending.write_text(json.dumps(errors, ensure_ascii=True), "utf8")
    pending.replace(path)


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
    # Windows terminals can insert control characters into long output lines.
    # Keep credentials on hidden stdin. Return metadata once over a normal pipe.
    result = cache / "photo-result.json"
    if action == "result":
        require(lock.is_file() and result.resolve() == result, "inactive")
        out = json.loads(result.read_text(encoding="utf8"))
        result.unlink()
        return out
    if action == "io":
        require(lock.is_file(), "inactive")
        obj = json.loads(getpass.getpass("private-input:"))
        if obj["action"] == "link_index":
            return stage_links(obj["days"])
        require(obj["action"] == "download", "unknown_io")
        out = []
        for x in obj["list"]:
            try:
                out.append(photo(x))
            except (
                Hold,
                OSError,
                ValueError,
                KeyError,
                TypeError,
                Image.DecompressionBombError,
                RequestException,
            ) as e:
                out.append({"error": failure_reason(e), "hash": x["hash"]})
        record_errors(out)
        with result.open("x", encoding="utf8") as f:
            json.dump(out, f, ensure_ascii=True)
        return {"ok": True}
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
