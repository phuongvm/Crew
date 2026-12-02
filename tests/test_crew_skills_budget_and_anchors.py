#!/usr/bin/env python3
"""TDD tests for Wave 4 Task 4.1 (Crew skills, references shipping, and budget/anchor invariants):
- `skills/crew-no-spec/SKILL.md` bans `mcp__graphify__query_graph` and worker Graphify MCP directives while preserving
  Coordinator-only `mcp__graphify__` (`god_nodes`, `shortest_path`, `get_neighbors`)
- Verbose templates & operational pitfalls live in `skills/crew-no-spec/references/intake-templates-and-pitfalls.md`
- All 12 `CREW-INV-8` anchors, `CREW-INV-6` Zero-Checkout anchors, and `CREW-INV-9` Tier A byte caps + <=60-char descriptions hold
- `install.py` (`PLUGIN_FILES`, `step_skills`, `_parity_compare`) ships and verifies `skills/*/references/*.md`
- `roles/roles.json` budget defaults and `crew_card.prepare_contract` floor clamping (`120,000` tokens) hold
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
for _p in (str(REPO / "scripts"), str(REPO)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

os.environ.setdefault("HERMES_BIN", os.path.join(tempfile.gettempdir(), "hermes-unit-test-stub"))

import crew_card  # noqa: E402
import crew_parity_check  # noqa: E402
import install as crew_install  # noqa: E402


class CrewSkillsAnchorsAndGraphifyRoutingTests(unittest.TestCase):
    def test_crew_no_spec_removes_query_graph_and_worker_mcp_while_keeping_coordinator_graphify(self):
        skill_md = REPO / "skills" / "crew-no-spec" / "SKILL.md"
        ref_md = REPO / "skills" / "crew-no-spec" / "references" / "intake-templates-and-pitfalls.md"
        self.assertTrue(skill_md.is_file())
        self.assertTrue(ref_md.is_file(), "intake-templates-and-pitfalls.md must exist under skills/crew-no-spec/references/")

        text = skill_md.read_text(encoding="utf-8")
        ref_text = ref_md.read_text(encoding="utf-8")

        # Forbidden natural-language query_graph removed everywhere in crew-no-spec
        self.assertNotIn("query_graph", text)
        self.assertNotIn("query_graph", ref_text)

        # Coordinator structural Graphify calls preserved (including literal mcp__graphify__ anchor)
        self.assertIn("mcp__graphify__", text)
        self.assertIn("mcp__graphify__god_nodes", text)
        self.assertIn("mcp__graphify__shortest_path", text)
        self.assertIn("mcp__graphify__get_neighbors", text)
        self.assertIn("references/intake-templates-and-pitfalls.md", text)

        # Worker (@coder) and Verifier (@reviewer) routing rows must NOT instruct headless workers to call mcp__graphify__*
        for line in text.splitlines():
            if "`@coder`" in line or "`@reviewer`" in line:
                self.assertNotIn(
                    "mcp__graphify__",
                    line,
                    f"Headless specialist row must not instruct worker MCP call: {line}",
                )

    def test_crew_inv_6_8_9_anchors_and_tier_a_byte_caps_hold(self):
        inv6_skills = ("crew-no-spec", "crew", "crew-role-worker", "crew-verifier")
        for sk in inv6_skills:
            txt = (REPO / "skills" / sk / "SKILL.md").read_text(encoding="utf-8")
            self.assertIn("Zero-Checkout", txt, f"CREW-INV-6 Zero-Checkout missing in {sk}/SKILL.md")

        inv8_anchors = [
            ("crew", "Unified Cognitive & Tool Routing Matrix"),
            ("crew", "mcp__graphify__"),
            ("crew-no-spec", "Adaptive Dual-Entry Intake"),
            ("crew-no-spec", "mcp__graphify__"),
            ("crew-no-spec", "diagnosing-bugs"),
            ("crew-no-spec", "grilling"),
            ("crew-role-worker", "Unified Engineering Discipline"),
            ("crew-role-worker", "TDD at Public Seams"),
            ("crew-role-content", "Interactive Prototypes"),
            ("crew-role-content", "improve-codebase-architecture"),
            ("crew-verifier", "Unified Verification Lenses"),
            ("crew-verifier", "TDD Anti-Tautology"),
        ]
        self.assertEqual(len(inv8_anchors), 12)
        for sk, pattern in inv8_anchors:
            txt = (REPO / "skills" / sk / "SKILL.md").read_text(encoding="utf-8")
            self.assertIn(pattern, txt, f"CREW-INV-8 anchor {pattern!r} missing in {sk}/SKILL.md")

        tier_a_caps = {
            "crew": 1850,
            "crew-role-content": 2000,
            "crew-role-worker": 2050,
            "crew-verifier": 1900,
        }
        all_skills = ("crew", "crew-diagnose", "crew-no-spec", "crew-role-content", "crew-role-worker", "crew-verifier")
        for sk in all_skills:
            txt = (REPO / "skills" / sk / "SKILL.md").read_text(encoding="utf-8").replace("\r\n", "\n")
            m = re.search(r'^description:\s*["\']?(.+?)["\']?\s*$', txt, re.M)
            self.assertIsNotNone(m, f"{sk}/SKILL.md missing description")
            desc = m.group(1)
            self.assertLessEqual(len(desc), 60, f"CREW-INV-9 description > 60 chars in {sk}: {desc!r}")
            if sk in tier_a_caps:
                self.assertLessEqual(
                    len(txt),
                    tier_a_caps[sk],
                    f"CREW-INV-9 Tier A cap exceeded in {sk}/SKILL.md: {len(txt)} > {tier_a_caps[sk]}",
                )


class InstallerReferencesShippingTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="crew-t41-install-"))

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_install_ships_and_verifies_skill_references_md_files(self):
        expected_refs = [
            "skills/crew/references/coordinator-intake.md",
            "skills/crew-no-spec/references/intake-templates-and-pitfalls.md",
            "skills/crew-verifier/references/verifier-pass.md",
            "skills/crew-role-worker/references/worker-pass.md",
            "skills/crew-role-content/references/content-pass.md",
        ]
        for rel in expected_refs:
            self.assertIn(rel, crew_install.PLUGIN_FILES, f"{rel} missing from install.PLUGIN_FILES")

        profile_home = self.tmp / "home"
        profile_home.mkdir(parents=True, exist_ok=True)

        st_check, _ = crew_install.step_skills(str(profile_home), apply=False)
        self.assertEqual(st_check, "CHANGED")

        st_apply, _ = crew_install.step_skills(str(profile_home), apply=True)
        self.assertEqual(st_apply, "CHANGED")
        st_plugin, _ = crew_install.step_plugin(str(profile_home), apply=True)
        self.assertEqual(st_plugin, "CHANGED")
        st_roles, _ = crew_install.step_roles(str(profile_home), apply=True)
        self.assertEqual(st_roles, "CHANGED")

        # Verify byte-identical SHA-256 across every SKILL.md and references/*.md in both destinations
        for sk_dir in sorted((REPO / "skills").iterdir()):
            if not sk_dir.is_dir() or not (sk_dir / "SKILL.md").is_file():
                continue
            bundle = [sk_dir / "SKILL.md"] + sorted((sk_dir / "references").glob("*.md"))
            for src_file in bundle:
                rel_in_skill = src_file.relative_to(sk_dir)
                installed_skill_copy = profile_home / "skills" / "crew" / sk_dir.name / rel_in_skill
                installed_plugin_copy = profile_home / "plugins" / "crew" / "skills" / sk_dir.name / rel_in_skill
                self.assertTrue(installed_skill_copy.is_file(), f"Missing {installed_skill_copy}")
                self.assertTrue(installed_plugin_copy.is_file(), f"Missing {installed_plugin_copy}")
                want_sha = hashlib.sha256(src_file.read_bytes()).hexdigest()
                self.assertEqual(hashlib.sha256(installed_skill_copy.read_bytes()).hexdigest(), want_sha)
                self.assertEqual(hashlib.sha256(installed_plugin_copy.read_bytes()).hexdigest(), want_sha)

        st_ok, _ = crew_install.step_skills(str(profile_home), apply=False)
        self.assertEqual(st_ok, "OK")
        parity_ok = crew_install._parity_compare(crew_parity_check, "default", str(profile_home))
        self.assertEqual(parity_ok["mismatches"], 0)
        self.assertEqual(parity_ok["missing"], 0)

        # Mutate a shipped reference file in skills/crew/<name>/references/ -> detected by step_skills and _parity_compare!
        target_ref = profile_home / "skills" / "crew" / "crew-no-spec" / "references" / "intake-templates-and-pitfalls.md"
        target_ref.write_text("# drifted\n", encoding="utf-8")
        st_drift, _ = crew_install.step_skills(str(profile_home), apply=False)
        self.assertEqual(st_drift, "CHANGED")
        parity_drift = crew_install._parity_compare(crew_parity_check, "default", str(profile_home))
        self.assertGreater(parity_drift["mismatches"], 0)


class RolesBudgetGovernanceTests(unittest.TestCase):
    def setUp(self):
        self._env = dict(os.environ)
        self.tmp = Path(tempfile.mkdtemp(prefix="crew-t41-budget-"))
        os.environ["HERMES_HOME"] = str(self.tmp)

    def tearDown(self):
        os.environ.clear()
        os.environ.update(self._env)
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_roles_json_budgets_and_prepare_contract_floor_clamping(self):
        roles_data = json.loads((REPO / "roles" / "roles.json").read_text(encoding="utf-8"))
        by_name = {r["name"]: r["budget_tokens"] for r in roles_data["roles"]}
        self.assertEqual(by_name["coordinator"], 60000)
        self.assertEqual(by_name["worker"], 1500000)
        self.assertEqual(by_name["content"], 1500000)
        self.assertEqual(by_name["verifier"], 800000)
        self.assertEqual(roles_data["default_budget_tokens"], 1500000)
        self.assertEqual(roles_data["budget_floor_tokens"], 120000)

        base_spec = {
            "title": "Implement parser",
            "role": "worker",
            "goal": "Parse config cleanly",
            "artifact": "src/parser.py",
            "lands": self.tmp.as_posix(),
            "audience": "commander",
            "done_when": "unit tests pass",
            "proof_cmd": "pytest -q",
        }
        # Omitted budget -> role default (1,500,000 for worker; 800,000 for verifier)
        c_worker = crew_card.prepare_contract(dict(base_spec))
        self.assertEqual(c_worker["budget"], 1500000)

        c_verifier = crew_card.prepare_contract(dict(base_spec, role="verifier", artifact="reviews/findings-v1.md"))
        self.assertEqual(c_verifier["budget"], 800000)

        # Explicit budget below floor (50,000) clamps up to budget_floor_tokens (120,000)
        c_clamped = crew_card.prepare_contract(dict(base_spec, budget=50000))
        self.assertEqual(c_clamped["budget"], 120000)

        # Explicit budget >= floor (250,000) is honored verbatim
        c_explicit = crew_card.prepare_contract(dict(base_spec, budget=250000))
        self.assertEqual(c_explicit["budget"], 250000)


if __name__ == "__main__":
    unittest.main()
