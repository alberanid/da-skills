#!/usr/bin/env python3
"""Transaction script for one staged change: <describe the change>.

Runs from its transaction directory BACKUP_BASE/<name>-<stamp>/, next to the
staged files it installs: as root in system scope, as the files' owner with
the user's systemd manager in user scope. Single use: stage a new transaction
to retry. Requires Python >= 3.9 and systemd on the host; deploy.sh is the
POSIX sh variant with the same modes, files and output lines.

  --check     read-only preflight (drift, validators, health); runs from the staging
              directory too, without root where the files are readable
  --apply     save originals, arm the timed rollback, install, reload, verify;
              a failure rolls back at once
  --verify    re-run the checks and rewrite verified.json
  --extend [SECONDS]
              re-arm the timed rollback SECONDS (default ROLLBACK_AFTER) from
              now: the new timer is armed before the old one is cancelled
  --accept    verify, mark accepted, cancel the timed rollback
  --rollback  restore the originals; refused once accepted
  --status    read-only: markers, timer state and rollback time
  --expire    run by the timer: ON_EXPIRY decides between rollback and accept
  --boot      run at boot while the change is pending: ON_BOOT decides

Every mode ends on one PASS or FAIL line; FAIL exits 1.
"""
import datetime
import fcntl
import grp
import hashlib
import json
import os
import pwd
import shutil
import subprocess
import sys
import tempfile
import time
import traceback
from pathlib import Path

# >>> change config: fill in for this change
HOST = 'example'           # must equal `uname -n` on the target
# 'system': root, the system manager. 'user': files the user owns and their
# `systemctl --user` units, run as that user; needs lingering.
SCOPE = 'system'
# A literal path, not $HOME or $XDG_*: the timer's environment differs. User
# scope: Path('/home/<user>/.local/state/staged-change').
BACKUP_BASE = Path('/root/.backups')
REQUIRE_ROOT = True        # system scope; user scope refuses root
ROLLBACK_AFTER = 600       # seconds until the automatic rollback
# When the timer fires unaccepted: 'rollback', or 'verify' (accept if --verify
# passes, roll back if not). 'verify' needs probes(); it cannot see a change
# that cuts remote access while the host still looks healthy to itself, so it
# is only for changes that cannot cut that access.
ON_EXPIRY = 'rollback'
# A reboot ends the timer. While the change is pending, a boot hook then
# rolls it back ('rollback'), or re-arms a full window once and rolls back on
# any later boot ('rearm': for a change read back after an intended reboot).
# 'off' installs no hook.
ON_BOOT = 'rollback'
BOOT_UNIT_DIR = None       # None: /etc/systemd/system, or ~/.config/systemd/user
# Evidence copies (before/verified/ACCEPTED/ROLLED_BACK.json) for read-back
# without root, owned by the staging directory's owner. None disables them.
STAGE_OUT = None           # e.g. Path('/home/<user>/<name>-stage/out')
# Live path -> staged file next to this script, its mode/owner/group, and
# 'base': a sha256 prefix (>= 12 hex) of the live file the change was reviewed
# against, or '' when the file must not exist yet. A mismatch is drift: the
# apply is refused before anything changes. Optional 'validate': a syntax
# check run on the staged copy by --check and by --apply before arming; '%s'
# in an argument becomes the staged file's path. Non-zero refuses the apply.
FILES = {
    # '/etc/ssh/sshd_config': {'src': 'sshd_config', 'mode': 0o644,
    #                          'owner': 'root', 'group': 'root', 'base': '0123456789ab',
    #                          'validate': ['sshd', '-t', '-f', '%s']},
}
# Commands run after installing, and again after restoring. Validators that
# need the installed file (a config with includes: nft -c -f, nginx -t) go
# before the restarts. User scope: ['systemctl', '--user', ...].
RELOAD = [
    # ['systemctl', 'daemon-reload'],
    # ['systemctl', 'restart', 'example.service'],
]
ROLLBACK_RELOAD = None     # a different list when RELOAD does not fit the restore
UNITS = []                 # must be active before and after (waited for)
PROTECTED_PATHS = []       # other files that must keep content, mode, owner
PROTECTED_UNITS = []       # units that must not restart (start timestamp kept)


