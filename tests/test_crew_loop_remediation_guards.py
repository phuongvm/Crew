#!/usr/bin/env python3
"""TDD tests for Layer 3 Task 3.1:
- shared_crew_home() across verdicts/, budget/<card>.json, and lessons.jsonl (preserving CREW-INV-2)
- Harmonized _verifier_allowed_write(args, *, card_body="") + Advisory A3 (delegate_task + read-only pytest/npm test; CREW-INV-5 preserved)
- Verifier-only hash-bound .crew/<card_id>/pins.json (load_card_pins + proof_env + proof_script_hashes)
- Intake Artifact: path validation + Advisory A4 (Pin env: parse & denylist validation at intake)
"""
from __future__ import annotations

import hashlib
import importlib.util
import json
import os
import shutil
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

REPO = Path(__file__).resolve().parents[1]
for _p in (str(REPO / "scripts"), str(REPO), str(REPO / "tests")):
    if _p not in sys.path:
        sys.path.insert(0, _p)

os.environ.setdefault("HERMES_BIN", os.path.join(tempfile.gettempdir(), "hermes-unit-test-stub"))

import contracts  # noqa: E402
import crew_card  # noqa: E402
import crew_safety  # noqa: E402
import crew_tools  # noqa: E402
import kernel_board  # noqa: E402


def _load_plugin():
    spec = importlib.util.spec_from_file_location("crew_plugin_t31_test", str(REPO / "__init__.py"))
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class SharedCrewHomeTests(unittest.TestCase):
    def setUp(self):
        self._env = dict(os.environ)
        self.root = Path(tempfile.mkdtemp(prefix="crew-shared-home-"))
        for prof in ("coder", "reviewer", "leader"):
            pdir = self.root / "profiles" / prof
            pdir.mkdir(parents=True, exist_ok=True)
            role = {"coder": "worker", "reviewer": "verifier", "leader": "coordinator"}[prof]
            (pdir / "config.yaml").write_text(f"crew:\n  role: {role}\n", encoding="utf-8")
        (self.root / "config.yaml").write_text("crew:\n  role: coordinator\n", encoding="utf-8")
        os.environ.pop("CREW_SHARED_HOME", None)
        os.environ.pop("HERMES_KANBAN_DB", None)
        os.environ.pop("KANBAN_DB", None)

    def tearDown(self):
        os.environ.clear()
        os.environ.update(self._env)
        shutil.rmtree(self.root, ignore_errors=True)

    def test_specialist_profiles_share_verdicts_budget_and_lessons_under_root_crew_home(self):
        expected_shared = os.path.normcase(os.path.abspath(str(self.root / "crew")))

        # Under @coder profile
        os.environ["HERMES_HOME"] = str(self.root / "profiles" / "coder")
        os.environ["HERMES_KANBAN_TASK"] = "t_abc12345"
        self.assertEqual(os.path.normcase(os.path.abspath(crew_card.shared_crew_home())), expected_shared)
        plug_coder = _load_plugin()
        self.assertEqual(os.path.normcase(os.path.abspath(plug_coder.shared_crew_home())), expected_shared)
        self.assertEqual(
            os.path.normcase(os.path.abspath(plug_coder._budget_file("t_abc12345"))),
            os.path.normcase(os.path.abspath(str(self.root / "crew" / "budget" / "t_abc12345.json"))),
        )
        plug_coder._card_budget = lambda _c: 500000
        plug_coder.crew_budget_account({"total_tokens": 12000, "input_tokens": 10000, "output_tokens": 2000})
        crew_card.record_verdict("t_abc12345", "pytest -q", 0, "1 passed", 0.25, by="coder")
        res_lesson = json.loads(crew_tools.crew_lesson({"role": "worker", "text": "Always check exit codes"}))
        self.assertNotIn("error", res_lesson)

        # Under @reviewer profile: sees shared verdict, shared budget, and shared lessons.jsonl
        os.environ["HERMES_HOME"] = str(self.root / "profiles" / "reviewer")
        plug_rev = _load_plugin()
        self.assertEqual(plug_rev._budget_used("t_abc12345"), 12000)
        self.assertEqual(crew_card.spent_tokens("t_abc12345"), 12000)
        self.assertTrue((self.root / "crew" / "verdicts" / "t_abc12345.jsonl").is_file())
        self.assertFalse((self.root / "profiles" / "coder" / "crew" / "verdicts" / "t_abc12345.jsonl").exists())

        lessons_jsonl = Path(crew_card.lessons_path())
        self.assertEqual(
            os.path.normcase(os.path.abspath(str(lessons_jsonl))),
            os.path.normcase(os.path.abspath(str(self.root / "crew" / "lessons.jsonl"))),
        )
        self.assertTrue(lessons_jsonl.is_file())
        entries = [json.loads(ln) for ln in lessons_jsonl.read_text(encoding="utf-8").splitlines() if ln.strip()]
        self.assertTrue(any("Always check exit codes" in e.get("text", "") for e in entries))

        # Transition fallback: legacy profile-local verdict is still read transparently
        legacy_dir = self.root / "profiles" / "reviewer" / "crew" / "verdicts"
        legacy_dir.mkdir(parents=True, exist_ok=True)
        (legacy_dir / "t_abc12345.jsonl").write_text(
            json.dumps({"ts": 9999999999.0, "card": "t_abc12345", "by": "reviewer", "command": "pytest -q", "rc": 0, "verdict": "PASS"})
            + "\n",
            encoding="utf-8",
        )
        merged = crew_card.all_verdicts("t_abc12345")
        self.assertEqual([v["by"] for v in merged], ["coder", "reviewer"])

        # CREW-INV-2 preserved: kanban_db() remains the single board resolver
        db_file = self.root / "kanban.db"
        sqlite3.connect(str(db_file)).close()
        with mock.patch.object(crew_card, "_hermes_kanban_db_path", return_value=None):
            self.assertEqual(
                os.path.normcase(os.path.abspath(crew_card.kanban_db())),
                os.path.normcase(os.path.abspath(str(db_file))),
            )

    def test_crew_shared_home_env_override_honored_without_moving_kanban_db(self):
        override = self.root / "custom-shared-crew"
        os.environ["HERMES_HOME"] = str(self.root / "profiles" / "coder")
        os.environ["CREW_SHARED_HOME"] = str(override)
        self.assertEqual(
            os.path.normcase(os.path.abspath(crew_card.shared_crew_home())),
            os.path.normcase(os.path.abspath(str(override))),
        )
        plug = _load_plugin()
        self.assertEqual(
            os.path.normcase(os.path.abspath(plug._budget_file("t_9999"))),
            os.path.normcase(os.path.abspath(str(override / "budget" / "t_9999.json"))),
        )
        self.assertEqual(
            os.path.normcase(os.path.abspath(crew_card.verdict_path("t_9999"))),
            os.path.normcase(os.path.abspath(str(override / "verdicts" / "t_9999.jsonl"))),
        )
        self.assertEqual(
            os.path.normcase(os.path.abspath(crew_card.lessons_path())),
            os.path.normcase(os.path.abspath(str(override / "lessons.jsonl"))),
        )


