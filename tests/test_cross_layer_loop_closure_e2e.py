#!/usr/bin/env python3
"""Task 4.3 Cross-Layer Loop-Closure End-to-End Test (incorporating Reviewer Advisory A6).

Proves full loop closure across all 3 isolated worktrees in a temporary `HERMES_HOME`:
  - Layer 1 Kanban (`wt-kanban-crew-auto-decompose-guard`): double transient block -> `triage` (`block_loop_detected`),
    and `auto_decompose_tick` / `decompose_task` / `specify_task` refuse with `0` aux-LLM calls and `0` child cards.
  - Layer 2 Nerve (`wt-nerve-crew-loop-remediation`): `ensure_kanban_binding` locks v1 DoD, Crew-safe
    `_nerve_review_handoff` sets local `REPLAN`, posts `[Nerve Budget Telemetry]` `kanban_comment`, and dispatches
    `kanban_block(kind="transient", reason="nerve-budget: ...")` (never `kanban_request_review` or `needs_input`),
    and real subprocess `nerve amend --from-card` locks superseding contract v2 after coordinator `rescope`.
  - Layer 3 Crew (`wt-crew-loop-remediation`): `crew_coordinator` `rescope` rewrites `Artifact:` + `Budget:` and exits
    `triage`; `crew_tool_guard` blocks writer `.crew/` writes while permitting verifier `pins.json`, `reviews/`,
    `delegate_task`, and read-only `pytest`/`npm test` (Advisory A3); `run_verdict` binds `pins.json` SHA-256 and
    strips hijack/secret keys; `close_check` ignores stray `@default` `FAIL` with `ignored_non_closer_verdict`;
    `audit_proof` verifies `script_hashes_intact` and skips `leader` re-run with `0` spurious follow-up cards.
"""
from __future__ import annotations

import gc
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
from typing import Any
from unittest import mock

# ---------------------------------------------------------------------------
# Reviewer Advisory A6: Explicit sibling worktree sys.path isolation & eviction
# Scoped strictly to setUpClass / addClassCleanup (zero collection-time mutation!)
# ---------------------------------------------------------------------------
WT_CREW = Path(__file__).resolve().parents[1]
WT_ROOT = WT_CREW.parent
WT_KANBAN = WT_ROOT / "wt-kanban-crew-auto-decompose-guard"
WT_NERVE = WT_ROOT / "wt-nerve-crew-loop-remediation"

_EVICT_PREFIXES = (
    "hermes_cli",
    "gateway",
    "hermes_constants",
    "hermes_nerve",
    "crew_card",
    "crew_coordinator",
    "crew_safety",
    "crew_proc",
    "crew_heal",
    "crew_handoff",
    "crew_notify",
    "crew_tools",
    "contracts",
    "openspec_gates",
)

# Populated in CrossLayerLoopClosureE2ETests.setUpClass and restored via addClassCleanup
contracts: Any = None
crew_card: Any = None
cc: Any = None
crew_safety: Any = None
openspec_gates: Any = None
kwd: Any = None
kb: Any = None
kbc: Any = None
kanban_decompose: Any = None
kanban_specify: Any = None
kanban_triage_guard: Any = None
hermes_nerve: Any = None
nerve_cli: Any = None
nerve_autobind: Any = None
nerve_hooks: Any = None
nerve_model: Any = None
nerve_runtime: Any = None
nerve_supervisor: Any = None


def _restore_cross_layer_process_state(
    saved_env: dict[str, str],
    saved_sys_path: list[str],
    saved_sys_modules: dict[str, Any],
) -> None:
    if nerve_runtime is not None:
        try:
            nerve_runtime.set_tool_dispatcher(None)
            nerve_runtime.set_supervisor_for_tests(None, enabled_value=False)
        except Exception:
            pass
    gc.collect()
    sys.modules.clear()
    sys.modules.update(saved_sys_modules)
    sys.path[:] = saved_sys_path
    os.environ.clear()
    os.environ.update(saved_env)


