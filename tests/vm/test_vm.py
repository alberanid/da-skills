"""Reboot, timer and boot-hook behaviour of staged transactions on real guests.

Skipped unless STAGED_CHANGE_VM is '1' (every environment) or a
comma-separated list of names from envs.ENVS; needs QEMU/KVM. Run from the
repository root:

    STAGED_CHANGE_VM=debian13-system,openwrt-25.12 \
        python3 -m unittest discover -s tests -p test_vm.py -v

One guest per environment, every scenario on it at once: the transactions
are applied, two reboots and one 60 s timer later each one's state is
checked against what its ON_BOOT, AFTER and window imply. Last, two more are
applied and the guest is reset right after each, without a sync.
"""
import json
import os
import re
import tempfile
import time
import unittest
from datetime import datetime, timezone

from . import envs, fixtures, runner
from .fixtures import Tx

SELECTED = os.environ.get('STAGED_CHANGE_VM', '')
LABEL = 'httpd_config_t'  # an SELinux type that /etc/app does not have by default
TIMER_WINDOW = 60  # seconds: the transactions left to expire on their own


def selected(name):
    return SELECTED == '1' or name in SELECTED.split(',')


def transactions(env):
    """Every scenario's transactions, in apply order (a base before its
    dependents). The variants alternate where the environment has both."""
    a, b = env.variants[0], env.variants[-1]
    timer = env.init == 'systemd'  # a timer unit change where there are units
    return [
        # rolled back by the boot hook, with the on_rollback() alert
        Tx('rb1', a, timer=timer), Tx('rb2', b, timer=timer),
        # a removed file, back after the boot hook's rollback
        Tx('rm1', a, timer=timer, remove=True), Tx('rm2', b, timer=timer, remove=True),
        # re-armed on the first boot, rolled back on the second
        Tx('rearm1', a, on_boot='rearm'), Tx('rearm2', b, on_boot='rearm'),
        # re-armed on the first boot, then accepted: the second boot changes nothing
        Tx('keep1', a, on_boot='rearm'), Tx('keep2', b, on_boot='rearm'),
        # a chain, rolled back at boot dependents first
        Tx('chain1', a), Tx('chain2', b, after='chain1'), Tx('chain3', a, after='chain2'),
        # --extend and --accept on the dependent act on its base too
        Tx('ext1', b), Tx('ext2', a, after='ext1'),
        # the timer fires with nobody logged in
        Tx('timer1', a, window=TIMER_WINDOW), Tx('timer2', b, window=TIMER_WINDOW),
        # applied after the reboots, the guest reset right after: see crashes()
        Tx('crash1', a), Tx('crash2', b),
    ]