class VerifierWriteAndDelegationFenceTests(unittest.TestCase):
    def setUp(self):
        self._env = dict(os.environ)
        self.tmp = Path(tempfile.mkdtemp(prefix="crew-verifier-fence-"))
        self.rev_home = self.tmp / "profiles" / "reviewer"
        self.rev_home.mkdir(parents=True, exist_ok=True)
        (self.rev_home / "config.yaml").write_text("crew:\n  role: verifier\n", encoding="utf-8")
        os.environ["HERMES_HOME"] = str(self.rev_home)
        self.kb, self.conn, self.db = kernel_board.open_board(str(self.tmp))
        self.card_body = (
            "Role: verifier\n"
            "Verify: agent\n"
            "Coordinator: leader/s1\n"
            "Budget: 400000 tokens\n\n"
            "GOAL: Audit change\n"
            "Artifact: docs/qa/audit-notes.md, src/sneaky.py, pyproject.toml\n"
            f"Lands at: {self.tmp.as_posix()}\n"
            "For: commander\n"
            "Done when: findings written\n"
            "proof command: true\n"
        )
        self.card_id = kernel_board.add_card(self.conn, status="running", body=self.card_body, assignee="reviewer")
        os.environ["HERMES_KANBAN_TASK"] = self.card_id
        self.plug = _load_plugin()

    def tearDown(self):
        self.conn.close()
        os.environ.clear()
        os.environ.update(self._env)
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_verifier_permits_reviews_receipts_agent_share_delegate_task_and_readonly_tests(self):
        # Advisory A3: delegate_task allowed in verifier lane
        self.assertNotIn("delegate_task", self.plug.VERIFIER_BLOCKED_TOOLS)
        self.assertIsNone(
            self.plug.crew_tool_guard(
                tool_name="delegate_task",
                args={"tasks": [{"prompt": "Axis 1 review"}]},
            )
        )
        # Advisory A3: read-only pytest and npm test allowed in terminal
        for cmd in (
            "pytest -p no:cacheprovider tests/test_foo.py -q",
            "python -m pytest -q",
            "npm test",
            "npm run test",
        ):
            with self.subTest(cmd=cmd):
                self.assertIsNone(self.plug.crew_tool_guard(tool_name="terminal", args={"command": cmd}))

        # Allowed write_file / patch targets
        allowed_paths = [
            ".crew/check.py",
            f"{self.tmp.as_posix()}/.crew/{self.card_id}/pins.json",
            "openspec/changes/foo/reviews/findings-v1.md",
            "openspec/changes/foo/reviews/review-axis1.md",
            "target/approved-receipts/manifest.json",
            "sub/agent_share.md",
            "agent_share.md",
            "docs/qa/audit-notes.md",  # safe card-declared Artifact: path
            f"{self.tmp.as_posix()}/docs/qa/audit-notes.md",
        ]
        for path in allowed_paths:
            with self.subTest(path=path):
                self.assertTrue(
                    self.plug._verifier_allowed_write({"path": path, "content": "# ok\n"}, card_body=self.card_body),
                    f"Expected allowed path: {path}",
                )
                self.assertIsNone(
                    self.plug.crew_tool_guard(tool_name="write_file", args={"path": path, "content": "# ok\n"})
                )

    def test_verifier_blocks_source_manifests_openspec_plans_traversal_board_sql_and_mutating_npm(self):
        blocked_paths = [
            "src/sneaky.py",  # blocked even though listed in Artifact:!
            "pyproject.toml",  # blocked even though listed in Artifact:!
            "package.json",
            "pnpm-lock.yaml",
            "uv.lock",
            "Cargo.toml",
            "Dockerfile",
            "Dockerfile.prod",
            ".github/workflows/ci.yml",
            "openspec/specs/auth/spec.md",
            "openspec/changes/foo/proposal.md",
            "openspec/changes/foo/design.md",
            "openspec/changes/foo/tasks.md",
            "openspec/changes/foo/specs/cap/spec.md",
            "config.yaml",
            "profiles/reviewer/config.yaml",
            "openspec/changes/foo/reviews/../../tasks.md",
            "../.crew/escape.py",
            "unlisted/random.md",
        ]
        for path in blocked_paths:
            with self.subTest(path=path):
                self.assertFalse(
                    self.plug._verifier_allowed_write({"path": path, "content": "x"}, card_body=self.card_body),
                    f"Expected blocked path: {path}",
                )
                verdict = self.plug.crew_tool_guard(tool_name="write_file", args={"path": path, "content": "x"})
                self.assertEqual((verdict or {}).get("action"), "block", f"Expected block for {path}")

        # BOARD_WRITE_FILE_RX SQL mutation blocked even inside .crew/ or reviews/
        sql_verdict = self.plug.crew_tool_guard(
            tool_name="write_file",
            args={
                "path": "openspec/changes/foo/reviews/findings-v1.md",
                "content": "INSERT INTO task_events VALUES (1, 'x');",
            },
        )
        self.assertEqual((sql_verdict or {}).get("action"), "block")

        # Multi-file patch where one file is allowed and one is source -> blocked!
        mixed_patch = (
            "*** Begin Patch\n"
            "*** Update File: openspec/changes/foo/reviews/findings-v1.md\n"
            "@@\n-old\n+new\n"
            "*** Update File: src/app.py\n"
            "@@\n-a\n+b\n"
            "*** End Patch\n"
        )
        self.assertFalse(self.plug._verifier_allowed_write({"patch": mixed_patch}, card_body=self.card_body))

        # Mutating npm commands remain blocked in terminal
        for bad_cmd in ("npm install evil-pkg", "npm publish", "pytest -q > out.txt"):
            with self.subTest(bad_cmd=bad_cmd):
                verdict = self.plug.crew_tool_guard(tool_name="terminal", args={"command": bad_cmd})
                self.assertEqual((verdict or {}).get("action"), "block")

        # CREW-INV-5 preserved: _create_guard skips when HERMES_KANBAN_TASK or parents is present
        self.assertIsNone(self.plug._create_guard({"parents": ["t_parent"]}, "S", "T"))


