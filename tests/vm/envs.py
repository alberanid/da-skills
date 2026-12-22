"""The environments the VM suite boots: one entry each, looked up by name."""
from dataclasses import dataclass


@dataclass(frozen=True)
class Env:
    name: str
    image_url: str  # a qcow2 cloud image, or (init 'procd') a gzipped raw disk image
    sums_url: str  # the upstream checksum file that lists the image, or holds its digest alone
    sums_algo: str  # hashlib name of the checksum file's digest
    memory_mb: int
    login: str  # the user that runs the transactions; sudo in system scope
    scope: str  # 'system' or 'user'
    variants: tuple[str, ...]  # 'py' (deploy.py), 'sh' (deploy.sh)
    # 'systemd', 'openrc': a cloud image set up by cloud-init (key login, sudo,
    # admin). 'procd': OpenWrt, root with an empty password, LAN on eth0 at
    # 192.168.1.1.
    init: str = 'systemd'
    hostname: str = ''  # `uname -n`; '' means the name (set by cloud-init)
    sudo: str = 'sudo'  # how a cloud image's users run a command as root: sudo or doas
    selinux: bool = False  # enforcing: labels are checked too
    python: str = ''  # the guest's `python3 --version` must start with it ('' unchecked)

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


def alpine(release):
    branch = release.rsplit('.', 1)[0]
    image = (f'https://dl-cdn.alpinelinux.org/alpine/v{branch}/releases/cloud/'
             f'alpine-{release}-x86_64-cloudinit-r0.qcow2')
    # deploy.py needs systemd: OpenRC hosts run deploy.sh.
    return Env(name=f'alpine-{branch}', image_url=image, sums_url=image + '.sha512',
               sums_algo='sha512', memory_mb=512, login='admin', scope='system',
               variants=('sh',), init='openrc', hostname=f'alpine{branch.replace(".", "")}',
               sudo='doas')


def rocky9(build):
    image = ('https://dl.rockylinux.org/pub/rocky/9/images/x86_64/'
             f'Rocky-9-GenericCloud-Base-{build}.x86_64.qcow2')
    # The deploy.py floor: Rocky 9's platform python3 is 3.9 (supported to 2032).
    return Env(name='rocky9', image_url=image, sums_url=image + '.CHECKSUM',
               sums_algo='sha256', memory_mb=1536, login='admin', scope='system',
               variants=('py', 'sh'), selinux=True, python='Python 3.9.')


ENVS = {e.name: e for e in [
    debian13('debian13-system', 'admin', 'system'),
    debian13('debian13-user', 'kim', 'user'),
    openwrt('24.10.8'),
    openwrt('25.12.7'),
    alpine('3.25.1'),
    rocky9('9.9-20261112.0'),
]}
