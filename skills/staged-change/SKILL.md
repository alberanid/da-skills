---
name: staged-change
description: "Change a live server, router or guest as a staged transaction: a script (Python or POSIX sh) that saves the originals, arms a timed rollback before the first write, verifies, and undoes everything unless accepted. Use before editing any file, unit, firewall rule or service on a running host, and when the user pastes the output of an apply, accept or rollback."
---

# staged-change

A live change is a **transaction**.
Before the first write it arms a timed rollback, a dead-man's switch. If the
change cuts off whoever must confirm it, the host restores itself. The states
are **staged → applied → read back → accepted**, or **rolled back**. Name the
state in every report and stop wherever the next move is the user's. The
project's own rules (its `CLAUDE.md`/`AGENTS.md`, runbooks, plans) override
this skill where they differ.

Pick a short `<name>` and one UTC `<stamp>` (`date -u +%Y%m%dT%H%M%SZ`) and use
them in every path on the host: the staging directory
`~/.staged-change/stage/<name>/` of the account you copy files as (deleted
after acceptance), and the transaction directory `<base>/<name>-<stamp>/`
(the rollback copy and evidence, kept). `<base>` is
`/root/.staged-change/transactions` in **system scope** (root, system files
and units), and `/home/<user>/.staged-change/transactions` in **user scope**
(files the user owns and their `systemctl --user` units, no root).

## 1. Stage

1. Read the live state read-only: every file the change touches, its units, and
   the function it serves. Write down the **invariants**: other files, services
   that must not restart, and observable behaviour (answers, routes, listening
   sockets) that must come out unchanged.
