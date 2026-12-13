"""Signed anonymous browser identity for the local demo; not real user authentication."""

import hashlib
import fcntl
import hmac
import os
import secrets

from agent.session import state_dir

COOKIE = "retail_owner"


def _key():
    path = state_dir() / "browser-signing-key"
    fd = os.open(path, os.O_CREAT | os.O_RDWR, 0o600)
    with os.fdopen(fd, "r+b") as stream:
        fcntl.flock(stream.fileno(), fcntl.LOCK_EX)
        key = stream.read()
        if not key:
            key = secrets.token_bytes(32)
            stream.write(key)
            stream.flush()
        return key


def browser_owner(cookie):
    key = _key()
    if cookie:
        owner, _, signature = cookie.partition(".")
        expected = hmac.new(key, owner.encode(), hashlib.sha256).hexdigest()
        if len(owner) == 32 and hmac.compare_digest(signature, expected):
            return f"browser:{owner}", cookie
    owner = secrets.token_hex(16)
    signed = owner + "." + hmac.new(key, owner.encode(), hashlib.sha256).hexdigest()
    return f"browser:{owner}", signed
