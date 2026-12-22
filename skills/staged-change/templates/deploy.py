#!/usr/bin/env python3
"""Transaction script for one staged change: <describe the change>.

Runs from its transaction directory BACKUP_BASE/<name>-<stamp>/, next to the
staged files it installs, where apply.sh copies it from the staging directory
and starts --apply-detached: as root in system scope, as the files' owner with
the user's systemd manager in user scope. Single use: stage a new transaction
to retry. Requires Python >= 3.9 and systemd on the host; deploy.sh is the
POSIX sh variant with the same modes, files and output lines.

  --check     read-only preflight (drift, validators, health); runs from the
              staging directory too, without root where the files are readable
  --diff      read-only: what --apply would change in each file; like --check,
              from the staging directory too
  --apply     save originals, arm the timed rollback, install, reload, verify;
              a failure rolls back at once
  --apply-detached
              run --apply in a transient unit that a lost session cannot
              stop; wait for it and print its output (apply.log, apply.exit)
  --verify    re-run the checks and rewrite verified.json
  --extend [SECONDS]
              re-arm the timed rollback SECONDS (default ROLLBACK_AFTER) from
              now: the new timer is armed before the old one is cancelled
  --accept    verify, mark accepted, cancel the timed rollback
  --rollback  restore the originals; refused once accepted
  --status    read-only: markers, timer state, rollback time, detached apply
  --expire [GENERATION]
              run by the timer: ON_EXPIRY decides between rollback and accept;
              does nothing when --extend has replaced that timer
  --boot      run at boot while the change is pending: ON_BOOT decides

Every mode ends on one PASS or FAIL line (--apply: Applied); FAIL exits 1.
The modes that change state also send these lines to syslog (SYSLOG). Above
that line, --apply and --rollback list what they did, --status describes the
state, and the modes a person runs list the commands for the next steps.
"""
import base64
import datetime
import difflib
import fcntl
import grp
import hashlib
import json
import os
import pwd
import shlex
import shutil
import signal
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
# scope: Path('/home/<user>/.staged-change/transactions').
BACKUP_BASE = Path('/root/.staged-change/transactions')
REQUIRE_ROOT = True        # system scope; user scope refuses root
ROLLBACK_AFTER = 600       # seconds until the automatic rollback
PROBE_WAIT = 30            # seconds probes() may take to answer as before after a reload
# Result lines of the changing modes go to syslog through `logger`, tagged
# staged-change: `journalctl -t staged-change` lists every transaction's steps.
SYSLOG = True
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
STAGE_OUT = None           # e.g. Path('/home/<user>/.staged-change/stage/<name>/out')
# The transaction this one builds on, for dependent changes applied in order:
# its directory under BACKUP_BASE. --apply needs it applied and not rolled
# back; --accept and --extend act on it first; its rollback (manual, timer or
# boot) rolls this one back first. None: the transaction stands alone.
AFTER = None               # e.g. Path('/root/.staged-change/transactions/<first>-<stamp>')
# Live path -> staged file next to this script, its mode/owner/group (names
# or numeric ids), and 'base': a sha256 prefix (>= 12 hex) of the live file the
# change was reviewed against, or '' when the file must not exist yet. A
# mismatch is drift: the apply is refused before anything changes. Optional 'validate': a syntax
# check run on the staged copy by --check and by --apply before arming; '%s'
# in an argument becomes the staged file's path. Non-zero refuses the apply.
# Optional 'secret': True: --diff names the file but prints none of its content.
# 'src': None removes the live file; it needs 'base', and no mode or owner.
FILES = {
    # '/etc/ssh/sshd_config': {'src': 'sshd_config', 'mode': 0o644,
    #                          'owner': 'root', 'group': 'root', 'base': '0123456789ab',
    #                          'validate': ['sshd', '-t', '-f', '%s']},
    # '/etc/ssh/sshd_config.d/old.conf': {'src': None, 'base': 'ba9876543210'},
}
# Commands run after installing, and again after restoring. Validators that
# need the installed file (a config with includes: nft -c -f, nginx -t) go
# before the restarts. User scope: ['systemctl', '--user', ...].
RELOAD = [
    # ['systemctl', 'daemon-reload'],
    # ['systemctl', 'restart', 'example.service'],
]
ROLLBACK_RELOAD = None     # a different list when RELOAD does not fit the restore
# Units the change enables (`systemctl enable` after the file installs, before
# RELOAD) or disables (before the files, which may remove the unit's); rollback
# restores the recorded is-enabled state. Only units that are enabled, disabled
# or (ENABLE: installed by FILES) not found yet.
ENABLE = []                # e.g. ['example.timer']
DISABLE = []
# Runtime sysctl values, set with `sysctl -w` after the file installs; rollback
# sets the recorded values back (deleting a sysctl.d file does not). Persist
# them with a sysctl.d file in FILES. System scope only.
SYSCTL = {}                # e.g. {'vm.swappiness': '10'}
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


def on_rollback(message):
    """Called when the timer or the boot hook rolled the change back, or failed
    to, with the final result line: an alert nobody has to read the logs for,
    e.g. run('ntfy', 'publish', 'alerts', message). Best effort: a failure here
    is reported on stderr and changes nothing else."""
# <<< change config


ROOT = Path(__file__).resolve().parent
SCRIPT = Path(__file__).resolve().name
TIMER = ROOT.name + '-rollback'
MANAGER = ['--user'] if SCOPE == 'user' else []  # for systemctl and systemd-run
BOOT_UNIT = ROOT.name + '-boot.service'
BOOT_TARGET = 'default.target' if SCOPE == 'user' else 'multi-user.target'
# Modes that take no lock and log nothing: the read-only ones, and the
# --apply-detached follower, whose --apply does both.
UNLOCKED = ('--check', '--diff', '--status', '--apply-detached')
UNATTENDED = ('--expire', '--boot')  # run by the timer or at boot: on_rollback() reports
MODE = ''  # the running mode, set by main()
RESULTS = []  # the result lines say() printed, in order


