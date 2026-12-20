"""Boot a disposable QEMU/KVM guest from a cloud image and drive it over SSH.

Images are cached in ~/.cache/staged-change-vm ($STAGED_CHANGE_VM_CACHE) and
checked against the upstream checksum file on every run. Each run gets a
qcow2 overlay, a cloud-init seed and an SSH key of its own in
<cache>/runs/<stamp>-<env>/; the run directory is removed after a passing
run and kept after a failing one ($STAGED_CHANGE_VM_KEEP=1 keeps it always).
"""
import hashlib
import os
import shutil
import socket
import subprocess
import time
import urllib.request
from pathlib import Path

CACHE = Path(os.environ.get('STAGED_CHANGE_VM_CACHE',
                            Path.home() / '.cache' / 'staged-change-vm'))
QEMU = 'qemu-system-x86_64'
SSH_OPTS = ['-o', 'BatchMode=yes', '-o', 'StrictHostKeyChecking=no',
            '-o', 'UserKnownHostsFile=/dev/null', '-o', 'LogLevel=ERROR',
            '-o', 'ConnectTimeout=5', '-o', 'ServerAliveInterval=5',
            '-o', 'ServerAliveCountMax=3']
ADMIN = 'admin'  # the sudo user that inspects the guest
BOOT_TIMEOUT = 300  # seconds from QEMU start or reboot to a working SSH login


class VMError(Exception):
    """The guest could not be prepared, booted or reached."""


def missing_tools():
    """Host commands the runner needs that are not installed."""
    tools = [QEMU, 'qemu-img', 'ssh', 'ssh-keygen', 'tar']
    missing = [x for x in tools if not shutil.which(x)]
    if not seed_tool():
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


def fetch_image(env):
    """The cached image, downloaded again if it no longer matches upstream."""
    CACHE.mkdir(parents=True, exist_ok=True)
    with urllib.request.urlopen(env.sums_url, timeout=60) as r:
        sums = r.read().decode()
    expected = next((line.split()[0] for line in sums.splitlines()
                     if line.split()[-1:] == [env.image_name]), None)
    if not expected:
        raise VMError(f'{env.sums_url} does not list {env.image_name}')
    image = CACHE / env.image_name
    if image.exists() and digest(image, env.sums_algo) == expected:
        return image
    part = image.with_suffix('.part')
    with urllib.request.urlopen(env.image_url, timeout=60) as r, open(part, 'wb') as f:
        shutil.copyfileobj(r, f, 1 << 20)
    if digest(part, env.sums_algo) != expected:
        part.unlink()
        raise VMError(f'{env.image_url}: checksum does not match {env.sums_url}')
    part.replace(image)
    return image


def free_port():
    with socket.socket() as s:
        s.bind(('127.0.0.1', 0))
        return s.getsockname()[1]


class Machine:
    """One guest: start() boots it, stop() always kills QEMU."""

    def __init__(self, env, stamp):
        self.env = env
        self.run_dir = CACHE / 'runs' / f'{stamp}-{env.name}'
        self.key = self.run_dir / 'key'
        self.serial = self.run_dir / 'serial.log'
        self.port = None
        self.proc = None

    def start(self):
        image = fetch_image(self.env)
        self.run_dir.mkdir(parents=True)
        run(['ssh-keygen', '-q', '-t', 'ed25519', '-N', '', '-C', 'staged-change-vm',
             '-f', str(self.key)])
        self.seed()
        overlay = self.run_dir / 'overlay.qcow2'
        run(['qemu-img', 'create', '-q', '-f', 'qcow2', '-F', 'qcow2', '-b', str(image),
             str(overlay)])
        self.port = free_port()
        qemu_log = open(self.run_dir / 'qemu.log', 'wb')
        try:
            self.proc = subprocess.Popen(
                [QEMU, '-enable-kvm', '-cpu', 'host', '-smp', '2',
                 '-m', str(self.env.memory_mb), '-display', 'none',
                 '-serial', f'file:{self.serial}', '-monitor', 'none',
                 '-drive', f'file={overlay},if=virtio,format=qcow2',
                 '-drive', f'file={self.run_dir / "seed.iso"},if=virtio,format=raw,readonly=on',
                 '-netdev', f'user,id=n0,hostfwd=tcp:127.0.0.1:{self.port}-:22',
                 '-device', 'virtio-net-pci,netdev=n0', *self.env.qemu_args],
                stdin=subprocess.DEVNULL, stdout=qemu_log, stderr=subprocess.STDOUT)
        finally:
            qemu_log.close()
        self.wait_boot(None)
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
        user_data = ['#cloud-config', f'hostname: {self.env.name}', 'users:']
        for name, sudo in users:
            user_data += [f'  - name: {name}', '    shell: /bin/bash', '    lock_passwd: true',
                          f'    ssh_authorized_keys: ["{key}"]']
            user_data += ['    sudo: ALL=(ALL) NOPASSWD:ALL'] if sudo else []
        if self.env.scope == 'user':
            user_data += ['runcmd:', f'  - [loginctl, enable-linger, {self.env.login}]']
        user_data = '\n'.join(user_data) + '\n'
        meta_data = f'instance-id: {self.env.name}\nlocal-hostname: {self.env.name}\n'
        (self.run_dir / 'user-data').write_text(user_data)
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

    def ssh_args(self, user=None):
        return ['ssh', '-i', str(self.key), '-p', str(self.port), *SSH_OPTS,
                f'{user or self.env.login}@127.0.0.1']

    def ssh(self, command, check=True, timeout=120, admin=False):
        """Run a shell command on the guest as the login user, or as ADMIN;
        a CompletedProcess with text."""
        try:
            result = subprocess.run([*self.ssh_args(ADMIN if admin else None), command],
                                    check=False,
                                    capture_output=True, text=True, timeout=timeout)
        except subprocess.TimeoutExpired as exc:
            raise VMError(f'ssh timed out after {timeout}s: {command}') from exc
        if check and result.returncode:
            raise VMError(f'ssh exited {result.returncode}: {command}\n'
                          f'{result.stdout}{result.stderr}')
        return result

    def put(self, local, remote):
        """Copy the contents of a local directory into a guest directory."""
        tar = subprocess.run(['tar', '-C', str(local), '-cf', '-', '.'], capture_output=True,
                             check=True)
        result = subprocess.run(
            [*self.ssh_args(), f'mkdir -p {remote} && tar -C {remote} -xf -'],
            check=False, input=tar.stdout, capture_output=True, timeout=120)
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
                self.ssh('sudo systemctl is-system-running --wait', check=False,
                         timeout=BOOT_TIMEOUT, admin=True)
                return current
            time.sleep(2)
        raise VMError(f'no SSH on a new boot within {BOOT_TIMEOUT}s: see {self.serial}')

    def reboot(self):
        old = self.boot_id()
        if not old:
            raise VMError('guest unreachable before reboot')
        self.ssh('sudo systemctl reboot', check=False, timeout=30, admin=True)
        return self.wait_boot(old)

    def collect(self, paths):
        """Copy guest paths (as root) into the run directory, for a failed run."""
        if not self.proc or self.proc.poll() is not None:
            return
        quoted = ' '.join(paths)
        result = subprocess.run(
            [*self.ssh_args(ADMIN), f'sudo tar -cf - --ignore-failed-read {quoted} 2>/dev/null'],
            check=False, capture_output=True, timeout=120)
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
