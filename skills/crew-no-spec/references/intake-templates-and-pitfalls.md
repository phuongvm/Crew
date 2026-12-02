# `/crew-no-spec` Intake Templates & Operational Pitfalls

Reference companion for `skills/crew-no-spec/SKILL.md`. All card contracts for `worker` and `verifier` roles MUST declare concrete file or directory paths in `Artifact:` (separated by `,` or `|`, never prose-only placeholders such as `"workspace changes"`).

## 1. Topology 2: Two-Card Chain (`Verify: proof` -> `Verify: agent`) Call Templates

For critical bugfixes, runtime troubleshooting, or remediation of reviewer rejections, the coordinator creates TWO linked cards in Turn 1:

1. **Card 1 (Worker Implementation / Remediation)**:
   ```python
   crew_card_create(
       title="<title>",
       role="worker",
       goal="<outcome>",
       artifact="src/target_module.py, tests/test_target_module.py",
       lands="<worktree_or_project_path>",
       audience="Commander",
       done_when="<observable end state>",
       proof_cmd="<shell command>",
       proof_mode="safe",
       verify="proof",
       constraints="<constraints>; Zero-Checkout: no branch checkout in production checkouts, branch work only in O:/workspaces/.worktrees/<name>",
       inputs="<exploration_doc_path>",
   )
   ```

2. **Card 2 (Independent Re-Review)**:
   ```python
   kanban_create(
       title="[review] Independent review of <title> by @reviewer",
       assignee="reviewer",
       parents=[card_1_id],
       skills=["crew-verifier", "openspec-verifier"],
       body="""Role: verifier
Budget: 800000 tokens
Route: auto
Verify: agent
GOAL: Independently review implementation and verify proof command for <title>
Artifact: reviews/findings-v1.md
Lands at: <worktree_or_project_path>
For: Commander
Inputs: <inputs from card 1>
Constraints: Independent review perspective; Zero-Checkout: do not switch branches in production checkouts
Done when: Review findings document exists with clear APPROVED / REJECTED verdict
proof command: test -s "<worktree_or_project_path>/reviews/findings-v1.md"
Proof mode: safe
""",
   )
   ```

Card 2 starts in `todo` (parent-gated) and automatically promotes to `ready` when Card 1 completes via `kanban_complete`.

## 2. Concrete `Artifact:` Paths & Verifier `pins.json` (`Pin env:`)

- **Concrete `Artifact:` Paths**: File-backed roles (`worker`, `verifier`) require concrete relative or absolute file/directory paths in `Artifact:` (e.g. `scripts/crew_card.py, tests/test_crew_card.py` or `reviews/findings-v1.md`). Prose-only descriptions fail intake validation and trip Nerve's `outside_allowed_artifacts` boundary check.
- **Verifier-Bound Proof Pins (`<workspace>/.crew/<card_id>/pins.json`)**:
  - When an `independent` or `dual` proof script needs digest pins computed during review (e.g. `BUZZ_CREW_RECEIPTS_SHA256`), the verifier writes `<workspace>/.crew/<card_id>/pins.json` (flat JSON object, max 16 string entries `<= 256` chars).
  - Keys matching `^[A-Z][A-Z0-9_]{2,63}_(SHA256|DIGEST|COMMIT|TREE_ID)$` are allowed automatically (subject to prefix/secret/OS denylists).
  - Any non-digest variable name MUST be declared at intake on an owner-confirmed `Pin env: VAR_ONE, VAR_TWO` contract line (never `HERMES_*`, `PYTHON*`, `PATH`, `LD_*`, `GIT_*`, or `*(TOKEN|SECRET|KEY|PASSWORD|AUTH)*`).

## 3. Operational Pitfalls for Intake & Execution

### Pitfall 1: Ambient PATH Resolution for Subagents
When spawning child subagents via `subprocess.run`, NEVER pass ambient `["hermes", ...]`. On Windows, PATH resolution can pick up internal PM runtime binaries with foreign `install_id` hashes, writing conflicting records to `spawn-ledger.json` and triggering `shared_profile_warning` across active sessions. Always pin to `sys.executable + " -m hermes_cli.main"` or `<project_root>/.venv/Scripts/python.exe`.

### Pitfall 2: Windows MSYS Proof Command Backslash Escaping
Never use literal escaped backslashes inside single-quoted strings in Python `-c` proof commands on Windows MSYS. During MSYS argument parsing, escaped backslashes adjacent to quotes break the string tokenizer with `SyntaxError: unterminated string literal`. Use forward slashes (`as_posix()`) or `chr(92)` in proof commands.

### Pitfall 3: Watcher Subshell Argument Passing Syntax Error
Do not wrap command resolution in a subshell with trailing arguments: `(which py ... || python) "arg"` causes `bash: syntax error near unexpected token`. Invoke Python directly with proper quotes.