class Fail(Exception):
    """A refused or failed step; main() prints it as the FAIL line."""


def run(*args, check=True, timeout=60):
    result = subprocess.run(args, check=False, capture_output=True, text=True, timeout=timeout)
    if check and result.returncode:
        raise Fail(f"command failed ({result.returncode}): {' '.join(args)}: "
                   f'{result.stderr.strip()[:500]}')
    return result.stdout.strip()


def emit(line, stream=None):
    """Print a line. A terminal that is gone (the session the change cut off)
    must not stop a rollback: what follows then goes to /dev/null."""
    stream = stream or sys.stdout
    try:
        print(line, file=stream, flush=True)
    except OSError:
        null = os.open(os.devnull, os.O_WRONLY)
        os.dup2(null, stream.fileno())
        os.close(null)


def say(line, stream=None):
    """Print a result line; outside UNLOCKED modes also log it to syslog."""
    emit(line, stream)
    RESULTS.append(line)
    if not SYSLOG or MODE in UNLOCKED or not shutil.which('logger'):
        return
    priority = 'user.err' if line.startswith('FAIL') else 'user.notice'
    try:
        subprocess.run(['logger', '-t', 'staged-change', '-p', priority,
                        f'{ROOT.name} {MODE}: {line}'],
                       check=False, capture_output=True, timeout=10)
    except (OSError, subprocess.TimeoutExpired):
        pass  # best effort: a missing syslog must not fail a rollback


def notify():
    """Run on_rollback() when an unattended mode ended in a rollback or a FAIL."""
    last = RESULTS[-1] if RESULTS else ''
    if MODE not in UNATTENDED or not last.startswith(('FAIL', 'PASS rolled back')):
        return
    try:
        on_rollback(f'{ROOT.name} {MODE}: {last}')
    except Exception as exc:  # noqa: BLE001 - best effort, like syslog
        print(f'on_rollback failed: {type(exc).__name__}: {exc}', file=sys.stderr, flush=True)


def as_root():
    """The prefix for a command that needs this scope's privileges, as the
    next-step lines print it: sudo in system scope where it is installed."""
    return 'sudo ' if SCOPE == 'system' and shutil.which('sudo') else ''


def command_for(mode, *args, root=True):
    """The command that runs `mode` of this script on the host."""
    return ' '.join([as_root() + 'python3' if root else 'python3',
                     shlex.quote(str(ROOT / SCRIPT)), mode, *args])


def next_steps(*steps):
    """Print (label, command) pairs above the result line. Not in the modes
    the timer and the boot hook run, nor in the chained modes they run
    (STAGED_CHANGE_UNATTENDED): nobody reads those as they happen."""
    steps = [(label, command) for label, command in steps if command]
    if not steps or MODE in UNATTENDED or os.environ.get('STAGED_CHANGE_UNATTENDED'):
        return
    width = max(len(label) for label, _ in steps) + 1
    emit(f'Next, on {HOST}:')
    for label, command in steps:
        emit(f"  {label + ':':<{width}} {command}")


def pending_steps():
    """The ways out of a pending transaction."""
    armed = timer_active()
    next_steps(('accept (keep the change)', command_for('--accept')),
               ('roll back now', command_for('--rollback')),
               (f'extend (new {ROLLBACK_AFTER}s window)',
                command_for('--extend', str(ROLLBACK_AFTER)) if armed else ''),
               ('status', command_for('--status')))


def staging_dir():
    """The staging directory (STAGE_OUT's parent) while it exists."""
    stage = Path(STAGE_OUT).parent if STAGE_OUT else None
    return stage if stage and stage.is_dir() else None


def prune_steps(label='remove the staging directory'):
    stage = staging_dir()
    next_steps((label, 'rm -r ' + shlex.quote(str(stage)) if stage else ''))


def systemctl(*args, check=False):
    return run('systemctl', *MANAGER, *args, check=check)


def now(after=0):
    moment = datetime.datetime.now(datetime.timezone.utc) + datetime.timedelta(seconds=after)
    return moment.isoformat(timespec='seconds')