def _load_crew_plugin():
    spec = importlib.util.spec_from_file_location("crew_plugin_e2e", str(WT_CREW / "__init__.py"))
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class CrossLayerLoopClosureE2ETests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        if not WT_KANBAN.is_dir() or not WT_NERVE.is_dir():
            raise unittest.SkipTest(
                f"Cross-layer worktrees not present for Task 4.3 E2E: kanban={WT_KANBAN.exists()}, nerve={WT_NERVE.exists()}"
            )

        saved_env = dict(os.environ)
        saved_sys_path = list(sys.path)
        saved_sys_modules = dict(sys.modules)
        cls.addClassCleanup(_restore_cross_layer_process_state, saved_env, saved_sys_path, saved_sys_modules)

        os.environ["HERMES_GOVERNANCE_AUDIT_DISABLE"] = "1"
        os.environ["HERMES_AGENT_DIR"] = str(WT_KANBAN)
        os.environ["HERMES_AGENT_SRC"] = str(WT_KANBAN)
        os.environ["HERMES_NERVE_PLUGIN_DIR"] = str(WT_NERVE)
        os.environ.setdefault("HERMES_BIN", os.path.join(tempfile.gettempdir(), "hermes-e2e-stub"))

        for mod_name in list(sys.modules):
            if any(mod_name == p or mod_name.startswith(p + ".") for p in _EVICT_PREFIXES):
                sys.modules.pop(mod_name, None)

        for wt_path in (str(WT_KANBAN), str(WT_NERVE), str(WT_CREW), str(WT_CREW / "scripts")):
            while wt_path in sys.path:
                sys.path.remove(wt_path)
            sys.path.insert(0, wt_path)

        global contracts, crew_card, cc, crew_safety, openspec_gates
        global kwd, kb, kbc, kanban_decompose, kanban_specify, kanban_triage_guard
        global hermes_nerve, nerve_cli, nerve_autobind, nerve_hooks, nerve_model, nerve_runtime, nerve_supervisor

        import contracts as _contracts
        import crew_card as _crew_card
        import crew_coordinator as _cc
        import crew_safety as _crew_safety
        import openspec_gates as _openspec_gates
        from gateway import kanban_watchers_dispatcher as _kwd
        from hermes_cli import (
            kanban_db as _kb,
            kanban_db_connect as _kbc,
            kanban_decompose as _kanban_decompose,
            kanban_specify as _kanban_specify,
            kanban_triage_guard as _kanban_triage_guard,
        )
        import hermes_nerve as _hermes_nerve
        import hermes_nerve.cli as _nerve_cli
        from hermes_nerve.work import (
            autobind as _nerve_autobind,
            hooks as _nerve_hooks,
            nerve as _nerve_model,
            runtime as _nerve_runtime,
            supervisor as _nerve_supervisor,
        )

        contracts = _contracts
        crew_card = _crew_card
        cc = _cc
        crew_safety = _crew_safety
        openspec_gates = _openspec_gates
        kwd = _kwd
        kb = _kb
        kbc = _kbc
        kanban_decompose = _kanban_decompose
        kanban_specify = _kanban_specify
        kanban_triage_guard = _kanban_triage_guard
        hermes_nerve = _hermes_nerve
        nerve_cli = _nerve_cli
        nerve_autobind = _nerve_autobind
        nerve_hooks = _nerve_hooks
        nerve_model = _nerve_model
        nerve_runtime = _nerve_runtime
        nerve_supervisor = _nerve_supervisor

    def setUp(self):
        self._saved_env = dict(os.environ)
        self.tmp = Path(tempfile.mkdtemp(prefix="crew-nerve-kanban-e2e-"))
        self.home = self.tmp / "hermes_home"
        self.ws = self.tmp / "workspace"
        self.home.mkdir(parents=True, exist_ok=True)
        self.ws.mkdir(parents=True, exist_ok=True)

        # Provision isolated 7-profile structure with canonical crew.role
        profile_roles = {
            "default": "coordinator",
            "leader": "coordinator",
            "coder": "worker",
            "reviewer": "verifier",
            "qa": "verifier",
            "designer": "content",
            "researcher": "content",
        }
        for name, role in profile_roles.items():
            p_root = self.home if name == "default" else (self.home / "profiles" / name)
            p_root.mkdir(parents=True, exist_ok=True)
            (p_root / "config.yaml").write_text(
                f"plugins:\n  enabled:\n  - nerve\n  - crew\n  - openspec\ncrew:\n  role: {role}\n",
                encoding="utf-8",
            )

        os.environ["HERMES_HOME"] = str(self.home)
        os.environ["HERMES_GOVERNANCE_AUDIT_DISABLE"] = "1"
        os.environ["HERMES_AGENT_DIR"] = str(WT_KANBAN)
        os.environ["HERMES_AGENT_SRC"] = str(WT_KANBAN)
        os.environ["HERMES_NERVE_PLUGIN_DIR"] = str(WT_NERVE)
        os.environ.pop("HERMES_KANBAN_DB", None)
        os.environ.pop("KANBAN_DB", None)
        os.environ["HERMES_KANBAN_BOARD"] = "crew"

        # Create canonical `crew` board at <HERMES_HOME>/kanban/boards/crew/kanban.db
        crew_board_dir = self.home / "kanban" / "boards" / "crew"
        crew_board_dir.mkdir(parents=True, exist_ok=True)
        (crew_board_dir / "board.json").write_text(
            json.dumps({"slug": "crew", "name": "Crew Board"}), encoding="utf-8"
        )
        (self.home / "kanban" / "current").write_text("crew\n", encoding="utf-8")
        self.db_path = crew_board_dir / "kanban.db"
        self.conn = kbc.connect(board="crew")

        # Configure Nerve work supervision against isolated SQLite DB under self.home
        self.nerve_db_path = self.home / "nerve" / "work-supervision.sqlite3"
        nerve_runtime.configure(
            enabled=True,
            mode="enforce",
            store_path=str(self.nerve_db_path),
            reviewer="reviewer",
            auto_bind_kanban=True,
            headless_workers=True,
        )
        self.dispatched_tools: list[tuple[str, dict]] = []
        nerve_runtime.set_tool_dispatcher(self._dispatch_tool_to_board)

        self.crew_plugin = _load_crew_plugin()
        self.board_comments: list[tuple[str, str]] = []
        self._patches = [
            mock.patch.object(crew_card.subprocess, "run", side_effect=self._fake_hermes_kanban_subprocess),
            mock.patch.object(cc, "kanban", side_effect=self._fake_cc_kanban),
        ]
        for p in self._patches:
            p.start()

    def tearDown(self):
        for p in reversed(self._patches):
            p.stop()
        nerve_runtime.set_tool_dispatcher(None)
        nerve_runtime.set_supervisor_for_tests(None, enabled_value=False)
        try:
            self.conn.close()
        except Exception:
            pass
        gc.collect()
        os.environ.clear()
        os.environ.update(self._saved_env)
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _dispatch_tool_to_board(self, name: str, args: dict):
        self.dispatched_tools.append((name, dict(args)))
        tid = str(args.get("task_id") or args.get("card_id") or "")
        with kbc.connect_closing(board="crew") as c:
            if name == "kanban_comment":
                body = str(args.get("body") or args.get("comment") or "")
                self.board_comments.append((tid, body))
                kb._append_event(c, tid, "commented", {"body": body, "author": "nerve"})
                c.commit()
                return {"ok": True, "task_id": tid}
            if name == "kanban_block":
                ok = kb.block_task(
                    c,
                    tid,
                    reason=str(args.get("reason") or "blocked"),
                    kind=str(args.get("kind") or "transient"),
                )
                return {"ok": bool(ok), "task_id": tid}
            if name == "kanban_request_review":
                raise AssertionError("Nerve MUST NOT call kanban_request_review on Crew cards!")
        raise AssertionError(f"Unexpected Nerve tool dispatch: {name}({args})")

    def _fake_hermes_kanban_subprocess(self, argv, **_kw):
        from types import SimpleNamespace

        args = [str(a) for a in argv]
        rest = args[args.index("kanban") + 1 :] if "kanban" in args else args
        verb, cid = rest[0], rest[1]
        with kbc.connect_closing(board="crew") as c:
            if verb == "unblock":
                ok = kb.unblock_task(c, cid)
            elif verb == "edit":
                ok = kb.edit_task(c, cid, body=rest[rest.index("--body") + 1])
            elif verb == "block":
                kind = rest[rest.index("--kind") + 1] if "--kind" in rest else "needs_input"
                words = [w for i, w in enumerate(rest[2:], 2) if w != "--kind" and rest[i - 1] != "--kind"]
                ok = kb.block_task(c, cid, reason=" ".join(words), kind=kind)
            elif verb == "reopen-review":
                ok = kb.reopen_review_task(c, cid)
            elif verb == "set-model":
                model = rest[2] if len(rest) > 2 else None
                provider = rest[rest.index("--provider") + 1] if "--provider" in rest else None
                ok = kb.set_model_override(c, cid, model, provider=provider)
            elif verb == "archive":
                ok = kb.archive_task(c, cid)
            else:
                raise AssertionError(f"Unhandled hermes kanban verb in E2E stub: {verb!r}")
        return SimpleNamespace(returncode=0 if ok else 1, stdout="ok" if ok else "", stderr="" if ok else "refused")

    def _fake_cc_kanban(self, *args, **_kw):
        if args and args[0] == "comment":
            self.board_comments.append((str(args[1]), str(args[2])))
            return 0, "ok"
        res = self._fake_hermes_kanban_subprocess(["hermes", "kanban", *args])
        return res.returncode, res.stdout

    def test_advisory_a6_all_imported_modules_resolve_strictly_to_assigned_worktrees(self):
        kanban_mods = (kb, kbc, kanban_decompose, kanban_specify, kanban_triage_guard, kwd)
        for mod in kanban_mods:
            mod_path = Path(mod.__file__).resolve()
            self.assertTrue(
                mod_path.is_relative_to(WT_KANBAN.resolve()),
                f"Advisory A6 violation: {mod.__name__} loaded from {mod_path}, expected under {WT_KANBAN}",
            )

        nerve_mods = (hermes_nerve, nerve_cli, nerve_autobind, nerve_hooks, nerve_model, nerve_runtime, nerve_supervisor)
        for mod in nerve_mods:
            mod_path = Path(mod.__file__).resolve()
            self.assertTrue(
                mod_path.is_relative_to(WT_NERVE.resolve()),
                f"Advisory A6 violation: {mod.__name__} loaded from {mod_path}, expected under {WT_NERVE}",
            )

        crew_mods = (contracts, crew_card, cc, crew_safety, openspec_gates, self.crew_plugin)
        for mod in crew_mods:
            mod_path = Path(mod.__file__).resolve()
            self.assertTrue(
                mod_path.is_relative_to(WT_CREW.resolve()),
                f"Advisory A6 violation: {mod.__name__} loaded from {mod_path}, expected under {WT_CREW}",
            )

    def test_full_cross_layer_crew_nerve_kanban_loop_closure(self):
        py_posix = sys.executable.replace("\\", "/")
        verify_script = self.ws / ".crew" / "verify_widget.py"
        proof_cmd = f'"{py_posix}" "{verify_script.as_posix()}"'

        initial_body = (
            "Role: worker\n"
            "Verify: dual\n"
            "Coordinator: leader/s-e2e\n"
            "Budget: 300000 tokens\n\n"
            "GOAL: Build deterministic widget processor\n"
            "Artifact: src/old_widget.py\n"
            f"Lands at: {self.ws.as_posix()}\n"
            "For: commander\n"
            "Done when: (1) implement widget module; (2) verifier receipt digest matches\n"
            f"proof command: {proof_cmd}\n"
        )
        cid = kb.create_task(self.conn, title="Build widget processor", body=initial_body, assignee="coder")
        crew_card.record_origin(cid, env={"origin": "cli:e2e", "session": "s-e2e"}, proof_cmd=proof_cmd)
        self.assertEqual(os.path.normcase(os.path.abspath(crew_card.kanban_db())), os.path.normcase(os.path.abspath(str(self.db_path))))

        # ------------------------------------------------------------------
        # Stage 1: Worker Run 1 -> Nerve autobind v1 -> Nerve budget exhaustion
        #          -> Crew-safe transient block + telemetry comment (never review!)
        # ------------------------------------------------------------------
        self.assertTrue(kb.claim_task(self.conn, cid, claimer="coder"))
        t_run1 = kb.get_task(self.conn, cid)
        run1_id = int(t_run1.current_run_id or 1)
        claim1 = str(t_run1.claim_lock or "claim-run-1")

        os.environ["HERMES_KANBAN_TASK"] = cid
        os.environ["HERMES_KANBAN_TASK_ID"] = cid
        os.environ["HERMES_KANBAN_RUN_ID"] = str(run1_id)
        os.environ["HERMES_KANBAN_CLAIM_LOCK"] = claim1
        os.environ["HERMES_PROFILE"] = "coder"
        os.environ["HERMES_KANBAN_WORKSPACE"] = str(self.ws)

        sup = nerve_runtime.supervisor()
        ident_v1 = nerve_autobind.ensure_kanban_binding(sup, task_id=cid, session_id="sess-coder-1")
        self.assertIsNotNone(ident_v1)
        contract_v1 = sup.active_contract(cid)
        self.assertIsNotNone(contract_v1)
        self.assertEqual(contract_v1.version, 1)
        self.assertEqual(contract_v1.allocated_tokens, 300000)

        budget_dec = nerve_model.NerveDecision(
            level="ORCH_REVIEW",
            reason="budget forecast MAYBE at 0.92x target",
            confidence=0.95,
            api_calls=14,
            consumed_tokens=276000,
            token_target=300000,
            base_token_target=300000,
            extension_tokens=0,
            fraction_of_target=0.92,
            repeated_failure_count=0,
            high_context_streak=0,
            requires_orchestrator_review=True,
            should_kill=False,
        )
        handoff_payload = nerve_hooks._nerve_review_handoff(
            sup, ident_v1, budget_dec, forecast={"value": "MAYBE", "confidence": 0.55}
        )
        self.assertTrue(handoff_payload["crew_card"])
        self.assertEqual(sup.control_for_run(ident_v1)["control"], "REPLAN")
        self.assertTrue(any(name == "kanban_comment" and "[Nerve Budget Telemetry]" in a["body"] for name, a in self.dispatched_tools))
        self.assertTrue(any(name == "kanban_block" and a["kind"] == "transient" and a["reason"].startswith("nerve-budget:") for name, a in self.dispatched_tools))

        t_after_b1 = kb.get_task(self.conn, cid)
        self.assertEqual(t_after_b1.status, "blocked")
        self.assertEqual(t_after_b1.block_kind, "transient")
        self.assertEqual(t_after_b1.block_recurrences, 1)

        # Second transient block hits BLOCK_RECURRENCE_LIMIT (2) -> status == 'triage' + block_loop_detected
        self.assertTrue(kb.unblock_task(self.conn, cid))
        self.assertTrue(kb.claim_task(self.conn, cid, claimer="coder"))
        self.assertTrue(kb.block_task(self.conn, cid, reason="nerve-budget: second overrun", kind="transient"))
        t_triaged = kb.get_task(self.conn, cid)
        self.assertEqual(t_triaged.status, "triage")
        self.assertEqual(t_triaged.block_recurrences, kb.BLOCK_RECURRENCE_LIMIT)

        for k in ("HERMES_KANBAN_TASK", "HERMES_KANBAN_TASK_ID", "HERMES_KANBAN_RUN_ID", "HERMES_KANBAN_CLAIM_LOCK", "HERMES_PROFILE"):
            os.environ.pop(k, None)

        # ------------------------------------------------------------------
        # Stage 2: Kanban auto_decompose_tick / decompose_task / specify_task
        #          refuse Crew triage card with 0 aux-LLM calls & 0 child cards
        # ------------------------------------------------------------------
        disp_settings = kwd._DispatcherSettings(
            interval=15,
            max_spawn=None,
            max_in_progress=4,
            failure_limit=3,
            stale_timeout_seconds=1800,
            reconcile_orphans=True,
            default_assignee="default",
            max_in_progress_per_profile={},
        )
        dispatcher = kwd._KanbanDispatcher(kb, disp_settings)
        with (
            mock.patch.object(kanban_decompose, "_call_aux", side_effect=AssertionError("aux LLM forbidden!")),
            mock.patch.object(kanban_specify, "_call_aux", side_effect=AssertionError("aux LLM forbidden!")),
        ):
            self.assertEqual(dispatcher.auto_decompose_tick(5), 0)
            dec_out = kanban_decompose.decompose_task(cid)
            self.assertFalse(dec_out.ok)
            self.assertIn("guarded", dec_out.reason)
            dec_force_out = kanban_decompose.decompose_task(cid, force=True)
            self.assertFalse(dec_force_out.ok)
            self.assertTrue(
                any(r in dec_force_out.reason for r in ("board_auto_decompose_disabled", "crew_contract_card")),
                dec_force_out.reason,
            )
            self.assertTrue(kanban_triage_guard.has_crew_contract_signature(t_triaged.body))
            spec_out = kanban_specify.specify_task(cid)
            self.assertFalse(spec_out.ok)
            self.assertIn("guarded", spec_out.reason)

        all_tasks_stage2 = kb.list_tasks(self.conn, limit=50)
        self.assertEqual([t.id for t in all_tasks_stage2], [cid], "Zero decomposed child cards may be created!")
        self.assertEqual(kb.get_task(self.conn, cid).status, "triage")

        # ------------------------------------------------------------------
        # Stage 3: Coordinator `rescope` rewrites Artifact: & Budget:, exits
        #          triage, and runs REAL `nerve amend --from-card` -> Nerve v2!
        # ------------------------------------------------------------------
        # Release in-process supervisor handle before spawning real subprocess `nerve amend` on Windows
        nerve_runtime.set_supervisor_for_tests(None, enabled_value=False)
        gc.collect()

        loop_ev = [
            dict(r)
            for r in self.conn.execute(
                "select id, task_id, kind, payload, created_at from task_events where task_id = ? and kind = 'block_loop_detected'",
                (cid,),
            )
        ][-1]
        rescope_dec = json.dumps({
            "decision": "rescope",
            "artifact": "src/widget.py, tests/test_widget.py",
            "budget": 600000,
            "fix": "rescope to src/widget.py with 600000 token budget",
        })
        coord_ctx = cc.Ctx(str(self.db_path), "crew", dry=False, decider=lambda _c, _p: (rescope_dec, 0), say=lambda *_: None)
        res_rescope = cc.handle_card(coord_ctx, cid, [loop_ev])
        self.assertEqual(res_rescope["action"], "rescope", res_rescope)

        t_rescoped = kb.get_task(self.conn, cid)
        self.assertEqual(t_rescoped.status, "ready")
        self.assertIn("Artifact: src/widget.py, tests/test_widget.py", t_rescoped.body)
        self.assertIn("Budget: 600000 tokens", t_rescoped.body)

        nerve_amend_rows = self.conn.execute(
            "select payload from task_events where task_id = ? and kind = 'nerve_amend'",
            (cid,),
        ).fetchall()
        self.assertEqual(len(nerve_amend_rows), 1)
        self.assertTrue(json.loads(nerve_amend_rows[0][0])["ok"])

        # Re-open Nerve supervisor and assert active contract is superseded at v2 with 600,000 tokens!
        nerve_runtime.configure(
            enabled=True,
            mode="enforce",
            store_path=str(self.nerve_db_path),
            reviewer="reviewer",
            auto_bind_kanban=True,
            headless_workers=True,
        )
        sup_v2 = nerve_runtime.supervisor()
        contract_v2 = sup_v2.active_contract(cid)
        self.assertIsNotNone(contract_v2)
        self.assertEqual(contract_v2.version, 2)
        self.assertNotEqual(contract_v2.contract_hash, contract_v1.contract_hash)
        self.assertEqual(contract_v2.allocated_tokens, 600000)

        # ------------------------------------------------------------------
        # Stage 4: Worker implements widget, hands off to review; crew_tool_guard
        #          enforces writer vs verifier rules (Advisory A3); verifier writes
        #          pins.json & verify_widget.py and runs crew_verdict -> PASS
        # ------------------------------------------------------------------
        self.assertTrue(kb.claim_task(self.conn, cid, claimer="coder"))
        widget_file = self.ws / "src" / "widget.py"
        widget_file.parent.mkdir(parents=True, exist_ok=True)
        widget_bytes = b"def compute_widget():\n    return 42\n"
        widget_file.write_bytes(widget_bytes)
        widget_sha = hashlib.sha256(widget_bytes).hexdigest()

        # Worker (`coder`) is blocked from writing `.crew/<cid>/pins.json`
        os.environ["HERMES_HOME"] = str(self.home / "profiles" / "coder")
        os.environ["HERMES_KANBAN_TASK"] = cid
        coder_plugin = _load_crew_plugin()
        pins_path = self.ws / ".crew" / cid / "pins.json"
        worker_guard = coder_plugin.crew_tool_guard("write_file", {"path": str(pins_path), "content": "{}"})
        self.assertIsNotNone(worker_guard)
        self.assertEqual(worker_guard["action"], "block")

        # Worker hands off to reviewer
        self.assertTrue(kb.request_review(self.conn, cid, summary="widget implemented", reviewer="reviewer"))
        self.assertTrue(kb.claim_review_task(self.conn, cid, claimer="reviewer"))

        # Switch to verifier (`reviewer`) profile
        os.environ["HERMES_HOME"] = str(self.home / "profiles" / "reviewer")
        reviewer_plugin = _load_crew_plugin()
        # Advisory A3: verifier CAN call delegate_task, write .crew/<cid>/pins.json, write reviews/findings-v1.md,
        # and run read-only pytest / npm test, while source/manifest/traversal writes remain blocked!
        self.assertIsNone(reviewer_plugin.crew_tool_guard("delegate_task", {"tasks": [{"goal": "check edge case"}]}))
        self.assertIsNone(reviewer_plugin.crew_tool_guard("write_file", {"path": str(pins_path), "content": "{}"}))
        self.assertIsNone(
            reviewer_plugin.crew_tool_guard("write_file", {"path": str(self.ws / "reviews" / "findings-v1.md"), "content": "APPROVED"})
        )
        self.assertIsNone(reviewer_plugin.crew_tool_guard("terminal", {"command": "pytest tests/test_widget.py -q"}))
        self.assertIsNone(reviewer_plugin.crew_tool_guard("terminal", {"command": "npm test"}))
        self.assertEqual(
            reviewer_plugin.crew_tool_guard("write_file", {"path": str(widget_file), "content": "hacked"})["action"],
            "block",
        )
        self.assertEqual(
            reviewer_plugin.crew_tool_guard("terminal", {"command": "npm install left-pad"})["action"],
            "block",
        )

        # Verifier writes verify_widget.py + pins.json (including denied hijack/secret keys to prove filtering)
        verify_script.parent.mkdir(parents=True, exist_ok=True)
        verify_script.write_text(
            "import hashlib, os, pathlib, sys\n"
            f"target = pathlib.Path({widget_file.as_posix()!r})\n"
            "actual = hashlib.sha256(target.read_bytes()).hexdigest()\n"
            "expected = os.environ.get('WIDGET_RECEIPT_SHA256', '')\n"
            "assert actual == expected, f'{actual} != {expected}'\n"
            "assert 'PYTHONSTARTUP' not in os.environ, 'hijack var leaked!'\n"
            "assert 'MY_SECRET_PIN_SHA256' not in os.environ, 'secret var leaked!'\n"
            "print('VERIFY_WIDGET_OK')\n"
            "sys.exit(0)\n",
            encoding="utf-8",
        )
        pins_path.parent.mkdir(parents=True, exist_ok=True)
        pins_raw = json.dumps(
            {
                "WIDGET_RECEIPT_SHA256": widget_sha,
                "PYTHONSTARTUP": "/tmp/evil.py",
                "MY_SECRET_PIN_SHA256": "deadbeef" * 8,
            },
            indent=2,
        ).encode("utf-8")
        pins_path.write_bytes(pins_raw)

        verdict_res = crew_card.run_verdict(cid, by="reviewer")
        self.assertEqual(verdict_res["rc"], 0, verdict_res)
        self.assertEqual(verdict_res["verdict"], "PASS")
        self.assertIn("VERIFY_WIDGET_OK", verdict_res["output"])

        # Shared crew home holds the verdict across profiles, and proof_script_hashes binds BOTH script and pins.json!
        os.environ.pop("HERMES_KANBAN_TASK", None)
        os.environ["HERMES_HOME"] = str(self.home)
        verdict_file = Path(crew_card.verdict_path(cid))
        self.assertTrue(verdict_file.is_file())
        self.assertTrue(verdict_file.resolve().is_relative_to((self.home / "crew").resolve()))
        bound_hashes = crew_card.proof_script_hashes(cid)
        self.assertIn(hashlib.sha256(pins_raw).hexdigest(), bound_hashes.values())
        self.assertEqual(crew_card.script_hashes_intact(cid, cmd=proof_cmd, cwd=str(self.ws)), (True, ""))

        # ------------------------------------------------------------------
        # Stage 5: Stray @default FAIL after @reviewer PASS is ignored with
        #          ignored_non_closer_verdict diagnostic
        # ------------------------------------------------------------------
        crew_card.record_verdict(cid, proof_cmd, 1, "stray non-closer probe fail", 0.02, by="default")
        latest_body = kb.get_task(self.conn, cid).body
        ok_close, why_close = crew_card.close_check(cid, latest_body)
        self.assertTrue(ok_close, why_close)
        self.assertEqual(why_close, "PASS by reviewer")

        ignored_rows = self.conn.execute(
            "select payload from task_events where task_id = ? and kind = 'ignored_non_closer_verdict'",
            (cid,),
        ).fetchall()
        self.assertEqual(len(ignored_rows), 1)
        self.assertEqual(json.loads(ignored_rows[0][0])["by"], "default")

        # ------------------------------------------------------------------
        # Stage 6: Complete card -> coordinator audit_proof verifies intact
        #          hashes, skips leader re-run, and creates 0 follow-up cards!
        # ------------------------------------------------------------------
        self.assertTrue(kb.complete_task(self.conn, cid, result="verified", summary="verified by reviewer"))
        completed_ev = [
            dict(r)
            for r in self.conn.execute(
                "select id, task_id, kind, payload, created_at from task_events where task_id = ? and kind = 'completed'",
                (cid,),
            )
        ][-1]
        with mock.patch.object(cc, "run_verdict", side_effect=AssertionError("leader MUST NOT re-run intact dual proof!")):
            audit_out = cc.handle_card(coord_ctx, cid, [completed_ev])
        self.assertEqual(audit_out["action"], "audit pass", audit_out)
        self.assertIn("script and pin hashes intact", audit_out["detail"])

        final_tasks = kb.list_tasks(self.conn, limit=50)
        self.assertEqual([t.id for t in final_tasks], [cid])
        self.assertEqual(final_tasks[0].status, "done")


if __name__ == "__main__":
    unittest.main()
