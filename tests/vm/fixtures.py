"""Staged transactions for the VM suite, filled with the contract tests'
renderers so that both suites fill the templates the same way.

Each transaction changes one plain file, /etc/app/<name>.conf in system
scope, from '<name> old' to '<name> new'. It is staged as the skill stages
it: script, staged file and a filled apply.sh in
~/.staged-change/stage/<name>, applied with `sudo sh apply.sh`.
"""
import hashlib
import shlex
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

TESTS = Path(__file__).resolve().parents[1]
if str(TESTS) not in sys.path:  # run as tests/vm/... from outside `discover -s tests`
    sys.path.insert(0, str(TESTS))
import test_staged_change as t  # noqa: E402

ALERTS = '/root/alerts.log'  # on_rollback() appends its message here
APP_DIR = '/etc/app'


@dataclass(frozen=True)
class Tx:
    name: str
    variant: str  # 'py' or 'sh'
    on_boot: str = 'rollback'
    after: Optional[str] = None  # the base transaction's name
    window: int = 1800

    @property
    def script(self):
        return 'deploy.py' if self.variant == 'py' else 'deploy.sh'

    @property
    def live(self):
        return f'{APP_DIR}/{self.name}.conf'

    @property
    def old(self):
        return f'{self.name} old\n'

    @property
    def new(self):
        return f'{self.name} new\n'


class Layout:
    """Where one environment's transactions live on the guest."""

    def __init__(self, env, stamp):
        self.env, self.stamp = env, stamp
        home = f'/home/{env.login}'
        self.stage = f'{home}/.staged-change/stage'
        self.base = '/root/.staged-change/transactions'

    def tx_dir(self, tx):
        return f'{self.base}/{tx.name}-{self.stamp}'

    def command(self, tx, mode, *args):
        """The shell command that runs `mode` of tx's applied script as root."""
        interpreter = 'python3' if tx.variant == 'py' else 'sh'
        return ' '.join(['sudo', interpreter, shlex.quote(f'{self.tx_dir(tx)}/{tx.script}'),
                         mode, *args])

    def apply_command(self, tx):
        return f'sudo sh {shlex.quote(f"{self.stage}/{tx.name}/apply.sh")}'


def render(layout, tx):
    """The filled script for tx."""
    env = layout.env
    variant = t.PythonVariant() if tx.variant == 'py' else t.ShVariant()
    cfg = {
        'host': env.name, 'scope': env.scope, 'owner': 'root', 'group': 'root',
        'backup_base': layout.base, 'require_root': True, 'rollback_after': tx.window,
        'stage_out': f'{layout.stage}/{tx.name}/out', 'on_expiry': 'rollback', 'syslog': True,
        'secret_files': [], 'on_boot': tx.on_boot,
        'boot_unit_dir': None if tx.variant == 'py' else '', 'init_dir': '/etc',
        'files': [(tx.live, f'{tx.name}.conf', 0o644,
                   hashlib.sha256(tx.old.encode()).hexdigest()[:16])],
        'reload': [], 'units': [], 'protected_paths': [], 'protected_units': [],
        'enable': [], 'disable': [], 'sysctl': {},
        'after': f'{layout.base}/{tx.after}-{layout.stamp}' if tx.after else None,
    }
    body = variant.render(cfg)
    if tx.variant == 'py':
        old = "    run('alert', message)"
        new = f"    with open({ALERTS!r}, 'a') as f:\n        f.write(message + '\\n')"
    else:
        old = 'on_rollback() { alert "$1"; }'
        new = f'on_rollback() {{ printf "%s\\n" "$1" >>{ALERTS}; }}'
    if body.count(old) != 1:
        raise AssertionError(f'renderer changed: no single {old!r} to replace')
    text = (t.TEMPLATES / tx.script).read_text()
    if text.count(t.END) != 1:
        raise AssertionError(f'{tx.script}: no single end of the config block')
    return text.replace(t.END, body.replace(old, new) + t.END)


def apply_sh(layout, tx):
    """apply.sh with its placeholders filled for tx."""
    text = (t.TEMPLATES / 'apply.sh').read_text()
    for old, new in [
            ("S='/home/<user>/.staged-change/stage/<name>'", f"S='{layout.stage}/{tx.name}'"),
            ("B='/root/.staged-change/transactions'", f"B='{layout.base}'"),
            ('T="$B/<name>-<stamp>"', f'T="$B/{tx.name}-{layout.stamp}"'),
            ("SCRIPT='deploy.py'", f"SCRIPT='{tx.script}'"),
            ("'<staged file>'", shlex.quote(f'{tx.name}.conf'))]:
        if text.count(old) != 1:
            raise AssertionError(f'apply.sh changed: no single {old!r}')
        text = text.replace(old, new)
    code = [ln.split('#', 1)[0] for ln in text.splitlines() if not ln.lstrip().startswith('#')]
    leftover = [ln for ln in code if '<' in ln]
    if leftover:
        raise AssertionError(f'apply.sh: unfilled placeholders: {leftover}')
    return text


def build(layout, txs, out):
    """Write each transaction's staging directory under `out`, and setup.sh,
    which writes every live file's original content (run as root)."""
    setup = ['set -eu', f'mkdir -p {APP_DIR}']
    for tx in txs:
        d = Path(out) / tx.name
        d.mkdir(parents=True)
        (d / tx.script).write_text(render(layout, tx))
        (d / f'{tx.name}.conf').write_text(tx.new)
        (d / 'apply.sh').write_text(apply_sh(layout, tx))
        setup.append(f'printf %s {shlex.quote(tx.old)} >{shlex.quote(tx.live)}')
    (Path(out) / 'setup.sh').write_text('\n'.join(setup) + '\n')
