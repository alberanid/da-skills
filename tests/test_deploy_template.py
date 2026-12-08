"""Tests for skills/staged-change/templates/deploy.py on temporary fixtures.

systemctl and systemd-run are replaced by a fake that keeps the rollback
timer's state; files are owned by the current user, so no root is needed.
"""
import grp
import importlib.util
import io
import json
import os
import pwd
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from typing import Any
from unittest import mock

TEMPLATE = Path(__file__).resolve().parents[1] / 'skills/staged-change/templates/deploy.py'
OWNER = pwd.getpwuid(os.getuid()).pw_name
GROUP = grp.getgrgid(os.getgid()).gr_name


def load_template() -> Any:  # a module whose config tests overwrite
    spec = importlib.util.spec_from_file_location('deploy_template', TEMPLATE)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class FakeSystemd:
    """Records commands; tracks the transient rollback timer."""

    def __init__(self, live, fail):
        self.live = live
        self.fail = fail
        self.calls = []
        self.armed = False
        self.live_at_arming = None
        self.fail_on = None

    def __call__(self, *args, check=True, timeout=60):
        self.calls.append(args)
        if self.fail_on and args[:len(self.fail_on)] == self.fail_on:
            raise self.fail('command failed (1): ' + ' '.join(args))
        if args[0] == 'systemd-run':
            self.armed = True
            self.live_at_arming = self.live.read_bytes() if self.live.exists() else None
            return ''
        if args[:2] == ('systemctl', 'stop') and args[2].endswith('-rollback.timer'):
            self.armed = False
            return ''
        if args[:2] == ('systemctl', 'is-active'):
            if args[2].endswith('-rollback.timer'):
                return 'active' if self.armed else 'inactive'
            return 'active'
        if args[:2] == ('systemctl', 'show'):
            return '12345'
        return ''


class TemplateTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        base = Path(self.tmp.name)
        self.etc = base / 'etc'
        self.etc.mkdir()
        self.live = self.etc / 'app.conf'
        self.live.write_bytes(b'old\n')
        self.live.chmod(0o640)
        self.root = base / 'backups' / 'app-20261208T100000Z'
        self.root.mkdir(parents=True, mode=0o700)
        (self.root / 'app.conf').write_bytes(b'new\n')
        (self.root / 'unit.conf').write_bytes(b'[Service]\n')
        self.dropin = self.etc / 'app.service.d' / 'override.conf'

        self.m = load_template()
        self.fake = FakeSystemd(self.live, self.m.Fail)
        self.m.run = self.fake
        self.m.ROOT = self.root
        self.m.TIMER = self.root.name + '-rollback'
        self.m.BACKUP_BASE = base / 'backups'
        self.m.FILES = {
            str(self.live): {'src': 'app.conf', 'mode': 0o644, 'owner': OWNER, 'group': GROUP,
                             'base': self.m.sha(self.live)[:16]},
            str(self.dropin): {'src': 'unit.conf', 'mode': 0o644, 'owner': OWNER,
                               'group': GROUP, 'base': ''},
        }
        self.m.RELOAD = [['systemctl', 'daemon-reload'], ['systemctl', 'restart', 'app']]
        self.m.UNITS = ['app.service']
        self.protected = self.etc / 'other.conf'
        self.protected.write_bytes(b'keep\n')
        self.m.PROTECTED_PATHS = [str(self.protected)]
        self.m.PROTECTED_UNITS = ['ssh.service']

    def tearDown(self):
        self.tmp.cleanup()

    def call(self, mode):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = self.m.main(['deploy.py', mode])
        return code, out.getvalue(), err.getvalue()

    def apply(self):
        with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
            self.m.apply()

    def test_apply_arms_timer_before_first_write(self):
        self.apply()
        self.assertEqual(self.fake.live_at_arming, b'old\n')
        self.assertTrue(self.fake.armed)
        self.assertEqual(self.live.read_bytes(), b'new\n')
        self.assertEqual(self.live.stat().st_mode & 0o7777, 0o644)
        self.assertEqual(self.dropin.read_bytes(), b'[Service]\n')
        self.assertEqual(self.dropin.parent.stat().st_mode & 0o7777, 0o755)
        before = json.loads((self.root / 'before.json').read_text())
        self.assertEqual(before['previous'][str(self.live)]['mode'], '0640')
        self.assertIsNone(before['previous'][str(self.dropin)])
        self.assertEqual(before['created_dirs'], [str(self.dropin.parent)])
        self.assertTrue((self.root / 'verified.json').exists())
        arm = next(c for c in self.fake.calls if c[0] == 'systemd-run')
        self.assertIn('--rollback', arm)

    def test_drift_refuses_before_any_change(self):
        self.live.write_bytes(b'edited by hand\n')
        with self.assertRaisesRegex(self.m.Fail, 'differs from reviewed base'):
            self.apply()
        self.assertFalse(self.fake.armed)
        self.assertFalse((self.root / 'before.json').exists())
        self.assertFalse(self.dropin.exists())

    def test_short_base_is_rejected(self):
        self.m.FILES[str(self.live)]['base'] = 'abc'
        self.assertIn('base must be >= 12', '; '.join(self.m.preflight()))

    def test_failed_target_check_rolls_back_at_once(self):
        def broken():
            raise self.m.Fail('service answers 503')
        self.m.check_target = broken
        with self.assertRaisesRegex(self.m.Fail, '503'):
            self.apply()
        self.assertEqual(self.live.read_bytes(), b'old\n')
        self.assertEqual(self.live.stat().st_mode & 0o7777, 0o640)
        self.assertFalse(self.dropin.exists())
        self.assertFalse(self.dropin.parent.exists())
        self.assertFalse(self.fake.armed)
        self.assertTrue((self.root / 'ROLLED_BACK.json').exists())

    def test_failed_arming_changes_nothing_and_frees_the_transaction(self):
        self.fake.fail_on = ('systemd-run',)
        with self.assertRaisesRegex(self.m.Fail, 'systemd-run'):
            self.apply()
        self.assertEqual(self.live.read_bytes(), b'old\n')
        self.assertFalse((self.root / 'before.json').exists())
        self.assertFalse((self.root / 'previous').exists())

    def test_invariant_change_fails_verify(self):
        self.apply()
        self.protected.write_bytes(b'changed\n')
        with self.assertRaisesRegex(self.m.Fail, 'paths.' + str(self.protected)):
            self.m.verify()

    def test_accept_cancels_timer_and_blocks_rollback(self):
        self.apply()
        with redirect_stdout(io.StringIO()):
            self.m.accept()
        self.assertFalse(self.fake.armed)
        self.assertTrue((self.root / 'ACCEPTED.json').exists())
        with self.assertRaisesRegex(self.m.Fail, 'accepted transaction'):
            self.m.rollback()
        self.assertEqual(self.live.read_bytes(), b'new\n')

    def test_rollback_restores_content_mode_and_removes_new_files(self):
        self.apply()
        with redirect_stdout(io.StringIO()):
            self.m.rollback()
        self.assertEqual(self.live.read_bytes(), b'old\n')
        self.assertEqual(self.live.stat().st_mode & 0o7777, 0o640)
        self.assertFalse(self.dropin.exists())
        self.assertFalse(self.fake.armed)
        restarts = [c for c in self.fake.calls if c == ('systemctl', 'restart', 'app')]
        self.assertEqual(len(restarts), 2)
        with redirect_stdout(io.StringIO()) as out:
            self.m.rollback()
        self.assertIn('already rolled back', out.getvalue())

    def test_rollback_leaves_third_party_edits_alone(self):
        self.apply()
        self.live.write_bytes(b'manual fix\n')
        with self.assertRaisesRegex(self.m.Fail, 'changed outside this transaction'):
            self.m.rollback()
        self.assertEqual(self.live.read_bytes(), b'manual fix\n')
        self.assertTrue(self.dropin.exists())

    def test_transaction_is_single_use(self):
        self.apply()
        with self.assertRaisesRegex(self.m.Fail, 'already used'):
            self.m.apply()

    def test_evidence_copies_go_to_stage_out(self):
        stage = Path(self.tmp.name) / 'stage'
        stage.mkdir()
        self.m.STAGE_OUT = stage / 'out'
        self.apply()
        copy = stage / 'out' / 'verified.json'
        self.assertEqual(copy.read_bytes(), (self.root / 'verified.json').read_bytes())
        self.assertEqual(copy.stat().st_mode & 0o7777, 0o600)

    def test_main_prints_one_fail_line_and_exits_1(self):
        self.m.HOST = 'elsewhere'
        code, out, _ = self.call('--status')
        self.assertEqual(code, 1)
        self.assertRegex(out, r'^FAIL status: wrong host: .*, expected elsewhere\n$')

    def test_main_requires_private_transaction_dir(self):
        self.m.HOST = self.m.socket.gethostname()
        self.root.chmod(0o755)
        with mock.patch.object(self.m.os, 'geteuid', return_value=0):
            code, out, _ = self.call('--status')
        self.assertEqual(code, 1)
        self.assertIn('mode-0700 transaction directory', out)

    def test_check_runs_without_root_and_changes_nothing(self):
        self.m.HOST = self.m.socket.gethostname()
        with mock.patch.object(self.m.os, 'geteuid', return_value=1000):
            code, out, _ = self.call('--check')
        self.assertEqual((code, out), (0, 'PASS preflight: 2 files match their reviewed base, '
                                           '1 units active\n'))
        self.assertEqual(self.live.read_bytes(), b'old\n')
        self.assertFalse(any(c[0] == 'systemd-run' for c in self.fake.calls))

    def test_main_usage(self):
        code, _, err = self.call('--bogus')
        self.assertEqual(code, 2)
        self.assertIn('--apply', err)


if __name__ == '__main__':
    unittest.main()
