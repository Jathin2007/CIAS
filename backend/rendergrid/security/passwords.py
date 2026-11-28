"""Password hashing with scrypt (Python standard library, memory-hard).

Parameters follow the OWASP Password Storage Cheat Sheet equivalent of N=2^17, r=8, p=1:
N=2^15, r=8, p=3 — 32 MiB per hash, so a login costs ~0.1 s and modest memory on this laptop.
Stored as ``scrypt$N$r$p$salt_b64$hash_b64`` so parameters can be raised later; ``needs_rehash``
tells the login path to upgrade old hashes.
"""

import base64
import hashlib
import hmac
import os
import re

N, R, P, DKLEN = 2 ** 15, 8, 3, 32
_MAXMEM = 128 * R * N * 2  # headroom over the 32 MiB the parameters need

MIN_LENGTH, MAX_LENGTH = 12, 128
USERNAME_RE = re.compile(r"^[a-z][a-z0-9_.-]{2,31}$")


class WeakPassword(ValueError):
    pass


def _b64(b: bytes) -> str:
    return base64.b64encode(b).decode()


def hash_password(password: str) -> str:
    salt = os.urandom(16)
    dk = hashlib.scrypt(password.encode(), salt=salt, n=N, r=R, p=P, dklen=DKLEN, maxmem=_MAXMEM)
    return f"scrypt${N}${R}${P}${_b64(salt)}${_b64(dk)}"


def verify_password(password: str, stored: str) -> bool:
    try:
        algo, n, r, p, salt, expected = stored.split("$")
        if algo != "scrypt":
            return False
        n, r, p = int(n), int(r), int(p)
        dk = hashlib.scrypt(password.encode(), salt=base64.b64decode(salt), n=n, r=r, p=p,
                            dklen=len(base64.b64decode(expected)), maxmem=128 * r * n * 2)
    except (ValueError, TypeError):
        return False
    return hmac.compare_digest(dk, base64.b64decode(expected))


def needs_rehash(stored: str) -> bool:
    return not stored.startswith(f"scrypt${N}${R}${P}$")


# Verifying against this when the username does not exist keeps the response time the same,
# so timing does not reveal which usernames exist.
DUMMY_HASH = hash_password(os.urandom(16).hex())


def check_password_policy(password: str, username: str = "") -> None:
    """NIST SP 800-63B style: length over composition rules, no truncation, reject the obvious."""
    if len(password) < MIN_LENGTH:
        raise WeakPassword(f"Password must be at least {MIN_LENGTH} characters")
    if len(password) > MAX_LENGTH:
        raise WeakPassword(f"Password must be at most {MAX_LENGTH} characters")
    if username and username.lower() in password.lower():
        raise WeakPassword("Password must not contain the username")
    if len(set(password)) < 4:
        raise WeakPassword("Password is too repetitive")
    if password.lower() in {"rendergrid123", "password1234", "123456789012", "qwertyuiopas"}:
        raise WeakPassword("Password is too common")


def normalise_username(username: str) -> str:
    u = username.strip().lower()
    if not USERNAME_RE.match(u):
        raise ValueError("Username must be 3–32 characters: a–z, 0–9, '_', '.', '-', starting with a letter")
    return u
