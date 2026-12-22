# Plan

Open work for the `staged-change` skill, as of 2026-12-22 (plugin 0.16.0).
Each entry says why it matters and where it touches. Every behaviour change
lands in both templates, in a contract test and in a version bump (see
[AGENTS.md](AGENTS.md)).

## Goal

The four eval cases that failed on 0.15.0 and 0.16.0 alike measure the skill
again: done on 2026-12-22 (see [State](#state)). No active work item; the open
ones are below. The review of 2026-12-22 is closed too: its defects and
improvements are in 0.15.0 and 0.16.0 (`git log v0.14.4..v0.16.0`).

## Decisions

All 2026-12-22, implemented in 0.15.0:

- **A rollback runs every step** and collects the failures. Once every file is
  back it writes `ROLLED_BACK.json`, with `errors`, and ends on `FAIL`: the
  marker is what lets a chain's base go on. The price is no automatic retry of
  a failed restart. An unrestored file leaves no marker, so the timer (if it
  has not fired) and the boot hook retry.
- **The timer is disarmed last**: the lock already prevents the race, and a
  killed rollback is finished by the timer.
- **`--rollback` is not detached**: it ignores SIGHUP and a lost terminal,
  which was enough and simpler. `deploy.sh` prints from a subshell (`note()`):
  BusyBox `ash` hung with a trap on SIGPIPE.
- **Whole-system `sync`** before the first write, not an `fsync` per path: one
  command, the same in both variants. The contract tests stub it.
- **`STAGE_OUT` copies are best effort**; the markers in the transaction
  directory are what counts.
- **`HOST` is checked only until `before.json` exists.**

2026-12-22, implemented in 0.16.0:

- **Overlaps are refused for units and sysctl keys too**, not only files: their
  rollback has the same order problem. Paths compare with their directory
  resolved (`/lib` and `/usr/lib`).
- **A damaged `before.json` in a pending transaction refuses the apply**: what
  it changed is unknown. A transaction settled by hand stays pending until its
  directory leaves `BACKUP_BASE` (REFERENCE.md, Failure modes).
- **Two applies started at the same moment are not serialized**: the check
  reads the other's `before.json`, which may not be there yet.
- **`PROBE_WAIT` is 30 s**, as the wait for units. In `deploy.py` a probe that
  raises is a late one too.
- **`deploy.py` keeps extended attributes, `deploy.sh` does not**: it runs
  `restorecon` where it exists and names what gets lost, since BusyBox has no
  tools for them.
- **`DISABLE` runs before the files change** and is undone after they are back:
  `systemctl` cannot act on a unit whose file the change removes.
- **An old timer that will not stop no longer fails `--extend`**: timers carry
  their generation, and a replaced one does nothing.

2026-12-22, eval cases:

- **Prompts state the time and the live state** that their graders rely on.
  `SKILL.md` is unchanged: the answers were sound.
- **The `runtime-inverse` grader accepts the `SYSCTL` setting without an
  explanation**, and no longer the bare claim that the value returns to 60. A
  correct plan had failed 3 votes to 0 for not explaining the setting. Checked
  on 14 stored answers: it passes the 6 that show the mechanism, and fails the
  other 8.
- **The `pasted-failed-apply` grader is unchanged**: the failing answer misses
  no clause, so there was none to loosen.
- **`Write` is granted to `stage-sshd-change` only** (commands in
  [AGENTS.md](AGENTS.md)): with it the plan goes to files that no judge reads.
- **Sonnet is the judge** (`--judge-model sonnet`), not the default Haiku: on
  five stored answers with a clear verdict it was right in 15 of 15 votes, Haiku
  in 6 of 15, wrong in both directions
  ([evals/README.md](evals/README.md#reading-the-results)).

## State

- `v0.16.0` (`1428d4f`) is on `origin`; the eval commits after it are local, not
  pushed. No version bump: no `SKILL.md` or template changed.
- 0.16.0, 2026-12-22: contract tests (435 over the three variants), OpenWrt
  container, ruff, shellcheck, plugin validation and all six VM environments
  pass.
- No host was touched.
- Evals, 2026-12-22, Sonnet at medium effort and as the judge: all twelve cases
  1.00, 20 runs (5 for `pasted-failed-apply`, 3 each for `plan-openwrt` and
  `plan-rearm-reboot`, one for the others). 3.86 USD, after 5.63 with the Haiku
  judge. The tables are in [evals/README.md](evals/README.md); results in
  `evals/results/2026-12-22T12-*` (git-ignored).

## Unchanged behaviour

- The timer is armed before the first write, and stays armed until the files
  are back or the change is accepted.
- A third version of a file is never overwritten: nothing is restored.
- Chains accept and extend base first, and roll back newest first.
- Modes, markers and result lines stay the same in both variants; `deploy.py`
  runs on Python 3.9, `deploy.sh` on the listed BusyBox applets only.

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

2026-12-22, before 0.16.0 (table in [evals/README.md](evals/README.md)): one
regression, fixed in `SKILL.md`: with no shell to copy the template, the agent
staged a shorter script of its own (`stage-sshd-change`, 3 of 3 since). The
other cases were rerun after that wording, on 0.16.0 ([State](#state)).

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

2026-12-22, opencode 2.6.4 on `pasted-applied-output` (prompt with the time),
3 runs per model:

- kimi-k2.6: 0 of 3, as on 2026-12-21. It answers without loading the skill and
  invents `accept.sh`.
- deepseek-v4.1-flash-1017: 3 of 3. It loads the skill first and gives the right
  accept command.

So opencode offers the skill and the description is enough for one model;
kimi-k2.6 loads it there for a change to plan, not for pasted output (in pi it
did, in one run). Taken as a known limit: the description stays as it is.

Open:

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
