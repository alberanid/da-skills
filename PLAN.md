# Plan

Open work for the `staged-change` skill, as of 2026-12-08 (plugin 0.7.0). It
covers ideas raised during development and not yet implemented, problems
found along the way, and what is still untested. Each entry says why it
matters and where it touches. Every behaviour change lands in both templates,
in a contract test and in a version bump (see [AGENTS.md](AGENTS.md)).

## Bugs

- **A numeric `owner`/`group` never verifies.** `FILES` accepts `'0'` (the
  install resolves digits through `_uid`/`_gid`), but `verify()` compares it
  with the names `stat` reports (`root`). So the file is installed, verify
  fails and the apply rolls back. Confirmed in `deploy.py`; `deploy.sh`
  compares `stat -c %U %G` the same way. `--diff` reports a spurious owner
  change for the same reason. Fix: resolve both sides to ids before
  comparing (or names in both), and add a contract test with a numeric owner.

## Features

- **Notify on rollback (`ON_ROLLBACK`).** An optional command run after an
  automatic rollback (timer, boot hook, failed expiry verify), e.g. a
  webhook or `ntfy`. Syslog already records it, but only someone who reads
  the logs or alerts on them learns of it. It must be best effort, like
  `logger`, and must run after `ROLLED_BACK.json` is written.
- **Boot hook without systemd.** `ON_BOOT` needs systemd, so on OpenWrt and
  OpenRC a pending change survives a reboot. An init script (`/etc/init.d`
  with `START=99` under procd, an OpenRC `local.d` script) could run `--boot`
  the same way. It needs the boot id check (`/proc/sys/kernel/random/boot_id`
  exists there too) and a contract test that installs into a fixture
  directory.
- **Built-in steps beyond file installs.** [REFERENCE.md](skills/staged-change/REFERENCE.md#changes-beyond-file-installs)
  tells the agent to hand-write unit enablement, runtime state and package
  steps. The two common ones could be config: `ENABLE`/`DISABLE` unit lists
  that record `systemctl is-enabled` and restore it, and runtime `sysctl`
  values recorded before and set back on rollback. The sysctl case matters
  because deleting a `sysctl.d` file does not restore the running value; an
  eval case already checks that the agent handles this.
- **Detached apply in `--status`.** After a lost session, `--status` shows the
  markers and the timer but not whether the detached apply is still running
  or how it ended. Add `apply_running` and `apply_exit` from the unit (or PID)
  and `apply.exit`.
- **Several transactions at once.** Applying dependent transactions from one
  `run.sh` is documented as a manual pattern (apply in order, roll back in
  reverse). A group file listing the transactions, with one `--accept` and
  one reverse-order rollback, would remove the manual bookkeeping. Low
  priority until a real change needs it.

## Consistency

- **Binary files in `--diff`.** `deploy.py` prints `Binary files <live> and
  <live> (staged) differ`, as GNU `diff` does; BusyBox `diff` names the real
  paths (`Files <a> and <b> differ`). Detect NUL bytes in `deploy.sh` and
  print the `deploy.py` line, so the two variants match exactly.

## Testing

- **Real reboot.** The boot hook is tested by simulating a change of boot id,
  and its unit passes `systemd-analyze verify`, but no host has rebooted with
  a pending transaction. Test `rollback` and `rearm` on a disposable VM.
- **System scope on real systemd.** End-to-end runs so far used the user
  manager. Run the timer, `--extend`, the boot hook and `--apply-detached`
  as root on a disposable VM.
- **OpenWrt.** `deploy.sh` is tested under BusyBox `sh` with the required
  applets only, never on an OpenWrt image. The `openwrt/rootfs` container
  could run the contract tests in CI with the image's own BusyBox, `logd`
  and no systemd.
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
