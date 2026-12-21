# Plan

Open work for the `staged-change` skill, as of 2026-12-21 (plugin 0.14.4).
Each entry says why it matters and where it touches. Every behaviour change
lands in both templates, in a contract test and in a version bump (see
[AGENTS.md](AGENTS.md)).

## Evals

The Sonnet runs of 2026-12-08 (all twelve cases 1.00 with the plugin, one run each;
baseline only for the first six) are taken
as enough to show the skill's validity. Rerun the suite only after a
significant change to a `SKILL.md`, a description or the templates' config
block, at the start of a fresh usage window (a full run with baseline hit
the 5-hour limit on 2026-12-20). Two graders also pass without the plugin
(`no-auto-accept-firewall`, the `runtime-inverse` grader of
`plan-sysctl-change`): they show that the skill keeps the behaviour, not that
it adds it.

## Other harnesses

Prompts of four eval cases (`stage-sshd-change`, `no-auto-accept-firewall`,
`pasted-applied-output`, `plan-user-scope`), shell tools disabled, graded by
hand against `evals/<case>/graders/`. Open:

- omp 19.8.4 (deepseek-v4.1-flash): passed all but the firewall case, where
  it set `ON_EXPIRY = 'verify'` (2026-12-20). SKILL.md step 1.3 and
  REFERENCE.md now forbid it for firewall, route, VPN, interface and `sshd`
  changes (0.14.2); rerun that case.
- pi 1.10.0: dropped the skill on its invalid frontmatter (fixed in 0.14.2);
  rerun the four cases with the installed skill.
- opencode 2.6.4: lists the skill; its runs were stopped before finishing.
  Rerun in a git-initialised scratch directory with a project
  `opencode.json` denying `shell *` (`OPENCODE_CONFIG` and a non-git
  directory are ignored). Its code-mode `execute` tool remains (no process
  access, but it offers to schedule a `shell` automation).
- Codex: not installed on `edo`.

## Decided against

- **Accepting on expiry by default** (an inverted timer): the rollback exists
  for the case where nobody can act any more, and inverting it would make a
  lockout permanent. The opt-in `ON_EXPIRY = 'verify'` covers long soaks of
  changes that cannot cut remote access.
- **An `--apply --timeout N` override**: the window belongs in the reviewed
  config (`ROLLBACK_AFTER`); `--extend` changes it at run time.
- **Hooks in the agent harness**: the safety net is the timer on the target
  host. A harness hook could only pattern-match command lines (see
  [README.md](README.md)).
- **The VM suite in CI** (GitHub or elsewhere): `tests/vm/` stays
  local-only; it passed on all six environments on 2026-12-20. Ubuntu
  24.04 is not added (little over Debian 13).
- **Enforcing the firewall no-auto-accept rule in preflight**: a path-based
  check would miss runtime `nft`/`ip` changes.
