"""Staged transactions for the VM suite, filled with the contract tests'
renderers so that both suites fill the templates the same way.

A transaction changes one file from '<name> old' to '<name> new': a plain
file in <app>/<name>.conf, or with `timer` set a real timer unit
<name>.timer whose OnCalendar goes from hourly to every 15 minutes, reloaded
and restarted on apply and on rollback. With `remove` it deletes that file
instead, a timer unit being disabled as well. It is staged as the skill stages it
(script, staged file and a filled apply.sh in ~/.staged-change/stage/<name>)
and applied with apply.sh: `sudo sh` (or `doas sh`) in system scope, `sh` as the user in
user scope.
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

ABSENT = 'absent\n'  # what the suite reads for a live file that is not there
OLD_CALENDAR, NEW_CALENDAR = 'hourly', '*:0/15'


def timer_unit(calendar):
    return (f'[Unit]\nDescription=staged-change vm test\n\n[Timer]\nOnCalendar={calendar}\n\n'
            '[Install]\nWantedBy=timers.target\n')


@dataclass(frozen=True)
class Tx:
    name: str
    variant: str  # 'py' or 'sh'
    on_boot: str = 'rollback'
    after: Optional[str] = None  # the base transaction's name
    window: int = 1800
    timer: bool = False  # change a timer unit instead of a plain file
    remove: bool = False  # delete the file (and disable the timer unit)

    @property
    def script(self):
        return 'deploy.py' if self.variant == 'py' else 'deploy.sh'

    @property
    def src(self):
        return f'{self.name}.timer' if self.timer else f'{self.name}.conf'

    @property
    def old(self):
        return timer_unit(OLD_CALENDAR) if self.timer else f'{self.name} old\n'

    @property
    def new(self):
        if self.remove:
            return ABSENT
        return timer_unit(NEW_CALENDAR) if self.timer else f'{self.name} new\n'


class Layout:
    """Where one environment's transactions live on the guest, and how its
    login user runs them."""

    def __init__(self, env, stamp):
        self.env, self.stamp = env, stamp
        self.user = env.scope == 'user'
        self.procd = env.init == 'procd'
        self.systemd = env.init == 'systemd'
        home = '/root' if env.login == 'root' else f'/home/{env.login}'
        self.stage = f'{home}/.staged-change/stage'
        self.base = f'{home}/.staged-change/transactions' if self.user else (
            '/root/.staged-change/transactions')
        self.app_dir = f'{home}/.config/app' if self.user else '/etc/app'
        self.unit_dir = (f'{home}/.config/systemd/user' if self.user
                         else '/etc/systemd/system' if self.systemd
                         else '/etc/init.d' if self.procd else '/etc/local.d')
        self.alerts = f'{home}/alerts.log' if self.user else '/root/alerts.log'
        self.owner = env.login if self.user else 'root'
        self.sudo = '' if self.user or env.login == 'root' else env.sudo + ' '
        self.systemctl = 'systemctl --user' if self.user else 'systemctl'

    def live(self, tx):
        return f'{self.unit_dir}/{tx.src}' if tx.timer else f'{self.app_dir}/{tx.src}'

    def tx_dir(self, tx):
        return f'{self.base}/{tx.name}-{self.stamp}'

    def command(self, tx, mode, *args):
        """The shell command that runs `mode` of tx's applied script."""
        interpreter = 'python3' if tx.variant == 'py' else 'sh'
        script = shlex.quote(f'{self.tx_dir(tx)}/{tx.script}')
        return ' '.join([f'{self.sudo}{interpreter}', script, mode, *args])

    def apply_command(self, tx):
        return f'{self.sudo}sh {shlex.quote(f"{self.stage}/{tx.name}/apply.sh")}'

    def journal_units(self, units):
        """journalctl arguments that select these units' output."""
        flag = '--user-unit' if self.user else '-u'
        return [f'{flag} {u}' for u in units]


def render(layout, tx):
    """The filled script for tx."""
    env = layout.env
    variant = t.PythonVariant() if tx.variant == 'py' else t.ShVariant()
    systemctl = layout.systemctl.split()
    cfg = {
        'host': env.host, 'scope': env.scope, 'owner': layout.owner, 'group': layout.owner,
        'backup_base': layout.base, 'require_root': not layout.user,
        'rollback_after': tx.window,
        'stage_out': f'{layout.stage}/{tx.name}/out', 'on_expiry': 'rollback', 'syslog': True,
        'probe_wait': 30, 'secret_files': [], 'on_boot': tx.on_boot,
        'boot_unit_dir': None if tx.variant == 'py' else '', 'init_dir': '/etc',
        'files': [(layout.live(tx), None if tx.remove else tx.src, 0o644,
                   hashlib.sha256(tx.old.encode()).hexdigest()[:16])],
        'reload': ([[*systemctl, 'daemon-reload']] if tx.timer else [])
                  + ([[*systemctl, 'restart', tx.src]] if tx.timer and not tx.remove else []),
        'units': [tx.src] if tx.timer and not tx.remove else [],
        'protected_paths': [], 'protected_units': [],
        'enable': [], 'disable': [tx.src] if tx.timer and tx.remove else [], 'sysctl': {},
        'after': f'{layout.base}/{tx.after}-{layout.stamp}' if tx.after else None,
    }
    if not layout.systemd:
        cfg['supervisor'] = 'none'  # the background sleep timer
    body = variant.render(cfg)
    if tx.variant == 'py':
        old = "    run('alert', message)"
        new = f"    with open({layout.alerts!r}, 'a') as f:\n        f.write(message + '\\n')"
    else:
        old = 'on_rollback() { alert "$1"; }'
        new = f'on_rollback() {{ printf "%s\\n" "$1" >>{layout.alerts}; }}'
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
            (""" '<staged file>'""", '' if tx.remove else ' ' + shlex.quote(tx.src))]:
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
    which writes every live file's original content and starts the timers
    (run as the scope's user: root, or the login user)."""
    q = shlex.quote
    setup = ['set -eu', f'mkdir -p {q(layout.app_dir)} {q(layout.unit_dir)}']
    timers, enabled = [], []
    for tx in txs:
        d = Path(out) / tx.name
        d.mkdir(parents=True)
        (d / tx.script).write_text(render(layout, tx))
        if not tx.remove:
            (d / tx.src).write_text(tx.new)
        (d / 'apply.sh').write_text(apply_sh(layout, tx))
        setup.append(f'printf %s {q(tx.old)} >{q(layout.live(tx))}')
        if tx.timer:
            service = f'{layout.unit_dir}/{tx.name}.service'
            setup.append(f"printf '[Service]\\nType=oneshot\\nExecStart=/bin/true\\n' "
                         f'>{q(service)}')
            timers.append(tx.src)
            if tx.remove:
                enabled.append(tx.src)
    if timers:
        setup += [f'{layout.systemctl} daemon-reload',
                  f'{layout.systemctl} start {" ".join(timers)}']
    if enabled:
        setup.append(f'{layout.systemctl} enable {" ".join(enabled)}')
    (Path(out) / 'setup.sh').write_text('\n'.join(setup) + '\n')
