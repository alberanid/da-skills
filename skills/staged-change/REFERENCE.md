# staged-change reference

Consult the section you need; [SKILL.md](SKILL.md) holds the steps.

## Transaction directory

`BACKUP_BASE/<name>-<stamp>/`, mode 0700, written only by the transaction
script. Both variants write the same JSON markers (the keys below):

| Entry | Written by | Meaning |
|---|---|---|
| `deploy.py` or `deploy.sh`, staged files | `apply.sh` | the reviewed change |
| `previous/` | `--apply` | originals, `NN-<basename>`, modes preserved |
| `apply.log`, `apply.exit` | `--apply-detached` | the detached apply's output, and its exit status once it ends; `apply.log` claims the transaction |
| `before.json` | `--apply` | `previous` (hash/mode/owner/group/copy, `xattrs` in `deploy.py`, or null), `created_dirs`, `boot_id`; its presence makes the transaction used |
| `timer.json` | `--apply`, `--extend` | armed timer (unit, or PID without systemd), `generation`, `seconds`, `armed_at`, `rollback_at` |
| `verified.json` | `--apply`, `--verify`, `--accept` | last passing verification |
| `boot.json` | `--boot` | the boot that re-armed the window (`ON_BOOT='rearm'`) |
| `ACCEPTED.json` | `--accept`, `--expire` | `by`: `user` or `expiry`; blocks `--rollback` |
| `ROLLED_BACK.json` | `--rollback`, `--expire`, `--boot` | every file restored; `errors` lists the other steps that failed, `invariants_differ` what did not come back |
| `boot.log` | `--boot` from an init script | its output (`deploy.sh` without systemd) |
| `dependents` | a dependent's `--apply` | one line per transaction applied with `AFTER` naming this one |

