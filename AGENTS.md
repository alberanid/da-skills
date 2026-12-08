# da-skills

One Claude Code plugin (`.claude-plugin/plugin.json`), listed by the marketplace
in the same directory; skills live in `skills/<name>/`.

Checks, from the repository root:

```sh
python3 -m unittest discover -s tests
ruff check .
shellcheck skills/*/templates/*.sh
claude plugin validate .
```

Templates run on target hosts: keep them stdlib-only and Python 3.9 compatible
(`ruff.toml` pins `py39`), and test every behaviour change on temporary
fixtures with systemd faked, as `tests/test_deploy_template.py` does. Bump
`version` in `.claude-plugin/plugin.json` on each release, or installed copies
do not update.