def sha(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def staged_sha(spec):
    """The hash of the live file once applied; None when it is removed."""
    return None if spec['src'] is None else sha(ROOT / spec['src'])


def norm(value):
    return json.loads(json.dumps(value, sort_keys=True))


def _name(table, key):
    try:
        return table(key)[0]
    except KeyError:
        return str(key)


def _uid(name):
    name = str(name)
    return int(name) if name.isdigit() else pwd.getpwnam(name).pw_uid


def _gid(name):
    name = str(name)
    return int(name) if name.isdigit() else grp.getgrnam(name).gr_gid


def stat_of(path):
    st = Path(path).stat()
    return {'sha256': sha(path), 'mode': f'{st.st_mode & 0o7777:04o}',
            'owner': _name(pwd.getpwuid, st.st_uid), 'group': _name(grp.getgrgid, st.st_gid)}


def meta_changes(path, spec):
    """(field, live, staged) for each of mode, owner, group that differs from
    spec. Owner and group match by name or by numeric id."""
    st = Path(path).stat()
    have = {'mode': (f'{st.st_mode & 0o7777:04o}',),
            'owner': (_name(pwd.getpwuid, st.st_uid), str(st.st_uid)),
            'group': (_name(grp.getgrgid, st.st_gid), str(st.st_gid))}
    want = {'mode': f"{spec['mode']:04o}", 'owner': str(spec['owner']),
            'group': str(spec['group'])}
    return [(key, have[key][0], want[key]) for key in ('mode', 'owner', 'group')
            if want[key] not in have[key]]


def enablement(unit):
    """`systemctl is-enabled`; 'not-found' for a unit without a unit file."""
    return systemctl('is-enabled', unit) or 'not-found'


def enablement_changes():
    """(unit, state, wanted) for ENABLE and DISABLE units not as wanted. One
    whose unit file FILES removed is as disabled as it gets."""
    states = [(unit, enablement(unit), 'enabled') for unit in ENABLE]
    states += [(unit, enablement(unit), 'disabled') for unit in DISABLE]
    return [(unit, state, want) for unit, state, want in states
            if state != want and (want, state) != ('disabled', 'not-found')]


def sysctl(key):
    """The running value, blanks normalized (multi-value keys print tabs)."""
    return ' '.join(run('sysctl', '-n', key).split())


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


def xattrs(path):
    """Extended attributes in base64: user.*, POSIX ACL, SELinux label, file
    capabilities. None: not readable. The IMA and EVM ones are left out: they
    sign one content and one inode."""
    found = {}
    try:
        names = os.listxattr(path)
    except OSError:  # the filesystem has none
        return found
    for name in names:
        if name in ('security.ima', 'security.evm'):
            continue
        try:
            found[name] = base64.b64encode(os.getxattr(path, name)).decode()
        except OSError:
            found[name] = None
    return found


def set_xattrs(path, wanted):
    """Give `path` the attributes `wanted` and take away the others, such as an
    ACL inherited from its directory; return the names that could not be set."""
    failed = []
    have = xattrs(path)
    for name in sorted(set(have) | set(wanted)):
        try:
            if name not in wanted:
                if not name.startswith('security.'):  # those the kernel gives
                    os.removexattr(path, name)
            elif wanted[name] is None:
                failed.append(name)
            elif have.get(name) != wanted[name]:
                os.setxattr(path, name, base64.b64decode(wanted[name]))
        except OSError:
            failed.append(name)
    return failed


def _write_atomic(path, raw, mode, owner=None, attrs=None):
    """Replace `path`. Synced, so that a crash leaves the old content or the
    new, not the empty file that delayed allocation can leave. With `attrs`,
    its extended attributes; returns the names of those that could not be set."""
    failed = []
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix='.' + path.name + '.')
    try:
        with os.fdopen(fd, 'wb') as fh:
            fh.write(raw)
            fh.flush()
            os.fsync(fh.fileno())
        if owner is not None:
            os.chown(tmp, *owner)
        if attrs is not None:  # after chown, which clears file capabilities
            failed = set_xattrs(tmp, attrs)
        # After chown, which may clear set-id bits, and after the ACL, whose
        # mask is the mode's group bits.
        os.chmod(tmp, mode)
        os.replace(tmp, path)
    except BaseException:
        if os.path.lexists(tmp):
            os.unlink(tmp)
        raise
    fsync_dir(path.parent)
    return failed


def load(name):
    path = ROOT / name
    if not path.exists():
        raise Fail(f'{name} missing: this transaction was never applied')
    return json.loads(path.read_text())


def save(name, data):
    raw = (json.dumps(data, indent=2, sort_keys=True) + '\n').encode()
    _write_atomic(ROOT / name, raw, 0o600)
    if STAGE_OUT:
        try:  # best effort: a removed staging directory must not stop a mode
            save_evidence(name, raw)
        except (OSError, Fail) as exc:
            emit(f'warning: no evidence copy of {name}: {exc}', sys.stderr)


def save_evidence(name, raw):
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
    """Changed invariant keys. A service may need a moment after its reload:
    while nothing but probes() differs, or it raises, retry for PROBE_WAIT
    seconds. A changed path or start time does not come back."""
    deadline = time.monotonic() + PROBE_WAIT
    while True:
        try:
            diff = compare_invariants(before)
            if not all(key.startswith('probes') for key in diff):
                return diff
        except Exception:  # noqa: BLE001 - a probe that fails is a late one too
            if time.monotonic() >= deadline:
                raise
        else:
            if not diff or time.monotonic() >= deadline:
                return diff
        time.sleep(1)


def compare_invariants(before):
    """Changed invariant keys now. Unit start times only compare within one boot."""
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
    """Arm a timer that runs --expire after `seconds`; record it in timer.json."""
    unit = TIMER if generation == 0 else f'{TIMER}-{generation}'
    # AccuracySec: systemd may otherwise fire up to a minute after rollback_at.
    run('systemd-run', *MANAGER, '--unit=' + unit, f'--on-active={seconds}s',
        '--timer-property=AccuracySec=1s', sys.executable, str(ROOT / SCRIPT), '--expire',
        str(generation))
    state = {'timer': unit, 'generation': generation, 'seconds': seconds,
             'armed_at': now(), 'rollback_at': now(seconds)}
    save('timer.json', state)
    return state


def dependents(root=ROOT):
    """Transactions applied with AFTER pointing to `root`, oldest first."""
    path = root / 'dependents'
    return path.read_text().splitlines() if path.exists() else []


