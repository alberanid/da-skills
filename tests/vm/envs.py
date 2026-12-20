"""The environments the VM suite boots: one entry each, looked up by name."""
from dataclasses import dataclass


@dataclass(frozen=True)
class Env:
    name: str
    image_url: str  # a qcow2 cloud image
    sums_url: str  # the upstream checksum file that lists the image
    sums_algo: str  # hashlib name of the checksum file's digest
    memory_mb: int
    login: str  # the user that runs the transactions; sudo in system scope
    scope: str  # 'system' or 'user'
    variants: tuple[str, ...]  # 'py' (deploy.py), 'sh' (deploy.sh)
    qemu_args: tuple[str, ...] = ()

    @property
    def image_name(self):
        return self.image_url.rsplit('/', 1)[1]


DEBIAN13 = 'https://cloud.debian.org/images/cloud/trixie/latest/'

ENVS = {e.name: e for e in [
    Env(name='debian13-system',
        image_url=DEBIAN13 + 'debian-13-genericcloud-amd64.qcow2',
        sums_url=DEBIAN13 + 'SHA512SUMS', sums_algo='sha512',
        memory_mb=1536, login='admin', scope='system', variants=('py', 'sh')),
    Env(name='debian13-user',
        image_url=DEBIAN13 + 'debian-13-genericcloud-amd64.qcow2',
        sums_url=DEBIAN13 + 'SHA512SUMS', sums_algo='sha512',
        memory_mb=1536, login='kim', scope='user', variants=('py', 'sh')),
]}
