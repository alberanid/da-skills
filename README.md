# da-skills

Agent skills for Claude Code, packaged as one plugin.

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

`git pull` updates it. The evals run only under Claude Code.

## Skills

### staged-change

Applies a change to a live server, router or guest as a transaction.
The agent stages the files and a `deploy.py` transaction script on the host.
The user runs `--apply`, which saves the originals, arms a timed rollback
(`systemd-run`) before the first write, installs, reloads and verifies.
Unless the user runs `--accept` within the window, the host restores itself.
Each mode ends on one `PASS`/`FAIL` line.

- [SKILL.md](skills/staged-change/SKILL.md): the steps (stage, apply, read
  back, accept, record).
- [templates/deploy.py](skills/staged-change/templates/deploy.py): the
  transaction script (Python >= 3.9, stdlib only, systemd).
- [templates/deploy.sh](skills/staged-change/templates/deploy.sh): the same
  contract in POSIX `sh` for hosts without Python (OpenWrt, BusyBox, Alpine),
  with a background `sleep` timer where systemd is missing.
- [templates/apply.sh](skills/staged-change/templates/apply.sh): the apply step,
  which copies the staging directory into the transaction directory and
  applies from there, detached.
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
dependent transactions chain (`AFTER`) so that the last one accepts or
extends them all and a rollback undoes them newest first, and a user scope
covers changes to a user's own files and `systemctl --user` units without
root.

The skill ships no hooks. The safety net is the rollback timer, which runs on
the target host. A hook in the agent's harness could only pattern-match
`ssh`/`sudo` command lines. Such a hook would be easy to bypass and would get
in the way of read-only inspection, and the root commands are run by the user
anyway.

## Development

See [AGENTS.md](AGENTS.md).

## License

Apache-2.0.
