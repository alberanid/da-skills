"""Boot a disposable QEMU/KVM guest from an upstream image and drive it over SSH.

Images are cached in ~/.cache/staged-change-vm ($STAGED_CHANGE_VM_CACHE) and
checked against the upstream checksum file on every run. Each run gets a
qcow2 overlay and, on cloud images, a cloud-init seed and an SSH key of its
own in <cache>/runs/<stamp>-<env>/; the run directory is removed after a
passing run and kept after a failing one ($STAGED_CHANGE_VM_KEEP=1 keeps it
always).
"""
import hashlib
import os
import shlex
import shutil
import socket
import subprocess
import time
import urllib.request
import zlib
from pathlib import Path

CACHE = Path(os.environ.get('STAGED_CHANGE_VM_CACHE',
                            Path.home() / '.cache' / 'staged-change-vm'))
QEMU = 'qemu-system-x86_64'
SSH_OPTS = ['-o', 'StrictHostKeyChecking=no', '-o', 'UserKnownHostsFile=/dev/null',
            '-o', 'LogLevel=ERROR', '-o', 'ConnectTimeout=5', '-o', 'ServerAliveInterval=5',
            '-o', 'ServerAliveCountMax=3']
ADMIN = 'admin'  # cloud images: the sudo user that inspects the guest
BOOT_TIMEOUT = 300  # seconds from QEMU start or reboot to a working SSH login
# Without systemd: boot is done when the init system has run every boot
# script and the boot hooks' --boot, which they start in the background, ended.
NO_BOOT_RUNNING = "! ps w | grep -v grep | grep -q -- ' --boot'"
BOOT_DONE = {
    'procd': "logread | grep -q -- '- init complete -' && " + NO_BOOT_RUNNING,
    # OpenRC: the default runlevel's run, whose last service (local) runs the
    # local.d hooks, has ended.
    'openrc': "! ps w | grep -v grep | grep -q '/sbin/openrc default' && " + NO_BOOT_RUNNING,
}


class VMError(Exception):
    """The guest could not be prepared, booted or reached."""


def missing_tools(env):
    """Host commands the runner needs for env that are not installed."""
    missing = [x for x in (QEMU, 'qemu-img', 'ssh', 'ssh-keygen', 'tar') if not shutil.which(x)]
    if env.init != 'procd' and not seed_tool():
        missing.append('cloud-localds, genisoimage, mkisofs or xorriso')
    if not os.access('/dev/kvm', os.R_OK | os.W_OK):
        missing.append('/dev/kvm (read-write: the kvm group)')
    return missing


def seed_tool():
    for tool in ('cloud-localds', 'genisoimage', 'mkisofs', 'xorriso'):
        if shutil.which(tool):
            return tool
    return None


def digest(path, algo):
    h = hashlib.new(algo)
    with open(path, 'rb') as f:
        for chunk in iter(lambda: f.read(1 << 20), b''):
            h.update(chunk)
    return h.hexdigest()


def listed_digest(sums, name):
    """The digest a checksum file gives for name: lines '<digest>  <name>',
    '<digest> *<name>' or BSD '<ALGO> (<name>) = <digest>', or a per-image
    file holding the digest alone. None if it is not listed."""
    lines = [line.split() for line in sums.splitlines()
             if line.strip() and not line.startswith('#')]
    if len(lines) == 1 and len(lines[0]) == 1:
        return lines[0][0]
    for fields in lines:
        if len(fields) == 4 and fields[1] == f'({name})' and fields[2] == '=':
            return fields[3]
        if len(fields) == 2 and fields[1].lstrip('*') == name:
            return fields[0]
    return None


