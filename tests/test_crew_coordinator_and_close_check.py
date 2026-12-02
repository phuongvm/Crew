#!/usr/bin/env python3
"""TDD tests for Layer 3 Task 3.2:
- crew_card.script_hashes_intact()
- crew_coordinator rescope rewriting Artifact:/Budget:, invoking `nerve amend --from-card` via explicit Nerve plugin
  PYTHONPATH/HERMES_HOME env with non-silent escalation, and preserving proof_change_ask -> ask_owner on proof_cmd changes
- crew_coordinator audit_proof skipping leader re-run on uses_verifier_lane (independent|dual|agent) cards when
  script_hashes_intact() passes, while catching tampered scripts/pins and still auditing Verify: proof
- crew_card.close_check evaluating latest eligible closer verdict with ignored_non_closer_verdict diagnostic
"""
from __future__ import annotations

import hashlib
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

import crew_card  # noqa: E402
import crew_coordinator as cc  # noqa: E402
import crew_proc  # noqa: E402
import crew_safety  # noqa: E402
import kernel_board as K  # noqa: E402


class ScriptHashesIntactAndAuditProofTests(unittest.TestCase):
    def setUp(self):
        self._env = dict(os.environ)
        self.tmp = Path(tempfile.mkdtemp(prefix="crew-t32-audit-"))
        self.home = self.tmp / "home"
        self.ws = self.tmp / "ws"
        self.home.mkdir(parents=True, exist_ok=True)
        self.ws.mkdir(parents=True, exist_ok=True)
        for prof in ("leader", "coder", "reviewer"):
            pdir = self.home / "profiles" / prof
            pdir.mkdir(parents=True, exist_ok=True)
            (pdir / "config.yaml").write_text("plugins:\n  enabled: [crew]\n", encoding="utf-8")
        os.environ["HERMES_HOME"] = str(self.home)
        self.kb, self.conn, self.db = K.open_board(str(self.home))
        self.cli = K.kernel_cli(self.db)
        self._patches = [
            mock.patch.object(crew_card.subprocess, "run", self.cli),
            mock.patch.object(cc, "kanban", side_effect=self._fake_kanban),
        ]
        for p in self._patches:
            p.start()
        self.comments: list[tuple] = []

    def tearDown(self):
        for p in reversed(self._patches):
            p.stop()
        self.conn.close()
        os.environ.clear()
        os.environ.update(self._env)
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _fake_kanban(self, *args, **_kw):
        self.comments.append(args)
        if args and args[0] == "comment":
            return 0, "ok"
        res = self.cli(["hermes", "kanban", *args])
        return res.returncode, res.stdout

    def _seed_completed_card(self, verify: str, proof_cmd: str, role: str = "worker") -> tuple[str, dict]:
        body = (
            f"Role: {role}\n"
            f"Verify: {verify}\n"
            "Coordinator: leader/s1\n"
            "Budget: 300000 tokens\n\n"
            "GOAL: Build module\n"
            "Artifact: src/mod.py\n"
            f"Lands at: {self.ws.as_posix()}\n"
            "For: commander\n"
            "Done when: verified\n"
            f"proof command: {proof_cmd}\n"
        )
        cid = K.add_card(self.conn, status="ready", body=body, assignee="coder")
        crew_card.record_origin(cid, env={"origin": "", "session": "s1"}, proof_cmd=proof_cmd)
        self.kb.claim_task(self.conn, cid, claimer="coder")
        if verify in ("independent", "dual"):
            self.kb.request_review(self.conn, cid, summary="ready", reviewer="reviewer")
            self.kb.claim_review_task(self.conn, cid, claimer="reviewer")
            crew_card.record_verdict(cid, proof_cmd, 0, "PASS", 0.1, by="reviewer")
        else:
            crew_card.record_verdict(cid, proof_cmd, 0, "PASS", 0.1, by="coder")
        self.kb.complete_task(self.conn, cid, result="done", summary="done")
        ev = [
            dict(r)
            for r in self.conn.execute(
                "select id, task_id, kind, payload, created_at from task_events where task_id = ? and kind = 'completed'",
                (cid,),
            )
        ][-1]
        return cid, ev

    def test_audit_proof_skips_intact_verifier_pass_catches_tampering_and_audits_proof_mode(self):
        script = self.ws / ".crew" / "t_check" / "verify.py"
        script.parent.mkdir(parents=True, exist_ok=True)
        script.write_text("import sys\nsys.exit(0)\n", encoding="utf-8")
        py_posix = sys.executable.replace("\\", "/")
        cmd = f'"{py_posix}" "{script.as_posix()}"'

        # 1. Verify: independent with intact script + pins.json -> skips leader re-run!
        cid, ev = self._seed_completed_card("independent", cmd)
        pins_file = self.ws / ".crew" / cid / "pins.json"
        pins_file.parent.mkdir(parents=True, exist_ok=True)
        pins_bytes = b'{"BUZZ_CREW_RECEIPTS_SHA256": "' + (b"f" * 64) + b'"}\n'
        pins_file.write_bytes(pins_bytes)
        crew_card.record_script_hashes(
            cid,
            crew_safety.script_hashes(cmd, card_id=cid, cwd=str(self.ws)),
            by="verifier",
        )
        self.assertEqual(crew_card.script_hashes_intact(cid, cmd=cmd, cwd=str(self.ws)), (True, ""))

        ctx = cc.Ctx(self.db, None, dry=False, say=lambda *_: None)
        with mock.patch.object(cc, "run_verdict", side_effect=AssertionError("leader must NOT re-run proof")):
            res = cc.handle_card(ctx, cid, [ev])
        self.assertEqual(res["action"], "audit pass")
        self.assertIn("script and pin hashes intact", res["detail"])

        # 2. Verify: dual with tampered pins.json -> script_hashes_intact fails and audit_proof detects tampering!
        cid_tamper, ev_tamper = self._seed_completed_card("dual", cmd)
        pins_tamper = self.ws / ".crew" / cid_tamper / "pins.json"
        pins_tamper.parent.mkdir(parents=True, exist_ok=True)
        pins_tamper.write_bytes(pins_bytes)
        crew_card.record_script_hashes(
            cid_tamper,
            crew_safety.script_hashes(cmd, card_id=cid_tamper, cwd=str(self.ws)),
            by="verifier",
        )
        pins_tamper.write_text('{"BUZZ_CREW_RECEIPTS_SHA256": "' + ("0" * 64) + '"}\n', encoding="utf-8")
        intact, reason = crew_card.script_hashes_intact(cid_tamper, cmd=cmd, cwd=str(self.ws))
        self.assertFalse(intact)
        self.assertEqual(reason, "script_or_pins_hash_drifted")

        with mock.patch.object(cc, "open_audit_followup", return_value={"id": "t_followup1"}) as m_follow:
            res_tamper = cc.handle_card(ctx, cid_tamper, [ev_tamper])
        self.assertIn("audit fail", res_tamper["action"])
        m_follow.assert_called_once()

        # 3. Pending script authorization also causes script_hashes_intact to return False
        crew_card.authorize_script_revision(cid, "needs verifier update")
        self.assertEqual(
            crew_card.script_hashes_intact(cid, cmd=cmd, cwd=str(self.ws)),
            (False, "pending_script_authorization"),
        )

        # 4. Verify: proof (writer-only) STILL runs coordinator re-audit via run_verdict!
        cid_proof, ev_proof = self._seed_completed_card("proof", "pytest -q")
        with mock.patch.object(cc, "run_verdict", return_value=(0, "1 passed")) as m_rv:
            res_proof = cc.handle_card(ctx, cid_proof, [ev_proof])
        self.assertEqual(res_proof["action"], "audit pass")
        m_rv.assert_called_once()