def run_tx(directory, *args):
    """Run a mode of another transaction's script, its output passed through;
    True when it passed."""
    directory = Path(directory)
    if (directory / 'deploy.py').is_file():
        command = [sys.executable, str(directory / 'deploy.py'), *args]
    elif (directory / 'deploy.sh').is_file():
        command = ['sh', str(directory / 'deploy.sh'), *args]
    else:
        raise Fail(f'no deploy.py or deploy.sh in {directory}')
    env = dict(os.environ, STAGED_CHANGE_CHAINED='1')
    if MODE in UNATTENDED:
        env['STAGED_CHANGE_UNATTENDED'] = '1'
    sys.stdout.flush()
    return subprocess.run(command, check=False, stdin=subprocess.DEVNULL,
                          env=env).returncode == 0


def register():
    """Add this transaction to AFTER/dependents under AFTER's lock, so that a
    rollback of AFTER, running or about to, sees it or sees it never applied."""
    after = Path(AFTER)
    try:
        lock = os.open(after, os.O_RDONLY)
    except OSError:
        raise Fail(f'AFTER not applied: {after} missing') from None
    try:
        fcntl.flock(lock, fcntl.LOCK_EX)
        if not (after / 'before.json').exists():
            raise Fail(f'AFTER not applied: {after}')
        if (after / 'ROLLED_BACK.json').exists():
            raise Fail(f'AFTER rolled back: {after}')
        with open(after / 'dependents', 'a', encoding='utf-8') as fh:
            fh.write(f'{ROOT}\n')
    finally:
        os.close(lock)


def chain_first(mode, args):
    """--accept and --extend act on AFTER before this transaction takes its own
    lock: a rollback of AFTER holds AFTER's lock and waits for this one's."""
    if not AFTER or not (Path(AFTER) / 'before.json').exists():
        return
    after = Path(AFTER)
    if mode == '--accept' and not (after / 'ACCEPTED.json').exists():
        if not run_tx(after, '--accept'):
            raise Fail(f'AFTER not accepted: {after}')
    if mode == '--extend' and not any((after / m).exists()
                                      for m in ('ACCEPTED.json', 'ROLLED_BACK.json')):
        if not run_tx(after, '--extend', *args):
            raise Fail(f'AFTER not extended: {after}')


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


def fsync_dir(path):
    directory = os.open(path, os.O_RDONLY)
    try:
        os.fsync(directory)
    except OSError:
        pass  # not supported there (some FUSE filesystems); the file is in place
    finally:
        os.close(directory)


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
                for live, spec in FILES.items()
                if spec['src'] is not None and str(spec['owner']) not in (me, str(os.geteuid()))]
    problems += [f'user scope removes files owned by {me} only: {live}'
                 for live, spec in FILES.items()
                 if spec['src'] is None and Path(live).is_file()
                 and Path(live).stat().st_uid != os.geteuid()]
    try:
        linger = run('loginctl', 'show-user', me, '-p', 'Linger', '--value', check=False)
    except OSError:
        linger = 'unknown'
    if linger != 'yes':
        problems.append(f'user scope needs lingering (loginctl enable-linger {me}): without it '
                        'the rollback timer stops with the last session')
    return problems


def overlap_problems():
    """Pending transactions that already changed a file, unit or sysctl key of
    this one. Each rollback puts back what its own apply found, so out of order
    the later one would restore the earlier one's version, with no timer left
    to undo it. The AFTER chain rolls back in order and may share them."""
    others = {}
    try:
        for directory in sorted(Path(BACKUP_BASE).iterdir()):
            try:
                record = (directory / 'before.json').read_bytes()
            except (FileNotFoundError, NotADirectoryError):
                continue  # never applied
            if directory != ROOT and not settled(directory):
                others[directory] = record
    except FileNotFoundError:
        return []
    except PermissionError as exc:
        if MODE != '--check':
            return [f'cannot read pending transactions: {exc.filename}']
        emit(f'not checked without root: pending transactions under {BACKUP_BASE}')
        return []
    chain = {str(AFTER)} if AFTER else set()
    while above := [d for d in others if str(d) not in chain and chain.intersection(dependents(d))]:
        chain.update(map(str, above))
    problems = []
    for directory, record in others.items():
        if str(directory) in chain:
            continue
        try:
            before = json.loads(record)
            files = {os.path.realpath(live) for live in before['previous']}
        except (ValueError, KeyError, TypeError):
            problems.append(f'damaged before.json in pending transaction {directory}')
            continue
        # realpath: /lib and /usr/lib may be one directory.
        taken = [live for live in FILES if os.path.realpath(live) in files]
        taken += [unit for unit in ENABLE + DISABLE if unit in before.get('enablement', {})]
        taken += [key for key in SYSCTL if key in before.get('sysctl', {})]
        if taken:
            problems.append(f"pending transaction {directory} already changed {', '.join(taken)}: "
                            'accept it or roll it back first, or chain with AFTER')
    return problems


def preflight():
    problems = overlap_problems()
    for live, spec in FILES.items():
        path = Path(live)
        base = spec['base']
        if spec['src'] is None:
            if not base:
                problems.append('removing a file needs its base: ' + live)
                continue
        elif not (ROOT / spec['src']).is_file():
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
    for unit in ENABLE + DISABLE:
        state = enablement(unit)
        if state not in ('enabled', 'disabled', 'not-found') or (
                unit in DISABLE and state == 'not-found'):
            problems.append(f'enablement {state}, not enabled or disabled: {unit}')
    if SYSCTL and SCOPE == 'user':
        problems.append('SYSCTL needs system scope')
    for key in SYSCTL:
        try:
            sysctl(key)
        except (Fail, OSError):
            problems.append('unknown sysctl key: ' + key)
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
    apply_steps(('show what the apply changes', command_for('--diff', root=False)))
    say(f'PASS preflight: {len(FILES)} files match their reviewed base, '
        f'{validated} validated, {len(UNITS)} units active')