def fetch_image(env):
    """The cached image and its QEMU format, downloaded again if it no longer
    matches upstream; a .gz image is decompressed next to it."""
    CACHE.mkdir(parents=True, exist_ok=True)
    with urllib.request.urlopen(env.sums_url, timeout=60) as r:
        sums = r.read().decode()
    expected = listed_digest(sums, env.image_name)
    if not expected:
        raise VMError(f'{env.sums_url} does not list {env.image_name}')
    image = CACHE / env.image_name
    fresh = not (image.exists() and digest(image, env.sums_algo) == expected)
    if fresh:
        part = image.with_name(image.name + '.part')
        with urllib.request.urlopen(env.image_url, timeout=60) as r, open(part, 'wb') as f:
            shutil.copyfileobj(r, f, 1 << 20)
        if digest(part, env.sums_algo) != expected:
            part.unlink()
            raise VMError(f'{env.image_url}: checksum does not match {env.sums_url}')
        part.replace(image)
    if image.suffix != '.gz':
        return image, 'qcow2'
    raw = image.with_suffix('')
    if fresh or not raw.exists():
        part = raw.with_name(raw.name + '.part')
        gunzip(image, part)
        part.replace(raw)
    return raw, 'raw'


def gunzip(src, dst):
    """Decompress the first gzip stream of src. OpenWrt appends image metadata
    after it (24.10 does), which gzip.open() rejects as a second member."""
    z = zlib.decompressobj(16 + zlib.MAX_WBITS)
    with open(src, 'rb') as fin, open(dst, 'wb') as fout:
        while not z.eof:
            chunk = fin.read(1 << 20)
            if not chunk:
                raise VMError(f'{src}: truncated gzip stream')
            fout.write(z.decompress(chunk))
        fout.write(z.flush())


def free_port():
    with socket.socket() as s:
        s.bind(('127.0.0.1', 0))
        return s.getsockname()[1]


