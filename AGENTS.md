# da-skills

One Claude Code plugin (`.claude-plugin/plugin.json`), listed by the marketplace
in the same directory; skills live in `skills/<name>/`.

Checks, from the repository root:

```sh
python3 -m unittest discover -s tests
ruff check .
shellcheck skills/*/templates/*.sh
claude plugin validate --strict .
```

`.github/workflows/checks.yml` runs the same checks on every push and pull
request, with the tests on Python 3.9 and 3.14 and BusyBox installed, and the
BusyBox variant again inside an OpenWrt root filesystem (its own BusyBox,
without `stat` or `diff`). Keep the two in step. Locally, with Docker:

```sh
docker build -t staged-change-openwrt tests/openwrt
docker run --rm -v "$PWD:/src:ro" staged-change-openwrt
```

`tests/vm/` boots real guests under QEMU/KVM and runs the reboot, timer and
boot-hook scenarios on each: what stubs and containers cannot show, since a
container shares the host's kernel and boot id. Local-only, not in CI;
`unittest discover` skips it unless `STAGED_CHANGE_VM` names environments
from `tests/vm/envs.py` (`1`: all). Run it after changing the timer, boot
hook, chain or apply code of a template, one environment at a time:

```sh
STAGED_CHANGE_VM=debian13-system,openwrt-25.12 \
    python3 -m unittest discover -s tests -p test_vm.py -v
```

It needs read-write `/dev/kvm` (the `kvm` group), `qemu-system-x86_64`,
`qemu-img`, `ssh`, `ssh-keygen` and, for cloud images, `cloud-localds` or
`genisoimage`/`mkisofs`/`xorriso`, and network access to the upstream image
sites. Images are cached in `~/.cache/staged-change-vm`
(`$STAGED_CHANGE_VM_CACHE`; 1.4 GB for all six, Rocky's 649 MB the largest)
and checked against the upstream checksum file on every run. Each guest
takes 3–4 min (two reboots, two crashes, a 60 s timer; Rocky's first run
longer, with the download), all six 18 min, or 4 min as six parallel
processes with one environment each; Debian and Rocky guests take 1.5 GB of RAM, Alpine 512 MB,
OpenWrt 256 MB. A failing run keeps
`<cache>/runs/<stamp>-<env>/` (serial log, overlay, `guest.tar` with the
transactions and the guest's logs) and prints its path; a passing run
removes it unless `STAGED_CHANGE_VM_KEEP=1`. Kept runs are not pruned.

`evals/` holds behaviour evals (`claude plugin eval`): real prompts run
through Claude with and without the plugin, graded on the transcript and the
files written. They spend model calls on the runner's credential, so they stay
out of CI; run them after changing a `SKILL.md`, a description or the
templates' config block:

```sh
for g in no pasted plan; do
    claude plugin eval . --case "$g-*" --judge-model sonnet --no-publish --max-cost-usd 10
done
claude plugin eval . --case stage-sshd-change --allow-tools Write Edit --no-publish --max-cost-usd 10
claude plugin eval . --case stage-sshd-change --runs 1 --ablation none --allow-tools Write Edit --no-publish
```

`stage-sshd-change` needs the `Write` grant; without it, it scores 0. The
other cases run without: with it the agent writes the plan to files, and the
judges read only the final message. The default judge (Haiku) is unreliable on
these rubrics (`evals/README.md`). Cases
assert on template text (`def apply_detached():`, the `FILES` keys): update
them with the template.

`tests/harness/` runs an eval case's prompt through another harness (omp,
pi, opencode: the workstation's binaries, mounted read-only) in a Docker
container on an internal network, whose only egress is `proxy.js`, a CONNECT
proxy allowing the model provider; shell tools are disabled as in the evals.
It uses `OPENROUTER_API_KEY`, else pi's stored OpenRouter login, and writes
`tests/harness/results/<stamp>-<harness>-<case>/` (git-ignored); grade by
hand against the case's graders, with `summary.py` for the transcript:

```sh
docker build -t staged-change-harness tests/harness
sh tests/harness/run.sh pi stage-sshd-change
python3 tests/harness/summary.py tests/harness/results/<run>
```

Skills follow the [Agent Skills](https://agentskills.io/specification)
format so that Codex, OpenCode, pi and omp load them from `~/.agents/skills/`
too: frontmatter limited to the spec's fields, `name` equal to the directory,
links relative and inside the skill directory, and no harness-specific tool
names in the text. `tests/test_skills.py` checks the first three.

Templates run on target hosts: `deploy.py` stays stdlib-only and Python 3.9
compatible (`ruff.toml` pins `py39`); `deploy.sh` stays POSIX `sh` using only
BusyBox applets: the `APPLETS` list in the tests and the one in REFERENCE.md
name them, and change together. Both implement one contract (modes, JSON markers, PASS/FAIL
lines), and `tests/test_staged_change.py` runs every contract test against
each variant (Python, dash, BusyBox `sh` when `busybox` is installed) with
stub `systemctl`/`systemd-run`. A behaviour change lands in both templates
and in a contract test.

A release bumps `version` in `.claude-plugin/plugin.json` (installed copies
do not update otherwise) and tags the commit that carries it with an
annotated `v<version>` tag, from 0.14.0 on:

```sh
git tag -a v0.14.0 -m 'da-skills 0.14.0'
git push origin main v0.14.0
```