def apply_steps(*steps):
    """From the staging directory, with apply.sh next to this script: the
    apply command, after `steps`."""
    if ROOT.is_relative_to(BACKUP_BASE) or not (ROOT / 'apply.sh').is_file():
        return
    next_steps(*steps, (f'apply (rolls back after {ROLLBACK_AFTER}s unless accepted)',
                        f"{as_root()}sh {shlex.quote(str(ROOT / 'apply.sh'))}"))


def content_diff(live, old, new, secret):
    """Unified diff lines from the live content (None: absent) to the staged
    (None: removed)."""
    if secret:
        return [f'{live}: content differs (secret: not shown)']
    source = live if old is not None else '/dev/null'
    target = live + ' (staged)' if new is not None else '/dev/null'
    if b'\0' in (old or b'') + (new or b''):
        return [f'Binary files {source} and {target} differ']
    lines = []
    for line in difflib.unified_diff(
            (old or b'').decode(errors='replace').splitlines(keepends=True),
            (new or b'').decode(errors='replace').splitlines(keepends=True), source, target):
        lines.append(line[:-1] if line.endswith('\n')
                     else line + '\n\\ No newline at end of file')
    return lines


def diff():
    """What --apply would change in each file, as the file is now."""
    problems, differ = [], 0
    for live, spec in FILES.items():
        removal = spec['src'] is None
        if not removal and not (ROOT / spec['src']).is_file():
            problems.append('staged file missing: ' + spec['src'])
            continue
        old = None
        try:
            if Path(live).exists():
                old = Path(live).read_bytes()
        except PermissionError:
            problems.append('unreadable without root: ' + live)
            continue
        new = None if removal else (ROOT / spec['src']).read_bytes()
        if removal:
            lines = [] if old is None else [f'{live}: removed']
        elif old is None:
            lines = [f"{live}: new file, mode {spec['mode']:04o} {spec['owner']}:{spec['group']}"]
        else:
            lines = [f'{live}: {key} {was} -> {will}'
                     for key, was, will in meta_changes(live, spec)]
        if old != new:
            lines += content_diff(live, old, new, spec.get('secret'))
        if lines:
            differ += 1
            print('\n'.join(lines))
    for unit, state, want in enablement_changes():
        print(f'{unit}: {state} -> {want}')
    for key, value in SYSCTL.items():
        try:
            if sysctl(key) != ' '.join(str(value).split()):
                print(f'sysctl {key}: {sysctl(key)} -> {value}')
        except (Fail, OSError):
            problems.append('unknown sysctl key: ' + key)
    if problems:
        raise Fail('; '.join(problems))
    apply_steps()
    say(f'PASS diff: {differ} of {len(FILES)} files differ')


def verify():
    before = load('before.json')
    for live, spec in FILES.items():
        if spec['src'] is None:
            if os.path.lexists(live):
                raise Fail('live file exists, expected removed: ' + live)
        elif (not Path(live).is_file() or sha(live) != staged_sha(spec)
                or meta_changes(live, spec)):
            raise Fail('live file does not match staged content/mode/owner: ' + live)
    for unit, state, want in enablement_changes():
        raise Fail(f'unit {state}, expected {want}: {unit}')
    for key, value in SYSCTL.items():
        if sysctl(key) != ' '.join(str(value).split()):
            raise Fail(f'sysctl {key} is {sysctl(key)}, expected {value}')
    wait_active(UNITS)
    diff = invariant_changes(before)
    if diff:
        raise Fail('invariants changed: ' + ', '.join(diff))
    what = check_target()
    save('verified.json', {'at': now(), 'transaction': str(ROOT), 'target': what,
                           'files': {live: None if spec['src'] is None else stat_of(live)
                                     for live, spec in FILES.items()},
                           'units_active': UNITS, 'invariants_unchanged': True})
    if MODE == '--verify' and not settled():
        pending_steps()
    say(f'PASS {what}; {len(FILES)} files match staged, invariants unchanged')


def apply():
    if (ROOT / 'before.json').exists():
        raise Fail('transaction already used (before.json exists): stage a new one')
    problems = preflight()
    if problems:
        raise Fail('; '.join(problems))
    if AFTER:
        register()
    previous_dir = ROOT / 'previous'
    previous_dir.mkdir(mode=0o700)
    previous = {}
    for index, live in enumerate(FILES):
        if Path(live).exists():
            copy = f'{index:02d}-{Path(live).name}'
            shutil.copy2(live, previous_dir / copy)
            previous[live] = dict(stat_of(live), copy=copy, xattrs=xattrs(live))
        else:
            previous[live] = None
    created = sorted({str(d) for live in FILES for d in missing_parents(Path(live))}, key=len)
    saved = sum(1 for copy in previous.values() if copy)
    print(f'saved originals in {previous_dir}: {saved} copied, {len(FILES) - saved} new')
    save('before.json', {'at': now(), 'previous': previous, 'created_dirs': created,
                         'enablement': {u: enablement(u) for u in ENABLE + DISABLE},
                         'sysctl': {k: sysctl(k) for k in SYSCTL},
                         'invariants': invariants(), 'boot_id': boot_id()})
    try:  # the dead-man's switch goes in before the first write
        timer = arm(ROLLBACK_AFTER, 0)
        print(f"armed {timer['timer']}.timer: rollback at {timer['rollback_at']}")
    except BaseException:
        shutil.rmtree(previous_dir)
        (ROOT / 'before.json').unlink()
        raise
    try:  # and its boot-time half, which a reboot does not clear
        if ON_BOOT != 'off':
            boot_install()
            print(f'boot hook installed: {boot_paths()[0]} (ON_BOOT={ON_BOOT})')
        # Everything the boot hook needs (it, this script, the originals) must
        # survive a crash that the first write causes.
        run('sync')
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
            print('created ' + directory)
        for unit in DISABLE:
            systemctl('disable', unit, check=True)
            print('disabled ' + unit)
        for live, spec in FILES.items():
            if spec['src'] is None:
                os.unlink(live)
                fsync_dir(Path(live).parent)
                print('removed ' + live)
                continue
            failed = _write_atomic(Path(live), (ROOT / spec['src']).read_bytes(), spec['mode'],
                                   (_uid(spec['owner']), _gid(spec['group'])),
                                   previous[live] and previous[live]['xattrs'])
            print(f"installed {live} ({spec['mode']:04o} {spec['owner']}:{spec['group']})")
            if failed:
                print(f"warning: not kept on {live}: {', '.join(failed)}")
        for key, value in SYSCTL.items():
            set_sysctl(key, value)
        for unit in ENABLE:
            systemctl('enable', unit, check=True)
            print('enabled ' + unit)
        for command in RELOAD:
            reload_step(command)
        verify()
    except BaseException as exc:
        say(f'FAIL apply: {exc}; rolling back now', sys.stderr)
        rollback()
        raise
    pending_steps()
    say(f"Applied at {now()}; automatic rollback at {timer['rollback_at']} "
        f"({ROLLBACK_AFTER}s after arming) unless accepted ({timer['timer']}.timer)")


