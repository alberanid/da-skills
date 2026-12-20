"""Reboot, timer and boot-hook behaviour of staged transactions on real guests.

Skipped unless STAGED_CHANGE_VM is '1' (every environment) or a
comma-separated list of names from envs.ENVS; needs QEMU/KVM. Run from the
repository root:

    STAGED_CHANGE_VM=debian13-system python3 -m unittest discover -s tests -p test_vm.py -v

One guest per environment, every scenario on it at once: the transactions
are applied, two reboots and one 60 s timer later each one's state is
checked against what its ON_BOOT, AFTER and window imply.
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
TIMER_WINDOW = 60  # seconds: the transactions left to expire on their own


def selected(name):
    return SELECTED == '1' or name in SELECTED.split(',')


def transactions():
    """Every scenario's transactions, in apply order (a base before its dependents)."""
    return [
        # a timer unit change, rolled back and reloaded by the boot hook, with
        # the on_rollback() alert
        Tx('rb-py', 'py', timer=True), Tx('rb-sh', 'sh', timer=True),
        # re-armed on the first boot, rolled back on the second
        Tx('rearm-py', 'py', on_boot='rearm'), Tx('rearm-sh', 'sh', on_boot='rearm'),
        # re-armed on the first boot, then accepted: the second boot changes nothing
        Tx('keep-py', 'py', on_boot='rearm'), Tx('keep-sh', 'sh', on_boot='rearm'),
        # a chain of mixed variants, rolled back at boot dependents first
        Tx('chain1-py', 'py'), Tx('chain2-sh', 'sh', after='chain1-py'),
        Tx('chain3-py', 'py', after='chain2-sh'),
        # --extend and --accept on the dependent act on its base too
        Tx('ext1-sh', 'sh'), Tx('ext2-py', 'py', after='ext1-sh'),
        # the timer fires with nobody logged in
        Tx('timer-py', 'py', window=TIMER_WINDOW), Tx('timer-sh', 'sh', window=TIMER_WINDOW),
    ]