class CloseCheckEligibleCloserTests(unittest.TestCase):
    def setUp(self):
        self._env = dict(os.environ)
        self.tmp = Path(tempfile.mkdtemp(prefix="crew-t32-close-"))
        os.environ["HERMES_HOME"] = str(self.tmp)
        for prof in ("leader", "coder", "reviewer"):
            pdir = self.tmp / "profiles" / prof
            pdir.mkdir(parents=True, exist_ok=True)
            (pdir / "config.yaml").write_text("plugins:\n  enabled: [crew]\n", encoding="utf-8")
        self.kb, self.conn, self.db = K.open_board(str(self.tmp))

    def tearDown(self):
        self.conn.close()
        os.environ.clear()
        os.environ.update(self._env)
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_stray_non_closer_verdict_ignored_with_diagnostic_while_closer_fail_still_blocks(self):
        cmd = "pytest tests/test_mod.py -q"
        body = (
            "Role: worker\n"
            "Verify: dual\n"
            "Coordinator: leader/s1\n"
            "Budget: 300000 tokens\n\n"
            "GOAL: Close check test\n"
            "Artifact: src/mod.py\n"
            f"Lands at: {self.tmp.as_posix()}\n"
            "For: commander\n"
            "Done when: tests pass\n"
            f"proof command: {cmd}\n"
        )
        cid = K.add_card(self.conn, status="review", body=body, assignee="reviewer")
        crew_card.record_origin(cid, env={"origin": "", "session": "s1"}, proof_cmd=cmd)
        crew_card.record_verdict(cid, cmd, 0, "ok", 0.1, by="reviewer")
        # Stray @default FAIL after eligible @reviewer PASS
        crew_card.record_verdict(cid, cmd, 1, "stray fail", 0.1, by="default")

        ok, why = crew_card.close_check(cid, body)
        self.assertTrue(ok, why)
        self.assertEqual(why, "PASS by reviewer")

        diag_rows = self.conn.execute(
            "select payload from task_events where task_id = ? and kind = 'ignored_non_closer_verdict'",
            (cid,),
        ).fetchall()
        self.assertEqual(len(diag_rows), 1)
        diag = json.loads(diag_rows[0][0])
        self.assertEqual(diag["by"], "default")
        self.assertEqual(diag["verdict"], "FAIL")

        # Subsequent FAIL by an eligible closer (@reviewer) MUST reject closure!
        crew_card.record_verdict(cid, cmd, 1, "real reviewer fail", 0.1, by="reviewer")
        ok2, why2 = crew_card.close_check(cid, body)
        self.assertFalse(ok2)
        self.assertIn("FAIL", why2)


