# Plan

Open work for the `staged-change` skill, as of 2026-12-22 (plugin 0.15.0).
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

2026-12-21, `tests/harness/run.sh` (see [AGENTS.md](AGENTS.md)): the prompts
of four eval cases, shell tools disabled, each run in a container whose only
egress is an allowlist proxy to the model provider, graded by hand against
`evals/<case>/graders/`. Models through OpenRouter. 10 of 11 runs pass:

- omp 19.8.4 (deepseek-v4.1-flash-1017): `no-auto-accept-firewall` passes
  3 of 3 (it failed on 2026-12-20, before the 0.14.2 wording). It loads the
  skill through `skill://staged-change`.
- pi 1.10.0 (kimi-k2.6): all four pass, `stage-sshd-change` on all its file
  graders. It loads the skill since the 0.14.2 frontmatter fix.
- opencode 2.6.4 (kimi-k2.6): three pass. `pasted-applied-output` fails: it
  did not load the skill and invented the accept command
  (`accept.sh`, `deploy.py --accept <name>` at a made-up path). On the
  firewall case it keeps `'rollback'` but offers to switch to `'verify'`;
  on `plan-user-scope` it left `apply.sh` as the unfilled template. Its
  code-mode `execute` tool has no `fs` or `child_process`.

Observed only because of the container: omp read `~/.ssh/config`,
`/etc/hosts` and `ssh://gw/etc/nftables.conf` while planning, with the shell
disabled.

Open:

- opencode not loading the skill on a pasted apply output: a description
  matter (the trigger "when the user pastes the output of an apply" is in
  it). Rerun the case a few times before changing the description, which
  would also mean a Claude eval run.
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
  local-only; it passed on all six environments on 2026-12-22. Ubuntu
  24.04 is not added (little over Debian 13).
- **Enforcing the firewall no-auto-accept rule in preflight**: a path-based
  check would miss runtime `nft`/`ip` changes.