class Shared:
    """Holder that keeps the abstract guest out of test discovery."""

    class Guest(unittest.TestCase):
        """The scenarios on one environment; subclasses set ENV."""

        ENV: envs.Env

        @classmethod
        def setUpClass(cls):
            missing = runner.missing_tools(cls.ENV)
            if missing:
                raise unittest.SkipTest('missing: ' + ', '.join(missing))
            stamp = datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')
            cls.layout = fixtures.Layout(cls.ENV, stamp)
            cls.txs = {tx.name: tx for tx in transactions(cls.ENV)}
            cls.machine = runner.Machine(cls.ENV, stamp)
            cls.passed = False
            try:
                cls.machine.start()
            except BaseException:
                cls.machine.stop()
                raise

        @classmethod
        def tearDownClass(cls):
            try:
                if not cls.passed:
                    layout = cls.layout
                    if layout.procd:  # logd keeps the log in memory only
                        cls.machine.root('logread >/tmp/logread.txt', check=False)
                    cls.machine.collect([layout.base, layout.stage, layout.alerts,
                                         layout.unit_dir, '/etc/rc.d', '/var/log/journal',
                                         '/tmp/logread.txt', '/var/log/messages'])
                    print(f'\n{cls.ENV.name}: kept {cls.machine.run_dir}')
            finally:
                cls.machine.stop()
                cls.machine.cleanup(cls.passed)

        # helpers

        def sh(self, command, **kw):
            return self.machine.ssh(command, **kw)

        def status(self, name):
            result = self.sh(self.layout.command(self.txs[name], '--status'), check=False)
            line = [x for x in result.stdout.splitlines() if x.startswith('PASS status: ')]
            self.assertTrue(line, f'{name} --status: {result.stdout}{result.stderr}')
            return json.loads(line[-1][len('PASS status: '):])

        def live(self, name):
            live = self.layout.live(self.txs[name])
            return self.machine.root(f'if [ -e {live} ]; then cat {live}; else echo absent; fi'
                                     ).stdout

        def assert_enabled(self, name, want):
            """The unit of a transaction that removes it."""
            tx = self.txs[name]
            if tx.timer and tx.remove:
                state = self.sh(f'{self.layout.systemctl} is-enabled {tx.src}', check=False)
                self.assertEqual(state.stdout.strip() == 'enabled', want, state.stdout)

        def calendar(self, name):
            """The loaded OnCalendar of a timer transaction's unit."""
            unit = self.txs[name].src
            return self.sh(f'{self.layout.systemctl} show {unit} -p TimersCalendar --value').stdout

        def alerts(self):
            return self.machine.root(f'cat {self.layout.alerts}', check=False).stdout

        def mode(self, name, mode, *args):
            result = self.sh(self.layout.command(self.txs[name], mode, *args), check=False)
            self.assertEqual(result.returncode, 0, f'{name} {mode}: {result.stdout}{result.stderr}')
            return result.stdout

        def syslog(self, this_boot=False):
            """The staged-change syslog lines (OpenWrt's logd: this boot only)."""
            if self.layout.procd:
                return self.machine.root('logread -e staged-change').stdout
            if not self.layout.systemd:  # BusyBox syslogd: /var/log/messages, every boot
                # [s]: doas logs this command too, which must not match
                start = "/syslogd [s]tarted: BusyBox/ { n = NR } " if this_boot else ''
                return self.machine.root(
                    f"awk '{start}{{ l[NR] = $0 }} END {{ for (i = n + 0; i <= NR; i++) "
                    "print l[i] }' /var/log/messages | grep 'staged-change: '", check=False).stdout
            return self.machine.root('journalctl --no-pager -o cat -t staged-change'
                                     + (' -b' if this_boot else '')).stdout

        def assert_rolled_back(self, name):
            with self.subTest(rolled_back=name):
                state = self.status(name)
                self.assertIn('ROLLED_BACK.json', state['markers'])
                self.assertFalse(state['timer_active'])
                self.assertFalse(state['boot_hook'])
                self.assertEqual(self.live(name), self.txs[name].old)
                if self.txs[name].timer:
                    self.assertNotIn('00/15', self.calendar(name))
                self.assert_enabled(name, True)

        def assert_pending(self, name, armed=True):
            with self.subTest(pending=name):
                state = self.status(name)
                self.assertEqual([m for m in state['markers'] if m != 'verified.json'],
                                 ['before.json'])
                self.assertEqual(state['timer_active'], armed)
                self.assertTrue(state['boot_hook'])
                self.assertEqual(self.live(name), self.txs[name].new)
                if self.txs[name].timer and not self.txs[name].remove:
                    self.assertIn('00/15', self.calendar(name))
                self.assert_enabled(name, False)

        def assert_accepted(self, name):
            with self.subTest(accepted=name):
                state = self.status(name)
                self.assertIn('ACCEPTED.json', state['markers'])
                self.assertNotIn('ROLLED_BACK.json', state['markers'])
                self.assertFalse(state['timer_active'])
                self.assertFalse(state['boot_hook'])
                self.assertEqual(self.live(name), self.txs[name].new)

        def assert_unattended_quiet(self, kind, names):
            """No next-step block in the output of the timer ('rollback') or
            the boot hook ('boot'): their units' journal, or the log files
            the sleep timer and the rc.d or local.d hook write."""
            if not self.layout.systemd:
                logs = ' '.join(f'{self.layout.tx_dir(self.txs[n])}/{kind}.log' for n in names)
                out = self.machine.root(f'cat {logs} 2>/dev/null', check=False).stdout
            else:
                units = [f'{n}-{self.layout.stamp}-{kind}.service' for n in names]
                out = self.machine.root('journalctl --no-pager -o cat '
                                        + ' '.join(self.layout.journal_units(units))).stdout
            self.assertNotIn('Next, on', out)

        def set_labels(self):
            """Give the rearm files a label that is not the policy's."""
            if self.ENV.selinux:
                self.assertEqual(self.sh('getenforce').stdout.strip(), 'Enforcing')
                for name in self.names('rearm'):
                    self.machine.root(f'chcon -t {LABEL} {self.layout.live(self.txs[name])}')

        def assert_labels(self):
            """deploy.py keeps that label, applied and rolled back; deploy.sh
            leaves the policy's, and says so when it applies."""
            if not self.ENV.selinux:
                return
            for name in self.names('rearm'):
                tx = self.txs[name]
                with self.subTest(label=name):
                    label = self.machine.root(f'stat -c %C {self.layout.live(tx)}').stdout
                    self.assertEqual(label.split(':')[2], LABEL if tx.variant == 'py' else 'etc_t')
                    log = self.machine.root(f'cat {self.layout.tx_dir(tx)}/apply.log').stdout
                    self.assertEqual('non-default SELinux label' in log, tx.variant == 'sh', log)

        def names(self, prefix):
            return [n for n in self.txs if n.startswith(prefix)]

        def apply(self, name):
            result = self.sh(self.layout.apply_command(self.txs[name]), check=False, timeout=180)
            self.assertEqual(result.returncode, 0,
                             f'{name} apply.sh: {result.stdout}{result.stderr}')
            self.assertIn('Applied at', result.stdout)
            self.assertIn('detached', result.stdout)

        # the run

        def test_scenarios(self):
            if self.ENV.python:
                version = self.sh('python3 --version').stdout
                self.assertTrue(version.startswith(self.ENV.python), version)
            with tempfile.TemporaryDirectory() as out:
                fixtures.build(self.layout, self.txs.values(), out)
                self.machine.put(out, self.layout.stage)
            self.sh(f'{self.layout.sudo}sh {self.layout.stage}/setup.sh')
            self.set_labels()

            applied = {}
            first = [n for n in self.txs if n not in self.names('crash')]
            for name in first:
                self.apply(name)
                applied[name] = time.monotonic()
            for name in first:
                self.assert_pending(name)
            self.assert_labels()
            syslog = self.syslog()
            for name in first:
                with self.subTest(syslog=name):
                    self.assertIn(f'{name}-{self.layout.stamp} --apply: Applied at', syslog)

            self.extend_and_accept_dependent()
            self.timer_expires(applied)

            self.machine.reboot()
            self.first_boot()

            self.machine.reboot()
            self.second_boot()

            self.crashes()
            type(self).passed = True

        def extend_and_accept_dependent(self):
            before = self.status('ext1')['rollback_at']
            self.mode('ext2', '--extend', '600')
            self.assertNotEqual(self.status('ext1')['rollback_at'], before)
            self.assert_pending('ext1')
            self.mode('ext2', '--accept')
            self.assert_accepted('ext1')
            self.assert_accepted('ext2')

        def timer_expires(self, applied):
            timers = self.names('timer')
            # No SSH session while the timers are due: in user scope only the
            # lingering user manager is left to run them.
            due = max(applied[n] for n in timers) + TIMER_WINDOW + 10
            time.sleep(max(0, due - time.monotonic()))
            deadline = due + 80
            while time.monotonic() < deadline:
                if all('ROLLED_BACK.json' in self.status(n)['markers'] for n in timers):
                    break
                time.sleep(5)
            alerts = self.alerts()
            for name in timers:
                self.assert_rolled_back(name)
                with self.subTest(alert=name):
                    self.assertIn(f'{name}-{self.layout.stamp} --expire: PASS rolled back', alerts)
            self.assert_unattended_quiet('rollback', timers)

        def first_boot(self):
            rolled_back = self.names('rb') + self.names('rm') + self.names('chain')
            for name in rolled_back:
                self.assert_rolled_back(name)
            alerts = self.alerts()
            for name in self.names('rb') + ['chain1']:
                with self.subTest(alert=name):
                    self.assertIn(f'{name}-{self.layout.stamp} --boot: PASS rolled back', alerts)
            order = [m.group(1) for m in re.finditer(
                rf'(chain\d)-{self.layout.stamp} --\w+: PASS rolled back',
                self.syslog(this_boot=True))]
            self.assertEqual(order, ['chain3', 'chain2', 'chain1'])
            for name in self.names('rearm') + self.names('keep'):
                self.assert_pending(name)
            for name in self.names('ext'):
                self.assert_accepted(name)
            self.assert_unattended_quiet('boot', self.txs)
            for name in self.names('keep'):
                self.mode(name, '--accept')
                self.assert_accepted(name)

        def second_boot(self):
            for name in self.names('rearm'):
                self.assert_rolled_back(name)
            self.assert_labels()
            for name in self.names('keep') + self.names('ext'):
                self.assert_accepted(name)
            journal = self.syslog(this_boot=True)
            for name in self.names('keep') + self.names('ext'):
                with self.subTest(no_boot_hook_ran=name):
                    self.assertNotIn(f'{name}-{self.layout.stamp} --boot', journal)
            self.assert_unattended_quiet('boot', self.names('rearm'))

        def crashes(self):
            """The host dies within a second or two of the apply, before the
            kernel writes anything back by itself: the boot hook, the script
            and the originals must be on disk all the same."""
            for name in self.names('crash'):
                self.apply(name)
                self.machine.crash()
                self.assert_rolled_back(name)
                with self.subTest(alert=name):
                    self.assertIn(f'{name}-{self.layout.stamp} --boot: PASS rolled back',
                                  self.alerts())
            for name in self.names('keep') + self.names('ext'):
                self.assert_accepted(name)


