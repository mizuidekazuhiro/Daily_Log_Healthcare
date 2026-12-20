"""Recover a new PC using only tracked sources, fake identifiers and temporary files."""

import hashlib
import json
import runpy
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from uuid import uuid4

PACKAGE = Path(__file__).resolve().parents[1] / "pfc-codex"
installer = runpy.run_path(str(PACKAGE / "restore.py"))
install = installer["install"]


class Recovery(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        self.output = self.home / "new PC"
        self.cfg = self.home / "config.json"
        self.data = {k: str(uuid4()) for k in installer["IDS"]}
        self.data.update(
            first_day="2001-01-01",
            resume_at="2001-01-02T08:30:00+09:00",
            diary_origin="https://sample.example.workers.dev",
        )
        self.cfg.write_text(json.dumps(self.data), encoding="utf8")

    def test_restore(self):
        digest = install(self.cfg, self.output)
        manifest = (self.output / "manifest.json").read_bytes()
        self.assertEqual(hashlib.sha256(manifest).hexdigest().upper(), digest)
        for name, expected in json.loads(manifest).items():
            self.assertEqual(
                hashlib.sha256((self.output / name).read_bytes()).hexdigest().upper(),
                expected,
            )
        self.assertFalse((self.output / "enabled").exists())
        self.assertFalse(list((self.output / "secrets").iterdir()))
        self.assertEqual(
            json.loads((self.output / "progress.json").read_text())["done"], []
        )
        with self.assertRaises(ValueError):
            install(self.cfg, self.output)
        for args in (
            ["-m", "unittest", "test_diary_sync"],
            ["stage.py", "start"],
            ["stage.py", "stop"],
        ):
            subprocess.run(
                [sys.executable, "-B", *args], cwd=self.output, check=True, timeout=30
            )
        self.assertFalse((self.output / "run.lock").exists())

    def test_invalid_config(self):
        for override in (
            {"token": "not-a-credential"},
            {"log": self.data["page"]},
            {"resume_at": "2001-01-01"},
            {"diary_origin": "https://sample.example.workers.dev@invalid.example"},
        ):
            self.cfg.write_text(json.dumps({**self.data, **override}), encoding="utf8")
            with self.assertRaises(ValueError):
                install(self.cfg, self.output)
        self.assertFalse(self.output.exists())

    def test_backup(self):
        state = {
            "cutover": self.data["resume_at"],
            "last": self.data["resume_at"],
            "done": ["0" * 64],
        }
        (self.home / "progress.json").write_text(json.dumps(state))
        path = self.home / "diary-state.json"
        path.write_text(json.dumps({self.data["first_day"]: {"pending": [1, 2, 3, 4]}}))
        with self.assertRaises(ValueError):
            install(self.cfg, self.output, self.home)
        path.write_text("{}")
        install(self.cfg, self.output, self.home)
        self.assertEqual(json.loads((self.output / "progress.json").read_text()), state)
