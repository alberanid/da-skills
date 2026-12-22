# da-skills

Agent skills for Claude Code and other harnesses, packaged as one plugin.

Right now the only skill is `staged-change`, to apply changes to a server
as a transaction.

## Install

```sh
/plugin install da-skills --marketplace alberanid/da-skills
```

On older Claude Code: `/plugin marketplace add alberanid/da-skills`, then
`/plugin install da-skills@da-skills`.

Other harnesses read the same skill directories (the
[Agent Skills](https://agentskills.io/specification) format) from
`~/.agents/skills/` for every project, or `.agents/skills/` in one repository:
Codex, OpenCode, pi and omp. Clone the repository and link each skill:

```sh
mkdir -p ~/src
git clone https://github.com/alberanid/da-skills ~/src/da-skills
mkdir -p ~/.agents/skills
ln -s ~/src/da-skills/skills/staged-change ~/.agents/skills/staged-change
```

`git pull` updates it. The evals ([evals/README.md](evals/README.md)) run only
under Claude Code.

## Skills

### staged-change

Applies a change to a live server, router or guest as a transaction.
The agent stages the files and a transaction script (`deploy.py`, or
`deploy.sh` on hosts without Python) on the host. The user runs `apply.sh`,
which saves the originals, arms a timed rollback (`systemd-run`, or a
background `sleep` without systemd) before the first write, installs, reloads
and verifies. Unless the user runs `--accept` within the window, the host
restores itself; `--rollback` restores it at once. Each mode ends on one
`PASS`/`FAIL` line; above it the script lists the steps it took and the
commands for the next ones (accept, roll back, extend, remove the staging
directory).

#### Example

A session that turns off SSH password logins on `web1`, abridged:

> disable password logins for sshd on web1

The agent reads `/etc/ssh/sshd_config` and the `ssh` service read-only, shows
the diff (`PasswordAuthentication no`), copies `deploy.py`, `apply.sh` and the
new `sshd_config` to `~/.staged-change/stage/sshd-pw/` on `web1`, and runs
`--check` and `--diff` there without root. Then it asks you to apply, and says
that the change rolls back by itself after 10 minutes unless accepted:

```sh
ssh -t web1 'sudo sh ~/.staged-change/stage/sshd-pw/apply.sh'
```

You run it and paste the output:

```
Apply detached as sshd-pw-20261210T091500Z-apply.service; output in /root/.staged-change/transactions/sshd-pw-20261210T091500Z/apply.log
saved originals in /root/.staged-change/transactions/sshd-pw-20261210T091500Z/previous: 1 copied, 0 new
armed sshd-pw-20261210T091500Z-rollback.timer: rollback at 2026-12-10T09:26:02+00:00
boot hook installed: /etc/systemd/system/sshd-pw-20261210T091500Z-boot.service (ON_BOOT=rollback)
installed /etc/ssh/sshd_config (0644 root:root)
ran systemctl reload ssh
PASS sshd accepts keys only; 1 files match staged, invariants unchanged
Next, on web1:
  accept (keep the change): sudo python3 /root/.staged-change/transactions/sshd-pw-20261210T091500Z/deploy.py --accept
  roll back now:            sudo python3 /root/.staged-change/transactions/sshd-pw-20261210T091500Z/deploy.py --rollback
  extend (new 600s window): sudo python3 /root/.staged-change/transactions/sshd-pw-20261210T091500Z/deploy.py --extend 600
  status:                   sudo python3 /root/.staged-change/transactions/sshd-pw-20261210T091500Z/deploy.py --status
Applied at 2026-12-10T09:16:02+00:00; automatic rollback at 2026-12-10T09:26:02+00:00 (600s after arming) unless accepted (sshd-pw-20261210T091500Z-rollback.timer)
```

The commands under `Next, on web1:` settle the transaction from the host
itself, and are what you have to hand if the session is lost. The agent
reports the state (applied, not accepted) and asks for a read-back from
outside the host: a new key login works, a password login is refused.

```sh
ssh -o BatchMode=yes web1 true
ssh -o PubkeyAuthentication=no -o PreferredAuthentications=password web1   # Permission denied (publickey).
```

If both behave, it gives the accept command, which ends on
`PASS accepted; timed rollback cancelled` and prints, above it, the
`rm -r` that removes the staging directory:

```sh
ssh -t web1 'sudo python3 /root/.staged-change/transactions/sshd-pw-20261210T091500Z/deploy.py --accept'
```

If a check fails, it gives the rollback command instead, which restores the
original `sshd_config` (`restored /etc/ssh/sshd_config (0644 root:root)`),
reloads `ssh` and ends on
`PASS rolled back; original files restored, invariants match`:

```sh
ssh -t web1 'sudo python3 /root/.staged-change/transactions/sshd-pw-20261210T091500Z/deploy.py --rollback'
```

Last, it gives the command that removes the staging directory; the
transaction directory stays as the rollback copy. Had the change locked you
out, waiting until 09:26:02 would have rolled it back the same way.

#### Files

- [SKILL.md](skills/staged-change/SKILL.md): the steps (stage, apply, read
  back, accept, record).
- [templates/deploy.py](skills/staged-change/templates/deploy.py): the
  transaction script (Python >= 3.9, stdlib only, systemd).
- [templates/deploy.sh](skills/staged-change/templates/deploy.sh): the same
  contract in POSIX `sh` for hosts without Python (OpenWrt, BusyBox, Alpine),
  with a background `sleep` timer where systemd is missing.
- [templates/apply.sh](skills/staged-change/templates/apply.sh): the apply
  step, which copies the transaction script and the staged files from the
  staging directory into a new transaction directory and applies from there,
  detached.
- [REFERENCE.md](skills/staged-change/REFERENCE.md): extra state, hosts without
  systemd/Python, SSH-cutting changes, failure modes.

Per-file validators run on the staged copy before anything changes,
`--diff` shows what the apply will change, the apply runs detached so that a
dropped SSH session cannot stop it halfway, `--extend` moves the rollback
deadline, a boot hook rolls back a change still pending after a reboot (or
re-arms once for a change that needs one), an opt-in expiry policy accepts a
change that still verifies, every step is logged to syslog, an optional
`on_rollback()` hook alerts when the timer or boot hook rolls back, unit
enablement and runtime `sysctl` values are built-in steps with their inverse,
files can be removed as well as installed, a change that overlaps a pending one
is refused, dependent transactions chain (`AFTER`) so that the last one accepts or
extends them all and a rollback undoes them newest first, and a user scope
covers changes to a user's own files and `systemctl --user` units without
root.

The skill ships no hooks. The safety net is the rollback timer, which runs on
the target host. A hook in the agent's harness could only pattern-match
`ssh`/`sudo` command lines. Such a hook would be easy to bypass and would get
in the way of read-only inspection, and the root commands are run by the user
anyway.

## Development

See [AGENTS.md](AGENTS.md). Contract tests run both templates against
stub `systemctl`/`systemd-run` in CI, BusyBox and an OpenWrt root
filesystem included. A local VM suite (`tests/vm/`) boots real guests under
QEMU/KVM and checks reboots, crashes, timers and boot hooks on:

| Environment | Init, boot hook | Templates | Scope |
| --- | --- | --- | --- |
| Debian 13 | systemd, boot unit | `deploy.py`, `deploy.sh` | system |
| Debian 13 | systemd user manager (lingering), user unit | `deploy.py`, `deploy.sh` | user |
| OpenWrt 24.10, 25.12 | procd, `rc.d` init script; `sleep` timer | `deploy.sh` | system |
| Alpine 3.25 | OpenRC, `local.d` script; `sleep` timer | `deploy.sh` | system |
| Rocky 9 (Python 3.9, SELinux) | systemd, boot unit | `deploy.py`, `deploy.sh` | system |

## License

Apache-2.0.