def probes():
    """Observable behaviour the change must leave unchanged (JSON values),
    e.g. DNS answers, routes, listening sockets. Compared before and after."""
    return {}


def check_target():
    """Assert that the change does what it is for; return the PASS text.
    Raise Fail with the reason otherwise. Use wait_for() for readiness."""
    return 'staged files installed'
# <<< change config


ROOT = Path(__file__).resolve().parent
SCRIPT = Path(__file__).resolve().name
TIMER = ROOT.name + '-rollback'
MANAGER = ['--user'] if SCOPE == 'user' else []  # for systemctl and systemd-run
BOOT_UNIT = ROOT.name + '-boot.service'
BOOT_TARGET = 'default.target' if SCOPE == 'user' else 'multi-user.target'


class Fail(Exception):
    """A refused or failed step; main() prints it as the FAIL line."""


def run(*args, check=True, timeout=60):
    result = subprocess.run(args, check=False, capture_output=True, text=True, timeout=timeout)
    if check and result.returncode:
        raise Fail(f"command failed ({result.returncode}): {' '.join(args)}: "
                   f'{result.stderr.strip()[:500]}')
    return result.stdout.strip()


def systemctl(*args, check=False):
    return run('systemctl', *MANAGER, *args, check=check)


def now(after=0):
    moment = datetime.datetime.now(datetime.timezone.utc) + datetime.timedelta(seconds=after)
    return moment.isoformat(timespec='seconds')


def sha(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def norm(value):
    return json.loads(json.dumps(value, sort_keys=True))


def _name(table, key):
    try:
        return table(key)[0]
    except KeyError:
        return str(key)


def _uid(name):
    return int(name) if name.isdigit() else pwd.getpwnam(name).pw_uid


def _gid(name):
    return int(name) if name.isdigit() else grp.getgrnam(name).gr_gid


def stat_of(path):
    st = Path(path).stat()
    return {'sha256': sha(path), 'mode': f'{st.st_mode & 0o7777:04o}',
            'owner': _name(pwd.getpwuid, st.st_uid), 'group': _name(grp.getgrgid, st.st_gid)}


def wait_for(probe, what, timeout=30, interval=0.5):
    """Poll probe() until it returns true; Fail naming `what` on timeout."""
    deadline = time.monotonic() + timeout
    while True:
        try:
            if probe():
                return
        except Exception:  # noqa: BLE001, S110 - not ready yet; the timeout reports it
            pass
        if time.monotonic() >= deadline:
            raise Fail(f'not ready after {timeout}s: {what}')
        time.sleep(interval)


def wait_active(units, timeout=30):
    for unit in units:
        wait_for(lambda u=unit: systemctl('is-active', u) == 'active',
                 'unit active: ' + unit, timeout)


def _write_atomic(path, raw, mode, owner=None):
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix='.' + path.name + '.')
    try:
        with os.fdopen(fd, 'wb') as fh:
            fh.write(raw)
        if owner is not None:
            os.chown(tmp, *owner)
        os.chmod(tmp, mode)  # after chown, which may clear set-id bits
        os.replace(tmp, path)
    except BaseException:
        if os.path.lexists(tmp):
            os.unlink(tmp)
        raise


def load(name):
    path = ROOT / name
    if not path.exists():
        raise Fail(f'{name} missing: this transaction was never applied')
    return json.loads(path.read_text())


def save(name, data):
    raw = (json.dumps(data, indent=2, sort_keys=True) + '\n').encode()
    _write_atomic(ROOT / name, raw, 0o600)
    if STAGE_OUT:
        out = Path(STAGE_OUT)
        if out.is_symlink() or out.parent.is_symlink():
            raise Fail('evidence directory is a symlink: ' + str(out))
        owner = out.parent.stat()
        out.mkdir(mode=0o700, exist_ok=True)
        os.chown(out, owner.st_uid, owner.st_gid)
        _write_atomic(out / name, raw, 0o600, (owner.st_uid, owner.st_gid))


def invariants():
    return norm({
        'paths': {p: stat_of(p) if Path(p).exists() else None for p in PROTECTED_PATHS},
        'unit_starts': {u: systemctl('show', u, '-p', 'ActiveEnterTimestampMonotonic', '--value',
                                     check=True) for u in PROTECTED_UNITS},
        'probes': probes(),
    })


