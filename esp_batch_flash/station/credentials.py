"""Local desktop bootstrap. A headless service cannot claim a new password."""

import hashlib
import hmac
import os
from pathlib import Path

from .delivery import require


def derive(key, salt):
    return hashlib.scrypt(key.encode(), salt=salt, n=2**15, r=8, p=1, maxmem=64 << 20)


def initialize(root, key):
    require(8 <= len(key) <= 256 and key.strip(), "PASSWORD_LENGTH")
    path = Path(root)
    path.mkdir(mode=0o700, parents=True, exist_ok=True)
    salt = os.urandom(16)
    data = salt + derive(key, salt)
    with os.fdopen(
        os.open(path / "admin.key", os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600), "wb"
    ) as stream:
        stream.write(data)


def valid(root, key):
    path = Path(root) / "admin.key"
    if not path.exists() or not isinstance(key, str) or not 8 <= len(key) <= 256:
        return False
    data = path.read_bytes()
    return len(data) == 80 and hmac.compare_digest(data[16:], derive(key, data[:16]))
