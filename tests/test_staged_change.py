"""Contract tests for the staged-change templates, run against every variant.

Each test fills a copy of a template the way the skill does (overrides
appended to its "change config" block), places it in a mode-0700 transaction
directory under a temporary backup base, and runs it as a subprocess. Stub
systemctl/systemd-run on PATH keep the rollback timer's state, so no root,
systemd or live host is involved. Variants: deploy.py, deploy.sh under dash,
and deploy.sh under BusyBox sh with only BusyBox applets on PATH (no flock:
the mkdir lock is exercised).
"""
import grp
import hashlib
import json
import os
import pwd
import re
import shlex
import shutil
import signal
import struct
import subprocess
import sys
import tempfile
import time
import unittest
from datetime import datetime
from pathlib import Path

TEMPLATES = Path(__file__).resolve().parents[1] / 'skills/staged-change/templates'
END = '# <<< change config\n'  # both templates close their config block with it
OWNER = pwd.getpwuid(os.getuid()).pw_name
GROUP = grp.getgrgid(os.getgid()).gr_name
HOST = os.uname().nodename
BUSYBOX = shutil.which('busybox')
# Every external command deploy.sh runs; REFERENCE.md lists the same set. The
# BusyBox variant gets these applets and nothing else, so a new dependency on a
# trimmed build (OpenWrt, Ubuntu's busybox without nohup) fails here first.
# stat is used when present, ls -ld otherwise (OpenWrt's BusyBox has no stat):
# this variant goes without it.
APPLETS = ('basename cat chmod chown cp cut date dirname grep head id ln ls mkdir mktemp mv '
           'pidof rm rmdir sed sh sha256sum sleep sort sync tr uname').split()
OPTIONAL_APPLETS = ['diff']  # --diff only; logger (syslog) is stubbed


def busybox_applets():
    """The applets BUSYBOX provides. Builds without --list (OpenWrt's) are probed
    one applet at a time."""
    listed = subprocess.run([str(BUSYBOX), '--list'], capture_output=True, text=True,
                            check=False)
    if listed.returncode == 0:
        return set(listed.stdout.split())
    return {applet for applet in APPLETS + OPTIONAL_APPLETS
            if 'applet not found' not in subprocess.run(
                [str(BUSYBOX), applet, '--help'], capture_output=True, text=True,
                check=False).stderr}

STUB_SYSTEMCTL = r'''#!/bin/sh
echo "systemctl $*" >>"$STUB_STATE/calls"
[ "$1" != --user ] || shift
case "$1" in is-enabled | enable | disable) # unitfile-X: the path of X's unit file
    if [ -e "$STUB_STATE/unitfile-$2" ] && [ ! -e "$(cat "$STUB_STATE/unitfile-$2")" ]; then
        [ "$1" != is-enabled ] || echo not-found
        echo "Unit $2 does not exist" >&2
        exit 1
    fi ;;
esac
case "$1" in
is-active)
    case "$2" in
    *.timer)
        [ -e "$STUB_STATE/armed-${2%.timer}" ] || { echo inactive; exit 3; }
        echo active ;;
    *) if [ -e "$STUB_STATE/down-$2" ]; then echo inactive; exit 3; fi; echo active ;;
    esac ;;
stop)
    [ ! -e "$STUB_STATE/stuck-${2%.timer}" ] || exit 0
    rm -f "$STUB_STATE/armed-${2%.timer}" ;;
show) cat "$STUB_STATE/start-$2" 2>/dev/null || echo 12345 ;;
is-enabled)
    [ -e "$STUB_STATE/enabled-$2" ] || { echo not-found; exit 1; }
    cat "$STUB_STATE/enabled-$2"
    [ "$(cat "$STUB_STATE/enabled-$2")" = enabled ] ;;
enable | disable)
    [ ! -e "$STUB_STATE/fail-$1-$2" ] || { echo "Failed to $1 unit" >&2; exit 1; }
    echo "$1d" >"$STUB_STATE/enabled-$2" ;;
restart)
    n=$(cat "$STUB_STATE/start-$2" 2>/dev/null || echo 12345)
    echo $((n + 1)) >"$STUB_STATE/start-$2" ;;
esac
exit 0
'''

STUB_SYSTEMD_RUN = r'''#!/bin/sh
echo "systemd-run $*" >>"$STUB_STATE/calls"
[ "$1" != --user ] || shift
[ ! -e "$STUB_STATE/fail-run" ] || { echo 'Unit already exists' >&2; exit 1; }
unit=${1#--unit=}
case $unit in
*-apply) # a transient service: run its command in the background
    shift
    while [ $# -gt 0 ]; do case $1 in --*) shift ;; *) break ;; esac; done
    [ -e "$STUB_STATE/lose-apply" ] || "$@" </dev/null >/dev/null 2>&1 &
    exit 0 ;;
esac
[ -e "$STUB_STATE/live-at-arming" ] || [ ! -e "$STUB_WATCH" ] ||
    cp "$STUB_WATCH" "$STUB_STATE/live-at-arming"
: >"$STUB_STATE/armed-$unit"
'''

STUB_CHECKCONF = r'''#!/bin/sh
echo "checkconf $*" >>"$STUB_STATE/calls"
if [ -e "$STUB_STATE/checkconf-fails" ]; then echo "line 1: unknown directive" >&2; exit 1; fi
if [ -e "$STUB_STATE/checkconf-silent" ]; then exit 2; fi
exit 0
'''

STUB_LOGINCTL = r'''#!/bin/sh
echo "loginctl $*" >>"$STUB_STATE/calls"
if [ -e "$STUB_STATE/no-linger" ]; then echo no; else echo yes; fi
'''

STUB_LOGGER = r'''#!/bin/sh
[ "$1 $3" = '-t -p' ] || { echo "logger: unexpected arguments: $*" >&2; exit 1; }
echo "$2 $4 $5" >>"$STUB_STATE/syslog"
'''

STUB_SYSCTL = r'''#!/bin/sh
echo "sysctl $*" >>"$STUB_STATE/calls"
case $1 in
-n) [ -e "$STUB_STATE/sysctl-$2" ] || { echo "sysctl: unknown key '$2'" >&2; exit 255; }
    cat "$STUB_STATE/sysctl-$2" ;;
-w) key=${2%%=*}
    [ -e "$STUB_STATE/sysctl-$key" ] || { echo "sysctl: unknown key '$key'" >&2; exit 255; }
    printf '%s\n' "${2#*=}" | tr ' ' '\t' >"$STUB_STATE/sysctl-$key" ;;
esac
'''

# Also spares the machine that runs the tests: logs the watched live file and
# the installed boot hooks as they are at each sync.
STUB_SYNC = r'''#!/bin/sh
hook=$(ls "$STUB_STATE/../units" 2>/dev/null | head -n 1)
echo "$(cat "$STUB_WATCH" 2>/dev/null) $hook" >>"$STUB_STATE/syncs"
[ ! -e "$STUB_STATE/fail-sync" ] || exit 1
'''

STUB_SUDO = r'''#!/bin/sh
exec "$@"
'''

STUB_ALERT = r'''#!/bin/sh
echo "$*" >>"$STUB_STATE/alerts"
[ ! -e "$STUB_STATE/alert-fails" ] || { echo 'alert: connection refused' >&2; exit 7; }
'''


class Variant:
    """Mixin: one template variant. Subclasses set NAME, TEMPLATE, command()."""

    NAME = ''
    TEMPLATE = ''
    INTERPRETER = ''  # how the next-step lines run the script
    SUPPORTS_SLEEP_TIMER = False

    def command(self, script, mode):
        raise NotImplementedError

    def path_dirs(self):
        return os.environ['PATH'].split(os.pathsep)

    def render(self, cfg):
        raise NotImplementedError


class PythonVariant(Variant):
    NAME = 'deploy.py'
    TEMPLATE = 'deploy.py'
    INTERPRETER = 'python3'

    def command(self, script, mode):
        return [sys.executable, str(script), mode]

    def render(self, cfg):
        files = {}
        for live, src, mode, base, *validate in cfg['files']:
            files[live] = {'src': src, 'base': base}
            if src is not None:  # None removes the live file
                files[live].update(mode=mode, owner=cfg['owner'], group=cfg['group'])
            if validate:
                files[live]['validate'] = validate[0]
            if live in cfg['secret_files']:
                files[live]['secret'] = True
        probe = cfg.get('probe_file')
        target = ("    raise Fail('service answers 503')" if cfg.get('target_fails')
                  else "    return 'staged files installed'")
        return '\n'.join([
            f"HOST = {cfg['host']!r}",
            f"SCOPE = {cfg['scope']!r}",
            f"BACKUP_BASE = Path({cfg['backup_base']!r})",
            f"REQUIRE_ROOT = {cfg['require_root']!r}",
            f"ROLLBACK_AFTER = {cfg['rollback_after']!r}",
            f"PROBE_WAIT = {cfg['probe_wait']!r}",
            f"SYSLOG = {cfg['syslog']!r}",
            f"ON_EXPIRY = {cfg['on_expiry']!r}",
            f"ON_BOOT = {cfg['on_boot']!r}",
            f"BOOT_UNIT_DIR = {cfg['boot_unit_dir']!r}",
            f"STAGE_OUT = {cfg['stage_out']!r}",
            f"AFTER = Path({cfg['after']!r})" if cfg['after'] else 'AFTER = None',
            f"FILES = {files!r}",
            f"RELOAD = {cfg['reload']!r}",
            f"ENABLE = {cfg['enable']!r}",
            f"DISABLE = {cfg['disable']!r}",
            f"SYSCTL = {cfg['sysctl']!r}",
            f"UNITS = {cfg['units']!r}",
            f"PROTECTED_PATHS = {cfg['protected_paths']!r}",
            f"PROTECTED_UNITS = {cfg['protected_units']!r}",
            '',
            'def probes():',
            (f"    return {{'answer': Path({probe!r}).read_text().strip()}}" if probe
             else '    return {}'),
            '',
            'def check_target():',
            target,
            '',
            'def on_rollback(message):',
            "    run('alert', message)",
            '',
        ])


class ShVariant(Variant):
    NAME = 'deploy.sh (dash)'
    TEMPLATE = 'deploy.sh'
    INTERPRETER = 'sh'
    SUPPORTS_SLEEP_TIMER = True
    SHELL = ['dash']

    def command(self, script, mode):
        return [*self.SHELL, str(script), mode]

    def render(self, cfg):
        q = shlex.quote
        lines = '\n'.join(
            f'{live} - - - - {base or "-"}' if src is None else  # - removes the live file
            f'{live} {src} {mode:04o} {cfg["owner"]} {cfg["group"]} {base or "-"} '
            f'{" ".join(validate[0]) if validate else ""}'.rstrip()
            for live, src, mode, base, *validate in cfg['files'])
        reload = ' && '.join(shlex.join(c) for c in cfg['reload']) or ':'
        probe = cfg.get('probe_file')
        target = ("echo 'service answers 503'; return 1" if cfg.get('target_fails')
                  else "echo 'staged files installed'")
        return '\n'.join([
            f"HOST={q(cfg['host'])}",
            f"SCOPE={q(cfg['scope'])}",
            f"BACKUP_BASE={q(cfg['backup_base'])}",
            f"REQUIRE_ROOT={1 if cfg['require_root'] else 0}",
            f"ROLLBACK_AFTER={cfg['rollback_after']}",
            f"PROBE_WAIT={cfg['probe_wait']}",
            f"SYSLOG={1 if cfg['syslog'] else 0}",
            f"ON_EXPIRY={q(cfg['on_expiry'])}",
            f"ON_BOOT={q(cfg['on_boot'])}",
            f"BOOT_UNIT_DIR={q(cfg['boot_unit_dir'])}",
            f"BOOT_HOOK={cfg.get('boot_hook', 'auto')}",
            f"INIT_DIR={q(cfg['init_dir'])}",
            f"SUPERVISOR={cfg.get('supervisor', 'systemd')}",
            f"STAGE_OUT={q(cfg['stage_out'] or '')}",
            f"AFTER={q(cfg['after'] or '')}",
            f"FILES={q(chr(10) + lines + chr(10))}",
            f"SECRET_FILES={q(' '.join(cfg['secret_files']))}",
            f"UNITS={q(' '.join(cfg['units']))}",
            f"PROTECTED_PATHS={q(' '.join(cfg['protected_paths']))}",
            f"PROTECTED_UNITS={q(' '.join(cfg['protected_units']))}",
            f"ENABLE={q(' '.join(cfg['enable']))}",
            f"DISABLE={q(' '.join(cfg['disable']))}",
            f"SYSCTL={q(chr(10).join(['', *(f'{k} {v}' for k, v in cfg['sysctl'].items()), '']))}",
            f'reload() {{ {reload}; }}',
            (f'probes() {{ printf "answer %s\\n" "$(cat {q(probe)})"; }}' if probe
             else 'probes() { :; }'),
            f'check_target() {{ {target}; }}',
            'on_rollback() { alert "$1"; }',
            '',
        ])


class BusyBoxVariant(ShVariant):
    NAME = 'deploy.sh (busybox)'
    SHELL = ['sh']
    bbdir = ''  # set per test: a directory of BusyBox applet links

    def path_dirs(self):
        return [self.bbdir]