class CoordinatorRescopeAndNerveAmendTests(unittest.TestCase):
    def setUp(self):
        self._env = dict(os.environ)
        self.tmp = Path(tempfile.mkdtemp(prefix="crew-t32-rescope-"))
        self.home = self.tmp / "home"
        self.home.mkdir(parents=True, exist_ok=True)
        for prof in ("leader", "coder", "reviewer"):
            pdir = self.home / "profiles" / prof
            pdir.mkdir(parents=True, exist_ok=True)
            (pdir / "config.yaml").write_text("plugins:\n  enabled: [crew]\n", encoding="utf-8")
        os.environ["HERMES_HOME"] = str(self.home)
        self.kb, self.conn, self.db = K.open_board(str(self.home))
        self.cli = K.kernel_cli(self.db)
        self.comments: list[tuple] = []
        self._patches = [
            mock.patch.object(crew_card.subprocess, "run", self.cli),
            mock.patch.object(cc, "kanban", side_effect=self._fake_kanban),
        ]
        for p in self._patches:
            p.start()

    def tearDown(self):
        for p in reversed(self._patches):
            p.stop()
        self.conn.close()
        os.environ.clear()
        os.environ.update(self._env)
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _fake_kanban(self, *args, **_kw):
        self.comments.append(args)
        if args and args[0] == "comment":
            return 0, "ok"
        res = self.cli(["hermes", "kanban", *args])
        return res.returncode, res.stdout

    def _make_blocked_card(self, proof_cmd: str = "pytest -q") -> tuple[str, dict]:
        body = (
            "Role: worker\n"
            "Verify: dual\n"
            "Coordinator: leader/s1\n"
            "Budget: 300000 tokens\n\n"
            "GOAL: Initial goal\n"
            "Artifact: src/old.py\n"
            f"Lands at: {self.tmp.as_posix()}\n"
            "For: commander\n"
            "Done when: old criterion\n"
            f"proof command: {proof_cmd}\n"
        )
        cid = K.add_card(self.conn, status="blocked", body=body, assignee="coder")
        crew_card.record_origin(cid, env={"origin": "", "session": "s1"}, proof_cmd=proof_cmd)
        ev = [
            dict(r)
            for r in self.conn.execute(
                "select id, task_id, kind, payload, created_at from task_events where task_id = ? and kind = 'blocked'",
                (cid,),
            )
        ][-1]
        return cid, ev

    def test_rescope_rewrites_artifact_and_budget_and_syncs_nerve_amend(self):
        nerve_dir = self.home / "plugins" / "nerve" / "hermes_nerve"
        nerve_dir.mkdir(parents=True, exist_ok=True)
        (nerve_dir / "__init__.py").write_text("", encoding="utf-8")
        (nerve_dir / "cli.py").write_text("", encoding="utf-8")

        cid, ev = self._make_blocked_card()
        seen_bounded: list[tuple] = []

        def fake_bounded(cmd, *, timeout_s=60.0, max_stream_bytes=65536, cwd=None, env=None):
            seen_bounded.append((cmd, env))
            return crew_proc.BoundedResult(
                0,
                json.dumps({"ok": True, "amended": True, "task_id": cid}),
                "",
                False,
                0.05,
                "crew-test",
            )

        dec_json = json.dumps({
            "decision": "rescope",
            "artifact": "src/new_mod.py, tests/test_new_mod.py",
            "budget": 600000,
            "done_when": "new criterion passes",
            "fix": "target src/new_mod.py with 600k budget",
        })
        ctx = cc.Ctx(self.db, "crew", dry=False, decider=lambda _c, _p: (dec_json, 0), say=lambda *_: None)
        with mock.patch.object(cc.crew_proc, "run_bounded", side_effect=fake_bounded):
            out = cc.handle_card(ctx, cid, [ev])

        self.assertEqual(out["action"], "rescope", out)
        task = self.kb.get_task(self.conn, cid)
        self.assertEqual(task.status, "ready")
        self.assertIn("Artifact: src/new_mod.py, tests/test_new_mod.py", task.body)
        self.assertIn("Budget: 600000 tokens", task.body)
        self.assertIn("Done when: new criterion passes", task.body)

        self.assertEqual(len(seen_bounded), 1)
        cmd_argv, env_used = seen_bounded[0]
        self.assertEqual(
            cmd_argv[2:],
            ["hermes_nerve.cli", "amend", "--task", cid, "--board", "crew", "--from-card", "--actor", "orchestrator", "--json"],
        )
        self.assertIn(os.path.normcase(os.path.realpath(str(self.home / "plugins" / "nerve"))), os.path.normcase(env_used["PYTHONPATH"]))
        self.assertEqual(os.path.normcase(os.path.abspath(env_used["HERMES_HOME"])), os.path.normcase(os.path.abspath(str(self.home))))

    def test_rescope_escalates_ask_owner_non_silently_when_nerve_amend_fails(self):
        nerve_dir = self.home / "plugins" / "nerve" / "hermes_nerve"
        nerve_dir.mkdir(parents=True, exist_ok=True)
        (nerve_dir / "__init__.py").write_text("", encoding="utf-8")
        (nerve_dir / "cli.py").write_text("", encoding="utf-8")

        cid, ev = self._make_blocked_card()
        dec_json = json.dumps({
            "decision": "rescope",
            "artifact": "src/new_mod.py",
            "budget": 450000,
        })
        ctx = cc.Ctx(self.db, "crew", dry=False, decider=lambda _c, _p: (dec_json, 0), say=lambda *_: None)
        fail_res = crew_proc.BoundedResult(1, '{"ok": false, "error": "db locked"}', "", False, 0.05, "crew-test")
        with mock.patch.object(cc.crew_proc, "run_bounded", return_value=fail_res):
            out = cc.handle_card(ctx, cid, [ev])

        self.assertEqual(out["action"], "ask_owner", out)
        self.assertEqual(self.kb.get_task(self.conn, cid).status, "blocked")
        amend_events = self.conn.execute(
            "select payload from task_events where task_id = ? and kind = 'nerve_amend'",
            (cid,),
        ).fetchall()
        self.assertEqual(len(amend_events), 1)
        self.assertFalse(json.loads(amend_events[0][0])["ok"])
        self.assertTrue(any(c[0] == "comment" and "nerve amend" in c[2].lower() for c in self.comments))

    def test_rescope_preserves_proof_change_ask_to_ask_owner_without_self_confirming_snapshot(self):
        cid, ev = self._make_blocked_card(proof_cmd="pytest tests/old.py -q")
        dec_json = json.dumps({
            "decision": "rescope",
            "artifact": "src/new.py",
            "budget": 500000,
            "proof_cmd": "pytest tests/new.py -q",
            "why": "test file renamed",
        })
        ctx = cc.Ctx(self.db, "crew", dry=False, decider=lambda _c, _p: (dec_json, 0), say=lambda *_: None)
        out = cc.handle_card(ctx, cid, [ev])
        self.assertEqual(out["action"], "ask_owner", out)
        # Snapshot MUST remain the original owner-confirmed proof command!
        self.assertEqual(crew_card.close_proof_command(cid), "pytest tests/old.py -q")
        ask = crew_card.pending_proof_ask(cid)
        self.assertIsNotNone(ask)
        self.assertEqual(ask["kind"], "rescope")
        self.assertEqual(ask["proposed"], "pytest tests/new.py -q")


if __name__ == "__main__":
    unittest.main()