# Run by the detached unit: the apply's output and, once it ends, its exit
# status, renamed into place so that the follower never reads half of it.
DETACHED = '"$0" "$1" --apply >>"$2" 2>&1; echo $? >"$3.tmp" && mv -f "$3.tmp" "$3"'


APPLY_UNIT = ROOT.name + '-apply'


def apply_running():
    """True while a detached apply has started and not yet written apply.exit."""
    return ((ROOT / 'apply.log').exists() and not (ROOT / 'apply.exit').exists()
            and systemctl('is-active', APPLY_UNIT + '.service') == 'active')


def apply_detached():
    log, result = ROOT / 'apply.log', ROOT / 'apply.exit'
    if (ROOT / 'before.json').exists():
        raise Fail('transaction already used (before.json exists): stage a new one')
    try:  # claims the transaction: a second follower stops here
        os.close(os.open(log, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600))
    except FileExistsError:
        raise Fail(f'apply already started: see {log} and --status') from None
    try:
        run('systemd-run', *MANAGER, '--unit=' + APPLY_UNIT, '--collect', '--quiet',
            '/bin/sh', '-c', DETACHED, sys.executable, str(ROOT / SCRIPT), str(log), str(result))
    except BaseException:
        log.unlink()
        raise
    print(f'Apply detached as {APPLY_UNIT}.service; output in {log}', flush=True)
    try:
        while not result.exists():
            if not apply_running() and not result.exists():
                follow_steps(log)
                raise Fail(f'apply ended without a result: see {log} and --status')
            time.sleep(1)
    except KeyboardInterrupt:
        follow_steps(log)
        print(f'FAIL apply-detached: stopped following; the apply goes on in {APPLY_UNIT}.service, '
              f'output in {log}')
        return 130
    sys.stdout.write(log.read_text())
    code = result.read_text().strip()
    return int(code) if code.isdigit() else 1


def follow_steps(log):
    """How to pick up a detached apply that this session no longer follows."""
    next_steps(('read its output', f'{as_root()}cat {shlex.quote(str(log))}'),
               ('status', command_for('--status')))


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
    # Should the old one fire meanwhile, it waits for this lock and then finds
    # its generation replaced.
    new = arm(int(seconds), old['generation'] + 1)
    systemctl('stop', old['timer'] + '.timer')
    if timer_active(old['timer']):
        emit(f"warning: previous timer still active, it will do nothing: {old['timer']}.timer")
    if not os.environ.get('STAGED_CHANGE_CHAINED'):  # the last in the chain gives them
        pending_steps()
    say(f"PASS extended: automatic rollback at {new['rollback_at']} unless accepted "
        f"({new['timer']}.timer)")


def accept(by='user'):
    if (ROOT / 'ROLLED_BACK.json').exists():
        raise Fail('already rolled back: stage a new transaction')
    if AFTER and not (Path(AFTER) / 'ACCEPTED.json').exists():
        raise Fail(f'AFTER not accepted: {AFTER}')
    verify()
    # The marker goes first: a timer firing between these steps then refuses.
    save('ACCEPTED.json', {'at': now(), 'transaction': str(ROOT), 'by': by})
    disarm()
    boot_remove()
    print(f'rollback copy kept: {ROOT}')
    prune_steps()
    say('PASS accepted; timed rollback cancelled')


def restore_enablement(unit, state):
    if enablement(unit) != state:
        verb = 'enable' if state == 'enabled' else 'disable'
        systemctl(verb, unit, check=True)
        emit(f'{verb}d {unit}')


def set_sysctl(key, value):
    run('sysctl', '-w', f'{key}={value}')
    emit(f'set sysctl {key}={value}')


def reload_step(command):
    run(*command)
    emit('ran ' + shlex.join(command))


def restore_file(live, previous, errors):
    """Put back the saved copy of `live`, or remove it if it was not there.
    Attributes that cannot be set go to `errors`: the file itself is back."""
    if previous is None:
        if os.path.lexists(live):
            os.unlink(live)
            emit(f'removed {live} (new in this transaction)')
        return
    raw = (ROOT / 'previous' / previous['copy']).read_bytes()
    if hashlib.sha256(raw).hexdigest() != previous['sha256']:
        raise Fail(f"saved copy damaged, not restored: {live} (previous/{previous['copy']})")
    failed = _write_atomic(Path(live), raw, int(previous['mode'], 8),
                           (_uid(previous['owner']), _gid(previous['group'])),
                           previous['xattrs'])
    emit(f"restored {live} ({previous['mode']} {previous['owner']}:{previous['group']})")
    if failed:
        errors.append(f"extended attributes not restored: {live}: {', '.join(failed)}")


