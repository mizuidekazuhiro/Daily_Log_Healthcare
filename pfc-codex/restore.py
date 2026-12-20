"""Install the Windows Codex photo runner into a NEW private directory. No network."""

import argparse
import hashlib
import json
import re
import shutil
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from uuid import UUID

SRC = Path(__file__).resolve().parent
JST = timezone(timedelta(hours=9))
IDS = (
    "page",
    "log_db",
    "log",
    "log_view",
    "master_db",
    "master",
    "master_view",
    "health_parent",
    "health_db",
    "health",
    "daily_db",
    "daily",
)
PROGRAMS = ("daily.js", "stage.py", "diary_sync.py", "test_diary_sync.py")
LIB = ("domain.py", "intake.py", "requirements.txt")


def need(ok, code):
    if not ok:
        raise ValueError(code)


def parse_settings(raw):
    need(
        set(raw) == set(IDS) | {"first_day", "resume_at", "diary_origin"},
        "settings_keys",
    )
    ids = {k: UUID(raw[k]) for k in IDS}
    need(len(set(ids.values())) == len(ids) and all(i.int for i in ids.values()), "ids")
    origin = raw["diary_origin"]
    need(
        re.fullmatch(r"https://[a-z0-9-]+\.[a-z0-9-]+\.workers\.dev", origin),
        "worker_origin",
    )
    first = date.fromisoformat(raw["first_day"])
    resume = datetime.fromisoformat(raw["resume_at"])
    need(
        first.isoformat() == raw["first_day"] and first <= datetime.now(JST).date(),
        "first_day",
    )
    need(
        resume.utcoffset() == timedelta(hours=9)
        and first <= resume.date()
        and resume <= datetime.now(JST),
        "resume_at",
    )
    return {
        **raw,
        **{
            k: (i.hex if k in ("page", "log_db", "master_db") else str(i))
            for k, i in ids.items()
        },
    }


def read(path):
    return json.loads(path.read_text(encoding="utf-8-sig"))


def states(cfg, backup):
    if not backup:
        return {"cutover": cfg["resume_at"], "last": cfg["resume_at"], "done": []}, {}
    progress = read(backup / "progress.json")
    book = read(backup / "diary-state.json")
    need(
        isinstance(progress["done"], list)
        and all(re.fullmatch("[0-9a-f]{64}", x) for x in progress["done"]),
        "progress",
    )
    cut, last = [datetime.fromisoformat(progress[k]) for k in ("cutover", "last")]
    need(
        cut.utcoffset() == last.utcoffset() == timedelta(hours=9)
        and cut <= last <= datetime.now(JST),
        "watermark",
    )
    need(
        isinstance(book, dict)
        and all(
            date.fromisoformat(k).isoformat() == k
            and v.get("h")
            and v.get("d")
            and len(v["values"]) == 4
            and "pending" not in v
            for k, v in book.items()
        ),
        "journal_needs_review",
    )
    return progress, book


def install(config, output, backup=None):
    root = output.resolve()
    need(
        not root.is_relative_to(SRC.parent)
        and not any((p / ".git").exists() for p in root.parents),
        "outside_git",
    )
    need(not any(c in str(root) for c in "'\r\n`$"), "unsafe_path")
    need(not root.exists(), "destination_exists")
    cfg = parse_settings(read(config))
    progress, book = states(cfg, backup)
    root.mkdir(parents=True, exist_ok=False)
    for folder in ("lib", "secrets", "work"):
        (root / folder).mkdir()
    for name in PROGRAMS:
        shutil.copyfile(SRC / name, root / name)
    for name in LIB:
        shutil.copyfile(SRC.parent / "pfc" / name, root / "lib" / name)
    for name, data in (
        ("settings.json", cfg),
        ("progress.json", progress),
        ("diary-state.json", book),
    ):
        (root / name).write_text(json.dumps(data, ensure_ascii=True), encoding="utf8")
    files = [*PROGRAMS, "settings.json", *("lib/" + file for file in LIB)]
    proofs = {
        name: hashlib.sha256((root / name).read_bytes()).hexdigest().upper()
        for name in files
    }
    # The operator must pin the digest of this manifest in the scheduler, outside this directory.
    manifest = root / "manifest.json"
    manifest.write_text(json.dumps(proofs, indent=2), encoding="utf8")
    pin = hashlib.sha256(manifest.read_bytes()).hexdigest().upper()
    manual = (SRC / "RUNBOOK.md").read_text(encoding="utf8")
    (root / "RUNBOOK.md").write_text(
        manual.replace("__PIN__", pin).replace("__ROOT__", str(root)), encoding="utf8"
    )
    return pin


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("config", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--backup", type=Path)
    args = parser.parse_args()
    print(install(args.config, args.output, args.backup))