`deploy.py` keeps the invariants inside `before.json`. `deploy.sh` keeps its
machine state in text files instead: `previous/index`,
`previous/created_dirs`, `invariants.before`/`invariants.after` (one
`key value` line each), `timer.id` (`id generation rollback_at`), `boot_id`
and `boot_id.rearmed`, and, with `SUPERVISOR=none`, `rollback.log` and
`apply.pid` (the detached apply's shell).

With `STAGE_OUT` set, each JSON file is copied there, owned by the staging
directory's owner, mode 0600. The copies are best effort: when the staging
directory is gone or cannot be written, the mode prints a `warning:` line and
goes on; the markers in the transaction directory are what counts. Evidence
holds hashes, modes and probe results: keep secret values out of `probes()`
and `check_target()`.

With systemd, the timer is the transient unit `<name>-<stamp>-rollback.timer`,
made by `systemd-run --on-active=<ROLLBACK_AFTER>s` with `AccuracySec=1s`
(systemd's default lets a timer fire up to a minute late). When it fires it runs
`--expire`, and its output goes to
`journalctl -u <name>-<stamp>-rollback.service`.

`--extend [SECONDS]` re-arms the rollback SECONDS (default `ROLLBACK_AFTER`)
from now. It arms generation N+1 (`<name>-<stamp>-rollback-<N>`, or a new
`sleep` process) and only then stops the old timer, so the change is never
unprotected. It refuses after acceptance or rollback, and when no timer is
armed (one that already fired cannot be revived: stage a new transaction). If
the old timer will not stop, a `warning:` line names it. Each timer runs
`--expire <generation>`: one that `--extend` has replaced, whether it would not
stop or fired while `--extend` held the lock, does nothing.

Every mode except `--check`, `--diff`, `--status` and the `--apply-detached`
follower takes an exclusive lock on the transaction directory (`flock`;
`deploy.sh` falls back to a `.lock` directory holding the PID and the boot id,
and takes over one whose holder died or is of an earlier boot). So a timer
that fires while `--accept` is running waits for it, then finds
`ACCEPTED.json` and does nothing.

`HOST` is compared with `uname -n` until `before.json` exists. After that the
transaction belongs to the host it was applied on, so a change of the hostname
itself (or one that a DHCP lease makes meanwhile) can still be accepted or
rolled back.

## Output

Every mode ends on one result line, `PASS …` or `FAIL <mode>: …` (`--apply`:
`Applied at …`), the only lines that go to syslog. Above it:

- `--apply` lists its steps as it takes them: `saved originals in …`,
  `armed <timer>: rollback at …`, `boot hook installed: …`, `created <dir>`,
  `installed <live> (<mode> <owner>:<group>)`, `removed <live>`, `set sysctl k=v`,
  `enabled`/`disabled <unit>`, `ran <command>` (`ran reload()` in
  `deploy.sh`); `--rollback` likewise (`restored`, `removed`, `ran`). In a
  detached apply they are in `apply.log`, the record of how far it got.
- `--status` describes the state in `label: value` lines (`transaction`,
  `state`, `rollback`, `boot hook`, `after`, `dependent`) before its JSON
  line.
- `Next, on <host>:` followed by indented `<what>: <command>` lines: the
  commands for the next steps, as they run on the host. Pending (after
  `--apply`, `--extend`, `--verify`, and in `--status`): accept, roll back
  now, extend by `ROLLBACK_AFTER` (only while a timer is armed) and status.
  After `--accept` or `--rollback`: `rm -r` of the staging directory, the
  parent of `STAGE_OUT`, while it exists (none without `STAGE_OUT`). From the
  staging directory with `apply.sh` next to the script, `--check` and `--diff`:
  the `--diff` and `apply.sh` commands. A detached apply this session stopped
  following: reading `apply.log`, and status.

Commands that need the scope's privileges start with `sudo` in system scope
when `sudo` is installed (not on OpenWrt; harmless for root), and without it
in user scope. `--expire` and `--boot` print no next steps (nobody reads them
as they happen), nor do the dependents they roll back, nor does a failed
`--apply` (its `FAIL` line says why), nor
the earlier transactions that a chained `--extend` runs: the last one, the
chain's handle, gives them. Plain ASCII, no colour or terminal control.

## Probes

`probes()` is compared after the reload of an apply and of a rollback, and by
`--verify` and `--accept`. A service that has just restarted may not answer
yet, so while only probes differ (or, in `deploy.py`, `probes()` raises) the
comparison is repeated every second for `PROBE_WAIT` seconds (30 by default; 0
compares once). A changed protected path or unit start time fails at once. A
probe that never comes back therefore delays the rollback of a failed apply by
that long, and the end of the rollback too if it is still wrong there. Give
the commands in `probes()` a short timeout of their own. `check_target()` runs
once, after the probes agree: use `wait_for()` in `deploy.py`, or a loop in
`deploy.sh`, for what needs time there.

## Syslog and alerts

With `SYSLOG` on (the default), every mode that takes the lock sends each of
its result lines (`PASS`, `FAIL`, `Applied`) to syslog through `logger`:
tag `staged-change`, facility `user`, `err` for `FAIL` and `notice` otherwise,
message `<name>-<stamp> <mode>: <line>`. The read-only modes log nothing. So
the host keeps the timeline of every transaction, including what the timer
and the boot hook did while nobody watched: `journalctl -t staged-change`, or
`logread -e staged-change` on OpenWrt; a central log collector picks it up
with the rest. Logging is best effort: without `logger` or a syslog daemon the
modes run unchanged.

`on_rollback()` (empty by default) is the alert for what happens unattended.
It runs once, at the end of `--expire` or `--boot`, when that mode rolled the
change back or ended on `FAIL` (a rollback that found a file changed outside
the transaction, a lock it could not take). Its argument is the syslog message
of the final line: `<name>-<stamp> --expire: PASS rolled back; ...`. A manual
`--rollback`, a failed `--apply` and an accept at expiry do not call it: someone
reads their output, or nothing went wrong. Use a command with its own short
timeout (`ntfy publish`, `curl -m 10`, `wget -T 10`); its failure goes to
stderr (the timer's journal) and changes neither the result nor the exit
status.

## Diff

`--diff` prints, for each file, what `--apply` would change in the live file as
it is now: mode, owner and group changes, `new file` for a file that does not
exist yet, then a unified diff from the live content to the staged one (`diff
-u` in `deploy.sh`, the same format from `difflib` in `deploy.py`; a file with
a NUL byte gets one line, `Binary files <live> and <live> (staged) differ`). It
ends on `PASS diff: <n> of <m> files differ`. Like `--check` it is read-only,
takes no lock and runs from the staging directory, without root where the live
files are readable. It does not check drift against `base`: `--check` does. A
file marked `secret` gets `content differs (secret: not shown)` instead of its
diff.

## Expiry policy

`--expire` is what the timer runs. With `ON_EXPIRY = 'rollback'` (the
default) it rolls back. With `'verify'` it runs `--accept` instead, which
verifies first: `ACCEPTED.json` gets `"by": "expiry"` when everything passes;
any failure rolls back and is reported on the final `FAIL` line.

Use `'verify'` only when the user asks for it and the change cannot cut remote
access: a self-check on the host does not notice a firewall rule, route or
`sshd` setting that locks out everyone else, and would accept it. Both
conditions hold or it stays `'rollback'`: a firewall, route, VPN, interface or
`sshd` change keeps it even when the user asks, with the reason. It suits
long soaks of changes the host can judge by itself (a service setting, a cron
job, a monitoring rule). Preflight refuses it without `probes()`, because the
file hashes alone prove nothing about behaviour. `--extend` usually covers the
same need with less risk.

## Reboots

A reboot ends the timer. Without a boot hook, a pending change stays live
after the reboot, unaccepted and unprotected; a change that crashes the host
would come back with it. With `ON_BOOT` other than `'off'`, `--apply` installs
a boot hook before the first write: the oneshot unit
`<name>-<stamp>-boot.service` in `/etc/systemd/system` (user scope:
`~/.config/systemd/user`), enabled by a symlink in `multi-user.target.wants/`
(`default.target.wants/`). It is written as files only, without
`daemon-reload`, because only the next boot has to load it. `--accept` and
`--rollback` remove it; a leftover one finds the transaction settled at boot
and removes itself.

At boot the unit runs `--boot`:

- `ON_BOOT = 'rollback'` (the default) rolls the pending change back.
- `ON_BOOT = 'rearm'` arms a fresh `ROLLBACK_AFTER` window the first time,
  for a change that needs a reboot before it can be read back (kernel command
  line, `fstab`, boot-time network). Read back, then accept. Any later boot
  with the change still pending rolls back, so a crash loop cannot keep it.
- With no reboot since the window was armed (same `/proc` boot id), `--boot`
  does nothing.

Unit start times (`PROTECTED_UNITS`) are compared only within one boot; after
a reboot every unit has restarted, so verify and rollback skip them and still
compare files, paths and probes.

A crash or a power loss is a reboot too, and can come seconds after the
first write. So `--apply` runs `sync` before that write: the hook, the script
and the originals are on disk by then (a `sync` that hangs or fails refuses
the apply). Installed and restored files are synced before they are renamed
into place, and the markers as they are written.

The hook runs only once the host boots far enough to reach
`multi-user.target`. A change that stops the boot before that (`fstab`,
initramfs, the kernel command line on a host that fails to come up) still
needs a console. Make such a change non-persistent first where the system
allows (runtime-only `nft` or `ip` commands, persisted in a second
transaction once proven).

Without systemd, `deploy.sh` installs an init script instead (`BOOT_HOOK`,
`auto` by default), system scope only:

- OpenWrt (`/etc/rc.common` exists): `/etc/init.d/staged-change-<name>-<stamp>`
  with `START=99`, enabled by the `/etc/rc.d/S99…` symlink that
  `/etc/init.d/<x> enable` would make.
- OpenRC (`/etc/local.d` exists): `/etc/local.d/staged-change-<name>-<stamp>.start`,
  run by the `local` service; preflight refuses unless it is in the default
  runlevel (`rc-update add local default`).

Both start `--boot` in the background, so the boot does not wait for a
rollback and procd's init timeout cannot cut it short; its output goes to
`boot.log` in the transaction directory, and its result lines to syslog once
`logd` or `syslogd` runs. A re-armed window then uses the background `sleep`
timer. With no hook available (`ON_BOOT needs a boot hook`), set
`ON_BOOT=off`: the host keeps a pending change after a reboot.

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

`BACKUP_BASE` is a literal path (`/home/<user>/.staged-change/transactions`),
not one built from `$HOME` or `$XDG_*`: the script also runs from the user
manager's timer and boot hook, whose environment need not match the login
shell's. `RELOAD`/`reload()` commands write `systemctl --user` themselves. Run
the modes from a login session over `ssh`, not through `sudo -u`, which leaves
no `XDG_RUNTIME_DIR` and so no user bus. Without systemd (`SUPERVISOR=none`)
the `sleep` timer survives logout unless logind runs with
`KillUserProcesses=yes`.

## Removing files

A `FILES` entry with `'src': None` (`deploy.sh`: `-` as the staged file, mode,
owner and group) removes the live file: a `conf.d` snippet, a unit's drop-in.
`base` is mandatory, so only the file that was reviewed goes. The apply saves
it like any other original and rollback restores it, with its mode and owner.
`--diff` prints `<live>: removed` and the content that goes; verify fails when
the file is there again, and rollback then restores nothing, as with any third
version. Its directory stays, even if empty. To remove a unit, put it in
`DISABLE` as well, if it is enabled: it is disabled before its file goes and
enabled again once the file is back. Stop it in the reload step and start it
in the rollback's.

## Extended attributes

Installing and restoring a file replaces its inode. `deploy.py` gives the new
one the extended attributes the live file had: `user.*`, POSIX ACL, file
capabilities, SELinux label. The staged mode still decides the group bits,
which are the ACL's mask. One it cannot set is named: `warning: not kept on
<live>: <names>` at the apply, `extended attributes not restored` in `errors`
at the rollback, whose files are back all the same. A file that is new gets
what its directory gives it. `before.json`, and so its evidence copy, holds
the values.

BusyBox has no tools for them, so `deploy.sh` keeps none. It runs `restorecon`
on what it installs and restores where that exists, which gives the policy's
label. `--check` and `--apply` print `warning: not kept on <live>: …` for what
gets lost, where `getfattr`, `getfacl` or `restorecon` can show it: use
`deploy.py` for that file, or set the ACL or label again in both `reload()`
and `rollback_reload()`. Without those tools nothing warns.

## Changes beyond file installs

Two steps are built in. `--apply` disables the `DISABLE` units, installs and
removes the files, sets `SYSCTL`, enables the `ENABLE` units and then runs
`RELOAD`. `before.json` records the previous state (`enablement`, `sysctl`),
verify checks the new one, and rollback restores it in the inverse order, so
that a unit's file is there whenever `systemctl` needs it:

- `SYSCTL`: runtime values, set with `sysctl -w`. Rollback sets each recorded
  value back, which deleting or restoring a `sysctl.d` file does not do.
  Persist the values with a `sysctl.d` file in `FILES`. System scope only;
  values compare with blanks squeezed (`net.ipv4.ip_local_port_range`).
- `ENABLE`/`DISABLE`: units for `systemctl enable`/`disable` (starting or
  stopping them stays in `RELOAD`). Rollback restores the recorded
  `is-enabled` state. Preflight accepts only units that are `enabled` or
  `disabled`, or, in `ENABLE`, `not-found` because `FILES` installs them;
  a `masked`, `static` or `alias` unit needs a hand-written step. Needs
  systemd (OpenWrt `/etc/init.d/<svc> enable`, OpenRC `rc-update` are
  hand-written).

`--diff` lists their changes too (`<unit>: disabled -> enabled`,
`sysctl <key>: 60 -> 10`).

Any other effect gets a hand-written step in `apply` after the file
installs, with its inverse in `rollback`; extend `tests/test_staged_change.py`
in the plugin repository when the step belongs in the template itself. Record
its previous state in `before.json`, check it in `verify()`, and test both
directions in a fixture.

- Runtime state that is not in a file (`ip rule`, `nft` sets): record
  it with the tool's JSON output (`ip -j`, `nft -j`). Persist it through a file
  in `FILES` where the system allows that.
- Packages: pin the exact version and record the previous one. A package
  rollback is often not clean (maintainer scripts, migrations), so say so
  before applying.

## Changes that can cut the SSH session

When the change restarts `sshd`, rewrites the firewall, or moves the route the
session uses, an apply running inside the session would die with it, halfway,
leaving the timer to restore the host. So `apply.sh` runs `--apply-detached`:
it starts `--apply` as the transient unit `<name>-<stamp>-apply.service`
(`systemd-run --collect`; without systemd, a background shell that ignores
SIGHUP), waits for it, prints its output and exits with its status. The apply
writes to `apply.log`, then its exit status to `apply.exit`. If the session
drops, or Ctrl-C stops the wait, the apply goes on: read `apply.log` and
`--status` from a new session. `--status` reports `"apply_running": true` until
the apply ends, then `"apply_exit"` (null when no detached apply finished);
`"after"` and `"dependents"` show a chain. A unit that ends without writing
`apply.exit` (killed, or the host rebooted) is reported as `apply ended without
a result`. The detached apply runs in the unit's clean environment, the same as
the rollback timer's.

`--rollback` runs in the session, but ignores its hangup and goes on without
a terminal to print to. Its result line is in syslog and `--status` tells how
it ended. The timer is disarmed only once every file is back, so a rollback
that is killed halfway is run again at `rollback_at`.

Keep a second session open over another path (console, out-of-band network)
when one exists.

## Hosts without systemd or Python

Use `deploy.sh`. Besides shell builtins it runs `basename cat chmod chown cp
cut date dirname grep head id ln ls mkdir mktemp mv pidof rm rmdir sed
sha256sum sleep sort sync tr uname`, all BusyBox applets; `stat` and `flock` when
present (without `stat` it reads modes and owners from `ls -ld`), `diff` for
`--diff` (without it `--diff` names each file whose content differs: diff a
read-back copy on the workstation), `sysctl` for `SYSCTL`, and `logger` for
syslog (skipped without it). Builds trim applets (OpenWrt's has no `stat`
or `diff`; Ubuntu's 1.37 has no `nohup`), so check before staging:

```sh
for a in basename cat chmod chown cp cut date dirname grep head id ln ls mkdir mktemp mv pidof rm rmdir sed sha256sum sleep sort sync tr uname; do command -v "$a" >/dev/null || echo "missing $a"; done
```

It is tested under dash, under BusyBox `sh` with exactly these applets on
`PATH`, and in CI on the `openwrt/rootfs` 24.10 image with its own BusyBox
(`tests/openwrt/Dockerfile`), never through a real OpenWrt boot.

With `SUPERVISOR=none` (or `auto` on a host without `/run/systemd/system`), the
timer is a background `sh -c` that ignores SIGHUP, waits on a background
`sleep N` and then runs `exec sh deploy.sh --expire`, with its PID in
`timer.id` and its output in `rollback.log`. Disarming kills that PID after
checking that `/proc/<pid>/cmdline` still names the timer; the timer's TERM
trap stops the `sleep` with it. The default `unit_active` and `unit_start` then use `pidof`, which
catches a crashed or restarted daemon by name; override them in the config
block for the host's service manager (OpenWrt `/etc/init.d/<svc> running`,
OpenRC `rc-service <svc> status`).

OpenWrt has no `sudo` and often no `bash`: run `apply.sh` and the modes as
`root` with `sh`. A `uci` change is a file under `/etc/config/`: stage the
file itself, and reload with the service's init script
(`/etc/init.d/network reload`).

The boot hook is an init script there (OpenWrt `rc.d`, OpenRC `local.d`;
see [Reboots](#reboots)).

## Several transactions at once

Changes that build on each other (a package config, then the firewall rule that
opens its port) are separate transactions, each with its own directory and
timer, chained with `AFTER`: the later one names the earlier one's directory.
Stage them together, with the stamps fixed in each `apply.sh`, and apply in
order: `sudo sh ~/.staged-change/stage/<first>/apply.sh && sudo sh
~/.staged-change/stage/<second>/apply.sh`. The `&&` matters: a failed first
apply has already rolled back, and the second must not run on top of it.

| Action | Effect on the chain |
|---|---|
| `--apply` of the later one | refused unless the earlier one is applied and not rolled back; records itself in the earlier one's `dependents` under its lock |
| `--rollback`, expiry or boot rollback of the earlier one | rolls back each pending dependent first, newest first, while its own timer still holds; a dependent whose files cannot come back (accepted, or changed since) refuses it before anything is restored here; one whose files are back but with errors does not, and is named in this one's `errors` |
| `--accept` of the later one | accepts the earlier one first; refused while the earlier one is not accepted |
| `--extend` of the later one | extends the earlier one first, so it does not expire under the later one |
| `--status` | `after` and `dependents` |

So the last transaction is the handle for the chain: `--extend` and
`--accept` on it act on all of them, in order. A rollback of the later one
alone leaves the earlier one pending under its own timer. Stage a chain
with the same `ROLLBACK_AFTER` throughout: the earlier one then expires
first and rolls the whole chain back in reverse. `ON_EXPIRY='verify'` on a
later one rolls it back when its earlier one is still pending at expiry.
Both variants can be mixed in a chain; the scripts must keep their names,
`deploy.py` and `deploy.sh`.

Without `AFTER`, two pending transactions must not change the same file, unit
(`ENABLE`/`DISABLE`) or `SYSCTL` key: each rollback puts back what its own
apply found, so the later one would restore the earlier one's version after the
earlier timer has gone. Preflight refuses the second, whichever variant wrote
the first: `pending transaction <dir> already changed <names>`. Accept the
first or roll it back, or chain the second with `AFTER`; every transaction
above it in the chain may share its files. The check compares with the
unsettled transactions under the same `BACKUP_BASE`: it does not see one in the
other scope, nor two applies started at the same moment. `--check` without root
cannot read root's transactions: it says `not checked without root` and goes
on, and the apply makes the check.

## Rolling back an accepted change

This is the user's decision. Once they make it: check that the live files still
match the staged ones (`--verify`), remove `ACCEPTED.json`, then run
`--rollback`. When later changes have built on the accepted one, roll those
back first, newest first: a chained one (`AFTER`) refuses the rollback
until its accepted dependents are rolled back the same way.

## Failure modes

- **Drift at apply** (`differs from reviewed base`): someone changed the file
  after review. Re-read it, rebuild and re-diff, and stage a new transaction.
- **Timer fired during read-back**: `ROLLED_BACK.json` exists, and accept
  refuses. Stage a new transaction, and use `--extend` before `rollback_at`
  next time the read-back runs long.
- **Rollback refused, `changed outside this transaction`**: a third version is
  live, probably a manual fix. The script restores nothing. The originals are
  in `previous/`. Decide by hand; a timer that is still armed will try again
  at `rollback_at`, and refuse the same way while the third version is live.
- **Apply refused, `pending transaction … already changed`**, for a
  transaction that nobody can accept or roll back (its rollback was refused and
  the files were resolved by hand), or `damaged before.json` in one: without
  `ACCEPTED.json` or `ROLLED_BACK.json` it stays pending. Once its files are as
  the user wants them, stop its timer if one is armed, remove its boot hook
  ([Reboots](#reboots)) and move its directory out of `BACKUP_BASE`.
- **Rollback restored the files but invariants differ**: the restart did not
  bring the old behaviour back, for example because of runtime state or a
  dependent service. `ROLLED_BACK.json` names the keys. Diagnose before
  retrying.
- **Rollback restored the files but a step failed** (`files restored, but …`):
  a rollback runs every step whatever the others do, so a sysctl key that is
  gone or a failing restart does not keep the files from coming back.
  `ROLLED_BACK.json` lists the failures in `errors`; finish those by hand. In
  `deploy.sh`, `rollback_reload()` is one step: a `&&` chain in it stops at
  its first failure, so when a later command must run regardless, write
  `rollback_reload()` as `a || rc=1; b || rc=1; return $rc` (with `rc=0`
  first).
- **`not every file restored`** (disk full, read-only filesystem, or `saved
  copy damaged`: its hash is not the recorded one): there is no
  `ROLLED_BACK.json`, and the timer (unless it is what ran the rollback) and
  the boot hook stay, so the rollback is tried again at `rollback_at` and at
  the next boot, or with `--rollback` once the cause is gone. To finish by
  hand, use `previous/`, with modes and owners from `before.json`.
- **`systemd-run` refuses** (the unit name already exists), or the boot hook
  cannot be written: the apply aborts before any write and the transaction
  stays unused. Inspect the leftover unit, then choose a new stamp.
- **Detached apply ended without a result**: the unit or background shell
  died before writing `apply.exit`. `apply.log` holds what it printed;
  `--status` shows whether the files were installed and whether the timer is
  armed (`apply_running` false, `apply_exit` null), and the timer still
  rolls back unless accepted.
- **Rollback at boot refused**: the hook stays, and every boot logs the same
  `FAIL` in `journalctl -u <name>-<stamp>-boot.service` until the files are
  resolved by hand and the hook is removed (`--status` reports `boot_hook`).