def boot_id():
    try:
        return Path('/proc/sys/kernel/random/boot_id').read_text().strip()
    except OSError:
        return ''


def invariant_changes(before):
    """Changed invariant keys. Unit start times only compare within one boot."""
    old, new = before['invariants'], invariants()
    if before.get('boot_id') != boot_id():
        old, new = dict(old, unit_starts={}), dict(new, unit_starts={})
    return changed(old, new)


def changed(before, after):
    """Second-level keys whose values differ, e.g. 'probes.dns'."""
    keys = []
    for group in sorted(set(before) | set(after)):
        old, new = before.get(group), after.get(group)
        if isinstance(old, dict) and isinstance(new, dict):
            keys += [f'{group}.{k}' for k in sorted(set(old) | set(new))
                     if old.get(k) != new.get(k)]
        elif old != new:
            keys.append(group)
    return keys


def missing_parents(path):
    missing = []
    parent = path.parent
    while not parent.exists():
        missing.append(parent)
        parent = parent.parent
    return missing


def timer_state():
    """timer.json: the armed timer's unit, generation and rollback time."""
    path = ROOT / 'timer.json'
    return json.loads(path.read_text()) if path.exists() else {'timer': TIMER, 'generation': 0}


def timer_active(unit=None):
    unit = unit or timer_state()['timer']
    return systemctl('is-active', unit + '.timer') == 'active'


def arm(seconds, generation):
    """Arm a timer that runs --rollback after `seconds`; record it in timer.json."""
    unit = TIMER if generation == 0 else f'{TIMER}-{generation}'
    # AccuracySec: systemd may otherwise fire up to a minute after rollback_at.
    run('systemd-run', *MANAGER, '--unit=' + unit, f'--on-active={seconds}s',
        '--timer-property=AccuracySec=1s', sys.executable, str(ROOT / SCRIPT), '--expire')
    state = {'timer': unit, 'generation': generation, 'seconds': seconds,
             'armed_at': now(), 'rollback_at': now(seconds)}
    save('timer.json', state)
    return state


def boot_paths():
    units = Path(BOOT_UNIT_DIR) if BOOT_UNIT_DIR else (
        Path.home() / '.config/systemd/user' if SCOPE == 'user' else Path('/etc/systemd/system'))
    return units / BOOT_UNIT, units / (BOOT_TARGET + '.wants') / BOOT_UNIT


def boot_install():
    """Enable a oneshot unit that runs --boot at the next boot. Written as
    files only: the running manager need not load it, so no daemon-reload."""
    unit, link = boot_paths()
    script = str(ROOT / SCRIPT).replace('%', '%%')
    unit.parent.mkdir(parents=True, exist_ok=True)
    _write_atomic(unit, (
        '[Unit]\n'
        f'Description=staged-change boot check for {ROOT.name}\n'
        f'ConditionPathExists={script}\n'
        f'After={BOOT_TARGET}\n\n'
        '[Service]\n'
        'Type=oneshot\n'
        f'ExecStart="{sys.executable}" "{script}" --boot\n').encode(), 0o644)
    link.parent.mkdir(exist_ok=True)
    if not link.is_symlink():
        link.symlink_to(unit)


def boot_remove():
    for path in reversed(boot_paths()):
        if os.path.lexists(path):
            os.unlink(path)


def disarm(unit=None):
    unit = unit or timer_state()['timer']
    systemctl('stop', unit + '.timer')
    if timer_active(unit):
        raise Fail('rollback timer still active: ' + unit + '.timer')


def validate(live, spec):
    """Run the file's validator on its staged copy; the problem text, or None."""
    command = spec.get('validate')
    if not command:
        return None
    if not isinstance(command, list):
        return 'validate must be a list of arguments: ' + live
    if not any('%s' in arg for arg in command):
        return 'validate needs a %s argument: ' + live
    staged = str(ROOT / spec['src'])
    try:
        result = subprocess.run([arg.replace('%s', staged) for arg in command], check=False,
                                capture_output=True, text=True, timeout=60)
    except (OSError, subprocess.TimeoutExpired) as exc:
        return f'validate failed: {live}: {exc}'
    if result.returncode:
        lines = (result.stderr.strip() or result.stdout.strip()).splitlines()
        reason = lines[0][:200] if lines else f'exit {result.returncode}'
        return f'validate failed: {live}: {reason}'
    return None


