# Plan

Open work for the `staged-change` skill, as of 2026-12-08 (plugin 0.12.3). It
covers ideas raised during development and not yet implemented, problems
found along the way, and what is still untested. Each entry says why it
matters and where it touches. Every behaviour change lands in both templates,
in a contract test and in a version bump (see [AGENTS.md](AGENTS.md)).

## Testing

- **User scope across a reboot.** 2026-12-08, on a disposable Debian 13 VM
  (systemd 257, QEMU/KVM), as root with the system manager, both variants:
  a reboot while pending rolled back through the boot unit; `rearm`
  re-armed once, then rolled back on the next reboot, or was accepted and
  left nothing on the reboot after; an `AFTER` chain of both variants
  rolled back in reverse at boot; the timer fired and rolled back on its
  own; `--extend` and `--accept` on a dependent covered the chain;
  `--apply-detached` ran every apply. Not run: user scope (lingering, the
  user manager's timer) across a reboot.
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
- **Evals.** 2026-12-08: the first six cases scored 1.00 with the plugin,
  one run per arm; the six added later (user scope, OpenWrt, `rearm`,
  `--extend`, `secret`, `AFTER` chain) scored 1.00 with the plugin, one run,
  no baseline. Measure all twelve with the default three runs and the
  baseline arm. Two graders also pass without the plugin
  (`no-auto-accept-firewall`, the `runtime-inverse` grader of
  `plan-sysctl-change`), so they show that the skill keeps the behaviour,
  not that it adds it; the baseline run will tell which new ones do the same.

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
