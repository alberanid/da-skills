# Plan

Open work for the `staged-change` skill, as of 2026-12-20 (plugin 0.14.2). It
covers ideas raised during development and not yet implemented, problems
found along the way, and what is still untested. Each entry says why it
matters and where it touches. Every behaviour change lands in both templates,
in a contract test and in a version bump (see [AGENTS.md](AGENTS.md)).

## Testing

- **Reboots, system scope.** Done 2026-12-08 on a disposable Debian 13 VM
  (systemd 257, QEMU/KVM), as root, both variants: boot rollback, `rearm`
  (rolled back on the second boot; accepted, nothing on the next), an
  `AFTER` chain of both variants rolled back in reverse at boot, the timer
  on its own, `--extend`/`--accept` on a dependent, `--apply-detached`.
- **Reboots, user scope.** Done 2026-12-20, same VM image, user `kim`
  with lingering and no sudo, both variants, all through `apply.sh`: the
  same scenarios as system scope all passed, with the boot unit in
  `~/.config/systemd/user` run by the user manager at boot, the re-armed
  window as a `systemd-run --user` timer, a real user timer change
  (`OnCalendar`) reloaded on rollback, the timer firing with no session
  open (only the lingering manager), and `on_rollback()` alerts.
- **OpenWrt boot.** Done 2026-12-20 on OpenWrt 25.12.6 x86-64 under QEMU,
  `deploy.sh` with `SUPERVISOR=none`: the `rc.d` S99 hook rolled back at
  boot, `rearm` as above, an `AFTER` chain in reverse, the `sleep` timer on
  its own, `--extend`/`--accept` on a dependent, `boot.log` written, every
  result line in `logread -e staged-change` through `logd`. A 24.10.8
  boot (the release CI's rootfs uses) passed in the VM suite the same day.
  The OpenRC `local.d` hook through a real boot: passed in the VM suite
  (Alpine 3.25.1) the same day.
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

Decided 2026-12-20: automate the manual boots above so each environment's
reboot, timer and boot-hook behaviour can be rerun on demand; local-only
until runs are stable, CI later. The harness tests (Other harnesses) are on
hold meanwhile.

Status 2026-12-20: delivery steps 1 to 5 done. `tests/vm/` holds `runner.py`
(QEMU/SSH machinery), `envs.py`, `fixtures.py` and `test_vm.py` (the
scenarios, skipped unless `STAGED_CHANGE_VM` selects an environment).
`debian13-system` passed in 121 s: thirteen transactions, both variants,
two reboots, a 60 s timer. A run with an inverted chain-order expectation
failed as it should and kept the run directory with `guest.tar`.
Observed: at boot each chain member's own boot unit rolled it back
(`chain3`, `chain2`, `chain1` alerts all from `--boot`), not the base's
chained `--rollback`; the order is still dependents first. Deviation from
the layout below: the scenarios are in `test_vm.py`, so that `unittest
discover` imports and skips them; `runner.py` is the machinery.
`debian13-user` (user `kim`, lingering, no sudo; `admin` with sudo only
inspects) and `debian13-system` passed together in 263 s
(`STAGED_CHANGE_VM=1`), each with a real timer unit (`OnCalendar`)
reloaded on rollback; the 60 s timers fire with no SSH session open.
`openwrt-24.10` (24.10.8) and `openwrt-25.12` (25.12.7) passed, 162 s
each: `deploy.sh` only, `SUPERVISOR=none`, the `rc.d` hook, root with an
empty password through `SSH_ASKPASS`, the LAN's 192.168.1.1 on slirp's
network; unattended output checked in `boot.log`/`rollback.log`, syslog
with `logread`. The 24.10.8 image carries data after its gzip stream,
which `gzip.open()` rejects: `runner.gunzip()` reads the first stream only.
Transactions are now named by role (`rb1`, `chain2`, ...) with the
variants alternating, so single-variant environments run every scenario.
`alpine-3.25` (3.25.1 cloud-init image, OpenRC, `deploy.sh` only,
`SUPERVISOR=none`, the `local.d` hook) passed in 182 s. What it took:
the image has `doas`, not `sudo` (`Env.sudo`, a cloud-init `doas` rule);
its OpenSSH has no PAM and refuses a key login to a `!`-locked account, so
the users get `hashed_passwd: '*'`; `local` is added to the default
runlevel by cloud-init, so it runs from the second boot on (the first boot
only applies); boot is done when `/sbin/openrc default` has exited; syslog
is BusyBox `syslogd` in `/var/log/messages` across boots, cut at the last
`syslogd started` line, and doas logs each command there too (the patterns
exclude themselves). The five-environment matrix (`STAGED_CHANGE_VM=1`)
passed in 771 s.
`rocky9` (Rocky 9.9 GenericCloud 20261112.0, SELinux enforcing, platform
`python3` asserted to be 3.9, both variants, system scope) passed in 293 s
with the 649 MB download; chosen over Debian 11, past its LTS end
(2026-08-31). Its checksum file is BSD-style (`SHA256 (<name>) = <digest>`):
`runner.listed_digest()` reads all four upstream formats, and
`ChecksumFiles` tests it without a VM, so CI runs it on 3.9 and 3.14.

Layout:

- `tests/vm/runner.py`: stdlib only; skipped by `unittest discover` unless
  `STAGED_CHANGE_VM=1`, so CI and the usual checks are unchanged.
- `tests/vm/envs.py`: one entry per environment (image URL, upstream
  checksum file, QEMU arguments, login method, variant, scope).
- `tests/vm/fixtures.py`: transactions built with the renderers in
  `tests/test_staged_change.py` (as the scratchpad `gen.py` did).
- Image cache in `~/.cache/staged-change-vm/`, outside Nextcloud; a
  throwaway qcow2 overlay per run.

Runner:

1. Download and verify the image; build a cloud-init seed with a per-run
   SSH key (OpenWrt: empty root password through `SSH_ASKPASS`).
2. Boot under QEMU/KVM with an SSH port forward; wait for SSH; capture the
   serial log.
3. Reboot over SSH and wait for a new `/proc` boot id; a hard timeout per
   step.
4. On failure keep the serial log, the overlay and the transaction
   directories; always kill QEMU.

Scenarios, both variants where the environment has Python:

- boot rollback, with the `on_rollback()` alert written;
- `rearm`: re-armed on the first boot, rolled back on the second;
- `rearm` then `--accept`: nothing changes on the next boot, hook removed;
- an `AFTER` chain of mixed variants rolled back in reverse at boot;
- the timer firing on its own with no session open;
- `--extend` and `--accept` on a dependent covering the chain;
- every apply through `apply.sh` and `--apply-detached`; result lines in
  syslog (`journalctl -t staged-change`, `logread -e staged-change`).

Environments:

- Debian 13: system scope (root) and user scope (lingering user, no sudo);
- OpenWrt 24.10 and 25.12: `rc.d` hook, `SUPERVISOR=none`, `logd`;
- Alpine with OpenRC: the `local.d` hook through a real boot (never run);
- one Python 3.9 host (Rocky 9 or Debian 11): the `deploy.py` floor.

Ubuntu 24.04 adds little over Debian 13 and is left out.

Estimate (2026-12-20, not measured): about a working day over two or three
sessions; Debian and OpenWrt alone 3–4 h. Runtime 5–10 min per environment
(two or three reboots, a 60 s timer), 30–45 min for the matrix run
sequentially; about 1.5 GB RAM per Debian VM, 256 MB for OpenWrt; images
100–350 MB each; no model calls.

Delivery, one commit each:

1. Runner and Debian 13 system scope.
2. Debian 13 user scope.
3. OpenWrt 24.10 and 25.12.
4. Alpine with OpenRC.
5. Python 3.9 host.
6. AGENTS.md: how to run it (`kvm` group, disk, duration, one environment
   at a time); the Testing entries above point at the suite, with each
   environment's first passing run and its date.

Open:

- CI on GitHub-hosted runners with `/dev/kvm`: unchecked for this repo;
  after local runs are stable.
- The suite asserts no next steps in unattended output (fixed in 0.14.2).

## Next steps

1. VM test suite, delivery step 6: AGENTS.md (how to run it: the `kvm`
   group, disk, duration, one environment at a time); the Testing entries
   point at the suite, with each environment's first passing run and date.
2. Run the full eval suite (`claude plugin eval . --allow-tools Write Edit
   --no-publish --max-cost-usd 20`) at the start of a fresh usage window:
   SKILL.md changed in 0.14.2.
3. On hold: rerun the four harness cases on pi (installed skill) and
   opencode (in a git-initialised scratch directory with the deny
   `opencode.json`), and the firewall case on omp; grade against
   `evals/<case>/graders/`.

The manual VM fixtures (generator `gen.py`, cloud-init seed, state scripts)
were in the session scratchpad, `/tmp/claude-1000/s/503661839885/scratchpad/`
(`vm/`, `owrt/`, `vmtest/`, `harness/`), which a reboot clears. The VMs are
stopped.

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