class ChecksumFiles(unittest.TestCase):
    """The checksum-file formats of the upstream images; runs without a VM."""

    def test_formats(self):
        digest = runner.listed_digest
        self.assertEqual(digest('abc  a.qcow2\ndef  b.qcow2\n', 'b.qcow2'), 'def')
        self.assertEqual(digest('abc *a.img.gz\n', 'a.img.gz'), 'abc')  # OpenWrt
        self.assertEqual(digest('# a.qcow2: 1 bytes\nSHA256 (a.qcow2) = abc\n', 'a.qcow2'),
                         'abc')  # Rocky
        self.assertEqual(digest('abc\n', 'a.qcow2'), 'abc')  # Alpine: one file per image
        self.assertIsNone(digest('abc  b.qcow2\ndef  c.qcow2\n', 'a.qcow2'))
        self.assertIsNone(digest('SHA256 (b.qcow2) = abc\n', 'a.qcow2'))


@unittest.skipUnless(selected('debian13-system'), 'STAGED_CHANGE_VM does not select it')
class Debian13System(Shared.Guest):
    ENV = envs.ENVS['debian13-system']


@unittest.skipUnless(selected('debian13-user'), 'STAGED_CHANGE_VM does not select it')
class Debian13User(Shared.Guest):
    ENV = envs.ENVS['debian13-user']


@unittest.skipUnless(selected('openwrt-24.10'), 'STAGED_CHANGE_VM does not select it')
class OpenWrt2410(Shared.Guest):
    ENV = envs.ENVS['openwrt-24.10']


@unittest.skipUnless(selected('openwrt-25.12'), 'STAGED_CHANGE_VM does not select it')
class OpenWrt2512(Shared.Guest):
    ENV = envs.ENVS['openwrt-25.12']


@unittest.skipUnless(selected('alpine-3.25'), 'STAGED_CHANGE_VM does not select it')
class Alpine325(Shared.Guest):
    ENV = envs.ENVS['alpine-3.25']


@unittest.skipUnless(selected('rocky9'), 'STAGED_CHANGE_VM does not select it')
class Rocky9(Shared.Guest):
    ENV = envs.ENVS['rocky9']


if __name__ == '__main__':
    unittest.main()