class VerifierPinsAndIntakeValidationTests(unittest.TestCase):
    def setUp(self):
        self._env = dict(os.environ)
        self.tmp = Path(tempfile.mkdtemp(prefix="crew-pins-intake-"))
        self.workspace = self.tmp / "ws"
        self.workspace.mkdir(parents=True, exist_ok=True)
        os.environ["HERMES_HOME"] = str(self.tmp / "home")
        (self.tmp / "home").mkdir(parents=True, exist_ok=True)
        self.kb, self.conn, self.db = kernel_board.open_board(str(self.tmp / "home"))
        crew_safety._hermes()
        try:
            p = mock.patch("tools.tirith_security.check_command_security", return_value={"action": "allow"})
            p.start()
            self.addCleanup(p.stop)
        except (ImportError, AttributeError):
            pass

    def tearDown(self):
        self.conn.close()
        os.environ.clear()
        os.environ.update(self._env)
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_card_pins_injects_sha256_rejects_hijack_and_secrets_and_binds_hash(self):
        card_id = "t_54fa22e9"
        body = (
            "Role: worker\n"
            "Verify: independent\n"
            "Coordinator: leader/s1\n"
            "Budget: 300000 tokens\n"
            "Pin env: CUSTOM_RELEASE_LABEL\n\n"
            "GOAL: Verify receipts\n"
            "Artifact: src/out.txt\n"
            f"Lands at: {self.workspace.as_posix()}\n"
            "For: commander\n"
            "Done when: pin verified\n"
            "proof command: true\n"
        )
        py_posix = sys.executable.replace("\\", "/")
        proof_cmd = (
            f'"{py_posix}" -c "import json, os; print(json.dumps({{'
            "'sha': os.environ.get('BUZZ_CREW_RECEIPTS_SHA256'), "
            "'custom': os.environ.get('CUSTOM_RELEASE_LABEL'), "
            "'ld': os.environ.get('LD_LIBRARY_PATH'), "
            "'node': os.environ.get('NODE_PATH'), "
            "'hk': os.environ.get('HERMES_KANBAN_TASK_ID'), "
            "'oai': os.environ.get('OPENAI_API_KEY'), "
            "'bad_suffix': os.environ.get('FOO_BAR_PATH')"
            '}))"'
        )
        created_id = kernel_board.add_card(self.conn, status="ready", body=body, title="pin test", assignee="reviewer")
        self.conn.execute("update tasks set id = ? where id = ?", (card_id, created_id))
        self.conn.execute("update task_events set task_id = ? where task_id = ?", (card_id, created_id))
        self.conn.commit()
        crew_card.record_origin(
            card_id,
            env={"origin": "", "session": "s1"},
            proof_cmd=proof_cmd,
            pin_env=["CUSTOM_RELEASE_LABEL"],
        )

        pins_file = self.workspace / ".crew" / card_id / "pins.json"
        pins_file.parent.mkdir(parents=True, exist_ok=True)
        digest = "a" * 64
        pins_payload = {
            "BUZZ_CREW_RECEIPTS_SHA256": digest,
            "CUSTOM_RELEASE_LABEL": "rel-2026-12",
            "LD_LIBRARY_PATH": "/evil",
            "NODE_PATH": "/evil",
            "HERMES_KANBAN_TASK_ID": "t_fake",
            "OPENAI_API_KEY": "sk-bad",
            "FOO_BAR_PATH": "/unapproved",
        }
        pins_bytes = json.dumps(pins_payload, indent=2).encode("utf-8")
        pins_file.write_bytes(pins_bytes)
        expected_pins_sha = hashlib.sha256(pins_bytes).hexdigest()

        # Direct proof_env(card_id="t_54fa22e9") call per spec scenario
        env = crew_safety.proof_env(card_id=card_id)
        self.assertEqual(env.get("BUZZ_CREW_RECEIPTS_SHA256"), digest)
        self.assertEqual(env.get("CUSTOM_RELEASE_LABEL"), "rel-2026-12")
        self.assertNotIn("LD_LIBRARY_PATH", env)
        self.assertNotIn("NODE_PATH", env)
        self.assertNotIn("HERMES_KANBAN_TASK_ID", env)
        self.assertNotIn("OPENAI_API_KEY", env)
        self.assertNotIn("FOO_BAR_PATH", env)

        # Run proof: binds pins.json SHA-256 into proof_script_hashes
        res = crew_safety.run_proof(proof_cmd, cwd=str(self.workspace), timeout=15, mode="brave", card=card_id)
        self.assertEqual((0, ""), (res.rc, res.blocked), res.out)
        child_seen = json.loads(res.out.strip().splitlines()[-1])
        self.assertEqual(child_seen["sha"], digest)
        self.assertEqual(child_seen["custom"], "rel-2026-12")
        self.assertIsNone(child_seen["ld"])
        self.assertIsNone(child_seen["node"])
        self.assertIsNone(child_seen["hk"])
        self.assertIsNone(child_seen["oai"])
        self.assertIsNone(child_seen["bad_suffix"])

        recorded_hashes = crew_card.proof_script_hashes(card_id)
        self.assertIn(expected_pins_sha, recorded_hashes.values())

        # Post-run tampering with pins.json is blocked by hash binding
        pins_file.write_text(json.dumps({"BUZZ_CREW_RECEIPTS_SHA256": "b" * 64}), encoding="utf-8")
        tampered = crew_safety.run_proof(proof_cmd, cwd=str(self.workspace), timeout=15, mode="brave", card=card_id)
        self.assertEqual(crew_safety.BLOCKED_RC, tampered.rc)
        self.assertTrue(crew_safety.is_script_block(tampered.blocked), tampered.blocked)

        # Writer attempt to create or modify .crew/<card>/pins.json is blocked by crew_tool_guard
        worker_home = self.tmp / "home" / "profiles" / "coder"
        worker_home.mkdir(parents=True, exist_ok=True)
        (worker_home / "config.yaml").write_text("crew:\n  role: worker\n", encoding="utf-8")
        with mock.patch.dict(os.environ, {"HERMES_HOME": str(worker_home), "HERMES_KANBAN_TASK": card_id}):
            w_plug = _load_plugin()
            blocked_w = w_plug.crew_tool_guard(
                tool_name="write_file",
                args={"path": pins_file.as_posix(), "content": "{}"},
            )
            self.assertEqual((blocked_w or {}).get("action"), "block")

    def test_intake_rejects_prose_only_artifact_normalizes_multipath_and_validates_pin_env(self):
        base_card = {
            "role": "worker",
            "goal": "Implement parser",
            "lands": "O:/workspaces/.worktrees/wt-demo",
            "audience": "commander",
            "done_when": "tests pass",
            "proof_cmd": "pytest -q",
        }
        for bad_role in ("worker", "verifier"):
            for prose in (
                "plain narrative prose without any path token",
                "workspace changes",
                "command output, file readback, page state",
                "none",
            ):
                with self.subTest(role=bad_role, prose=prose):
                    with self.assertRaises(ValueError) as ctx_err:
                        crew_card.prepare_contract(dict(base_card, role=bad_role, artifact=prose))
                    self.assertIn("Artifact", str(ctx_err.exception))
                    with self.assertRaises(ValueError):
                        contracts.prepare_contract_model(dict(base_card, role=bad_role, artifact=prose))

        # Content role allows descriptive prose
        content_ok = crew_card.prepare_contract(
            dict(base_card, role="content", artifact="rendered executive briefing plus raw notes")
        )
        self.assertEqual(content_ok["role"], "content")

        # Multi-path comma / pipe strings accepted and normalized
        multi = crew_card.prepare_contract(
            dict(base_card, artifact="`src/parser.py` (core) | tests/test_parser.py, docs/guide.md")
        )
        self.assertEqual(multi["artifact"], "src/parser.py, tests/test_parser.py, docs/guide.md")

        multi_model = contracts.prepare_contract_model(
            dict(base_card, artifact="src/a.py | src/b.py")
        )
        self.assertEqual(multi_model.artifact, "src/a.py, src/b.py")

        # Advisory A4: Pin env: parse & denylist validation at intake
        for bad_pin in ("OPENAI_API_KEY", "LD_LIBRARY_PATH", "HERMES_KANBAN_TASK_ID", "PATH", "MY_SECRET_VAL", "bad-lower"):
            with self.subTest(bad_pin=bad_pin):
                with self.assertRaises(ValueError) as ctx_pin:
                    crew_card.prepare_contract(dict(base_card, artifact="src/a.py", pin_env=bad_pin))
                self.assertIn("Pin env", str(ctx_pin.exception))
                with self.assertRaises(ValueError):
                    contracts.prepare_contract_model(dict(base_card, artifact="src/a.py", pin_env=bad_pin))

        good_pin = crew_card.prepare_contract(
            dict(base_card, artifact="src/a.py", pin_env="BUZZ_CREW_RECEIPTS_SHA256 | APP_RELEASE_TAG")
        )
        self.assertEqual(good_pin["pin_env"], "BUZZ_CREW_RECEIPTS_SHA256, APP_RELEASE_TAG")
        rendered = crew_card.render_body(good_pin)
        self.assertIn("Pin env: BUZZ_CREW_RECEIPTS_SHA256, APP_RELEASE_TAG", rendered)
        reparsed = crew_card.parse_contract(rendered)
        self.assertEqual(reparsed["pin_env"], "BUZZ_CREW_RECEIPTS_SHA256, APP_RELEASE_TAG")
        model_parsed = contracts.parse_markdown_card(rendered)
        self.assertEqual(model_parsed.pin_env, "BUZZ_CREW_RECEIPTS_SHA256, APP_RELEASE_TAG")


if __name__ == "__main__":
    unittest.main()