class Shared:
    """Holder that keeps the abstract contract out of test discovery."""

    class Contract(unittest.TestCase):
        """The shared contract; subclassed once per variant."""

        variant: Variant

        def setUp(self):
            self.tmp = tempfile.TemporaryDirectory()
            base = Path(self.tmp.name)
            self.etc = base / 'etc'
            self.etc.mkdir()
            self.live = self.etc / 'app.conf'
            self.live.write_bytes(b'old\n')
            self.live.chmod(0o640)
            self.dropin = self.etc / 'app.service.d' / 'override.conf'
            self.protected = self.etc / 'other.conf'
            self.protected.write_bytes(b'keep\n')
            self.backups = base / 'backups'
            self.root = self.backups / 'app-20261208T100000Z'
            self.state = base / 'state'
            self.state.mkdir()
            self.bin = base / 'bin'
            self.bin.mkdir()
            for name, body in [('systemctl', STUB_SYSTEMCTL), ('systemd-run', STUB_SYSTEMD_RUN),
                               ('checkconf', STUB_CHECKCONF), ('loginctl', STUB_LOGINCTL),
                               ('logger', STUB_LOGGER), ('alert', STUB_ALERT),
                               ('sysctl', STUB_SYSCTL), ('sync', STUB_SYNC),
                               ('sudo', STUB_SUDO)]:
                (self.bin / name).write_text(body)
                (self.bin / name).chmod(0o755)
            if isinstance(self.variant, BusyBoxVariant):
                bbdir = base / 'busybox'
                bbdir.mkdir()
                built = busybox_applets()
                missing = sorted(set(APPLETS) - built)
                if missing:
                    self.fail(f'this busybox lacks applets deploy.sh needs: {missing}')
                for applet in APPLETS + sorted(set(OPTIONAL_APPLETS) & built):
                    (bbdir / applet).symlink_to(str(BUSYBOX))
                self.variant.bbdir = str(bbdir)
            self.cfg = {
                'host': HOST, 'scope': 'system', 'owner': OWNER, 'group': GROUP,
                'backup_base': str(self.backups), 'require_root': False,
                'rollback_after': 600, 'stage_out': None, 'on_expiry': 'rollback', 'syslog': True,
                'secret_files': [], 'probe_wait': 0,
                'on_boot': 'rollback', 'boot_unit_dir': str(base / 'units'),
                'init_dir': str(base / 'init'),
                'files': [(str(self.live), 'app.conf', 0o644, self.sha(self.live)[:16]),
                          (str(self.dropin), 'unit.conf', 0o644, '')],
                'reload': [['systemctl', 'daemon-reload'], ['systemctl', 'restart', 'app']],
                'units': ['app.service'], 'protected_paths': [str(self.protected)],
                'protected_units': ['ssh.service'], 'enable': [], 'disable': [], 'sysctl': {},
                'after': None,
            }

        def tearDown(self):
            self.kill_leftovers()
            self.tmp.cleanup()

        def kill_leftovers(self):
            """Stop the background timers and applies a test left running."""
            needle = str(self.backups).encode()
            for proc in Path('/proc').iterdir():
                try:
                    if proc.name.isdigit() and needle in (proc / 'cmdline').read_bytes():
                        os.kill(int(proc.name), signal.SIGTERM)
                except OSError:
                    pass

        @staticmethod
        def sha(path):
            return hashlib.sha256(Path(path).read_bytes()).hexdigest()

        def script_text(self):
            text = (TEMPLATES / self.variant.TEMPLATE).read_text()
            assert text.count(END) == 1
            return text.replace(END, self.variant.render(self.cfg) + END)

        def stage(self, where=None):
            """Write the filled script and staged files into the transaction dir."""
            where = where or self.root
            where.mkdir(parents=True, mode=0o700, exist_ok=True)
            script = where / self.variant.TEMPLATE
            script.write_text(self.script_text())
            (where / 'app.conf').write_bytes(b'new\n')
            (where / 'unit.conf').write_bytes(b'[Service]\n')
            return script

        def env(self):
            return dict(os.environ, STUB_STATE=str(self.state), STUB_WATCH=str(self.live),
                        PATH=os.pathsep.join([str(self.bin), *self.variant.path_dirs()]))

        def run_mode(self, mode, *args, where=None):
            where = where or self.root
            script = where / self.variant.TEMPLATE
            if not script.exists():
                self.stage(where)
            result = subprocess.run([*self.variant.command(script, mode), *args],
                                    capture_output=True, text=True, env=self.env(), timeout=120,
                                    check=False)
            return result.returncode, result.stdout, result.stderr

        def ok(self, mode, *args):
            code, out, err = self.run_mode(mode, *args)
            self.assertEqual(code, 0, f'{mode}: {out}{err}')
            self.assertRegex(out.splitlines()[-1], r'^(PASS|Applied) ')
            return out

        def fails(self, mode, text, *args):
            code, out, err = self.run_mode(mode, *args)
            self.assertEqual(code, 1, f'{mode}: {out}{err}')
            last = out.splitlines()[-1]
            self.assertTrue(last.startswith(f'FAIL {mode[2:]}: '), out)
            self.assertIn(text, last)
            return out + err

        def armed(self):
            return sorted(p.name.removeprefix('armed-') for p in self.state.glob('armed-*'))

        def calls(self):
            path = self.state / 'calls'
            return path.read_text().splitlines() if path.exists() else []

        def marker(self, name):
            return json.loads((self.root / name).read_text())

        # --- apply ---------------------------------------------------------------

        def test_apply_arms_timer_before_first_write(self):
            out = self.ok('--apply')
            self.assertIn('PASS staged files installed; 2 files match staged, invariants unchanged',
                          out)
            self.assertEqual((self.state / 'live-at-arming').read_bytes(), b'old\n')
            self.assertTrue(self.armed())
            self.assertEqual(self.live.read_bytes(), b'new\n')
            self.assertEqual(self.live.stat().st_mode & 0o7777, 0o644)
            self.assertEqual(self.dropin.read_bytes(), b'[Service]\n')
            self.assertEqual(self.dropin.parent.stat().st_mode & 0o7777, 0o755)
            before = self.marker('before.json')
            self.assertEqual(before['previous'][str(self.live)]['mode'], '0640')
            previous = before['previous'][str(self.live)]
            copy = self.root / 'previous' / previous['copy']
            self.assertEqual(previous['sha256'], self.sha(copy))
            self.assertIsNone(before['previous'][str(self.dropin)])
            self.assertEqual(before['created_dirs'], [str(self.dropin.parent)])
            verified = self.marker('verified.json')
            self.assertEqual(verified['files'][str(self.live)]['sha256'], self.sha(self.live))
            arm = [c for c in self.calls() if c.startswith('systemd-run ')]
            self.assertEqual(len(arm), 1)
            self.assertIn('--on-active=600s --timer-property=AccuracySec=1s ', arm[0])
            self.assertTrue(arm[0].endswith(' --expire 0'))

        def test_applied_line_names_the_timer_unit(self):
            name = self.root.name + '-rollback'
            self.assertIn(f'unless accepted ({name}.timer)', self.ok('--apply'))

        def test_drift_refuses_before_any_change(self):
            self.live.write_bytes(b'edited by hand\n')
            self.fails('--apply', 'live file differs from reviewed base: ' + str(self.live))
            self.assertFalse(self.armed())
            self.assertFalse((self.root / 'before.json').exists())
            self.assertFalse(self.dropin.exists())

        def test_check_reports_bad_base_and_inactive_unit(self):
            self.cfg['files'][0] = (str(self.live), 'app.conf', 0o644, 'abc')
            (self.state / 'down-app.service').touch()
            out = self.fails('--check', 'base must be >= 12')
            self.assertIn('unit not active: app.service', out)

        def test_failed_target_check_rolls_back_at_once(self):
            self.cfg['target_fails'] = True
            out = self.fails('--apply', 'service answers 503')
            self.assertIn('PASS rolled back', out)
            self.assertEqual(self.live.read_bytes(), b'old\n')
            self.assertEqual(self.live.stat().st_mode & 0o7777, 0o640)
            self.assertFalse(self.dropin.exists())
            self.assertFalse(self.dropin.parent.exists())
            self.assertFalse(self.armed())
            self.assertEqual(self.marker('ROLLED_BACK.json')['invariants_differ'], [])

        def test_failed_arming_changes_nothing_and_frees_the_transaction(self):
            (self.state / 'fail-run').touch()
            self.fails('--apply', 'systemd-run')
            self.assertEqual(self.live.read_bytes(), b'old\n')
            self.assertFalse((self.root / 'before.json').exists())
            self.assertFalse((self.root / 'previous').exists())
            (self.state / 'fail-run').unlink()
            self.ok('--apply')

        def test_apply_syncs_the_rollback_before_the_first_write(self):
            self.ok('--apply')
            syncs = (self.state / 'syncs').read_text().splitlines()
            self.assertIn(f'old {self.root.name}-boot.service', syncs)

        def test_failed_sync_changes_nothing_and_frees_the_transaction(self):
            (self.state / 'fail-sync').touch()
            self.fails('--apply', 'sync')
            self.assertEqual(self.live.read_bytes(), b'old\n')
            self.assertEqual(self.armed(), [])
            self.assertFalse(self.boot_files()[1].is_symlink())
            self.assertFalse((self.root / 'before.json').exists())
            (self.state / 'fail-sync').unlink()
            self.ok('--apply')

        def test_restarting_a_protected_unit_fails_and_rolls_back(self):
            self.cfg['protected_units'] = ['app']
            out = self.fails('--apply', 'invariants differ from before: unit_starts.app')
            self.assertIn('FAIL apply: invariants changed: unit_starts.app; rolling back now', out)
            self.assertEqual(self.live.read_bytes(), b'old\n')
            self.assertEqual(self.marker('ROLLED_BACK.json')['invariants_differ'],
                             ['unit_starts.app'])

        def validate_live(self, *command):
            self.cfg['files'][0] = (*self.cfg['files'][0], list(command))

        def test_validator_checks_staged_copy_before_arming(self):
            self.validate_live('checkconf', '-f', '%s')
            out = self.ok('--check')
            self.assertEqual(out, 'PASS preflight: 2 files match their reviewed base, '
                                  '1 validated, 1 units active\n')
            self.ok('--apply')
            calls = self.calls()
            run = f'checkconf -f {self.root}/app.conf'
            self.assertEqual(calls.count(run), 2)
            arm = next(i for i, c in enumerate(calls) if c.startswith('systemd-run '))
            self.assertLess(max(i for i, c in enumerate(calls) if c == run), arm)

        def test_failed_validator_refuses_before_any_change(self):
            self.validate_live('checkconf', '-f', '%s')
            (self.state / 'checkconf-fails').touch()
            self.fails('--apply', f'validate failed: {self.live}: line 1: unknown directive')
            self.assertFalse(self.armed())
            self.assertFalse((self.root / 'before.json').exists())
            self.assertEqual(self.live.read_bytes(), b'old\n')
            self.assertFalse(self.dropin.exists())

        def test_silent_validator_reports_exit_status(self):
            self.validate_live('checkconf', '%s')
            (self.state / 'checkconf-silent').touch()
            self.fails('--check', f'validate failed: {self.live}: exit 2')

        def test_validator_needs_placeholder_and_an_installed_command(self):
            self.validate_live('checkconf', '-f')
            self.cfg['files'][1] = (*self.cfg['files'][1], ['no-such-checker', '%s'])
            out = self.fails('--check', f'validate needs a %s argument: {self.live}')
            self.assertIn(f'validate failed: {self.dropin}: ', out)
            self.assertNotIn('checkconf', '\n'.join(self.calls()))

        def test_transaction_is_single_use(self):
            self.ok('--apply')
            self.fails('--apply', 'transaction already used')

        # --- verify --------------------------------------------------------------

        def test_changed_protected_path_fails_verify(self):
            self.ok('--apply')
            self.protected.write_bytes(b'changed\n')
            self.fails('--verify', 'invariants changed: paths.' + str(self.protected))

        def test_changed_probe_fails_verify(self):
            probe = Path(self.tmp.name) / 'answer'
            probe.write_text('10.0.0.1\n')
            self.cfg['probe_file'] = str(probe)
            self.ok('--apply')
            probe.write_text('10.0.0.2\n')
            self.fails('--verify', 'invariants changed: probes.answer')

        def test_probe_that_recovers_after_the_reload_passes(self):
            self.cfg['probe_wait'] = 20
            for name, breaks in (('wrong', 'echo starting >"$1"'), ('failing', 'rm "$1"')):
                with self.subTest(name):
                    if self.root.exists():
                        shutil.rmtree(self.backups)
                    probe = self.with_probe()
                    self.cfg['reload'] = [['sh', '-c', breaks + '; (sleep 2; echo 10.0.0.1 >"$1") '
                                           '>/dev/null 2>&1 &', 'reload', str(probe)]]
                    self.ok('--apply')
                    self.assertEqual(self.live.read_bytes(), b'new\n')
                    self.assertIn('invariants match', self.ok('--rollback'))

        def test_probe_that_stays_changed_fails_after_the_wait(self):
            probe = self.with_probe()
            self.cfg['probe_wait'] = 3
            self.ok('--apply')
            probe.write_text('10.0.0.2\n')
            start = time.monotonic()
            self.fails('--verify', 'invariants changed: probes.answer')
            self.assertGreaterEqual(time.monotonic() - start, 2)

        def test_changed_path_does_not_wait_for_the_probes(self):
            probe = self.with_probe()
            self.cfg['probe_wait'] = 60
            self.ok('--apply')
            probe.write_text('10.0.0.2\n')
            self.protected.write_bytes(b'changed\n')
            start = time.monotonic()
            self.fails('--verify', f'invariants changed: paths.{self.protected}, probes.answer')
            self.assertLess(time.monotonic() - start, 30)

        def test_verify_before_apply_refuses(self):
            self.fails('--verify', 'before.json missing')

        # --- the lock without flock -------------------------------------------------

        def apply_and_read_lock(self):
            """Apply; return what the .lock directory's pid file held meanwhile."""
            if not isinstance(self.variant, BusyBoxVariant):
                self.skipTest('this variant has flock')
            seen = self.state / 'lock-pid'
            self.cfg['reload'] = [['cp', str(self.root / '.lock' / 'pid'), str(seen)]]
            self.ok('--apply')
            self.assertFalse((self.root / '.lock').exists())
            return seen.read_text()

        def hold_lock(self, content):
            (self.root / '.lock').mkdir()
            if content is not None:
                (self.root / '.lock' / 'pid').write_text(content)

        def rollback_within(self, seconds):
            script = self.root / self.variant.TEMPLATE
            return subprocess.run(self.variant.command(script, '--rollback'), env=self.env(),
                                  capture_output=True, text=True, timeout=seconds, check=False)

        def test_lock_from_before_a_reboot_is_taken_over(self):
            held = self.apply_and_read_lock()
            boot = Path('/proc/sys/kernel/random/boot_id').read_text().strip()
            # Its PID now belongs to another process: this one.
            stale = re.sub(r'^\d+', str(os.getpid()), held).replace(boot, 'f' * len(boot))
            self.hold_lock(stale)
            self.assertEqual(self.rollback_within(20).returncode, 0)
            self.assertEqual(self.live.read_bytes(), b'old\n')
            self.assertFalse((self.root / '.lock').exists())

        def test_lock_whose_holder_was_never_written_is_taken_over(self):
            for content in (None, ''):  # a crash right after the mkdir
                with self.subTest(content=content):
                    if self.root.exists():
                        shutil.rmtree(self.backups)
                    self.apply_and_read_lock()
                    self.hold_lock(content)
                    self.assertEqual(self.rollback_within(30).returncode, 0)
                    self.assertEqual(self.live.read_bytes(), b'old\n')

        def test_lock_of_a_live_holder_is_respected(self):
            held = self.apply_and_read_lock()
            self.hold_lock(re.sub(r'^\d+', str(os.getpid()), held))
            with self.assertRaises(subprocess.TimeoutExpired):
                self.rollback_within(8)
            self.assertEqual(self.live.read_bytes(), b'new\n')

        # --- removing files --------------------------------------------------------

        def with_removal(self):
            """A change that installs the live file and removes etc/old.conf."""
            gone = self.etc / 'old.conf'
            gone.write_bytes(b'legacy\n')
            gone.chmod(0o604)
            self.cfg['files'][1] = (str(gone), None, None, self.sha(gone)[:16])
            return gone

        def test_removed_file_comes_back_on_rollback(self):
            gone = self.with_removal()
            self.assertIn('2 files match their reviewed base', self.ok('--check'))
            out = self.ok('--apply')
            self.assertIn(f'\nremoved {gone}\n', out)
            self.assertFalse(gone.exists())
            self.assertEqual(self.live.read_bytes(), b'new\n')
            self.assertIsNone(self.marker('verified.json')['files'][str(gone)])
            self.assertEqual(self.marker('before.json')['previous'][str(gone)]['mode'], '0604')
            self.ok('--verify')
            self.assertIn(f'restored {gone} (0604 ', self.ok('--rollback'))
            self.assertEqual(gone.read_bytes(), b'legacy\n')
            self.assertEqual(gone.stat().st_mode & 0o7777, 0o604)

        def test_removal_can_be_the_whole_change(self):
            gone = self.with_removal()
            del self.cfg['files'][0]
            self.ok('--apply')
            self.ok('--accept')
            self.assertFalse(gone.exists())
            self.assertEqual(self.live.read_bytes(), b'old\n')

        def test_removal_needs_the_reviewed_file(self):
            gone = self.with_removal()
            gone.write_bytes(b'edited\n')
            self.fails('--apply', f'live file differs from reviewed base: {gone}')
            gone.unlink()
            self.fails('--apply', f'live file missing: {gone}')
            self.cfg['files'][1] = (str(gone), None, None, '')
            shutil.rmtree(self.root)
            self.fails('--check', f'removing a file needs its base: {gone}')

        def test_removed_file_that_reappears(self):
            gone = self.with_removal()
            self.ok('--apply')
            gone.write_bytes(b'by hand\n')
            self.fails('--verify', f'live file exists, expected removed: {gone}')
            self.fails('--rollback', f'changed outside this transaction, nothing restored: {gone}')
            self.assertEqual(self.live.read_bytes(), b'new\n')
            gone.unlink()
            gone.mkdir()
            self.fails('--rollback', f'changed outside this transaction, nothing restored: {gone}')
            gone.rmdir()
            self.ok('--rollback')
            self.assertEqual(gone.read_bytes(), b'legacy\n')

        def test_disabled_unit_can_lose_its_file(self):
            gone = self.with_removal()
            (self.state / 'unitfile-old.service').write_text(str(gone))
            (self.state / 'enabled-old.service').write_text('enabled\n')
            self.cfg['disable'] = ['old.service']
            self.ok('--apply')
            self.assertFalse(gone.exists())
            self.assertEqual(self.enabled('old.service'), 'disabled')
            self.assertTrue(self.ok('--diff').endswith('PASS diff: 0 of 2 files differ\n'))
            self.assertNotIn('old.service', self.ok('--diff'))
            self.ok('--verify')
            self.ok('--rollback')
            self.assertTrue(gone.exists())
            self.assertEqual(self.enabled('old.service'), 'enabled')

        def test_diff_shows_a_removal(self):
            gone = self.with_removal()
            out = self.ok('--diff')
            self.assertIn(f'{gone}: removed\n', out)
            if self.shows_diffs():
                self.assertIn(f'--- {gone}\n+++ /dev/null\n', out)
                self.assertIn('\n-legacy\n', out)
            self.assertTrue(out.endswith('PASS diff: 2 of 2 files differ\n'))
            self.cfg['secret_files'] = [str(gone)]
            shutil.rmtree(self.root)
            out = self.ok('--diff')
            self.assertIn(f'{gone}: removed\n', out)
            self.assertNotIn('legacy', out)
            self.ok('--apply')
            self.assertTrue(self.ok('--diff').endswith('PASS diff: 0 of 2 files differ\n'))

        def shows_diffs(self):
            return (self.variant.TEMPLATE == 'deploy.py'
                    or shutil.which('diff', path=self.env()['PATH']) is not None)

        def test_user_scope_removes_only_own_files(self):
            if os.geteuid() == 0:
                self.skipTest('running as root')
            self.cfg['scope'] = 'user'
            self.cfg['files'] = [('/etc/passwd', None, None, self.sha('/etc/passwd'))]
            self.fails('--check', f'user scope removes files owned by {OWNER} only: /etc/passwd')

        # --- extended attributes --------------------------------------------------

        ACL = 'system.posix_acl_access'

        @staticmethod
        def acl(group):
            """A POSIX ACL as the kernel stores it: 0640 plus `group`:r."""
            none = 0xffffffff
            entries = [(0x01, 6, none), (0x04, 4, none), (0x08, 4, group), (0x10, 4, none),
                       (0x20, 0, none)]
            return struct.pack('<I', 2) + b''.join(struct.pack('<HHI', *e) for e in entries)

        def set_xattrs(self, path, **attrs):
            try:
                for name, value in attrs.items():
                    os.setxattr(path, name.replace('__', '.'), value)
            except OSError as exc:
                self.skipTest(f'no extended attributes here: {exc}')

        def xattrs(self, path):
            return {n: os.getxattr(path, n) for n in os.listxattr(path)
                    if not n.startswith('security.')}

        def with_xattrs(self):
            """The live file with an ACL and an attribute, its mode kept by the
            change; returns them."""
            if self.variant.TEMPLATE != 'deploy.py':
                self.skipTest('deploy.sh does not keep them')
            self.set_xattrs(self.live, user__note=b'\x00keep',
                            system__posix_acl_access=self.acl(12))
            self.cfg['files'] = [(str(self.live), 'app.conf', 0o640, self.sha(self.live))]
            return self.xattrs(self.live)

        def test_extended_attributes_are_kept_and_restored(self):
            attrs = self.with_xattrs()
            self.assertEqual(set(attrs), {'user.note', self.ACL})
            self.assertNotIn('warning', self.ok('--apply'))
            self.assertEqual(self.xattrs(self.live), attrs)
            os.setxattr(self.live, 'user.note', b'changed while pending')
            os.setxattr(self.live, 'user.new', b'added while pending')
            self.ok('--rollback')
            self.assertEqual(self.xattrs(self.live), attrs)
            self.assertEqual(self.live.stat().st_mode & 0o7777, 0o640)

        def test_staged_mode_wins_over_the_kept_acl(self):
            attrs = self.with_xattrs()
            self.cfg['files'] = [(str(self.live), 'app.conf', 0o600, self.sha(self.live))]
            self.ok('--apply')
            self.assertEqual(self.live.stat().st_mode & 0o7777, 0o600)
            self.ok('--rollback')
            self.assertEqual(self.xattrs(self.live), attrs)

        def test_acl_inherited_from_the_directory_is_not_added(self):
            if self.variant.TEMPLATE != 'deploy.py':
                self.skipTest('deploy.sh does not remove it')
            self.set_xattrs(self.etc, system__posix_acl_default=self.acl(12))
            self.ok('--apply')
            self.assertEqual(self.xattrs(self.live), {})
            self.ok('--rollback')
            self.assertEqual(self.xattrs(self.live), {})

        def test_attribute_that_cannot_be_restored_is_reported(self):
            if os.geteuid() == 0:
                self.skipTest('running as root')
            self.with_xattrs()
            self.ok('--apply')
            before = self.marker('before.json')
            before['previous'][str(self.live)]['xattrs']['trusted.note'] = 'eA=='  # needs root
            (self.root / 'before.json').write_text(json.dumps(before))
            self.fails('--rollback', 'files restored, but extended attributes not restored: '
                                     f'{self.live}: trusted.note')
            self.assertEqual(self.live.read_bytes(), b'old\n')
            self.assertTrue((self.root / 'ROLLED_BACK.json').exists())

        def stub(self, name, body):
            (self.bin / name).write_text('#!/bin/sh\n' + body)
            (self.bin / name).chmod(0o755)

        def test_attributes_that_sh_cannot_keep_are_named(self):
            if self.variant.TEMPLATE != 'deploy.sh':
                self.skipTest('deploy.py keeps them')
            self.stub('getfattr', '[ "$1 $2 $3" = "-m - --absolute-names" ] || exit 1\n'
                      'printf "# file: %s\\nsecurity.selinux\\nsystem.posix_acl_access\\n'
                      'user.note\\n\\n" "$4"\n')
            warning = (f'warning: not kept on {self.live}: system.posix_acl_access, user.note\n')
            self.assertTrue(self.ok('--check').startswith(warning))
            self.assertIn(warning, self.ok('--apply'))
            # Without getfattr, getfacl still tells an ACL.
            self.ok('--rollback')
            shutil.rmtree(self.root)
            (self.bin / 'getfattr').unlink()
            if shutil.which('getfattr', path=self.env()['PATH']):
                return
            self.stub('getfacl', '[ "$1" = -s ] || exit 1\necho "group:adm:r--"\n')
            self.assertTrue(self.ok('--check').startswith(
                f'warning: not kept on {self.live}: POSIX ACL\n'))

        def test_sh_relabels_what_it_installs_and_restores(self):
            if self.variant.TEMPLATE != 'deploy.sh':
                self.skipTest('deploy.py keeps the label')
            self.stub('restorecon', 'echo "restorecon $*" >>"$STUB_STATE/calls"\n'
                      '[ "$1" != -n ] || echo "Would relabel $3 from a_t to etc_t"\n'
                      '[ ! -e "$STUB_STATE/fail-restorecon" ] || exit 1\n')
            self.assertIn(f'warning: not kept on {self.live}: non-default SELinux label\n',
                          self.ok('--apply'))
            relabels = [c for c in self.calls() if c.startswith('restorecon /')]
            self.assertEqual(relabels, [f'restorecon {self.live}', f'restorecon {self.dropin}'])
            (self.state / 'fail-restorecon').touch()  # best effort
            self.assertIn(f'warning: restorecon failed: {self.live}\n', self.ok('--rollback'))
            self.assertEqual(self.live.read_bytes(), b'old\n')

        # --- accept --------------------------------------------------------------

        def test_accept_cancels_timer_and_blocks_rollback(self):
            self.ok('--apply')
            out = self.ok('--accept')
            self.assertTrue(out.endswith('PASS accepted; timed rollback cancelled\n'))
            self.assertFalse(self.armed())
            self.assertEqual(self.marker('ACCEPTED.json')['transaction'], str(self.root))
            self.assertEqual(self.marker('ACCEPTED.json')['by'], 'user')
            self.fails('--rollback', 'accepted transaction')
            self.assertEqual(self.live.read_bytes(), b'new\n')

        # --- extend --------------------------------------------------------------

        def test_extend_arms_new_timer_before_stopping_old(self):
            self.ok('--apply')
            unit = self.root.name + '-rollback'
            self.assertEqual(self.armed(), [unit])
            out = self.ok('--extend', '900')
            self.assertEqual(self.armed(), [unit + '-1'])
            calls = self.calls()
            arm = next(i for i, c in enumerate(calls)
                       if c.startswith(f'systemd-run --unit={unit}-1 --on-active=900s '))
            self.assertLess(arm, calls.index(f'systemctl stop {unit}.timer'))
            timer = self.marker('timer.json')
            self.assertEqual((timer['timer'], timer['generation'], timer['seconds']),
                             (unit + '-1', 1, 900))
            self.assertEqual(out.splitlines()[-1],
                             f"PASS extended: automatic rollback at {timer['rollback_at']} "
                             f"unless accepted ({unit}-1.timer)")
            self.assertEqual(self.next_block(out)[2],
                             ('extend (new 600s window)', self.command_for('--extend', '600')))
            self.assertEqual(self.status()['rollback_at'], timer['rollback_at'])
            self.ok('--extend')
            self.assertEqual(self.armed(), [unit + '-2'])
            self.assertEqual(self.marker('timer.json')['seconds'], 600)
            self.ok('--accept')
            self.assertEqual(self.armed(), [])

        def test_extend_refuses_outside_the_pending_window(self):
            self.fails('--extend', 'before.json missing')
            self.ok('--apply')
            self.fails('--extend', 'seconds must be a positive integer: 0', '0')
            self.fails('--extend', 'seconds must be a positive integer: 5m', '5m')
            (self.state / f'armed-{self.root.name}-rollback').unlink()
            self.fails('--extend', 'no armed rollback timer')
            self.ok('--rollback')
            self.fails('--extend', 'already rolled back')

        def test_extend_after_accept_refuses(self):
            self.ok('--apply')
            self.ok('--accept')
            self.fails('--extend', 'accepted: no rollback to extend')

        def test_failed_rearm_keeps_the_old_timer(self):
            self.ok('--apply')
            (self.state / 'fail-run').touch()
            self.fails('--extend', 'systemd-run', '900')
            self.assertEqual(self.armed(), [self.root.name + '-rollback'])
            self.assertEqual(self.marker('timer.json')['generation'], 0)

        def fire(self, generation):
            """Run what the timer of that generation was armed with."""
            command = [c for c in self.calls() if c.startswith('systemd-run ')
                       and ' --expire' in c][generation].split()
            mode = command.index('--expire')
            return self.run_mode('--expire', *command[mode + 1:])

        def test_timer_replaced_by_extend_does_nothing(self):
            # It fired while --extend held the lock, and gets it afterwards.
            self.ok('--apply')
            self.ok('--extend', '900')
            code, out, err = self.fire(0)
            self.assertEqual((code, out), (0, 'PASS expired: nothing to do, a later timer '
                                              'replaced this one\n'), err)
            self.assertEqual(self.live.read_bytes(), b'new\n')
            self.assertTrue(self.status()['boot_hook'])
            self.assertEqual(self.armed(), [self.root.name + '-rollback-1'])
            code, out, err = self.fire(1)
            self.assertIn('PASS rolled back', out, err)
            self.assertEqual(self.live.read_bytes(), b'old\n')

        def test_old_timer_that_will_not_stop_is_reported(self):
            self.ok('--apply')
            unit = self.root.name + '-rollback'
            (self.state / f'stuck-{unit}').touch()
            self.assertIn('warning: previous timer still active, it will do nothing: '
                          f'{unit}.timer\n', self.ok('--extend', '900'))
            self.assertEqual(self.armed(), [unit, unit + '-1'])
            self.fire(0)
            self.assertEqual(self.live.read_bytes(), b'new\n')

        # --- rollback ------------------------------------------------------------

        def test_rollback_restores_content_mode_and_removes_new_files(self):
            self.ok('--apply')
            out = self.ok('--rollback')
            self.assertTrue(out.endswith('PASS rolled back; original files restored, '
                                         'invariants match\n'))
            self.assertEqual(self.live.read_bytes(), b'old\n')
            self.assertEqual(self.live.stat().st_mode & 0o7777, 0o640)
            self.assertFalse(self.dropin.exists())
            self.assertFalse(self.dropin.parent.exists())
            self.assertFalse(self.armed())
            self.assertEqual(self.calls().count('systemctl restart app'), 2)
            self.assertIn('PASS already rolled back', self.ok('--rollback'))
            self.fails('--accept', 'already rolled back')

        def test_rollback_leaves_third_party_edits_alone(self):
            self.ok('--apply')
            self.live.write_bytes(b'manual fix\n')
            self.fails('--rollback', 'changed outside this transaction')
            self.assertEqual(self.live.read_bytes(), b'manual fix\n')
            self.assertTrue(self.dropin.exists())

        def failing_command(self, name):
            """A command that fails while <state>/fail-<name> exists."""
            (self.bin / name).write_text(
                f'#!/bin/sh\necho "{name}" >>"$STUB_STATE/calls"\n'
                f'[ ! -e "$STUB_STATE/fail-{name}" ] || {{ echo "{name} broke" >&2; exit 1; }}\n')
            (self.bin / name).chmod(0o755)
            return [name]

        def test_failed_steps_do_not_stop_the_rollback(self):
            self.with_steps()
            self.ok('--apply')
            (self.state / 'sysctl-vm.swappiness').unlink()  # e.g. an interface that is gone
            (self.state / 'fail-disable-new.timer').touch()
            out = self.fails('--expire', 'files restored, but ')
            self.assertIn('systemctl disable new.timer', out)
            self.assertIn("unknown key 'vm.swappiness'", out)
            self.assertEqual(self.live.read_bytes(), b'old\n')
            self.assertFalse(self.dropin.exists())
            self.assertEqual(self.kernel('net.ipv4.ip_local_port_range'), ['32768', '60999'])
            self.assertEqual(self.enabled('old.service'), 'enabled')
            self.assertEqual(self.calls().count('systemctl restart app'), 2)
            self.assertEqual(len(self.marker('ROLLED_BACK.json')['errors']), 2)
            self.assertIn(', with errors: see ROLLED_BACK.json', self.ok('--status'))
            self.assertEqual(len(self.alerts()), 1)

        def test_failed_reload_in_rollback_is_reported_as_restored(self):
            self.cfg['reload'].insert(0, self.failing_command('reloader'))
            self.ok('--apply')
            (self.state / 'fail-reloader').touch()
            self.fails('--rollback', 'files restored, but ')
            self.assertEqual(self.live.read_bytes(), b'old\n')
            self.assertIn('reloader broke', self.marker('ROLLED_BACK.json')['errors'][0])
            self.assertFalse(self.boot_files()[1].is_symlink())
            if self.variant.TEMPLATE == 'deploy.py':  # deploy.sh: reload() is one `&&` chain
                self.assertEqual(self.calls().count('systemctl restart app'), 2)

        @unittest.skipIf(os.geteuid() == 0, 'running as root')
        def test_unrestorable_file_leaves_the_rollback_pending(self):
            self.ok('--apply')
            self.etc.chmod(0o500)
            try:
                self.fails('--rollback', 'not every file restored: ')
            finally:
                self.etc.chmod(0o755)
            self.assertFalse(self.dropin.exists())  # the others are restored
            self.assertFalse((self.root / 'ROLLED_BACK.json').exists())
            self.assertTrue(self.boot_files()[1].is_symlink())
            self.assertTrue(self.armed())  # it retries
            self.ok('--expire')
            self.assertEqual(self.live.read_bytes(), b'old\n')
            self.assertFalse(self.armed())

        def test_damaged_saved_copy_is_not_restored(self):
            self.ok('--apply')
            copy = self.root / 'previous' / (
                self.marker('before.json')['previous'][str(self.live)]['copy'])
            copy.write_bytes(b'')
            self.fails('--rollback', f'saved copy damaged, not restored: {self.live}')
            self.assertEqual(self.live.read_bytes(), b'new\n')
            self.assertFalse(self.dropin.exists())  # the others are restored
            self.assertFalse((self.root / 'ROLLED_BACK.json').exists())

        def rollback_held_in_reload(self):
            """A manual --rollback stopped in its reload step until `hold` goes."""
            hold = self.state / 'hold'
            (self.bin / 'holder').write_text(
                '#!/bin/sh\n: >"$STUB_STATE/holding"\n'
                'while [ -e "$STUB_STATE/hold" ]; do sleep 1; done\n')
            (self.bin / 'holder').chmod(0o755)
            self.cfg['reload'].insert(0, ['holder'])
            self.ok('--apply')
            (self.state / 'holding').unlink()
            hold.touch()
            proc = subprocess.Popen(
                self.variant.command(self.root / self.variant.TEMPLATE, '--rollback'),
                env=self.env(), stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                start_new_session=True)
            self.addCleanup(proc.stdout.close)
            self.assertTrue(self.wait_for((self.state / 'holding').exists))
            self.assertTrue(self.armed())  # still covered while it works
            return proc, hold

        def test_rollback_outlives_the_session(self):
            proc, hold = self.rollback_held_in_reload()
            proc.stdout.close()  # no reader any more, and the hangup
            os.killpg(proc.pid, signal.SIGHUP)
            hold.unlink()
            self.assertEqual(proc.wait(timeout=20), 0)
            self.assertEqual(self.marker('ROLLED_BACK.json')['errors'], [])
            self.assertEqual(self.calls().count('systemctl restart app'), 2)
            self.assertFalse(self.dropin.parent.exists())
            self.assertFalse(self.armed())
            self.assertIn('PASS rolled back', self.syslog()[-1])

        def test_rollback_without_a_reader_restores_everything(self):
            self.with_steps()
            self.ok('--apply')
            read_end, write_end = os.pipe()
            os.close(read_end)
            try:
                code = subprocess.run(
                    self.variant.command(self.root / self.variant.TEMPLATE, '--rollback'),
                    env=self.env(), stdout=write_end, stderr=write_end, timeout=60,
                    check=False).returncode
            finally:
                os.close(write_end)
            self.assertEqual(code, 0)
            self.assertEqual(self.marker('ROLLED_BACK.json')['errors'], [])
            self.assertEqual(self.live.read_bytes(), b'old\n')
            self.assertFalse(self.dropin.parent.exists())
            self.assertFalse(self.armed())

        def test_killed_rollback_is_finished_by_the_timer(self):
            proc, hold = self.rollback_held_in_reload()
            proc.kill()
            proc.wait(timeout=20)
            hold.unlink()
            self.assertFalse((self.root / 'ROLLED_BACK.json').exists())
            self.assertTrue(self.armed())
            self.assertIn('PASS rolled back', self.ok('--expire'))
            self.assertEqual(self.live.read_bytes(), b'old\n')
            self.assertFalse(self.armed())

        # --- evidence, status, guard ---------------------------------------------

        def test_evidence_copies_go_to_stage_out(self):
            stage = Path(self.tmp.name) / 'stage'
            stage.mkdir()
            self.cfg['stage_out'] = str(stage / 'out')
            self.ok('--apply')
            self.ok('--accept')
            for name in ['before.json', 'verified.json', 'ACCEPTED.json']:
                copy = stage / 'out' / name
                self.assertEqual(copy.read_bytes(), (self.root / name).read_bytes())
                self.assertEqual(copy.stat().st_mode & 0o7777, 0o600)

        def test_removed_staging_dir_stops_no_mode(self):
            stage = self.with_stage_out()
            self.ok('--apply')
            shutil.rmtree(stage)
            for mode in ('--extend', '--accept'):
                code, out, err = self.run_mode(mode)
                self.assertEqual(code, 0, f'{mode}: {out}{err}')
                self.assertIn('warning: no evidence copy of ', err)
                if mode == '--extend':
                    self.assertEqual(self.armed(), [self.root.name + '-rollback-1'])
            self.assertFalse(stage.exists())
            self.assertEqual(self.armed(), [])
            (self.root / 'ACCEPTED.json').unlink()
            self.ok('--rollback')
            self.assertEqual(self.live.read_bytes(), b'old\n')

        def test_symlinked_evidence_dir_is_not_written(self):
            stage = self.with_stage_out()
            target = Path(self.tmp.name) / 'elsewhere'
            target.mkdir()
            (stage / 'out').symlink_to(target)
            code, out, err = self.run_mode('--apply')
            self.assertEqual(code, 0, out + err)
            self.assertIn('evidence directory is a symlink', err)
            self.assertEqual(list(target.iterdir()), [])

        def status(self):
            line = self.ok('--status').splitlines()[-1]
            return json.loads(line.removeprefix('PASS status: '))

        def test_status_reports_markers_and_timer(self):
            self.ok('--apply')
            state = self.status()
            rollback_at = datetime.fromisoformat(state.pop('rollback_at'))
            self.assertEqual(state, {'transaction': str(self.root), 'timer_active': True,
                                     'markers': ['before.json', 'verified.json'],
                                     'boot_hook': True, 'apply_running': False,
                                     'apply_exit': None, 'after': None, 'dependents': []})
            self.assertAlmostEqual(rollback_at.timestamp(), time.time() + 600, delta=30)
            self.ok('--accept')
            self.assertEqual(self.status()['rollback_at'], None)

        def test_check_runs_from_staging_dir_and_changes_nothing(self):
            staging = Path(self.tmp.name) / 'home' / 'app-stage'
            self.stage(staging)
            code, out, _ = self.run_mode('--check', where=staging)
            self.assertEqual((code, out), (0, 'PASS preflight: 2 files match their reviewed base, '
                                              '0 validated, 1 units active\n'))
            self.assertEqual(self.live.read_bytes(), b'old\n')
            self.assertFalse(any(c.startswith('systemd-run') for c in self.calls()))

        def test_wrong_host(self):
            self.cfg['host'] = 'elsewhere'
            code, out, _ = self.run_mode('--status')
            self.assertEqual(code, 1)
            self.assertEqual(out, f'FAIL status: wrong host: {HOST}, expected elsewhere\n')

        def rename_host(self):
            """Make HOST differ from `uname -n`, as after a hostname change."""
            self.cfg['host'] = 'before-rename'
            (self.root / self.variant.TEMPLATE).write_text(self.script_text())

        def test_hostname_change_does_not_block_the_rollback(self):
            for mode in ('--expire', '--boot', '--rollback'):
                with self.subTest(mode=mode):
                    self.root = self.backups / f'app{mode}'
                    self.cfg['host'] = HOST
                    self.ok('--apply')
                    self.rename_host()
                    if mode == '--boot':
                        self.fake_reboot()
                    self.assertIn('PASS rolled back', self.ok(mode))
                    self.assertEqual(self.live.read_bytes(), b'old\n')

        def test_hostname_change_can_be_accepted(self):
            self.ok('--apply')
            self.rename_host()
            self.ok('--extend')
            self.ok('--accept')

        def test_requires_private_transaction_dir(self):
            self.stage()
            self.root.chmod(0o755)
            self.fails('--status', 'mode-0700 transaction directory')

        def test_requires_transaction_dir_under_backup_base(self):
            self.cfg['backup_base'] = str(Path(self.tmp.name) / 'elsewhere')
            self.fails('--apply', 'mode-0700 transaction directory')

        @unittest.skipIf(os.geteuid() == 0, 'running as root')
        def test_requires_root(self):
            self.cfg['require_root'] = True
            self.fails('--apply', 'run as root')

        def test_usage(self):
            for args in [('--bogus',), ('--status', 'extra'), ('--extend', '60', 'extra')]:
                code, _, err = self.run_mode(*args)
                self.assertEqual(code, 2, args)
                self.assertIn('--extend [SECONDS]', err)

        # --- output: progress and next steps -------------------------------------

        def command_for(self, mode, *args, where=None, sudo='sudo '):
            script = (where or self.root) / self.variant.TEMPLATE
            return ' '.join([sudo + self.variant.INTERPRETER, str(script), mode, *args])

        def next_block(self, out):
            """The (label, command) pairs of the last next-steps block, which
            must end right above the result line."""
            lines = out.splitlines()
            start = max(i for i, line in enumerate(lines) if line == f'Next, on {HOST}:')
            block = lines[start + 1:-1]
            self.assertTrue(block and all(line.startswith('  ') for line in block), out)
            return [tuple(part.strip() for part in line.split(': ', 1)) for line in block]

        def with_stage_out(self):
            stage = Path(self.tmp.name) / 'stage'
            stage.mkdir()
            self.cfg['stage_out'] = str(stage / 'out')
            return stage

        def assert_lines_in_order(self, out, prefixes):
            lines = out.splitlines()
            at = [next((i for i, line in enumerate(lines) if line.startswith(prefix)), -1)
                  for prefix in prefixes]
            self.assertNotIn(-1, at, out)
            self.assertEqual(at, sorted(at), out)

        def test_apply_lists_its_steps_and_the_commands_that_settle_it(self):
            out = self.ok('--apply')
            self.assert_lines_in_order(out, [
                f'saved originals in {self.root}/previous: 1 copied, 1 new',
                f'armed {self.root.name}-rollback.timer: rollback at ',
                'boot hook installed: ',
                f'created {self.dropin.parent}',
                f'installed {self.live} (0644 {OWNER}:{GROUP})',
                f'installed {self.dropin} (0644 {OWNER}:{GROUP})',
                'ran ',
                'PASS staged files installed',
                f'Next, on {HOST}:'])
            self.assertEqual(self.next_block(out), [
                ('accept (keep the change)', self.command_for('--accept')),
                ('roll back now', self.command_for('--rollback')),
                ('extend (new 600s window)', self.command_for('--extend', '600')),
                ('status', self.command_for('--status'))])
            self.assertTrue(out.splitlines()[-1].startswith('Applied at '), out)
            self.assertFalse([line for line in self.syslog() if 'Next' in line or 'saved' in line])

        def test_rollback_lists_what_it_restored_and_how_to_prune(self):
            stage = self.with_stage_out()
            self.ok('--apply')
            out = '\n' + self.ok('--rollback')
            self.assertIn(f'\nrestored {self.live} (0640 {OWNER}:{GROUP})\n', out)
            self.assertIn(f'\nremoved {self.dropin} (new in this transaction)\n', out)
            self.assertIn(f'\nremoved {self.dropin.parent}\n', out)
            self.assertEqual(self.next_block(out), [
                ('unless retrying, remove the staging directory', f'rm -r {stage}')])
            self.assertEqual(self.next_block(self.ok('--rollback')), [
                ('unless retrying, remove the staging directory', f'rm -r {stage}')])

        def test_accept_gives_the_command_that_removes_the_staging_dir(self):
            stage = self.with_stage_out()
            self.ok('--apply')
            out = self.ok('--accept')
            self.assertIn(f'rollback copy kept: {self.root}\n', out)
            self.assertEqual(self.next_block(out),
                             [('remove the staging directory', f'rm -r {stage}')])
            shutil.rmtree(stage)
            out = self.ok('--status')
            self.assertNotIn('Next, on', out)  # nothing left to do

        def test_failed_and_unattended_modes_give_no_next_steps(self):
            self.with_stage_out()
            self.ok('--apply')
            self.assertNotIn('Next, on', self.ok('--expire'))
            self.root = self.backups / 'app-20261208T120000Z'
            self.live.write_bytes(b'old\n')
            self.cfg['target_fails'] = True
            self.assertNotIn('Next, on', self.fails('--apply', 'service answers 503'))

        def test_verify_and_status_describe_a_pending_change(self):
            out = self.ok('--status')
            self.assertIn('\nstate:       not applied\n', out)
            self.assertNotIn('Next, on', out)
            self.ok('--apply')
            self.assertEqual(len(self.next_block(self.ok('--verify'))), 4)
            out = self.ok('--status')
            self.assertTrue(out.startswith(f'transaction: {self.root}\n'), out)
            self.assertRegex(out, r'\nstate: {7}applied, waiting for accept or rollback; '
                                  r'last verified at \S+\n')
            self.assertRegex(out, rf'\nrollback: {{4}}at \S+ '
                                  rf'\({self.root.name}-rollback\.timer\)\n')
            self.assertIn('\nboot hook:   installed\n', out)
            self.assertEqual(len(self.next_block(out)), 4)
            (self.state / f'armed-{self.root.name}-rollback').unlink()  # the timer is gone
            out = self.ok('--status')
            self.assertIn('\nrollback:    no timer armed\n', out)
            self.assertEqual([label for label, _ in self.next_block(out)],
                             ['accept (keep the change)', 'roll back now', 'status'])
            self.ok('--accept')
            out = self.ok('--status')
            self.assertRegex(out, r'\nstate: {7}accepted at \S+ by user\n')
            self.assertIn('\nboot hook:   none\n', out)
            self.assertNotIn('Next, on', out)  # no STAGE_OUT: no staging directory known

        def test_check_and_diff_from_staging_dir_give_the_apply_command(self):
            staging = Path(self.tmp.name) / 'home' / 'app-stage'
            self.stage(staging)
            (staging / 'apply.sh').write_text('')
            apply = ('apply (rolls back after 600s unless accepted)', f'sudo sh {staging}/apply.sh')
            _, out, _ = self.run_mode('--check', where=staging)
            self.assertEqual(self.next_block(out), [
                ('show what the apply changes', self.command_for('--diff', where=staging, sudo='')),
                apply])
            _, out, _ = self.run_mode('--diff', where=staging)
            self.assertEqual(self.next_block(out), [apply])

        # --- expiry --------------------------------------------------------------

        def with_probe(self, value='10.0.0.1'):
            probe = Path(self.tmp.name) / 'answer'
            probe.write_text(value + '\n')
            self.cfg['probe_file'] = str(probe)
            return probe

        def test_expiry_rolls_back_by_default(self):
            self.ok('--apply')
            self.assertIn('PASS rolled back', self.ok('--expire'))
            self.assertEqual(self.live.read_bytes(), b'old\n')
            self.assertEqual(self.syslog()[-1],
                             f'staged-change user.notice {self.root.name} --expire: '
                             'PASS rolled back; original files restored, invariants match')

        def test_expiry_verify_accepts_a_healthy_change(self):
            self.with_probe()
            self.cfg['on_expiry'] = 'verify'
            self.ok('--apply')
            out = self.ok('--expire')
            self.assertTrue(out.endswith('PASS accepted; timed rollback cancelled\n'))
            self.assertEqual(self.marker('ACCEPTED.json')['by'], 'expiry')
            self.assertEqual(self.armed(), [])
            self.assertFalse(self.status()['boot_hook'])
            self.assertEqual(self.live.read_bytes(), b'new\n')

        def test_expiry_verify_rolls_back_an_unhealthy_change(self):
            probe = self.with_probe()
            self.cfg['on_expiry'] = 'verify'
            self.ok('--apply')
            probe.write_text('10.0.0.2\n')
            # The probe reads state outside the change, so it stays changed after
            # the rollback, and the rollback's own FAIL line says so.
            out = self.fails('--expire', 'files restored, but invariants differ from before: '
                                         'probes.answer')
            self.assertIn('FAIL expire: verify failed: invariants changed: probes.answer; '
                          'rolling back now', out)
            self.assertEqual(self.live.read_bytes(), b'old\n')
            self.assertFalse((self.root / 'ACCEPTED.json').exists())

        def test_expiry_verify_reports_a_failed_target_after_rolling_back(self):
            self.with_probe()
            self.cfg['on_expiry'] = 'verify'
            self.ok('--apply')
            self.cfg['target_fails'] = True
            self.stage()  # same transaction, now with a check_target that fails
            self.fails('--expire', 'verify failed at expiry, rolled back: service answers 503')
            self.assertEqual(self.live.read_bytes(), b'old\n')
            self.assertEqual(self.marker('ROLLED_BACK.json')['invariants_differ'], [])

        def test_expiry_verify_needs_probes(self):
            self.cfg['on_expiry'] = 'verify'
            self.fails('--check', 'ON_EXPIRY=verify needs probes()')

        def test_expiry_after_accept_does_nothing(self):
            self.ok('--apply')
            self.ok('--accept')
            self.assertIn('PASS expired: nothing to do, ACCEPTED.json exists', self.ok('--expire'))
            self.assertEqual(self.live.read_bytes(), b'new\n')

        def test_bad_policy_values(self):
            self.cfg['on_expiry'] = 'accept'
            self.fails('--status', 'ON_EXPIRY must be rollback or verify')
            self.stage()
            self.cfg.update(on_expiry='rollback', on_boot='later')
            self.stage()
            self.fails('--status', 'ON_BOOT must be rollback, rearm or off')

        # --- reboot --------------------------------------------------------------

        def boot_files(self):
            units = Path(self.cfg['boot_unit_dir'])
            name = self.root.name + '-boot.service'
            return units / name, units / 'multi-user.target.wants' / name

        def fake_reboot(self, n=1):
            """What a reboot changes: the boot id, and transient timers are gone."""
            earlier = f'earlier-boot-{n}'
            for name in ('before.json', 'boot.json'):
                path = self.root / name
                if path.exists():
                    path.write_text(json.dumps(dict(json.loads(path.read_text()), boot_id=earlier)))
            for name in ('boot_id', 'boot_id.rearmed'):
                if (self.root / name).exists():
                    (self.root / name).write_text(earlier + '\n')
            for armed in self.state.glob('armed-*'):
                armed.unlink()
            (self.state / 'start-ssh.service').write_text('99999\n')  # every unit restarted

        def test_apply_installs_boot_hook_and_accept_removes_it(self):
            self.ok('--apply')
            unit, link = self.boot_files()
            text = unit.read_text()
            self.assertIn(f'"{self.root / self.variant.TEMPLATE}" --boot', text)
            self.assertIn('After=multi-user.target', text)
            self.assertEqual(os.readlink(link), str(unit))
            self.ok('--accept')
            self.assertFalse(unit.exists() or link.is_symlink())

        def test_rollback_removes_boot_hook(self):
            self.ok('--apply')
            self.ok('--rollback')
            unit, link = self.boot_files()
            self.assertFalse(unit.exists() or link.is_symlink())

        def test_boot_off_installs_no_hook(self):
            self.cfg['on_boot'] = 'off'
            self.ok('--apply')
            self.assertFalse(Path(self.cfg['boot_unit_dir']).exists())
            self.assertFalse(self.status()['boot_hook'])
            self.fails('--boot', 'ON_BOOT is off')

        def test_boot_without_reboot_does_nothing(self):
            self.ok('--apply')
            self.assertIn('PASS boot: no reboot since the window was armed', self.ok('--boot'))
            self.assertEqual(self.live.read_bytes(), b'new\n')
            self.assertTrue(self.boot_files()[1].is_symlink())

        def test_boot_after_reboot_rolls_back(self):
            self.ok('--apply')
            self.fake_reboot()
            self.assertIn('PASS rolled back', self.ok('--boot'))
            self.assertEqual(self.live.read_bytes(), b'old\n')
            self.assertEqual(self.marker('ROLLED_BACK.json')['invariants_differ'], [])
            self.assertFalse(self.boot_files()[1].is_symlink())

        def test_rearm_once_then_roll_back_on_the_next_boot(self):
            self.cfg['on_boot'] = 'rearm'
            self.ok('--apply')
            self.fake_reboot(1)
            out = self.ok('--boot')
            self.assertIn('PASS boot: re-armed after reboot', out)
            self.assertEqual(self.armed(), [self.root.name + '-rollback-1'])
            self.assertIn('PASS staged files installed', self.ok('--verify'))  # starts ignored
            self.assertIn('no reboot since', self.ok('--boot'))
            self.fake_reboot(2)
            self.assertIn('PASS rolled back', self.ok('--boot'))
            self.assertEqual(self.live.read_bytes(), b'old\n')

        def test_boot_after_accept_removes_a_leftover_hook(self):
            self.ok('--apply')
            self.ok('--accept')
            unit, link = self.boot_files()
            unit.write_text('[Unit]\n')
            link.symlink_to(unit)
            self.assertIn('PASS boot: nothing pending, ACCEPTED.json exists', self.ok('--boot'))
            self.assertFalse(unit.exists() or link.is_symlink())

        def test_failed_boot_hook_aborts_apply_before_any_write(self):
            Path(self.cfg['boot_unit_dir']).write_text('not a directory\n')
            self.fails('--apply', self.cfg['boot_unit_dir'])
            self.assertEqual(self.armed(), [])
            self.assertEqual(self.live.read_bytes(), b'old\n')
            self.assertFalse((self.root / 'before.json').exists())
            Path(self.cfg['boot_unit_dir']).unlink()
            self.ok('--apply')

        # --- user scope ----------------------------------------------------------

        def test_user_scope_uses_the_user_manager(self):
            self.cfg.update(scope='user', require_root=True)  # ignored in user scope
            self.ok('--apply')
            self.ok('--extend', '900')
            self.ok('--accept')
            manager = [c for c in self.calls() if c.startswith(('systemctl', 'systemd-run'))
                       and not c.startswith(('systemctl daemon-reload', 'systemctl restart'))]
            self.assertTrue(manager)
            self.assertEqual([c for c in manager if ' --user ' not in c], [])
            self.assertIn(f'loginctl show-user {OWNER} -p Linger --value', self.calls())
            self.assertEqual(self.armed(), [])

        def test_user_scope_next_steps_run_without_sudo(self):
            self.cfg['scope'] = 'user'
            out = self.ok('--apply')
            self.assertEqual(self.next_block(out)[0],
                             ('accept (keep the change)', self.command_for('--accept', sudo='')))

        def test_user_scope_needs_lingering(self):
            self.cfg['scope'] = 'user'
            (self.state / 'no-linger').touch()
            self.fails('--apply', f'loginctl enable-linger {OWNER}')
            self.assertFalse(self.armed())
            self.assertEqual(self.live.read_bytes(), b'old\n')

        def test_user_scope_installs_only_own_files(self):
            if OWNER == 'root':
                self.skipTest('running as root')
            self.cfg.update(scope='user', owner='root')
            self.fails('--check', f'user scope installs files owned by {OWNER} only: {self.live}')

        def test_unknown_scope(self):
            self.cfg['scope'] = 'host'
            self.fails('--status', 'SCOPE must be system or user')

        # --- syslog --------------------------------------------------------------

        def syslog(self):
            path = self.state / 'syslog'
            return path.read_text().splitlines() if path.exists() else []

        def test_changing_modes_log_their_result_lines(self):
            self.ok('--check')
            self.ok('--diff')
            self.ok('--apply')
            self.ok('--status')
            self.ok('--accept')
            log = self.syslog()
            tx = self.root.name
            self.assertEqual([line.split(': ', 1)[0] for line in log],
                             [f'staged-change user.notice {tx} --apply'] * 2
                             + [f'staged-change user.notice {tx} --accept'] * 2)
            self.assertTrue(log[1].split(': ', 1)[1].startswith('Applied at '), log)
            self.assertEqual(log[3].split(': ', 1)[1], 'PASS accepted; timed rollback cancelled')

        def test_failures_log_as_errors(self):
            self.cfg['target_fails'] = True
            self.fails('--apply', 'service answers 503')
            tx = self.root.name
            log = self.syslog()
            self.assertEqual(log[0], f'staged-change user.err {tx} --apply: FAIL apply: '
                                     'service answers 503; rolling back now')
            self.assertIn(f'staged-change user.notice {tx} --apply: PASS rolled back', log[1])
            self.assertEqual(log[-1], f'staged-change user.err {tx} --apply: FAIL apply: '
                                      'service answers 503')

        def test_syslog_off(self):
            self.cfg['syslog'] = False
            self.ok('--apply')
            self.ok('--accept')
            self.assertEqual(self.syslog(), [])

        # --- enablement and sysctl ------------------------------------------------

        def enabled(self, unit):
            path = self.state / f'enabled-{unit}'
            return path.read_text().strip() if path.exists() else 'not-found'

        def kernel(self, key):
            return (self.state / f'sysctl-{key}').read_text().split()

        def with_steps(self):
            """A change that enables a new timer, disables a unit and sets two sysctls."""
            (self.state / 'enabled-old.service').write_text('enabled\n')
            (self.state / 'sysctl-vm.swappiness').write_text('60\n')
            (self.state / 'sysctl-net.ipv4.ip_local_port_range').write_text('32768\t60999\n')
            self.cfg.update(enable=['new.timer'], disable=['old.service'],
                            sysctl={'vm.swappiness': '10',
                                    'net.ipv4.ip_local_port_range': '1024 65000'})

        def test_steps_are_applied_verified_and_rolled_back(self):
            self.with_steps()
            out = self.ok('--diff')
            self.assertIn('new.timer: not-found -> enabled\n', out)
            self.assertIn('old.service: enabled -> disabled\n', out)
            self.assertIn('sysctl vm.swappiness: 60 -> 10\n', out)
            self.assertIn('sysctl net.ipv4.ip_local_port_range: 32768 60999 -> 1024 65000\n', out)
            self.ok('--apply')
            self.assertEqual((self.enabled('new.timer'), self.enabled('old.service')),
                             ('enabled', 'disabled'))
            self.assertEqual(self.kernel('vm.swappiness'), ['10'])
            self.assertEqual(self.kernel('net.ipv4.ip_local_port_range'), ['1024', '65000'])
            before = self.marker('before.json')
            self.assertEqual(before['enablement'], {'new.timer': 'not-found',
                                                    'old.service': 'enabled'})
            self.assertEqual(before['sysctl'], {'vm.swappiness': '60',
                                                'net.ipv4.ip_local_port_range': '32768 60999'})
            self.assertTrue(self.ok('--diff').endswith('PASS diff: 0 of 2 files differ\n'))
            calls = self.calls()
            self.assertLess(calls.index('systemctl enable new.timer'),
                            calls.index('systemctl restart app'))
            self.ok('--rollback')
            self.assertEqual((self.enabled('new.timer'), self.enabled('old.service')),
                             ('disabled', 'enabled'))
            self.assertEqual(self.kernel('vm.swappiness'), ['60'])
            self.assertEqual(self.kernel('net.ipv4.ip_local_port_range'), ['32768', '60999'])

        def test_changed_step_fails_verify(self):
            self.with_steps()
            self.ok('--apply')
            (self.state / 'sysctl-vm.swappiness').write_text('30\n')
            self.fails('--verify', 'sysctl vm.swappiness is 30, expected 10')
            (self.state / 'sysctl-vm.swappiness').write_text('10\n')
            (self.state / 'enabled-new.timer').write_text('disabled\n')
            self.fails('--verify', 'unit disabled, expected enabled: new.timer')

        def test_failed_step_rolls_back_everything(self):
            self.with_steps()
            self.cfg['enable'].append('late.timer')
            (self.state / 'fail-enable-late.timer').touch()
            out = self.fails('--apply', 'systemctl enable late.timer')
            self.assertIn('\ndisabled old.service\n', out)
            self.assertIn('PASS rolled back', out)
            self.assertEqual(self.live.read_bytes(), b'old\n')
            self.assertEqual(self.kernel('vm.swappiness'), ['60'])
            self.assertEqual(self.enabled('new.timer'), 'disabled')  # enabled, then undone
            self.assertEqual(self.enabled('old.service'), 'enabled')

        def test_steps_are_checked_before_arming(self):
            self.with_steps()
            (self.state / 'enabled-old.service').write_text('masked\n')
            self.cfg['sysctl']['vm.no_such_key'] = '1'
            out = self.fails('--apply', 'enablement masked, not enabled or disabled: old.service')
            self.assertIn('unknown sysctl key: vm.no_such_key', out)
            self.assertFalse(self.armed())

        def test_sysctl_needs_system_scope(self):
            self.with_steps()
            self.cfg['scope'] = 'user'
            self.fails('--check', 'SYSCTL needs system scope')

        # --- rollback notification -----------------------------------------------

        def alerts(self):
            path = self.state / 'alerts'
            return path.read_text().splitlines() if path.exists() else []

        def test_timer_rollback_is_notified(self):
            self.ok('--apply')
            self.ok('--expire')
            self.assertEqual(self.alerts(), [f'{self.root.name} --expire: PASS rolled back; '
                                             'original files restored, invariants match'])

        def test_boot_rollback_is_notified(self):
            self.ok('--apply')
            self.ok('--boot')  # no reboot: nothing to report
            self.assertEqual(self.alerts(), [])
            self.fake_reboot()
            self.ok('--boot')
            self.assertEqual(self.alerts(), [f'{self.root.name} --boot: PASS rolled back; '
                                             'original files restored, invariants match'])

        def test_failed_timer_rollback_is_notified(self):
            self.ok('--apply')
            self.live.write_bytes(b'manual fix\n')
            self.fails('--expire', 'changed outside this transaction')
            self.assertEqual(self.alerts(), [f'{self.root.name} --expire: FAIL expire: changed '
                                             f'outside this transaction, nothing restored: '
                                             f'{self.live}'])

        def test_attended_and_accepting_modes_are_not_notified(self):
            self.cfg['target_fails'] = True
            self.fails('--apply', 'service answers 503')  # its user reads the output
            self.cfg['target_fails'] = False
            self.root = self.backups / 'app-20261208T110000Z'
            self.ok('--apply')
            self.ok('--rollback')
            self.with_probe()
            self.cfg['on_expiry'] = 'verify'
            self.root = self.backups / 'app-20261208T120000Z'
            self.ok('--apply')
            self.ok('--expire')  # accepted at expiry
            self.ok('--expire')  # nothing to do
            self.assertEqual(self.alerts(), [])

        def test_failed_notification_changes_nothing_else(self):
            (self.state / 'alert-fails').touch()
            self.ok('--apply')
            code, out, err = self.run_mode('--expire')
            self.assertEqual(code, 0, out + err)
            self.assertTrue(out.endswith('PASS rolled back; original files restored, '
                                         'invariants match\n'), out)
            self.assertIn('on_rollback failed: ', err)
            self.assertEqual(len(self.alerts()), 1)

        # --- diff ----------------------------------------------------------------

        def needs_diff(self):
            if isinstance(self.variant, BusyBoxVariant) and not Path(self.variant.bbdir,
                                                                     'diff').exists():
                self.skipTest('this busybox has no diff (OpenWrt)')

        def test_diff_shows_what_apply_would_change(self):
            self.needs_diff()
            live, dropin = self.live, self.dropin
            self.assertEqual(self.ok('--diff'), '\n'.join([
                f'{live}: mode 0640 -> 0644',
                f'--- {live}', f'+++ {live} (staged)', '@@ -1 +1 @@', '-old', '+new',
                f'{dropin}: new file, mode 0644 {OWNER}:{GROUP}',
                '--- /dev/null', f'+++ {dropin} (staged)', '@@ -0,0 +1 @@', '+[Service]',
                'PASS diff: 2 of 2 files differ', '']))
            self.assertEqual(self.live.read_bytes(), b'old\n')
            self.assertEqual(self.calls(), [])
            self.ok('--apply')
            self.assertEqual(self.ok('--diff'), 'PASS diff: 0 of 2 files differ\n')

        def test_diff_names_binary_files(self):
            self.stage()
            (self.root / 'app.conf').write_bytes(b'new\0\n')
            out = self.ok('--diff')
            self.assertIn(f'{self.live}: mode 0640 -> 0644\n'
                          f'Binary files {self.live} and {self.live} (staged) differ\n', out)
            self.live.write_bytes(b'\0old\n')
            (self.root / 'app.conf').write_bytes(b'new\n')
            self.assertIn(f'Binary files {self.live} and {self.live} (staged) differ\n',
                          self.ok('--diff'))

        def test_numeric_owner_and_group_match_by_id(self):
            self.cfg.update(owner=str(os.getuid()), group=str(os.getgid()))
            self.assertNotIn(' owner ', self.ok('--diff'))
            self.ok('--apply')
            self.assertEqual(self.ok('--diff'), 'PASS diff: 0 of 2 files differ\n')
            self.ok('--accept')
            self.assertEqual(self.marker('verified.json')['files'][str(self.live)]['owner'], OWNER)

        def test_diff_reports_owner_and_group_changes(self):
            if os.getuid() == 0 or GROUP == 'root':
                self.skipTest('running as root')
            self.cfg.update(owner='0', group='root')
            out = self.ok('--diff')
            self.assertIn(f'{self.live}: owner {OWNER} -> 0\n', out)
            self.assertIn(f'{self.live}: group {GROUP} -> root\n', out)

        def test_diff_without_diff_command_names_the_file(self):
            if not isinstance(self.variant, BusyBoxVariant):
                self.skipTest('deploy.py diffs in Python')
            Path(self.variant.bbdir, 'diff').unlink(missing_ok=True)
            out = self.ok('--diff')
            self.assertIn(f'{self.live}: content differs (no diff command to show it)\n', out)
            self.assertTrue(out.endswith('PASS diff: 2 of 2 files differ\n'), out)

        def test_diff_withholds_secret_content(self):
            self.needs_diff()
            self.cfg['secret_files'] = [str(self.live)]
            out = self.ok('--diff')
            self.assertIn(f'{self.live}: content differs (secret: not shown)\n', out)
            self.assertNotIn('-old', out)
            self.assertNotIn('+new', out)
            self.assertIn('+[Service]', out)

        def test_diff_runs_from_staging_dir_without_root(self):
            self.cfg['require_root'] = True
            staging = Path(self.tmp.name) / 'home' / 'app-stage'
            self.stage(staging)
            code, out, _ = self.run_mode('--diff', where=staging)
            self.assertEqual(code, 0, out)
            self.assertTrue(out.endswith('PASS diff: 2 of 2 files differ\n'))

        def test_diff_reports_unreadable_files(self):
            if os.geteuid() == 0:
                self.skipTest('running as root')
            self.live.chmod(0)
            self.fails('--diff', 'unreadable without root: ' + str(self.live))

        # --- detached apply ------------------------------------------------------

        def test_detached_apply_runs_apply_in_its_own_unit(self):
            unit = self.root.name + '-apply'
            out = self.ok('--apply-detached')
            lines = out.splitlines()
            self.assertEqual(lines[0], f'Apply detached as {unit}.service; output in '
                                       f'{self.root}/apply.log')
            self.assertIn('PASS staged files installed', out)
            self.assertTrue(lines[-1].startswith('Applied at '), out)
            self.assertEqual(self.live.read_bytes(), b'new\n')
            self.assertEqual((self.root / 'apply.exit').read_text(), '0\n')
            start = next(c for c in self.calls() if c.startswith(f'systemd-run --unit={unit} '))
            self.assertIn(' --collect ', start)
            self.assertEqual(self.armed(), [self.root.name + '-rollback'])
            self.assertEqual([line.split(': ', 1)[0] for line in self.syslog()],
                             [f'staged-change user.notice {self.root.name} --apply'] * 2)
            self.fails('--apply-detached', 'transaction already used')
            self.assertEqual((self.status()['apply_running'], self.status()['apply_exit']),
                             (False, 0))
            self.ok('--accept')

        def test_detached_apply_ends_with_the_apply_result(self):
            self.cfg['target_fails'] = True
            code, out, _ = self.run_mode('--apply-detached')
            self.assertEqual(code, 1, out)
            self.assertIn('PASS rolled back', out)
            self.assertEqual(out.splitlines()[-1], 'FAIL apply: service answers 503')
            self.assertEqual(self.live.read_bytes(), b'old\n')

        def test_detached_apply_that_vanishes_is_reported(self):
            (self.state / 'lose-apply').touch()
            (self.state / f'down-{self.root.name}-apply.service').touch()
            self.fails('--apply-detached', 'apply ended without a result')
            self.assertEqual(self.live.read_bytes(), b'old\n')
            self.fails('--apply-detached', 'apply already started')
            self.assertEqual((self.status()['apply_running'], self.status()['apply_exit']),
                             (False, None))
            (self.state / f'down-{self.root.name}-apply.service').unlink()
            self.assertTrue(self.status()['apply_running'])  # the unit is back up

        def test_failed_detach_leaves_the_transaction_unused(self):
            (self.state / 'fail-run').touch()
            self.fails('--apply-detached', 'systemd-run')
            self.assertFalse((self.root / 'apply.log').exists())
            (self.state / 'fail-run').unlink()
            self.ok('--apply-detached')

        # --- timer without systemd (sh only) -------------------------------------

        def wait_for(self, predicate, timeout=20):
            deadline = time.monotonic() + timeout
            while time.monotonic() < deadline:
                if predicate():
                    return True
                time.sleep(0.2)
            return False

        def test_sleep_timer_rolls_back_unaccepted_change(self):
            if not self.variant.SUPPORTS_SLEEP_TIMER:
                self.skipTest('variant needs systemd')
            self.cfg.update(supervisor='none', rollback_after=2, units=[], protected_units=[],
                            on_boot='off')
            self.ok('--apply')
            self.assertEqual(self.live.read_bytes(), b'new\n')
            log = self.root / 'rollback.log'
            self.assertTrue(self.wait_for(lambda: 'PASS rolled back' in log.read_text()),
                            log.read_text())
            self.assertTrue((self.root / 'ROLLED_BACK.json').exists())
            self.assertEqual(self.live.read_bytes(), b'old\n')
            self.assertFalse(self.dropin.exists())

        def test_boot_hook_needs_an_init_system(self):
            if not self.variant.SUPPORTS_SLEEP_TIMER:
                self.skipTest('variant needs systemd')
            self.cfg.update(supervisor='none', units=[], protected_units=[])
            self.fails('--check', 'ON_BOOT needs a boot hook')

        def init_hook(self, kind):
            """A host without systemd whose init is OpenWrt's (rc.d) or OpenRC (local.d)."""
            init = Path(self.cfg['init_dir'])
            if kind == 'rc.d':
                init.mkdir()
                (init / 'rc.common').write_text('# OpenWrt\n')
            else:
                (init / 'local.d').mkdir(parents=True)
                (init / 'runlevels' / 'default').mkdir(parents=True)
                (init / 'init.d').mkdir()
                (init / 'init.d' / 'local').write_text('#!/sbin/openrc-run\n')
                (init / 'runlevels' / 'default' / 'local').symlink_to(init / 'init.d' / 'local')
            self.cfg.update(supervisor='none', units=[], protected_units=[])
            return init

        def run_boot_hook(self, kind, init, done):
            """What the init system runs at boot; --boot runs in the background."""
            name = 'staged-change-' + self.root.name
            if kind == 'rc.d':  # /etc/rc.common sources the script and calls boot()
                script = init / 'rc.d' / f'S99{name}'
                command = ['sh', '-c', '. "$1"; boot', 'rc.common', str(script)]
            else:
                command = [str(init / 'local.d' / f'{name}.start')]
            subprocess.run(command, env=self.env(), check=True, timeout=30)
            log = self.root / 'boot.log'

            def output():
                return log.read_text() if log.exists() else ''
            self.assertTrue(self.wait_for(lambda: done in output()), output())

        def test_init_boot_hooks_roll_back_after_reboot(self):
            if not self.variant.SUPPORTS_SLEEP_TIMER:
                self.skipTest('variant needs systemd')
            for kind in ('rc.d', 'local.d'):
                with self.subTest(kind):
                    self.setUp()
                    init = self.init_hook(kind)
                    self.ok('--apply')
                    name = 'staged-change-' + self.root.name
                    if kind == 'rc.d':
                        hook, link = init / 'init.d' / name, init / 'rc.d' / f'S99{name}'
                        self.assertEqual(os.readlink(link), str(hook))
                        self.assertIn('START=99', hook.read_text())
                    else:
                        hook = link = init / 'local.d' / f'{name}.start'
                    self.assertTrue(os.access(hook, os.X_OK))
                    self.assertTrue(self.status()['boot_hook'])
                    self.run_boot_hook(kind, init, 'PASS boot: no reboot since')
                    self.assertEqual(self.live.read_bytes(), b'new\n')
                    self.fake_reboot()
                    self.run_boot_hook(kind, init, 'PASS rolled back')
                    self.assertEqual(self.live.read_bytes(), b'old\n')
                    self.assertFalse(os.path.lexists(hook) or os.path.lexists(link))
                    self.tearDown()

        def test_init_boot_hook_is_removed_by_accept(self):
            if not self.variant.SUPPORTS_SLEEP_TIMER:
                self.skipTest('variant needs systemd')
            init = self.init_hook('rc.d')
            self.ok('--apply')
            self.ok('--accept')
            self.assertEqual([*(init / 'rc.d').iterdir(), *(init / 'init.d').iterdir()], [])
            self.assertFalse(self.status()['boot_hook'])

        def test_local_d_hook_needs_the_local_service(self):
            if not self.variant.SUPPORTS_SLEEP_TIMER:
                self.skipTest('variant needs systemd')
            init = self.init_hook('local.d')
            (init / 'runlevels' / 'default' / 'local').unlink()
            self.fails('--check', 'rc-update add local default')

        def test_init_boot_hook_is_system_scope_only(self):
            if not self.variant.SUPPORTS_SLEEP_TIMER:
                self.skipTest('variant needs systemd')
            self.init_hook('rc.d')
            self.cfg['scope'] = 'user'
            self.fails('--check', 'ON_BOOT in user scope needs systemd')

        def test_sleep_timer_survives_hangup(self):
            if not self.variant.SUPPORTS_SLEEP_TIMER:
                self.skipTest('variant needs systemd')
            self.cfg.update(supervisor='none', rollback_after=2, units=[], protected_units=[],
                            on_boot='off')
            self.ok('--apply')
            pid = int((self.root / 'timer.id').read_text().split()[0])
            os.kill(pid, signal.SIGHUP)  # what the session's end delivers
            self.assertTrue(self.wait_for((self.root / 'ROLLED_BACK.json').exists),
                            (self.root / 'rollback.log').read_text())
            self.assertEqual(self.live.read_bytes(), b'old\n')

        def test_sleep_timer_is_extended(self):
            if not self.variant.SUPPORTS_SLEEP_TIMER:
                self.skipTest('variant needs systemd')
            self.cfg.update(supervisor='none', rollback_after=2, units=[], protected_units=[],
                            on_boot='off')
            self.ok('--apply')
            self.ok('--extend', '5')
            time.sleep(3)
            self.assertEqual(self.live.read_bytes(), b'new\n')
            self.assertFalse((self.root / 'ROLLED_BACK.json').exists())
            self.assertTrue(self.wait_for((self.root / 'ROLLED_BACK.json').exists),
                            (self.root / 'rollback.log').read_text())
            self.assertEqual(self.live.read_bytes(), b'old\n')

        def test_detached_apply_outlives_the_session(self):
            if not self.variant.SUPPORTS_SLEEP_TIMER:
                self.skipTest('variant needs systemd')
            self.cfg.update(supervisor='none', units=[], protected_units=[], on_boot='off',
                            reload=[['sleep', '3']])
            script = self.stage()
            follower = subprocess.Popen(self.variant.command(script, '--apply-detached'),
                                        env=self.env(), stdout=subprocess.PIPE,
                                        stderr=subprocess.STDOUT, start_new_session=True)
            self.assertTrue(self.wait_for((self.root / 'before.json').exists))
            os.killpg(follower.pid, signal.SIGHUP)  # the session ends mid-apply
            self.assertEqual(follower.wait(timeout=10), -signal.SIGHUP, follower.stdout.read())
            self.assertTrue(self.status()['apply_running'])
            self.assertTrue(self.wait_for((self.root / 'apply.exit').exists),
                            (self.root / 'apply.log').read_text())
            self.assertEqual((self.root / 'apply.exit').read_text(), '0\n',
                             (self.root / 'apply.log').read_text())
            self.assertEqual(self.live.read_bytes(), b'new\n')
            self.assertEqual((self.status()['apply_running'], self.status()['apply_exit']),
                             (False, 0))
            self.ok('--accept')

        # --- chains: AFTER -------------------------------------------------------

        def stage_dependent(self):
            """A second transaction, AFTER this one, that installs etc/second.conf."""
            root2 = self.backups / 'app-20261208T110000Z'
            second = self.etc / 'second.conf'
            saved = self.cfg
            self.cfg = dict(saved, after=str(self.root),
                            files=[(str(second), 'app.conf', 0o644, '')])
            try:
                self.stage(root2)
            finally:
                self.cfg = saved
            return root2, second

        def ok_at(self, where, mode, *args):
            code, out, err = self.run_mode(mode, *args, where=where)
            self.assertEqual(code, 0, f'{mode}: {out}{err}')
            return out

        def test_chain_rollback_of_first_rolls_back_dependent_first(self):
            self.ok('--apply')
            root2, second = self.stage_dependent()
            self.ok_at(root2, '--apply')
            self.assertEqual(second.read_bytes(), b'new\n')
            self.assertEqual(self.status()['dependents'], [str(root2)])
            out = self.ok('--expire')
            first = out.index('PASS rolled back')
            self.assertLess(first, out.rindex('PASS rolled back'), out)
            self.assertTrue((root2 / 'ROLLED_BACK.json').exists())
            self.assertFalse(second.exists())
            self.assertEqual(self.live.read_bytes(), b'old\n')
            self.assertEqual(self.armed(), [])
            self.assertEqual(self.ok('--rollback').splitlines()[-1], 'PASS already rolled back')

        def test_chain_unclean_dependent_does_not_keep_the_first_live(self):
            self.ok('--apply')
            root2, second = self.stage_dependent()
            self.ok_at(root2, '--apply')
            # The dependent's files come back, but its invariants differ.
            (self.state / 'start-ssh.service').write_text('99999\n')
            out = self.fails('--expire', f'dependent rolled back with errors: {root2}')
            self.assertIn('FAIL rollback: files restored, but invariants differ', out)
            self.assertFalse(second.exists())
            self.assertEqual(self.live.read_bytes(), b'old\n')
            self.assertTrue((self.root / 'ROLLED_BACK.json').exists())
            self.assertEqual(self.armed(), [])

        def test_chain_accept_of_dependent_accepts_first(self):
            self.ok('--apply')
            root2, _ = self.stage_dependent()
            self.ok_at(root2, '--apply')
            self.assertEqual(self.ok_at(root2, '--status').count(f'"after": "{self.root}"'), 1)
            out = self.ok_at(root2, '--accept')
            self.assertEqual(out.count('PASS accepted'), 2, out)
            self.assertTrue((self.root / 'ACCEPTED.json').exists())
            self.assertEqual(self.armed(), [])
            # Undoing the first while the dependent stays accepted is refused.
            (self.root / 'ACCEPTED.json').unlink()
            self.fails('--rollback', 'dependent not rolled back, nothing restored here: '
                       + str(root2))
            self.assertEqual(self.live.read_bytes(), b'new\n')

        def test_chain_dependent_accept_refused_while_first_cannot_accept(self):
            self.ok('--apply')
            root2, second = self.stage_dependent()
            self.ok_at(root2, '--apply')
            self.live.write_bytes(b'edited by hand\n')  # the first no longer verifies
            code, out, _ = self.run_mode('--accept', where=root2)
            self.assertEqual(code, 1, out)
            self.assertIn('FAIL accept: AFTER not accepted: ' + str(self.root), out)
            self.assertFalse((root2 / 'ACCEPTED.json').exists())
            self.assertEqual(second.read_bytes(), b'new\n')

        def test_chain_extend_of_dependent_extends_first(self):
            self.ok('--apply')
            root2, _ = self.stage_dependent()
            self.ok_at(root2, '--apply')
            out = self.ok_at(root2, '--extend', '900')
            self.assertEqual(self.armed(), [f'{self.root.name}-rollback-1',
                                            f'{root2.name}-rollback-1'])
            # Only the last transaction, the chain's handle, gives the next steps.
            self.assertEqual(out.count(f'Next, on {HOST}:'), 1, out)
            self.assertEqual(self.next_block(out)[0][1],
                             self.command_for('--accept', where=root2))

        def test_chain_unattended_rollback_gives_no_next_steps(self):
            self.with_stage_out()
            self.ok('--apply')
            root2, second = self.stage_dependent()
            self.ok_at(root2, '--apply')
            # The dependent's --rollback runs inside the timer's --expire (or
            # the boot hook's --boot): nobody reads its next steps either.
            out = self.ok('--expire')
            self.assertNotIn('Next, on', out)
            self.assertTrue((root2 / 'ROLLED_BACK.json').exists())
            self.assertFalse(second.exists())

        def test_chain_manual_rollback_gives_each_prune_step(self):
            stage = self.with_stage_out()
            self.ok('--apply')
            root2, _ = self.stage_dependent()
            self.ok_at(root2, '--apply')
            out = self.ok('--rollback')
            self.assertEqual(out.count(f'Next, on {HOST}:'), 2, out)
            self.assertEqual(self.next_block(out), [
                ('unless retrying, remove the staging directory', f'rm -r {stage}')])

        def test_chain_apply_needs_first_applied_and_pending(self):
            root2, second = self.stage_dependent()
            code, out, _ = self.run_mode('--apply', where=root2)
            self.assertIn('FAIL apply: AFTER not applied', out)
            self.ok('--apply')
            self.ok('--rollback')
            code, out, _ = self.run_mode('--apply', where=root2)
            self.assertEqual(code, 1, out)
            self.assertIn('FAIL apply: AFTER rolled back: ' + str(self.root), out)
            self.assertFalse(second.exists())
            self.assertFalse((root2 / 'before.json').exists())
            self.assertEqual(self.armed(), [])

        def test_chain_after_must_be_another_transaction(self):
            self.cfg['after'] = str(self.root)
            self.fails('--status', 'AFTER must be another transaction directory under')

        # --- overlapping transactions --------------------------------------------

        def stage_other(self, hour, files=(), variant=None, **cfg):
            """Another transaction, stamped `hour`, that installs `files`
            ((live, base) pairs) and shares nothing else with this one."""
            root = self.backups / f'other-20261208T{hour}0000Z'
            saved = self.cfg, self.variant
            self.cfg = dict(self.cfg, **{
                'files': [(str(live), 'app.conf', 0o644, base) for live, base in files],
                'protected_paths': [], **cfg})
            self.variant = variant or self.variant
            try:
                self.stage(root)
            finally:
                self.cfg, self.variant = saved
            (root / 'app.conf').write_bytes(f'other {hour}\n'.encode())
            return root

        def refused_at(self, where, mode, *texts):
            code, out, err = self.run_mode(mode, where=where)
            self.assertEqual(code, 1, f'{mode}: {out}{err}')
            for text in texts:
                self.assertIn(text, out.splitlines()[-1])
            self.assertFalse((where / 'before.json').exists())
            return out

        def test_overlap_with_a_pending_transaction_is_refused(self):
            self.ok('--apply')
            other = self.stage_other(11, [(self.live, self.sha(self.live))])
            for mode in ('--check', '--apply'):
                self.refused_at(other, mode, f'pending transaction {self.root} '
                                             f'already changed {self.live}: ')
            self.assertEqual(self.live.read_bytes(), b'new\n')
            self.assertEqual(self.armed(), [self.root.name + '-rollback'])
            self.ok('--expire')
            self.assertEqual(self.live.read_bytes(), b'old\n')

        def test_settled_transactions_do_not_overlap(self):
            self.ok('--apply')
            self.ok('--accept')
            other = self.stage_other(11, [(self.live, self.sha(self.live))])
            self.ok_at(other, '--apply')
            self.ok_at(other, '--rollback')
            third = self.stage_other(12, [(self.live, self.sha(self.live))])
            self.ok_at(third, '--apply')
            self.assertEqual(self.live.read_bytes(), b'other 12\n')

        def test_pending_transaction_on_other_files_does_not_overlap(self):
            self.ok('--apply')
            other = self.stage_other(11, [(self.etc / 'second.conf', '')])
            self.ok_at(other, '--apply')
            self.ok('--expire')
            self.assertEqual((self.etc / 'second.conf').read_bytes(), b'other 11\n')

        def test_overlap_through_a_linked_directory_is_refused(self):
            self.ok('--apply')
            alias = Path(self.tmp.name) / 'alias'  # as /lib is /usr/lib
            alias.symlink_to(self.etc)
            live = alias / 'app.conf'
            other = self.stage_other(11, [(live, self.sha(live))])
            self.refused_at(other, '--apply', f'{self.root} already changed {live}: ')

        def test_overlap_of_units_and_sysctls_is_refused(self):
            self.with_steps()
            self.ok('--apply')
            other = self.stage_other(11, enable=['old.service'], disable=[],
                                     sysctl={'vm.swappiness': '20'})
            self.refused_at(other, '--apply',
                            f'{self.root} already changed old.service, vm.swappiness: ')
            self.assertEqual(self.kernel('vm.swappiness'), ['10'])

        def test_chain_on_the_same_file_expires_in_either_order(self):
            for first_expires in (True, False):
                with self.subTest(first_expires=first_expires):
                    if self.root.exists():
                        shutil.rmtree(self.backups)
                    self.ok('--apply')
                    chained = self.stage_other(11, [(self.live, self.sha(self.live))],
                                               after=str(self.root))
                    self.ok_at(chained, '--apply')
                    if not first_expires:
                        self.ok_at(chained, '--expire')
                        self.assertEqual(self.live.read_bytes(), b'new\n')
                    self.ok('--expire')
                    self.assertEqual(self.live.read_bytes(), b'old\n')
                    self.assertEqual(self.armed(), [])

        def test_chain_may_share_a_file_with_its_whole_ancestry(self):
            self.ok('--apply')
            middle = self.stage_other(11, [(self.etc / 'second.conf', '')], after=str(self.root))
            self.ok_at(middle, '--apply')
            # A sibling of `middle`, not above it in the chain, is still refused.
            sibling = self.stage_other(12, [(self.etc / 'second.conf',
                                             self.sha(self.etc / 'second.conf'))],
                                       after=str(self.root))
            self.refused_at(sibling, '--apply', f'pending transaction {middle} already changed')
            last = self.stage_other(13, [(self.live, self.sha(self.live))], after=str(middle))
            self.ok_at(last, '--apply')
            self.assertEqual(self.live.read_bytes(), b'other 13\n')
            self.ok('--expire')
            self.assertEqual(self.live.read_bytes(), b'old\n')
            self.assertFalse((self.etc / 'second.conf').exists())

        def test_overlap_is_seen_across_variants(self):
            peer = ShVariant() if self.variant.TEMPLATE == 'deploy.py' else PythonVariant()
            if peer.TEMPLATE == 'deploy.sh' and not shutil.which('dash'):
                self.skipTest('dash not installed')
            self.with_steps()
            first = self.stage_other(11, [(self.live, self.sha(self.live))], variant=peer,
                                     protected_paths=[str(self.protected)])
            own, self.variant = self.variant, peer
            try:
                self.ok_at(first, '--apply')
            finally:
                self.variant = own
            other = self.stage_other(12, [(self.live, self.sha(self.live))])
            self.refused_at(other, '--apply', f'{first} already changed {self.live}, '
                                              'new.timer, old.service, vm.swappiness, '
                                              'net.ipv4.ip_local_port_range: ')
            # A path the first only protects is not one it changed.
            free = self.stage_other(13, [(self.protected, self.sha(self.protected))],
                                    enable=[], disable=[], sysctl={})
            self.ok_at(free, '--apply')

        def test_unreadable_record_of_another_transaction_refuses(self):
            other = self.backups / 'broken-20261208T090000Z'
            other.mkdir(parents=True, mode=0o700)
            (other / 'before.json').write_text('')
            self.fails('--apply', f'damaged before.json in pending transaction {other}')
            (other / 'ROLLED_BACK.json').write_text('{}')
            self.ok('--apply')

        def test_check_without_root_says_what_it_could_not_read(self):
            if os.geteuid() == 0:
                self.skipTest('running as root')
            staging = Path(self.tmp.name) / 'home' / 'app-stage'
            self.stage(staging)
            closed = Path(self.tmp.name) / 'closed'
            for base in (closed, closed / 'transactions'):  # /root itself, or the base in it
                self.cfg['backup_base'] = str(base)
                self.stage(staging)
                closed.mkdir(exist_ok=True)
                closed.chmod(0)
                try:
                    code, out, _ = self.run_mode('--check', where=staging)
                finally:
                    closed.chmod(0o700)
                self.assertEqual(code, 0, out)
                self.assertTrue(out.startswith('not checked without root: pending transactions '
                                               f'under {base}\n'), out)

        def test_sleep_timer_is_cancelled_by_accept(self):
            if not self.variant.SUPPORTS_SLEEP_TIMER:
                self.skipTest('variant needs systemd')
            self.cfg.update(supervisor='none', rollback_after=3, units=[], protected_units=[],
                            on_boot='off')
            self.ok('--apply')
            self.assertIn('"timer_active": true', self.ok('--status'))
            self.ok('--accept')
            self.assertIn('"timer_active": false', self.ok('--status'))
            time.sleep(4)
            self.assertEqual(self.live.read_bytes(), b'new\n')
            self.assertFalse((self.root / 'ROLLED_BACK.json').exists())

        @staticmethod
        def proc_stat(pid):
            """(state, ppid) of a live process, None once it is gone or a zombie."""
            try:
                fields = Path(f'/proc/{pid}/stat').read_text().rpartition(')')[2].split()
            except OSError:
                return None
            return None if fields[0] in 'ZX' else (fields[0], int(fields[1]))

        def timer_processes(self):
            """The sleep timer's shell and its children (the sleep) as PIDs."""
            pid = int((self.root / 'timer.id').read_text().split()[0])
            deadline = time.monotonic() + 5
            while True:
                kids = [int(p.name) for p in Path('/proc').iterdir()
                        if p.name.isdigit() and (self.proc_stat(p.name) or ('', 0))[1] == pid]
                if kids or time.monotonic() > deadline:
                    break
                time.sleep(0.1)
            self.assertTrue(kids, f'timer {pid} has no sleep child')
            return [pid, *kids]

        def test_sleep_timer_disarm_leaves_no_process(self):
            # A killed timer shell once left its sleep running to rollback_at, and
            # the wait for it printed "can't open /proc/<pid>/cmdline" on stderr.
            if not self.variant.SUPPORTS_SLEEP_TIMER:
                self.skipTest('variant needs systemd')
            self.cfg.update(supervisor='none', rollback_after=60, units=[], protected_units=[],
                            on_boot='off')
            self.ok('--apply')
            for mode, args in (('--extend', ('60',)), ('--accept', ())):
                old = self.timer_processes()
                code, out, err = self.run_mode(mode, *args)
                self.assertEqual((code, err), (0, ''), f'{mode}: {out}{err}')
                self.assertTrue(self.wait_for(lambda old=old: not any(map(self.proc_stat, old)), 5),
                                f'{mode}: still running: {[p for p in old if self.proc_stat(p)]}')
            self.assertFalse((self.root / 'ROLLED_BACK.json').exists())


class PythonTest(Shared.Contract):
    variant = PythonVariant()


class DashTest(Shared.Contract):
    variant = ShVariant()


@unittest.skipUnless(BUSYBOX, 'busybox not installed')
class BusyBoxTest(Shared.Contract):
    variant = BusyBoxVariant()


if __name__ == '__main__':
    unittest.main()
