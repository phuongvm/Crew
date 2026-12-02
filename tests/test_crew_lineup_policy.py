#!/usr/bin/env python3
"""CREW-INV-10 unit tests: blocked shipped offensive lineup policy across discovery and install."""

import importlib.util
import json
import os
import shutil
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "scripts"))
sys.path.insert(0, str(Path(__file__).resolve().parent))
os.environ.setdefault("HERMES_BIN", "/bin/false")

import module_env  # noqa: E402

module_env.pin(globals(), HERMES_HOME=tempfile.mkdtemp(prefix="crew-inv10-mod-"))

import crew_lineup  # noqa: E402
from crew_lineup import LineupError  # noqa: E402

_install_spec = importlib.util.spec_from_file_location("crew_install_inv10", str(REPO / "install.py"))
CI = importlib.util.module_from_spec(_install_spec)
_install_spec.loader.exec_module(CI)


class CrewLineupPolicyTests(unittest.TestCase):
    def setUp(self):
        self._env = dict(os.environ)
        self.tmp = tempfile.mkdtemp(prefix="crew-inv10-test-")
        self.board = os.path.join(self.tmp, "kanban.db")
        os.environ.update(
            {
                "HOME": self.tmp,
                "USERPROFILE": self.tmp,
                "LOCALAPPDATA": self.tmp,
                "HERMES_HOME": self.tmp,
                "HERMES_KANBAN_DB": self.board,
                "KANBAN_DB": self.board,
            }
        )
        self.crew = os.path.join(self.tmp, "crew")
        os.makedirs(os.path.join(self.crew, "lineups"), exist_ok=True)
        conn = sqlite3.connect(self.board)
        conn.execute("create table tasks (id text primary key, title text, assignee text, status text)")
        conn.commit()
        conn.close()

    def tearDown(self):
        os.environ.clear()
        os.environ.update(self._env)
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_blocked_shipped_lineups_policy_surface(self):
        self.assertEqual(frozenset({"pentest"}), crew_lineup.BLOCKED_SHIPPED_LINEUPS)
        self.assertTrue(crew_lineup.is_blocked_shipped_lineup("pentest"))
        self.assertTrue(crew_lineup.is_blocked_shipped_lineup("PENTEST.JSON"))
        self.assertTrue(crew_lineup.is_blocked_shipped_lineup("/tmp/crew-home/lineups/pentest.json"))
        self.assertFalse(crew_lineup.is_blocked_shipped_lineup("design"))
        self.assertFalse(crew_lineup.is_blocked_shipped_lineup("security.json"))
        self.assertFalse(crew_lineup.is_blocked_shipped_lineup("docs-audit.json"))

    def test_shipped_lineup_files_default_and_src_dir_override(self):
        self.assertTrue((REPO / "crew-home" / "lineups" / "pentest.json").is_file())
        default_files = crew_lineup.shipped_lineup_files()
        self.assertEqual(["design.json", "security.json"], default_files)
        self.assertNotIn("pentest.json", default_files)

        custom_src = Path(self.tmp) / "custom-shipped"
        custom_src.mkdir()
        for fname in ("design.json", "pentest.json", "custom.json", "notes.txt"):
            (custom_src / fname).write_text("{}", encoding="utf-8")
        self.assertEqual(["custom.json", "design.json"], crew_lineup.shipped_lineup_files(custom_src))
        self.assertEqual([], crew_lineup.shipped_lineup_files(Path(self.tmp) / "missing-dir"))

    def test_discovery_and_load_refuse_blocked_shipped_pentest(self):
        listed = {entry["name"]: entry for entry in crew_lineup.list_lineups()}
        self.assertIn("design", listed)
        self.assertIn("security", listed)
        self.assertNotIn("pentest", listed)

        pkg_pentest = str(REPO / "crew-home" / "lineups" / "pentest.json")
        for call in (
            lambda: crew_lineup.find("pentest"),
            lambda: crew_lineup.load("pentest"),
            lambda: crew_lineup.uninstall_plan("pentest"),
            lambda: crew_lineup.find(pkg_pentest),
            lambda: crew_lineup.load(pkg_pentest),
        ):
            with self.assertRaises(LineupError) as ctx:
                call()
            self.assertIn("blocked", str(ctx.exception).lower())

    def test_installer_step_lineups_skips_pentest_and_installs_defensive_lineups(self):
        shutil.rmtree(os.path.join(self.crew, "lineups"))
        status_dry, detail_dry = CI.step_lineups(False)
        self.assertEqual("CHANGED", status_dry, detail_dry)
        self.assertNotIn("pentest", detail_dry)
        self.assertFalse(os.path.exists(os.path.join(self.crew, "lineups")))

        status_apply, detail_apply = CI.step_lineups(True)
        self.assertEqual("CHANGED", status_apply, detail_apply)
        self.assertNotIn("pentest", detail_apply)

        installed = sorted(os.listdir(os.path.join(self.crew, "lineups")))
        self.assertEqual(["design.json", "security.json"], installed)
        self.assertFalse(os.path.exists(os.path.join(self.crew, "lineups", "pentest.json")))

        rec_path = os.path.join(self.crew, CI.SHIPPED_LINEUPS_RECORD)
        recorded = json.loads(Path(rec_path).read_text(encoding="utf-8"))
        self.assertEqual(["design.json", "security.json"], sorted(recorded.keys()))

    def test_user_authored_non_blocked_lineup_supported(self):
        custom_path = Path(self.crew) / "lineups" / "docs-audit.json"
        custom_path.write_text(
            json.dumps(
                {
                    "name": "docs-audit",
                    "description": "Documentation auditor lineup",
                    "roles": [{"name": "auditor", "purpose": "Audits docs without mutating code."}],
                }
            ),
            encoding="utf-8",
        )
        listed = {entry["name"]: entry for entry in crew_lineup.list_lineups()}
        self.assertIn("docs-audit", listed)
        self.assertEqual("user", listed["docs-audit"]["source"])
        self.assertEqual(os.path.abspath(str(custom_path)), crew_lineup.find("docs-audit"))
        loaded = crew_lineup.load("docs-audit")
        self.assertEqual("docs-audit", loaded["name"])


if __name__ == "__main__":
    unittest.main()