def rollback():
    # The session it runs in may be the one its reload cuts: go on without it.
    # Commands started from here inherit this.
    signal.signal(signal.SIGHUP, signal.SIG_IGN)
    if (ROOT / 'ACCEPTED.json').exists():
        raise Fail('accepted transaction: delete ACCEPTED.json only after deciding '
                   'to roll back an accepted change')
    if (ROOT / 'ROLLED_BACK.json').exists():
        disarm()
        boot_remove()
        prune_steps('unless retrying, remove the staging directory')
        say('PASS already rolled back')
        return
    before = load('before.json')
    errors = []
    # Dependents first, newest first, while this timer still covers the change.
    # One whose files are back is out of the way even if its rollback failed.
    for dependent in reversed(dependents()):
        if (Path(dependent) / 'before.json').exists() and not run_tx(dependent, '--rollback'):
            if not (Path(dependent) / 'ROLLED_BACK.json').exists():
                raise Fail('dependent not rolled back, nothing restored here: ' + dependent)
            errors.append('dependent rolled back with errors: ' + dependent)
    # The timer stays armed until the files are back: should this rollback die
    # or fail, the timer runs it again. They cannot race: a timer that fires
    # meanwhile waits for the lock, then finds ROLLED_BACK.json.
    # Restore only what this transaction wrote: a third version is someone's
    # manual fix, and overwriting it would be worse than leaving it.
    for live, spec in FILES.items():
        previous = before['previous'][live]
        current = (sha(live) if Path(live).is_file()
                   else 'not a file' if os.path.lexists(live) else None)
        if current not in {staged_sha(spec), previous and previous['sha256']}:
            raise Fail('changed outside this transaction, nothing restored: ' + live)
    # From here every step runs whatever the others do: a sysctl key that is
    # gone or a failing restart must not keep the files from being restored.
    def attempt(step, *args):
        try:
            step(*args)
        except Exception as exc:  # noqa: BLE001 - collected for the FAIL line
            errors.append(str(exc) if isinstance(exc, Fail) else f'{type(exc).__name__}: {exc}')
            return False
        return True

    # The inverse order of apply: ENABLE while the unit files are still there
    # to disable, then sysctl, the files, and DISABLE once its files are back.
    for unit in ENABLE:
        attempt(restore_enablement, unit, before['enablement'][unit])
    for key, value in before.get('sysctl', {}).items():
        attempt(set_sysctl, key, value)
    restored = [attempt(restore_file, live, before['previous'][live], errors) for live in FILES]
    for unit in DISABLE:
        attempt(restore_enablement, unit, before['enablement'][unit])
    for directory in reversed(before['created_dirs']):
        try:
            os.rmdir(directory)
            emit('removed ' + directory)
        except OSError:  # not empty: something else uses it now
            pass
    for command in RELOAD if ROLLBACK_RELOAD is None else ROLLBACK_RELOAD:
        attempt(reload_step, command)
    attempt(wait_active, UNITS)
    diff = []
    attempt(lambda: diff.extend(invariant_changes(before)))
    if not all(restored):  # still pending: the timer, the boot hook or --rollback retries
        raise Fail('not every file restored: ' + '; '.join(errors))
    save('ROLLED_BACK.json', {'at': now(), 'files_restored': True, 'invariants_differ': diff,
                              'errors': errors})
    attempt(disarm)
    attempt(boot_remove)
    if diff:
        errors.append('invariants differ from before: ' + ', '.join(diff))
    if errors:
        raise Fail('files restored, but ' + '; '.join(errors))
    if MODE != '--apply':  # a failed apply ends on its FAIL line, which says why
        prune_steps('unless retrying, remove the staging directory')
    say('PASS rolled back; original files restored, invariants match')


def settled(root=ROOT):
    """The marker that ended the transaction, or None while it is pending."""
    return next((m for m in ('ACCEPTED.json', 'ROLLED_BACK.json') if (root / m).exists()), None)


def expire(generation=None):
    if generation not in (None, str(timer_state()['generation'])):
        say('PASS expired: nothing to do, a later timer replaced this one')
        return
    if settled():
        boot_remove()
        say(f'PASS expired: nothing to do, {settled()} exists')
        return
    if ON_EXPIRY != 'verify':
        rollback()
        return
    try:
        accept(by='expiry')
    except Fail as exc:
        say(f'FAIL expire: verify failed: {exc}; rolling back now', sys.stderr)
        rollback()
        raise Fail(f'verify failed at expiry, rolled back: {exc}') from exc


def boot():
    if ON_BOOT == 'off':
        raise Fail('ON_BOOT is off: no boot handling for this transaction')
    before = load('before.json')
    if settled():
        boot_remove()
        say(f'PASS boot: nothing pending, {settled()} exists; boot hook removed')
        return
    rearmed = (ROOT / 'boot.json').exists()
    last = load('boot.json')['boot_id'] if rearmed else before.get('boot_id')
    if last == boot_id():
        say('PASS boot: no reboot since the window was armed')
        return
    if ON_BOOT == 'rearm' and not rearmed:
        save('boot.json', {'at': now(), 'boot_id': boot_id()})
        timer = arm(ROLLBACK_AFTER, timer_state()['generation'] + 1)
        say(f"PASS boot: re-armed after reboot; automatic rollback at {timer['rollback_at']} "
            f"unless accepted ({timer['timer']}.timer)")
        return
    rollback()


