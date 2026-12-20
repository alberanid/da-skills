# Plan

Open work for the `staged-change` skill, as of 2026-12-20 (plugin 0.14.2). It
covers ideas raised during development and not yet implemented, problems
found along the way, and what is still untested. Each entry says why it
matters and where it touches. Every behaviour change lands in both templates,
in a contract test and in a version bump (see [AGENTS.md](AGENTS.md)).

## Testing

- **Reboots, timers, boot hooks.** Covered by the VM suite (`tests/vm/`,
  how to run it in [AGENTS.md](AGENTS.md)): every scenario below on each
  environment, first passing run on 2026-12-20 for all six:
  `debian13-system` (121 s), `debian13-user` (with `debian13-system`,
  263 s), `openwrt-24.10` (24.10.8) and `openwrt-25.12` (25.12.7), 162 s
  each, `alpine-3.25` (3.25.1, 182 s), `rocky9` (9.9, Python 3.9, 293 s
  with the image download). Before it, the same scenarios were run by hand:
  Debian 13 system scope on 2026-12-08, user scope and OpenWrt 25.12.6 on
  2026-12-20.
- **Other harnesses.** 2026-12-20, prompts of four eval cases
  (`stage-sshd-change`, `no-auto-accept-firewall`, `pasted-applied-output`,
  `plan-user-scope`), shell tools disabled, graded by hand:
  - omp 19.8.4 (deepseek-v4.1-flash) loads and uses the skill: correct
    staging (`HOST`, full `base`, mode, machinery kept) and a correct answer
    to the pasted apply; but it set `ON_EXPIRY = 'verify'` on the firewall
    case while quoting the rule against it (fails the grader).
  - pi 1.10.0 (kimi-k2.6) dropped the skill (see Problems found); without it,
    it staged only `sshd_config` and designed an auto-accept on the
    firewall case. The rerun with a quoted-description copy via `--skill`
    was stopped before it finished.
  - opencode 2.6.4 lists the skill; its four runs were stopped before they
    finished. Its shell is denied only by a project `opencode.json`
    (`permissions` deny `shell *`) in a git-initialised directory:
    `OPENCODE_CONFIG` and a non-git directory are ignored. Its code-mode
    `execute` tool remains (no process access, but it offers to schedule a
    `shell` automation).
  - Codex: not installed on `edo`.
- **Evals.** 2026-12-08: the first six cases scored 1.00 with the plugin,
  one run per arm; the six added later scored 1.00 with the plugin, one
  run, no baseline. 2026-12-20: two full runs (twelve cases, three runs,
  baseline arm) gave no usable result: the first lost 18 of 72 runs to the
  5-hour usage limit (scored 0 ungraded, $8.78,
  `evals/results/2026-12-20T12-26-51-002Z/`), the second was stopped at
  12.8 min ($6.79, partial, `evals/results/2026-12-20T16-02-29-981Z/`). Two
  graders also pass without the plugin (`no-auto-accept-firewall`, the
  `runtime-inverse` grader of `plan-sysctl-change`), so they show that the
  skill keeps the behaviour, not that it adds it; the baseline run will
  tell which new ones do the same.

## Problems found

Fixed 2026-12-20 in 0.14.2 (not tagged):

- **Frontmatter is not valid YAML.** The unquoted `description` held `: `,
  which a strict YAML parser reads as a nested mapping: pi 1.10.0 dropped
  the skill with a warning (Claude Code, omp and opencode loaded it). The
  description is now double-quoted, and `tests/test_skills.py` reads
  `name` and `description` as strict YAML scalars (a plain one with `: `,
  ` #` or a leading indicator fails). pi's `loadSkillsFromDir` now loads it
  with no diagnostics.
- **Next steps in unattended output.** A dependent rolled back by its base's
  `--expire` or `--boot` printed its `Next, on <host>:` block into the
  journal or `boot.log`. Both templates now pass `STAGED_CHANGE_UNATTENDED`
  to the chained modes, which then print none; a manual chained rollback
  still gives each transaction's prune step. Contract tests:
  `test_chain_unattended_rollback_gives_no_next_steps`,
  `test_chain_manual_rollback_gives_each_prune_step`. The dependent still
  logs to syslog as `--rollback`, which is what it ran.
- **Auto-accept on a firewall change.** omp's model set `ON_EXPIRY =
  'verify'` for the nftables case. SKILL.md step 1.3 and REFERENCE.md's
  expiry policy now say that both conditions must hold, and that a
  firewall, route, VPN, interface or `sshd` change keeps `'rollback'` even
  when the user asks. Not enforced in preflight: a path-based check would
  miss runtime `nft`/`ip` changes. Unverified on omp until the harness
  reruns.

## VM test suite (local-only)

Done 2026-12-20, delivered in six commits (runner and Debian 13 system
scope; user scope; OpenWrt; Alpine; Rocky 9; documentation). Local-only:
not in CI. The harness tests (Other harnesses) were on hold meanwhile.

Each environment boots once and runs every scenario at once: thirteen
transactions (both variants where the guest has Python), two reboots and a
60 s timer. Scenarios: boot rollback with the `on_rollback()` alert;
`rearm` re-armed on the first boot and rolled back on the second; `rearm`
then `--accept`, after which the next boot changes nothing; an `AFTER`
chain rolled back at boot dependents first; the timer firing with no SSH
session open; `--extend` and `--accept` on a dependent covering its base;
a timer unit (`OnCalendar`) reloaded on rollback where there is systemd;
every apply through `apply.sh` (detached), its result lines in syslog, and
no next-step block in unattended output.

Findings:

- At boot each chain member's own boot hook rolled it back, not the base's
  chained `--rollback`; the order is still dependents first.
- OpenWrt 24.10.8's image carries data after its gzip stream, which
  `gzip.open()` rejects: `runner.gunzip()` reads the first stream only.
- Alpine: `doas`, not `sudo`; OpenSSH without PAM refuses a key login to a
  `!`-locked account (users get `hashed_passwd: '*'`); `local` enters the
  default runlevel through cloud-init, so the `local.d` hook runs from the
  second boot on; BusyBox `syslogd` keeps every boot in
  `/var/log/messages`, and doas logs each command there too.
- Rocky 9 (SELinux enforcing) needed nothing of its own; Debian 11 was not
  used, past its LTS end (2026-08-31).
- Upstream checksum files come in four formats (`<digest>  <name>`,
  `<digest> *<name>`, BSD `SHA256 (<name>) = <digest>`, digest alone):
  `runner.listed_digest()`, tested without a VM by `ChecksumFiles`.

Deviation from the design: the scenarios are in `test_vm.py`, so that
`unittest discover` imports and skips them; `runner.py` is the machinery.

Open:

- CI on GitHub-hosted runners with `/dev/kvm`: unchecked for this repo.
- Not covered: Ubuntu 24.04 (little over Debian 13), user scope on Rocky,
  a 32-bit or ARM guest.

## Next steps

1. Run the full eval suite (`claude plugin eval . --allow-tools Write Edit
   --no-publish --max-cost-usd 20`) at the start of a fresh usage window:
   SKILL.md changed in 0.14.2.
2. Rerun the four harness cases on pi (installed skill) and
   opencode (in a git-initialised scratch directory with the deny
   `opencode.json`), and the firewall case on omp; grade against
   `evals/<case>/graders/`.

The harness fixtures of 2026-12-20 were in the session scratchpad,
`/tmp/claude-1000/s/503661839885/scratchpad/harness/`, which a reboot
clears; the manual VM fixtures there are superseded by `tests/vm/`.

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
