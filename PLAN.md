# Plan

Open work for the `staged-change` skill, as of 2026-12-08 (plugin 0.12.2). It
covers ideas raised during development and not yet implemented, problems
found along the way, and what is still untested. Each entry says why it
matters and where it touches. Every behaviour change lands in both templates,
in a contract test and in a version bump (see [AGENTS.md](AGENTS.md)).

## Testing

- **Real reboot.** The boot hook is tested by simulating a change of boot id,
  and its unit passes `systemd-analyze verify`, but no host has rebooted with
  a pending transaction. Test `rollback` and `rearm` on a disposable VM.
- **System scope on real systemd.** End-to-end runs so far used the user
  manager. Run the timer, `--extend`, the boot hook and `--apply-detached`
  as root on a disposable VM.
- **OpenWrt boot.** CI runs the BusyBox contract tests on the
  `openwrt/rootfs` image with its own BusyBox and no systemd (2026-12-08:
  it lacks `stat` and `diff`, now handled). The `rc.d` and OpenRC `local.d`
  boot hooks are tested by running the hook scripts in a fixture, never
  through a real boot, and syslog never through `logd`. Boot an OpenWrt
  x86-64 image under QEMU with a pending transaction.
- **Other harnesses.** The skill is in Agent Skills format and
  `tests/test_skills.py` checks the spec's frontmatter and link rules.
  2026-12-08: omp 19.4.9 lists it when linked into `.agents/skills/`;
  Codex, OpenCode and pi discovery is from their docs only. No harness other
  than Claude Code has run it on a task, so whether their models follow the
  steps (staging, the reviewed `base`, waiting for `--accept`) is untested.
- **Evals.** The suite was run once per arm (2026-12-08: all six cases 1.00
  with the plugin). Measure with the default three runs. Two graders also
  pass without the plugin (`no-auto-accept-firewall`, the `runtime-inverse`
  grader of `plan-sysctl-change`), so they show that the skill keeps the
  behaviour, not that it adds it. Make them stricter, or accept that. Cases
  still missing:
  - user scope (a dotfile change, without root);
  - choosing `deploy.sh` for an OpenWrt host;
  - `ON_BOOT='rearm'` for a change that needs a reboot;
  - `--extend` when the read-back runs long;
  - marking a credential-bearing file `secret`.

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