class Machine:
    """One guest: start() boots it, stop() always kills QEMU."""

    def __init__(self, env, stamp):
        self.env = env
        self.procd = env.init == 'procd'
        self.run_dir = CACHE / 'runs' / f'{stamp}-{env.name}'
        self.key = self.run_dir / 'key'
        self.askpass = self.run_dir / 'askpass'
        self.serial = self.run_dir / 'serial.log'
        self.port = None
        self.proc = None

    def start(self):
        image, fmt = fetch_image(self.env)
        self.run_dir.mkdir(parents=True)
        overlay = self.run_dir / 'overlay.qcow2'
        run(['qemu-img', 'create', '-q', '-f', 'qcow2', '-F', fmt, '-b', str(image),
             str(overlay)])
        self.port = free_port()
        drives = ['-drive', f'file={overlay},if=virtio,format=qcow2']
        if self.procd:
            # OpenWrt's LAN is static 192.168.1.1 on eth0: slirp's network matches it.
            net = (f'user,id=n0,net=192.168.1.0/24,host=192.168.1.2,dhcpstart=192.168.1.100,'
                   f'hostfwd=tcp:127.0.0.1:{self.port}-192.168.1.1:22')
            # Root has an empty password: SSH_ASKPASS answers with an empty line.
            self.askpass.write_text('#!/bin/sh\necho\n')
            self.askpass.chmod(0o700)
        else:
            net = f'user,id=n0,hostfwd=tcp:127.0.0.1:{self.port}-:22'
            run(['ssh-keygen', '-q', '-t', 'ed25519', '-N', '', '-C', 'staged-change-vm',
                 '-f', str(self.key)])
            self.seed()
            drives += ['-drive',
                       f'file={self.run_dir / "seed.iso"},if=virtio,format=raw,readonly=on']
        with open(self.run_dir / 'qemu.log', 'wb') as qemu_log:
            self.proc = subprocess.Popen(  # noqa: SIM115 - runs until stop()
                [QEMU, '-enable-kvm', '-cpu', 'host', '-smp', '2',
                 '-m', str(self.env.memory_mb), '-display', 'none',
                 '-serial', f'file:{self.serial}', '-monitor', 'none', *drives,
                 '-netdev', net, '-device', 'virtio-net-pci,netdev=n0'],
                stdin=subprocess.DEVNULL, stdout=qemu_log, stderr=subprocess.STDOUT)
        self.wait_boot(None)
        if not self.procd:
            # cloud-init's user setup must be complete before the tests start.
            self.ssh('cloud-init status --wait >/dev/null', check=False, timeout=BOOT_TIMEOUT,
                     admin=True)

    def seed(self):
        key = (self.key.with_suffix('.pub')).read_text().strip()
        # The login user runs the transactions; in user scope it has lingering
        # and no sudo, and ADMIN (sudo) inspects the guest.
        users = [(self.env.login, self.env.scope == 'system')]
        if self.env.login != ADMIN:
            users.append((ADMIN, True))
        user_data = ['#cloud-config', f'hostname: {self.env.host}', 'users:']
        for name, sudo in users:
            # No password either way; but OpenSSH without PAM (Alpine) refuses a
            # key login to a locked ('!') account, so there it is '*' instead.
            lock = (['    lock_passwd: false', "    hashed_passwd: '*'"]
                    if self.env.init == 'openrc' else ['    lock_passwd: true'])
            user_data += [f'  - name: {name}', '    shell: /bin/sh', *lock,
                          f'    ssh_authorized_keys: ["{key}"]']
            if sudo:
                user_data += ([f'    doas: ["permit nopass {name}"]'] if self.env.sudo == 'doas'
                              else ['    sudo: ALL=(ALL) NOPASSWD:ALL'])
        if self.env.scope == 'user':
            user_data += ['runcmd:', f'  - [loginctl, enable-linger, {self.env.login}]']
        if self.env.init == 'openrc':  # the local.d boot hook needs the local service
            user_data += ['runcmd:', '  - [rc-update, add, local, default]']
        meta_data = f'instance-id: {self.env.name}\nlocal-hostname: {self.env.host}\n'
        (self.run_dir / 'user-data').write_text('\n'.join(user_data) + '\n')
        (self.run_dir / 'meta-data').write_text(meta_data)
        tool = seed_tool()
        iso = str(self.run_dir / 'seed.iso')
        if tool == 'cloud-localds':
            cmd = [tool, iso, 'user-data', 'meta-data']
        else:
            cmd = ([tool] + (['-as', 'mkisofs'] if tool == 'xorriso' else [])
                   + ['-quiet', '-output', iso, '-volid', 'cidata', '-joliet', '-rock',
                      'user-data', 'meta-data'])
        run(cmd, cwd=self.run_dir)

    def ssh_args(self, admin=False):
        """The ssh command line, and the environment it needs."""
        if self.procd:
            env = dict(os.environ, SSH_ASKPASS=str(self.askpass), SSH_ASKPASS_REQUIRE='force',
                       DISPLAY=os.environ.get('DISPLAY', ':0'))
            auth = ['-o', 'PubkeyAuthentication=no',
                    '-o', 'PreferredAuthentications=password,keyboard-interactive']
            user = 'root'
        else:
            env = None
            auth = ['-i', str(self.key), '-o', 'BatchMode=yes']
            user = ADMIN if admin else self.env.login
        return ['ssh', '-p', str(self.port), *auth, *SSH_OPTS, f'{user}@127.0.0.1'], env

    def ssh(self, command, check=True, timeout=120, admin=False, stdin=None):
        """Run a shell command on the guest as the login user, or as ADMIN;
        a CompletedProcess (text unless stdin is bytes)."""
        args, env = self.ssh_args(admin)
        try:
            result = subprocess.run([*args, command], check=False, input=stdin, env=env,
                                    capture_output=True, text=not isinstance(stdin, bytes),
                                    timeout=timeout)
        except subprocess.TimeoutExpired as exc:
            raise VMError(f'ssh timed out after {timeout}s: {command}') from exc
        if check and result.returncode:
            raise VMError(f'ssh exited {result.returncode}: {command}\n'
                          f'{result.stdout}{result.stderr}')
        return result

    def root(self, command, check=True, timeout=120, stdin=None):
        """Run a shell command as root: ADMIN's sudo (or doas), or the root login."""
        if self.procd:
            return self.ssh(command, check=check, timeout=timeout, stdin=stdin)
        return self.ssh(f'{self.env.sudo} sh -c {shlex.quote(command)}', check=check,
                        timeout=timeout, admin=True, stdin=stdin)

    def put(self, local, remote):
        """Copy the contents of a local directory into a guest directory."""
        tar = subprocess.run(['tar', '-C', str(local), '-cf', '-', '.'], capture_output=True,
                             check=True)
        q = shlex.quote(remote)
        result = self.ssh(f'mkdir -p {q} && tar -C {q} -xf -', check=False, stdin=tar.stdout)
        if result.returncode:
            raise VMError(f'copy to {remote} failed: {result.stderr.decode()}')

    def boot_id(self):
        result = self.ssh('cat /proc/sys/kernel/random/boot_id', check=False, timeout=15)
        return result.stdout.strip() if result.returncode == 0 else None

    def wait_boot(self, old):
        """Wait for SSH on a boot other than `old`; then for startup to finish,
        so that the boot hooks have run."""
        deadline = time.monotonic() + BOOT_TIMEOUT
        while time.monotonic() < deadline:
            if self.proc.poll() is not None:
                raise VMError(f'QEMU exited {self.proc.returncode}: see {self.run_dir}')
            current = self.boot_id()
            if current and current != old:
                break
            time.sleep(2)
        else:
            raise VMError(f'no SSH on a new boot within {BOOT_TIMEOUT}s: see {self.serial}')
        if self.env.init == 'systemd':
            self.root('systemctl is-system-running --wait', check=False, timeout=BOOT_TIMEOUT)
            return current
        while time.monotonic() < deadline:
            if self.root(BOOT_DONE[self.env.init], check=False, timeout=15).returncode == 0:
                return current
            time.sleep(2)
        raise VMError(f'boot scripts still running after {BOOT_TIMEOUT}s: see {self.serial}')

    def reboot(self):
        old = self.boot_id()
        if not old:
            raise VMError('guest unreachable before reboot')
        self.root('systemctl reboot' if self.env.init == 'systemd' else 'reboot', check=False,
                  timeout=30)
        return self.wait_boot(old)

    def crash(self):
        """Reset the guest at once: no shutdown, no sync."""
        old = self.boot_id()
        if not old:
            raise VMError('guest unreachable before crash')
        self.root('echo b >/proc/sysrq-trigger', check=False, timeout=30)
        return self.wait_boot(old)

    def collect(self, paths):
        """Copy the guest paths that exist into the run directory, for a failed run."""
        if not self.proc or self.proc.poll() is not None:
            return
        listed = ' '.join(shlex.quote(p) for p in paths)
        result = self.root(f'tar -cf - $(for p in {listed}; do [ ! -e "$p" ] || echo "$p"; done)'
                           ' 2>/dev/null', check=False, stdin=b'')
        (self.run_dir / 'guest.tar').write_bytes(result.stdout)

    def stop(self):
        if self.proc and self.proc.poll() is None:
            self.proc.terminate()
            try:
                self.proc.wait(10)
            except subprocess.TimeoutExpired:
                self.proc.kill()
                self.proc.wait()

    def cleanup(self, passed):
        if passed and not os.environ.get('STAGED_CHANGE_VM_KEEP'):
            shutil.rmtree(self.run_dir, ignore_errors=True)


def run(cmd, cwd=None):
    result = subprocess.run(cmd, check=False, cwd=cwd, capture_output=True, text=True)
    if result.returncode:
        raise VMError(f"{' '.join(map(str, cmd))} exited {result.returncode}: {result.stderr}")
    return result.stdout