def user_scope_problems():
    me = pwd.getpwuid(os.geteuid()).pw_name
    problems = [f'user scope installs files owned by {me} only: {live}'
                for live, spec in FILES.items() if spec['owner'] not in (me, str(os.geteuid()))]
    try:
        linger = run('loginctl', 'show-user', me, '-p', 'Linger', '--value', check=False)
    except OSError:
        linger = 'unknown'
    if linger != 'yes':
        problems.append(f'user scope needs lingering (loginctl enable-linger {me}): without it '
                        'the rollback timer stops with the last session')
    return problems


def preflight():
    problems = []
    for live, spec in FILES.items():
        path = Path(live)
        base = spec['base']
        if not (ROOT / spec['src']).is_file():
            problems.append('staged file missing: ' + spec['src'])
        elif problem := validate(live, spec):
            problems.append(problem)
        if base and (len(base) < 12 or set(base) - set('0123456789abcdef')):
            problems.append('base must be >= 12 lowercase hex: ' + live)
        if path.is_symlink():
            problems.append('live path is a symlink: ' + live)
        elif base:
            try:
                if not path.is_file():
                    problems.append('live file missing: ' + live)
                elif not sha(path).startswith(base):
                    problems.append('live file differs from reviewed base: ' + live)
            except PermissionError:
                problems.append('unreadable without root: ' + live)
        elif path.exists():
            problems.append('live file exists, expected absent: ' + live)
    for unit in UNITS:
        if systemctl('is-active', unit) != 'active':
            problems.append('unit not active: ' + unit)
    if SCOPE == 'user':
        problems += user_scope_problems()
    if ON_EXPIRY == 'verify' and not probes():
        problems.append('ON_EXPIRY=verify needs probes(): verify would accept on file '
                        'hashes alone')
    if timer_active():
        problems.append('rollback timer already armed: ' + TIMER)
    return problems


def check():
    problems = preflight()
    if problems:
        raise Fail('; '.join(problems))
    validated = sum(1 for spec in FILES.values() if spec.get('validate'))
    print(f'PASS preflight: {len(FILES)} files match their reviewed base, '
          f'{validated} validated, {len(UNITS)} units active')


def verify():
    before = load('before.json')
    for live, spec in FILES.items():
        want = {'sha256': sha(ROOT / spec['src']), 'mode': f"{spec['mode']:04o}",
                'owner': spec['owner'], 'group': spec['group']}
        if not Path(live).is_file() or stat_of(live) != want:
            raise Fail('live file does not match staged content/mode/owner: ' + live)
    wait_active(UNITS)
    diff = invariant_changes(before)
    if diff:
        raise Fail('invariants changed: ' + ', '.join(diff))
    what = check_target()
    save('verified.json', {'at': now(), 'transaction': str(ROOT), 'target': what,
                           'files': {live: stat_of(live) for live in FILES},
                           'units_active': UNITS, 'invariants_unchanged': True})
    print(f'PASS {what}; {len(FILES)} files match staged, invariants unchanged')


def apply():
    if (ROOT / 'before.json').exists():
        raise Fail('transaction already used (before.json exists): stage a new one')
    problems = preflight()
    if problems:
        raise Fail('; '.join(problems))
    previous_dir = ROOT / 'previous'
    previous_dir.mkdir(mode=0o700)
    previous = {}
    for index, live in enumerate(FILES):
        if Path(live).exists():
            copy = f'{index:02d}-{Path(live).name}'
            shutil.copy2(live, previous_dir / copy)
            previous[live] = dict(stat_of(live), copy=copy)
        else:
            previous[live] = None
    created = sorted({str(d) for live in FILES for d in missing_parents(Path(live))}, key=len)
    save('before.json', {'at': now(), 'previous': previous, 'created_dirs': created,
                         'invariants': invariants(), 'boot_id': boot_id()})
    try:  # the dead-man's switch goes in before the first write
        timer = arm(ROLLBACK_AFTER, 0)
    except BaseException:
        shutil.rmtree(previous_dir)
        (ROOT / 'before.json').unlink()
        raise
    try:  # and its boot-time half, which a reboot does not clear
        if ON_BOOT != 'off':
            boot_install()
    except BaseException:
        disarm()
        boot_remove()
        shutil.rmtree(previous_dir)
        for name in ('before.json', 'timer.json'):
            (ROOT / name).unlink()
        raise
    try:
        for directory in created:
            Path(directory).mkdir(mode=0o755)
            os.chmod(directory, 0o755)
        for live, spec in FILES.items():
            _write_atomic(Path(live), (ROOT / spec['src']).read_bytes(), spec['mode'],
                          (_uid(spec['owner']), _gid(spec['group'])))
        for command in RELOAD:
            run(*command)
        verify()
    except BaseException as exc:
        print(f'FAIL apply: {exc}; rolling back now', file=sys.stderr)
        rollback()
        raise
    print(f"Applied at {now()}; automatic rollback at {timer['rollback_at']} "
          f"({ROLLBACK_AFTER}s after arming) unless accepted ({timer['timer']}.timer)")


