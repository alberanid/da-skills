# staged-change reference

Consult the section you need; [SKILL.md](SKILL.md) holds the steps.

## Transaction directory

`/root/.backups/<name>-<stamp>/`, mode 0700, written only by `deploy.py`:

| Entry | Written by | Meaning |
|---|---|---|
| `deploy.py`, staged files | `run.sh` | the reviewed change |
| `previous/` | `--apply` | originals, `NN-<basename>`, modes preserved |
| `before.json` | `--apply` | previous hashes/modes/owners, created directories, invariants; its presence makes the transaction used |
| `verified.json` | `--apply`, `--verify`, `--accept` | last passing verification |
| `ACCEPTED.json` | `--accept` | blocks `--rollback` |
| `ROLLED_BACK.json` | `--rollback` | restore done; `invariants_differ` lists what did not come back |

With `STAGE_OUT` set, each JSON file is copied there, owned by the staging
directory's owner, mode 0600. Evidence holds hashes, modes and probe results:
keep secret values out of `probes()` and `check_target()`.

The timer is the transient unit `<name>-<stamp>-rollback.timer`, made by
`systemd-run --on-active=<ROLLBACK_AFTER>`. When it fires it runs
`deploy.py --rollback`, and its output goes to
`journalctl -u <name>-<stamp>-rollback.service`. Every mode except `--check`
and `--status` takes an exclusive lock on the transaction directory. So a
rollback fired by the timer while `--accept` is running waits for it, then
finds `ACCEPTED.json` and refuses.

## Changes beyond file installs

Add each extra effect as a step in `apply()` after the file installs, with its
inverse in `rollback()`. Record its previous state in `before.json`, check it
in `verify()`, and test both directions in a fixture.

- Unit enablement: record `systemctl is-enabled`. Apply with `enable`/`disable`.
  Restore the recorded value.
- Runtime state that is not in a file (sysctl, `ip rule`, `nft` sets): record
  it with the tool's JSON output (`ip -j`, `nft -j`). Persist it through a file
  in `FILES` where the system allows that.
- Packages: pin the exact version and record the previous one. A package
  rollback is often not clean (maintainer scripts, migrations), so say so
  before applying.
- Validators that take a path (`nft -c -f`, `sshd -t -f`, `visudo -cf`,
  `nginx -t -c`) can also check the staged file in `--check`, before anything
  is installed.

## Changes that can cut the SSH session

When the change restarts `sshd`, rewrites the firewall, or moves the route the
session uses, the apply can die with the session. The timer still restores the
host, but the output is lost. Start the apply detached and read it from the
journal:

```sh
sudo systemd-run --unit=<name>-<stamp>-apply sh ~/<name>-stage/run.sh
journalctl -u <name>-<stamp>-apply.service
```

Keep a second session open over another path (console, out-of-band network)
when one exists.

## Hosts without systemd or Python

Without systemd (OpenWrt, BusyBox), arm the rollback with
`setsid sh -c 'sleep 600; exec <rollback>' </dev/null >>"$T/rollback.log" 2>&1 &`
and write its PID to the transaction directory. Disarming is `kill` of that
PID, after checking that `/proc/<pid>/cmdline` still names the rollback. Where
`at` exists, `echo '<rollback>' | at now + 10 minutes` is an alternative. Its
job number serves as the handle for `atrm`.

Without Python, port the same modes and markers to a POSIX `sh` script.
`sha256sum` replaces hashlib. `cp -p` into the transaction directory replaces
`previous/`. Install to a temporary name followed by `mv` to keep writes
atomic. Keep one `PASS`/`FAIL` line per mode.

## Several transactions at once

Give each one its own directory and timer, and apply them in dependency order
from one `run.sh`. Accept them in the same order and roll back in reverse. One
`run.sh` that applies several needs `set -e` between them. A failed second
apply has already rolled back on its own, but the first is still pending. Say
which one in the report.

## Rolling back an accepted change

This is the user's decision. Once they make it: check that the live files still
match the staged ones (`--verify`), remove `ACCEPTED.json`, then run
`--rollback`. When later changes have built on the accepted one, roll those
back first, newest first.

## Failure modes

- **Drift at apply** (`differs from reviewed base`): someone changed the file
  after review. Re-read it, rebuild and re-diff, and stage a new transaction.
- **Timer fired during read-back**: `ROLLED_BACK.json` exists, and accept
  refuses. Stage a new transaction with a longer `ROLLBACK_AFTER` if the
  read-back needs one.
- **Rollback refused, `changed outside this transaction`**: a third version is
  live, probably a manual fix. The script restores nothing. The originals are
  in `previous/`. Decide by hand.
- **Rollback restored the files but invariants differ**: the restart did not
  bring the old behaviour back, for example because of runtime state or a
  dependent service. `ROLLED_BACK.json` names the keys. Diagnose before
  retrying.
- **Rollback fails partway** (a reload command fails): the timer is already
  disarmed. Finish from `previous/` by hand, using `before.json` for modes and
  owners.
- **`systemd-run` refuses** (the unit name already exists): the apply aborts
  before any write and the transaction stays unused. Inspect the leftover
  unit, then choose a new stamp.
