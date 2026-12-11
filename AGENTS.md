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

`evals/` holds behaviour evals (`claude plugin eval`): real prompts run
through Claude with and without the plugin, graded on the transcript and the
files written. They spend model calls on the runner's credential, so they stay
out of CI; run them after changing a `SKILL.md`, a description or the
templates' config block:

```sh
claude plugin eval . --allow-tools Write Edit --no-publish --max-cost-usd 20
claude plugin eval . --case stage-sshd-change --runs 1 --ablation none --allow-tools Write Edit --no-publish
```

`stage-sshd-change` needs the `Write` grant; without it, it scores 0. Cases
assert on template text (`def apply_detached():`, the `FILES` keys): update
them with the template.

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