def extend(seconds=None):
    seconds = str(ROLLBACK_AFTER) if seconds is None else seconds
    if not (seconds.isascii() and seconds.isdigit() and seconds[0] != '0'):
        raise Fail('seconds must be a positive integer: ' + seconds)
    load('before.json')
    if (ROOT / 'ACCEPTED.json').exists():
        raise Fail('accepted: no rollback to extend')
    if (ROOT / 'ROLLED_BACK.json').exists():
        raise Fail('already rolled back: stage a new transaction')
    old = timer_state()
    if not timer_active(old['timer']):
        raise Fail('no armed rollback timer: it fired or was cancelled')
    # The new timer goes in before the old one is stopped: no unarmed gap.
    # Should the old one fire meanwhile, its rollback waits for this lock.
    new = arm(int(seconds), old['generation'] + 1)
    systemctl('stop', old['timer'] + '.timer')
    if timer_active(old['timer']):
        raise Fail(f"previous timer still active: {old['timer']}.timer still rolls back "
                   f"at {old.get('rollback_at', 'its original time')}")
    print(f"PASS extended: automatic rollback at {new['rollback_at']} unless accepted "
          f"({new['timer']}.timer)")


def accept(by='user'):
    if (ROOT / 'ROLLED_BACK.json').exists():
        raise Fail('already rolled back: stage a new transaction')
    verify()
    # The marker goes first: a timer firing between these steps then refuses.
    save('ACCEPTED.json', {'at': now(), 'transaction': str(ROOT), 'by': by})
    disarm()
    boot_remove()
    print('PASS accepted; timed rollback cancelled')


def rollback():
    if (ROOT / 'ACCEPTED.json').exists():
        raise Fail('accepted transaction: delete ACCEPTED.json only after deciding '
                   'to roll back an accepted change')
    if (ROOT / 'ROLLED_BACK.json').exists():
        disarm()
        boot_remove()
        print('PASS already rolled back')
        return
    before = load('before.json')
    disarm()  # a manual rollback must not race the timer
    # Restore only what this transaction wrote: a third version is someone's
    # manual fix, and overwriting it would be worse than leaving it.
    for live, spec in FILES.items():
        previous = before['previous'][live]
        current = sha(live) if Path(live).is_file() else None
        if current not in {sha(ROOT / spec['src']), previous and previous['sha256']}:
            raise Fail('changed outside this transaction, nothing restored: ' + live)
    for live in FILES:
        previous = before['previous'][live]
        if previous is None:
            if os.path.lexists(live):
                os.unlink(live)
        else:
            _write_atomic(Path(live), (ROOT / 'previous' / previous['copy']).read_bytes(),
                          int(previous['mode'], 8),
                          (_uid(previous['owner']), _gid(previous['group'])))
    for directory in reversed(before['created_dirs']):
        try:
            os.rmdir(directory)
        except OSError:  # not empty: something else uses it now
            pass
    for command in RELOAD if ROLLBACK_RELOAD is None else ROLLBACK_RELOAD:
        run(*command)
    wait_active(UNITS)
    diff = invariant_changes(before)
    save('ROLLED_BACK.json', {'at': now(), 'files_restored': True, 'invariants_differ': diff})
    boot_remove()
    if diff:
        raise Fail('files restored, but invariants differ from before: ' + ', '.join(diff))
    print('PASS rolled back; original files restored, invariants match')