def status():
    markers = [m for m in ['before.json', 'verified.json', 'ACCEPTED.json', 'ROLLED_BACK.json']
               if (ROOT / m).exists()]
    timer = timer_state()
    active = timer_active(timer['timer'])
    code = (ROOT / 'apply.exit').read_text().strip() if (ROOT / 'apply.exit').exists() else ''
    state = {'transaction': str(ROOT), 'markers': markers, 'timer_active': active,
             'rollback_at': timer.get('rollback_at') if active else None,
             'boot_hook': os.path.lexists(boot_paths()[1]),
             'apply_running': apply_running(), 'apply_exit': int(code) if code.isdigit() else None,
             'after': str(AFTER) if AFTER else None, 'dependents': dependents()}
    describe(state, timer)
    say('PASS status: ' + json.dumps(state))


def describe(state, timer):
    """--status in words, then the next steps for that state."""
    markers = state['markers']
    if 'ROLLED_BACK.json' in markers:
        rolled_back = load('ROLLED_BACK.json')
        phase = f"rolled back at {rolled_back['at']}"
        if rolled_back.get('errors'):
            phase += ', with errors: see ROLLED_BACK.json'
    elif 'ACCEPTED.json' in markers:
        accepted = load('ACCEPTED.json')
        phase = f"accepted at {accepted['at']} by {accepted['by']}"
    elif 'before.json' in markers:
        phase = 'applied, waiting for accept or rollback'
        if 'verified.json' in markers:
            phase += f"; last verified at {load('verified.json')['at']}"
    elif state['apply_running']:
        phase = 'apply running'
    elif state['apply_exit'] is not None:
        phase = f"not applied: the apply exited {state['apply_exit']} before any change"
    else:
        phase = 'not applied'
    lines = [('transaction', str(ROOT)), ('state', phase),
             ('rollback', f"at {state['rollback_at']} ({timer['timer']}.timer)"
              if state['timer_active'] else 'no timer armed'),
             ('boot hook', 'installed' if state['boot_hook'] else 'none')]
    lines += [('after', state['after'])] if state['after'] else []
    lines += [('dependent', d) for d in state['dependents']]
    for label, value in lines:
        print(f"{label + ':':<13}{value}")
    if 'ROLLED_BACK.json' in markers:
        prune_steps('unless retrying, remove the staging directory')
    elif 'ACCEPTED.json' in markers:
        prune_steps()
    elif 'before.json' in markers:
        pending_steps()
    elif state['apply_running'] or state['apply_exit'] is not None:
        next_steps(('read its output', f"{as_root()}cat {shlex.quote(str(ROOT / 'apply.log'))}"))


MODES = {'--check': check, '--diff': diff, '--apply': apply, '--apply-detached': apply_detached,
         '--verify': verify, '--extend': extend, '--accept': accept, '--rollback': rollback,
         '--status': status, '--expire': expire, '--boot': boot}


def guard(mode):
    # Once applied, the transaction is bound to this host by before.json: a
    # change of the hostname must not lock out its own rollback.
    if os.uname().nodename != HOST and not (ROOT / 'before.json').exists():
        raise Fail(f'wrong host: {os.uname().nodename}, expected {HOST}')
    if SCOPE not in ('system', 'user'):
        raise Fail('SCOPE must be system or user')
    if ON_EXPIRY not in ('rollback', 'verify'):
        raise Fail('ON_EXPIRY must be rollback or verify')
    if ON_BOOT not in ('rollback', 'rearm', 'off'):
        raise Fail('ON_BOOT must be rollback, rearm or off')
    if AFTER and (not Path(AFTER).is_relative_to(BACKUP_BASE)
                  or Path(AFTER) in (ROOT, Path(BACKUP_BASE))):
        raise Fail(f'AFTER must be another transaction directory under {BACKUP_BASE}')
    if SCOPE == 'user' and os.geteuid() == 0:
        raise Fail("user scope runs as the files' owner, not root")
    if mode in ('--check', '--diff'):
        return
    if SCOPE == 'system' and REQUIRE_ROOT and os.geteuid() != 0:
        raise Fail('run as root')
    if not ROOT.is_relative_to(BACKUP_BASE) or ROOT.stat().st_mode & 0o077:
        raise Fail(f'run from a mode-0700 transaction directory under {BACKUP_BASE}')


def main(argv):
    global MODE  # noqa: PLW0603 - say() names the mode in syslog
    if len(argv) < 2 or argv[1] not in MODES or \
            len(argv) > (3 if argv[1] in ('--extend', '--expire') else 2):
        print(__doc__, file=sys.stderr)
        return 2
    MODE = argv[1]
    os.umask(0o077)
    try:
        guard(MODE)
        chain_first(MODE, argv[2:])
        if MODE not in UNLOCKED:
            # Serializes modes: a timer-fired rollback waits for a running
            # --accept, then sees ACCEPTED.json and refuses.
            lock = os.open(ROOT, os.O_RDONLY)
            fcntl.flock(lock, fcntl.LOCK_EX)
        code = MODES[MODE](*argv[2:]) or 0
    except Fail as exc:
        say(f'FAIL {MODE[2:]}: {exc}')
        code = 1
    except Exception as exc:  # noqa: BLE001 - every mode must end on a FAIL line
        traceback.print_exc()
        say(f'FAIL {MODE[2:]}: {type(exc).__name__}: {exc}')
        code = 1
    notify()
    return code


if __name__ == '__main__':
    sys.exit(main(sys.argv))
