"""The environments the VM suite boots: one entry each, looked up by name."""
from dataclasses import dataclass


@dataclass(frozen=True)
class Env:
    name: str
    image_url: str  # a qcow2 cloud image, or (init 'procd') a gzipped raw disk image
    sums_url: str  # the upstream checksum file that lists the image
    sums_algo: str  # hashlib name of the checksum file's digest
    memory_mb: int
    login: str  # the user that runs the transactions; sudo in system scope
    scope: str  # 'system' or 'user'
    variants: tuple[str, ...]  # 'py' (deploy.py), 'sh' (deploy.sh)
    # 'systemd': a cloud image set up by cloud-init (key login, sudo, admin).
    # 'procd': OpenWrt, root with an empty password, LAN on eth0 at 192.168.1.1.
    init: str = 'systemd'
    hostname: str = ''  # `uname -n`; '' means the name (set by cloud-init)

    @property
    def image_name(self):
        return self.image_url.rsplit('/', 1)[1]

    @property
    def host(self):
        return self.hostname or self.name


DEBIAN13 = 'https://cloud.debian.org/images/cloud/trixie/latest/'


def debian13(name, login, scope):
    return Env(name=name, image_url=DEBIAN13 + 'debian-13-genericcloud-amd64.qcow2',
               sums_url=DEBIAN13 + 'SHA512SUMS', sums_algo='sha512', memory_mb=1536,
               login=login, scope=scope, variants=('py', 'sh'))


def openwrt(release):
    base = f'https://downloads.openwrt.org/releases/{release}/targets/x86/64/'
    return Env(name=f'openwrt-{release.rsplit(".", 1)[0]}',
               image_url=f'{base}openwrt-{release}-x86-64-generic-ext4-combined.img.gz',
               sums_url=base + 'sha256sums', sums_algo='sha256', memory_mb=256,
               login='root', scope='system', variants=('sh',), init='procd',
               hostname='OpenWrt')


ENVS = {e.name: e for e in [
    debian13('debian13-system', 'admin', 'system'),
    debian13('debian13-user', 'kim', 'user'),
    openwrt('24.10.8'),
    openwrt('25.12.7'),
]}