def settled():
    """The marker that ended the transaction, or None while it is pending."""
    return next((m for m in ('ACCEPTED.json', 'ROLLED_BACK.json') if (ROOT / m).exists()), None)


def expire():
    if settled():
        boot_remove()
        print(f'PASS expired: nothing to do, {settled()} exists')
        return
    if ON_EXPIRY != 'verify':
        rollback()
        return
    try:
        accept(by='expiry')
    except Fail as exc:
        print(f'FAIL expire: verify failed: {exc}; rolling back now', file=sys.stderr)
        rollback()
        raise Fail(f'verify failed at expiry, rolled back: {exc}') from exc


def boot():
    if ON_BOOT == 'off':
        raise Fail('ON_BOOT is off: no boot handling for this transaction')
    before = load('before.json')
    if settled():
        boot_remove()
        print(f'PASS boot: nothing pending, {settled()} exists; boot hook removed')
        return
    rearmed = (ROOT / 'boot.json').exists()
    last = load('boot.json')['boot_id'] if rearmed else before.get('boot_id')
    if last == boot_id():
        print('PASS boot: no reboot since the window was armed')
        return
    if ON_BOOT == 'rearm' and not rearmed:
        save('boot.json', {'at': now(), 'boot_id': boot_id()})
        timer = arm(ROLLBACK_AFTER, timer_state()['generation'] + 1)
        print(f"PASS boot: re-armed after reboot; automatic rollback at {timer['rollback_at']} "
              f"unless accepted ({timer['timer']}.timer)")
        return
    rollback()


def status():
    markers = [m for m in ['before.json', 'verified.json', 'ACCEPTED.json', 'ROLLED_BACK.json']
               if (ROOT / m).exists()]
    timer = timer_state()
    active = timer_active(timer['timer'])
    state = {'transaction': str(ROOT), 'markers': markers, 'timer_active': active,
             'rollback_at': timer.get('rollback_at') if active else None,
             'boot_hook': os.path.lexists(boot_paths()[1])}
    print('PASS status: ' + json.dumps(state))


MODES = {'--check': check, '--apply': apply, '--verify': verify, '--extend': extend,
         '--accept': accept, '--rollback': rollback, '--status': status, '--expire': expire,
         '--boot': boot}


def guard(mode):
    if os.uname().nodename != HOST:
        raise Fail(f'wrong host: {os.uname().nodename}, expected {HOST}')
    if SCOPE not in ('system', 'user'):
        raise Fail('SCOPE must be system or user')
    if ON_EXPIRY not in ('rollback', 'verify'):
        raise Fail('ON_EXPIRY must be rollback or verify')
    if ON_BOOT not in ('rollback', 'rearm', 'off'):
        raise Fail('ON_BOOT must be rollback, rearm or off')
    if SCOPE == 'user' and os.geteuid() == 0:
        raise Fail("user scope runs as the files' owner, not root")
    if mode == '--check':
        return
    if SCOPE == 'system' and REQUIRE_ROOT and os.geteuid() != 0:
        raise Fail('run as root')
    if not ROOT.is_relative_to(BACKUP_BASE) or ROOT.stat().st_mode & 0o077:
        raise Fail(f'run from a mode-0700 transaction directory under {BACKUP_BASE}')


def main(argv):
    if len(argv) < 2 or argv[1] not in MODES or len(argv) > (3 if argv[1] == '--extend' else 2):
        print(__doc__, file=sys.stderr)
        return 2
    os.umask(0o077)
    try:
        guard(argv[1])
        if argv[1] not in ('--check', '--status'):
            # Serializes modes: a timer-fired rollback waits for a running
            # --accept, then sees ACCEPTED.json and refuses.
            lock = os.open(ROOT, os.O_RDONLY)
            fcntl.flock(lock, fcntl.LOCK_EX)
        MODES[argv[1]](*argv[2:])
    except Fail as exc:
        print(f'FAIL {argv[1][2:]}: {exc}')
        return 1
    except Exception as exc:  # noqa: BLE001 - every mode must end on a FAIL line
        traceback.print_exc()
        print(f'FAIL {argv[1][2:]}: {type(exc).__name__}: {exc}')
        return 1
    return 0


if __name__ == '__main__':
    sys.exit(main(sys.argv))
