# staged-change reference

Consult the section you need; [SKILL.md](SKILL.md) holds the steps.

## Transaction directory

`BACKUP_BASE/<name>-<stamp>/`, mode 0700, written only by the transaction
script. Both variants write the same JSON markers (the keys below):

| Entry | Written by | Meaning |
|---|---|---|
| `deploy.py` or `deploy.sh`, staged files | `run.sh` | the reviewed change |
| `previous/` | `--apply` | originals, `NN-<basename>`, modes preserved |
| `before.json` | `--apply` | `previous` (hash/mode/owner/group/copy, or null), `created_dirs`; its presence makes the transaction used |
| `timer.json` | `--apply`, `--extend` | armed timer (unit, or PID without systemd), `generation`, `seconds`, `armed_at`, `rollback_at` |
| `verified.json` | `--apply`, `--verify`, `--accept` | last passing verification |
| `ACCEPTED.json` | `--accept` | blocks `--rollback` |
| `ROLLED_BACK.json` | `--rollback` | restore done; `invariants_differ` lists what did not come back |

`deploy.py` keeps the invariants inside `before.json`. `deploy.sh` keeps its
machine state in text files instead: `previous/index`,
`previous/created_dirs`, `invariants.before`/`invariants.after` (one
`key value` line each), `timer.id` (`id generation rollback_at`), and, with
`SUPERVISOR=none`, `rollback.log`.

With `STAGE_OUT` set, each JSON file is copied there, owned by the staging
directory's owner, mode 0600. Evidence holds hashes, modes and probe results:
keep secret values out of `probes()` and `check_target()`.

With systemd, the timer is the transient unit `<name>-<stamp>-rollback.timer`,
made by `systemd-run --on-active=<ROLLBACK_AFTER>s` with `AccuracySec=1s`
(systemd's default lets a timer fire up to a minute late). When it fires it runs
`--rollback`, and its output goes to
`journalctl -u <name>-<stamp>-rollback.service`.

`--extend [SECONDS]` re-arms the rollback SECONDS (default `ROLLBACK_AFTER`)
from now. It arms generation N+1 (`<name>-<stamp>-rollback-<N>`, or a new
`sleep` process) and only then stops the old timer, so the change is never
unprotected. It refuses after acceptance or rollback, and when no timer is
armed (one that already fired cannot be revived: stage a new transaction). If
the old timer will not stop, it fails and names the old rollback time, which
still holds.

Every mode except `--check`
and `--status` takes an exclusive lock on the transaction directory (`flock`;
`deploy.sh` falls back to a `.lock` directory holding the PID). So a rollback
fired by the timer while `--accept` is running waits for it, then finds
`ACCEPTED.json` and refuses.

## Validators

A `FILES` entry's `validate` is a command run on the staged copy, with every
`%s` in an argument replaced by that copy's path: `['sshd', '-t', '-f', '%s']`
in `deploy.py`, the rest of the `FILES` line (`sshd -t -f %s`, split on
blanks, no quoting or shell syntax) in `deploy.sh`. `--check` runs it, and
`--apply` runs it again in its preflight, as root, before saving the originals
or arming the timer. A non-zero exit refuses the apply with
`validate failed: <live>: <first output line>`, or `exit <n>` when the
validator printed nothing.

It suits self-contained files: `sshd -t -f`, `visudo -cf`, `named-checkzone`,
`nginx -t -c` for a complete `nginx.conf`. The staged copy lives in the
transaction directory, so a validator that resolves includes or relative paths
from the file's own directory checks the wrong tree. Run that kind (`nft -c -f
/etc/nftables.conf` with includes, `nginx -t`, `named-checkconf`) at the start
of the reload step instead: it then sees the installed files, and a failure
rolls back at once. Some validators need root (`sshd -t` reads the host keys),
so `--check` without root fails on them; the apply runs them as root.

## User scope

`SCOPE = 'user'` (`SCOPE=user`) changes files the user owns and their
`systemctl --user` units, without root: dotfiles, a user service, an
application's config under `~`. It runs as that user and refuses root;
`systemctl` and `systemd-run` get `--user`, so the timer lives in the user's
systemd manager. Preflight refuses:

- a `FILES` owner other than the running user (chown to another user needs
  root);
- with systemd, a user without lingering (`loginctl enable-linger <user>`):
  without it the user manager, and the timer with it, stops when the last
  session ends, so a change that cuts the session would never roll back.

`BACKUP_BASE` is a literal path (`/home/<user>/.local/state/staged-change`):
the rollback runs from the user manager, whose environment need not match the
login shell's `$XDG_STATE_HOME`. `RELOAD`/`reload()` commands write
`systemctl --user` themselves. Run the modes from a login session over `ssh`,
not through `sudo -u`, which leaves no `XDG_RUNTIME_DIR` and so no user bus.
Without systemd (`SUPERVISOR=none`) the `sleep` timer survives logout unless
logind runs with `KillUserProcesses=yes`.

## Changes beyond file installs

Add each extra effect as a step in `apply` after the file installs, with its
inverse in `rollback`; extend `tests/test_staged_change.py` in the plugin
repository when the step belongs in the template itself. Record its previous state in `before.json`, check it
in `verify()`, and test both directions in a fixture.

- Unit enablement: record `systemctl is-enabled`. Apply with `enable`/`disable`.
  Restore the recorded value.
- Runtime state that is not in a file (sysctl, `ip rule`, `nft` sets): record
  it with the tool's JSON output (`ip -j`, `nft -j`). Persist it through a file
  in `FILES` where the system allows that.
- Packages: pin the exact version and record the previous one. A package
  rollback is often not clean (maintainer scripts, migrations), so say so
  before applying.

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

Use `deploy.sh`. Besides shell builtins it runs `basename cat chmod chown cp
cut date dirname grep head id mkdir mktemp mv pidof rm rmdir sed sha256sum
sleep sort stat tr uname` (`flock` when present), all BusyBox applets. Builds
trim applets (OpenWrt; Ubuntu's 1.37 has no `nohup`), so check before staging:

```sh
for a in basename cat chmod chown cp cut date dirname grep head id mkdir mktemp mv pidof rm rmdir sed sha256sum sleep sort stat tr uname; do command -v "$a" >/dev/null || echo "missing $a"; done
```

It is tested under dash and under BusyBox `sh` with exactly these applets on
`PATH`, not on a real OpenWrt image.

With `SUPERVISOR=none` (or `auto` on a host without `/run/systemd/system`),
the timer is `sh -c 'trap "" HUP; sleep N; exec sh deploy.sh --rollback'` in
the background, with its PID in `timer.id` and its output in `rollback.log`.
Disarming kills that PID after checking that `/proc/<pid>/cmdline` still names
the timer. The default `unit_active` and `unit_start`
then use `pidof`, which catches a crashed or restarted daemon by name; override
them in the config block for the host's service manager (OpenWrt
`/etc/init.d/<svc> running`, OpenRC `rc-service <svc> status`).

OpenWrt has no `sudo` and often no `bash`: run `run.sh` and the modes as
`root` with `sh`. A `uci` change is a file under `/etc/config/`: stage the
file itself, and reload with the service's init script
(`/etc/init.d/network reload`).

Neither timer survives a reboot: a transient systemd timer is gone after one,
like the background `sleep`. A change that can hang the host, so that only a
power cycle recovers it, keeps its change after that power cycle. Make it
non-persistent first where the system allows (runtime-only `nft` or `ip`
commands, persisted in a second transaction once proven), or keep a console at
hand.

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
  refuses. Stage a new transaction, and use `--extend` before `rollback_at`
  next time the read-back runs long.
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