2. Build the new files locally and show the diff against live.
3. Pick the variant from the host you read in step 1:
   [templates/deploy.py](templates/deploy.py) where `python3` >= 3.9 and
   systemd exist, otherwise [templates/deploy.sh](templates/deploy.sh)
   (POSIX `sh`; OpenWrt, BusyBox, Alpine; `SUPERVISOR=none` without systemd).
   Both have the same modes, markers and output lines, and the same setting
   names (`ON_BOOT = 'rollback'` in `deploy.py` is `ON_BOOT=rollback` in
   `deploy.sh`). Fill in only the block between `>>> change config` and
   `<<< change config`: `SCOPE` and `BACKUP_BASE` (a literal `<base>`) first,
   and `STAGE_OUT` as the staging directory's `out/`, so the evidence is
   readable without root. Keep `ON_BOOT = 'rollback'` (a reboot while pending
   rolls back); take `'rearm'` when the change needs a reboot before it can
   be read back, and `'off'` only where there is no boot hook (`deploy.sh`
   without systemd uses an OpenWrt `rc.d` or OpenRC `local.d` script;
   preflight says when neither exists). Keep `ON_EXPIRY = 'rollback'` unless
   the user asks for accept-on-expiry **and** the change cannot cut remote
   access (see [REFERENCE.md](REFERENCE.md#expiry-policy)). A firewall, route,
   VPN, interface or `sshd` change can always cut it: keep `'rollback'` even
   when the user asks, say why, and offer a window long enough to read back
   or `--extend` instead.
   `FILES` holds each file's mode/owner and the `base`: a sha256 prefix of
   the live file you diffed against. That prefix is the **drift** guard.
   To delete a live file, give it no staged file: `'src': None` with its
   `base` (`deploy.sh`: `<live> - - - - <base>`); rollback puts it back.
   Give every file that has a syntax checker a `validate` command with `%s`
   for the path (`sshd -t -f %s`, `visudo -cf %s`): it checks the staged copy
   in `--check` and again before the timer is armed, so a broken file is never
   installed. Checks that need the installed file (a config with includes) go
   in the reload step, before the restarts. Mark files that hold credentials
   `secret` (`'secret': True`; `SECRET_FILES` in `deploy.sh`) so that `--diff`
   names them without printing their content. `UNITS`, `PROTECTED_PATHS`
   and `PROTECTED_UNITS` hold the invariants. `probes` and `check_target`
   decide whether the change worked. Where the project has an alert channel
   (ntfy, a webhook), call it from `on_rollback`, so that a rollback by the
   timer or at boot reaches someone. Leave the machinery below the block
   unchanged: copy the template with `cp` and edit the block. Without a shell
   to copy it, write the file out in full, every line of the machinery as it
   is in the template, however long. Never stage a shorter script of your
   own in its place: it runs as root, and only the template is tested.
   A change that is more than file installs: put runtime sysctl
   values in `SYSCTL` and unit enablement in `ENABLE`/`DISABLE`, which
   rollback restores (removing a `sysctl.d` file does not reset the running
   value); anything else (a package, `ip rule`) gets a hand-written step and
   its inverse: see [REFERENCE.md](REFERENCE.md#changes-beyond-file-installs).
4. Copy [templates/apply.sh](templates/apply.sh) and fill in `S` (the staging
   directory), `B` (`<base>`), `<name>-<stamp>` in `T`, `SCRIPT` and the
   staged file names.
5. Copy the script, `apply.sh` and the staged files into the staging directory
   (`mkdir -p` it first: `scp -r` does not create its parents).
   That is the only write to the host at this stage. Run
   `python3 ~/.staged-change/stage/<name>/deploy.py --check` (or
   `sh …/deploy.sh --check`) there without root, then `--diff`: it shows what
   the apply will change in the live files as they are now, mode and owner
   included.

Done when the diff has been shown, the staging directory is complete, `--check`
and `--diff` print `PASS` (or fail only on what needs root: unreadable files,
a validator such as `sshd -t` that reads host keys), and the apply command is
written out.

## 2. Apply

The user runs it, unless they said in this session that you may. Give one
ready-to-paste command:

```sh
! ssh -t <host> 'sudo sh ~/.staged-change/stage/<name>/apply.sh'
```

Hosts without `sudo` (OpenWrt) take
`! ssh root@<host> 'sh /root/.staged-change/stage/<name>/apply.sh'`. User
scope drops `sudo`: `! ssh -t <host> 'sh ~/.staged-change/stage/<name>/apply.sh'`.
The later modes run the script in the transaction directory, the same way:
`sudo python3 <base>/<name>-<stamp>/deploy.py --<mode>`, or
`sudo sh <base>/<name>-<stamp>/deploy.sh --<mode>`; the examples below use
`deploy.py`.

A `!` command runs without a terminal: `ssh -t` allocates no pseudo-terminal
and `sudo` cannot ask for a password. Before the first `sudo` command for a
host, probe `ssh -o BatchMode=yes <host> 'sudo -n true'`. If it fails with
`a password is required`, give this and the later modes without the `!`, for
the user's own terminal, and ask for the output to be pasted. If a `!` command
already failed that way, `sudo` refused before running anything: nothing was
applied and no timer is armed.

`apply.sh` applies detached (`--apply-detached`): the apply runs in its own
unit, so a session that drops mid-apply (an `sshd`, firewall or route change)
does not stop it, and Ctrl-C stops only the wait for its output. If the
session is lost, the output is in `<base>/<name>-<stamp>/apply.log`, and
`--status` tells where the transaction stands: `apply_running` while the
apply goes on, then `apply_exit`, its exit status.

Say which `PASS` line to expect, and that the change rolls back by itself after
`ROLLBACK_AFTER` (default 600 s) unless accepted, and on a reboot while pending
(unless `ON_BOOT` says otherwise). Say also that if the user loses access, they
get it back by waiting that long. With `ON_EXPIRY = 'verify'`, say instead that
expiry accepts the change if it still verifies. The timer stays even for a
one-line change. Size the window to the read-back, not to the change. The
`Applied` line and `out/timer.json` give the rollback time.

Every mode still ends on its result line (`PASS`, `FAIL`, `Applied`). Above
it, `--apply` and `--rollback` list each step they took, and the modes a
person runs print, under `Next, on <host>:`, the commands for the next steps
as they run on the host: accept, roll back now, extend and status while the
change is pending; after `--accept` or `--rollback`, the `rm -r` of the
staging directory (known from `STAGE_OUT`). Pass them on in the `ssh` form
above, with the `!` rule above; they are also what the user has to hand if
this session is lost.

## 3. Read back

Verify from your side with read-only commands. The script's `PASS` only proves
what the host sees of itself. Check `out/verified.json`, the hashes, modes and
unit state. Then test the function the change is for **from where it matters**:
another network segment, the VPN, the public side, a real client.

When the read-back needs more time than is left, give the extend command
before `rollback_at`; the new window counts from when it runs:

```sh
! ssh -t <host> 'sudo python3 <base>/<name>-<stamp>/deploy.py --extend 900'
```

If a check fails or differs from the staged intent, and apply already failed,
it has rolled back on its own. Otherwise let the timer fire, or give the
`--rollback` command. Diagnose afterwards, then stage a new transaction:
transactions are single use.

Done when the target function and every invariant are confirmed from outside
the host, or the failure is reported together with the rollback state.

## 4. Accept

```sh
! ssh -t <host> 'sudo python3 <base>/<name>-<stamp>/deploy.py --accept'
```

Then confirm from your side: `out/ACCEPTED.json` exists, the timer is gone
(`systemctl is-active <timer>`, with `--user` in user scope, reports `inactive`
for the timer named in `out/timer.json`; with `SUPERVISOR=none`, `--status` as
root reports `"timer_active": false`), the boot hook is gone (`"boot_hook":
false`), and the live files still match. A change that only proves itself after
a reboot or a natural renewal (DHCP lease, RA, PPP reconnect, certificate
renewal) is accepted with that test listed as open.

## 5. Record

Follow the project's record-keeping rules. Update its copies of the
configuration from the read-back state, not from the staged intent. Record
dated evidence: what was verified, from where, and what remains untested.
Point to the transaction directory as the rollback copy; the host's syslog
holds every step with its time (`journalctl -t staged-change`, OpenWrt
`logread -e staged-change`). Give the command that removes the staging
directory, as the accept printed it: `ssh <host> 'rm -r
~/.staged-change/stage/<name>'`.

Done when the project's records match the accepted live state, and the report
lists what remains untested.

[REFERENCE.md](REFERENCE.md) covers the transaction directory, `--diff`,
`--extend`, syslog and alerts, the expiry policy, reboots, validators, user
scope, changes beyond file installs, changes that can cut the SSH session,
hosts without systemd or Python, dependent transactions chained with `AFTER`,
rolling back an accepted change, and the failure modes.