class Shared:
    """Holder that keeps the abstract guest out of test discovery."""

    class Guest(unittest.TestCase):
        """The scenarios on one environment; subclasses set ENV."""

        ENV: envs.Env

        @classmethod
        def setUpClass(cls):
            missing = runner.missing_tools()
            if missing:
                raise unittest.SkipTest('missing: ' + ', '.join(missing))
            stamp = datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')
            cls.layout = fixtures.Layout(cls.ENV, stamp)
            cls.txs = {tx.name: tx for tx in transactions() if tx.variant in cls.ENV.variants}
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
                    cls.machine.collect([layout.base, layout.stage, layout.alerts,
                                         layout.unit_dir, '/var/log/journal'])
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
            return self.sh(f'sudo cat {self.layout.live(self.txs[name])}', admin=True).stdout

        def calendar(self, name):
            """The loaded OnCalendar of a timer transaction's unit."""
            unit = self.txs[name].src
            return self.sh(f'{self.layout.systemctl} show {unit} -p TimersCalendar --value').stdout

        def alerts(self):
            return self.sh(f'sudo cat {self.layout.alerts}', check=False, admin=True).stdout

        def mode(self, name, mode, *args):
            result = self.sh(self.layout.command(self.txs[name], mode, *args), check=False)
            self.assertEqual(result.returncode, 0, f'{name} {mode}: {result.stdout}{result.stderr}')
            return result.stdout

        def journal(self, *args):
            return self.sh('sudo journalctl --no-pager -o cat ' + ' '.join(args),
                           admin=True).stdout

        def assert_rolled_back(self, name):
            with self.subTest(rolled_back=name):
                state = self.status(name)
                self.assertIn('ROLLED_BACK.json', state['markers'])
                self.assertFalse(state['timer_active'])
                self.assertFalse(state['boot_hook'])
                self.assertEqual(self.live(name), self.txs[name].old)
                if self.txs[name].timer:
                    self.assertNotIn('00/15', self.calendar(name))

        def assert_pending(self, name, armed=True):
            with self.subTest(pending=name):
                state = self.status(name)
                self.assertEqual([m for m in state['markers'] if m != 'verified.json'],
                                 ['before.json'])
                self.assertEqual(state['timer_active'], armed)
                self.assertTrue(state['boot_hook'])
                self.assertEqual(self.live(name), self.txs[name].new)
                if self.txs[name].timer:
                    self.assertIn('00/15', self.calendar(name))

        def assert_accepted(self, name):
            with self.subTest(accepted=name):
                state = self.status(name)
                self.assertIn('ACCEPTED.json', state['markers'])
                self.assertNotIn('ROLLED_BACK.json', state['markers'])
                self.assertFalse(state['timer_active'])
                self.assertFalse(state['boot_hook'])
                self.assertEqual(self.live(name), self.txs[name].new)

        def assert_unattended_quiet(self, units):
            """No next-step block in the output of the timer and boot units."""
            out = self.journal(*self.layout.journal_units(units))
            self.assertNotIn('Next, on', out)

        def tx_units(self, suffix, names):
            return [f'{name}-{self.layout.stamp}-{suffix}' for name in names]

        def names(self, prefix):
            return [n for n in self.txs if n.startswith(prefix)]

        # the run

        def test_scenarios(self):
            with tempfile.TemporaryDirectory() as out:
                fixtures.build(self.layout, self.txs.values(), out)
                self.machine.put(out, self.layout.stage)
            self.sh(f'{self.layout.sudo}sh {self.layout.stage}/setup.sh')

            applied = {}
            for name, tx in self.txs.items():
                result = self.sh(self.layout.apply_command(tx), check=False, timeout=180)
                self.assertEqual(result.returncode, 0,
                                 f'{name} apply.sh: {result.stdout}{result.stderr}')
                self.assertIn('Applied at', result.stdout)
                self.assertIn('detached', result.stdout)
                applied[name] = time.monotonic()
            for name in self.txs:
                self.assert_pending(name)
            syslog = self.journal('-t staged-change')
            for name in self.txs:
                with self.subTest(syslog=name):
                    self.assertIn(f'{name}-{self.layout.stamp} --apply: Applied at', syslog)

            self.extend_and_accept_dependent()
            self.timer_expires(applied)

            self.machine.reboot()
            self.first_boot()

            self.machine.reboot()
            self.second_boot()
            type(self).passed = True

        def extend_and_accept_dependent(self):
            before = self.status('ext1-sh')['rollback_at']
            self.mode('ext2-py', '--extend', '600')
            self.assertNotEqual(self.status('ext1-sh')['rollback_at'], before)
            self.assert_pending('ext1-sh')
            self.mode('ext2-py', '--accept')
            self.assert_accepted('ext1-sh')
            self.assert_accepted('ext2-py')

        def timer_expires(self, applied):
            timers = self.names('timer-')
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
            self.assert_unattended_quiet(self.tx_units('rollback.service', timers))

        def first_boot(self):
            rolled_back = self.names('rb-') + self.names('chain')
            for name in rolled_back:
                self.assert_rolled_back(name)
            alerts = self.alerts()
            for name in self.names('rb-') + ['chain1-py']:
                with self.subTest(alert=name):
                    self.assertIn(f'{name}-{self.layout.stamp} --boot: PASS rolled back', alerts)
            order = [m.group(1) for m in re.finditer(
                rf'^(chain\d)-\S+-{self.layout.stamp} --\w+: PASS rolled back',
                self.journal('-b', '-t staged-change'), re.M)]
            self.assertEqual(order, ['chain3', 'chain2', 'chain1'])
            for name in self.names('rearm-') + self.names('keep-'):
                self.assert_pending(name)
            for name in self.names('ext'):
                self.assert_accepted(name)
            self.assert_unattended_quiet(self.tx_units('boot.service', self.txs))
            for name in self.names('keep-'):
                self.mode(name, '--accept')
                self.assert_accepted(name)

        def second_boot(self):
            for name in self.names('rearm-'):
                self.assert_rolled_back(name)
            for name in self.names('keep-') + self.names('ext'):
                self.assert_accepted(name)
            journal = self.journal('-b', '-t staged-change')
            for name in self.names('keep-') + self.names('ext'):
                with self.subTest(no_boot_hook_ran=name):
                    self.assertNotIn(f'{name}-{self.layout.stamp} --boot', journal)
            self.assert_unattended_quiet(self.tx_units('boot.service', self.names('rearm-')))


@unittest.skipUnless(selected('debian13-system'), 'STAGED_CHANGE_VM does not select it')
class Debian13System(Shared.Guest):
    ENV = envs.ENVS['debian13-system']


@unittest.skipUnless(selected('debian13-user'), 'STAGED_CHANGE_VM does not select it')
class Debian13User(Shared.Guest):
    ENV = envs.ENVS['debian13-user']


if __name__ == '__main__':
    unittest.main()
