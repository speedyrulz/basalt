"""Who sent a request, and the named API keys: inference-only keys beside the server's own, each one's use its own.

The server makes every named key itself, from 256 random bits, and shows it once. The keys file holds its SHA-256, which
is enough for a value nobody can guess. One server owns the file: it is read at the start and written whole at each change.
"""
from __future__ import annotations

import hashlib
import hmac
import json
import os
import re
import secrets
import threading
import time
from dataclasses import asdict, dataclass, replace
from pathlib import Path

from serve.config_sampling import _whole
from serve.util.atomic_file import write_file

VERSION = 1
NAME_MAX = 64
ACTIVE_MAX = 256                            # each request with a named key is compared with every active one
PRIORITY_MOST = 1000                        # a key's `priority` is -PRIORITY_MOST..PRIORITY_MOST
_ID = re.compile(r"key_[0-9a-f]{16}")
_DIGEST = re.compile(r"[0-9a-f]{64}")


@dataclass(frozen=True)
class Caller:
    """Who sent a request, as the authorization check found it. `key_id`: the named key, "" for the server's own key and for
    every request of a server without one. `digest`: of the key it came with, "" without one. `priority`: the named key's, None
    for a caller without a limit."""
    key_id: str = ""
    name: str = ""
    digest: str = ""
    priority: int | None = None

    def limited(self, req: dict) -> dict:
        """`req` with the `priority` it runs with: no more urgent than the key's, which also stands in for a missing one. A
        value that is no whole number stays, for the request's own check to refuse."""
        asked = req.get("priority")
        if self.priority is None or not (asked is None or _whole(asked)):
            return req
        kept = self.priority if asked is None else max(asked, self.priority)
        return req if kept == (asked or 0) else {**req, "priority": kept}


def scoped(key_id: str, session: str | None) -> str | None:
    """A client's session id as the server keeps it: two keys that send the same one have two sessions."""
    return f"{key_id}:{session}" if key_id and session else session


def key_digest(key: bytes) -> str:
    return hashlib.sha256(key).hexdigest()


@dataclass(frozen=True)
class NamedKey:
    id: str
    name: str
    created: int
    sha256: str
    revoked: int | None                         # when; its id and name stay, so its past use keeps its label
    priority: int = 0                           # the most urgent one its requests may have; 0 in a file that names none

    def shown(self) -> dict:
        """What the keys routes say of it: all but its hash."""
        return {"id": self.id, "name": self.name, "created": self.created, "revoked": self.revoked, "priority": self.priority}


class KeysChanged(ValueError):
    """The change does not fit the keys as they are now."""


def keys_path_of(given: str, config: str | None) -> str | None:
    """Where the named keys live: --keys-file, else '<config>.keys.json' next to the config, else nowhere."""
    return given or (str(Path(config).with_suffix("")) + ".keys.json" if config else None)


def _name(value) -> str:
    name = value.strip() if isinstance(value, str) else ""
    if not 0 < len(name) <= NAME_MAX or not name.isprintable():
        raise ValueError(f"name: 1 to {NAME_MAX} printable characters")
    return name


def _priority(value) -> int:
    if type(value) is not int or abs(value) > PRIORITY_MOST:
        raise ValueError(f"priority: a whole number from -{PRIORITY_MOST} to {PRIORITY_MOST}")
    return value


def _time(value) -> bool:
    return type(value) is int and value >= 0


def _parsed(raw: bytes) -> tuple[NamedKey, ...]:
    """The records of a keys file; ValueError for anything this version would not have written."""
    data = json.loads(raw)
    if not isinstance(data, dict) or set(data) != {"version", "keys"} or not isinstance(data["keys"], list):
        raise ValueError("not a keys file")
    if data["version"] != VERSION:
        raise ValueError(f"version {data['version']!r}, this server reads version {VERSION}")
    keys = []
    for at, row in enumerate(data["keys"]):
        try:
            key = NamedKey(**row)
            good = (_ID.fullmatch(key.id) and _name(key.name) == key.name and _time(key.created) and _DIGEST.fullmatch(key.sha256)
                    and (key.revoked is None or _time(key.revoked)) and _priority(key.priority) == key.priority)
        except (TypeError, ValueError):
            good = False
        if not good:
            raise ValueError(f"key {at + 1} is damaged")
        keys.append(key)
    for field in ("id", "sha256"):
        if len({getattr(k, field) for k in keys}) != len(keys):
            raise ValueError(f"two keys have the same {field}")
    return tuple(keys)


class NamedKeys:
    """The named keys of this server. Without a `path` there are none and none can be made. A file that is there but cannot
    be read as one raises ValueError: a damaged file never means "no keys"."""

    def __init__(self, path: str | None = None):
        self.path = os.path.realpath(path) if path else None
        self.lock = threading.Lock()
        self.keys: tuple[NamedKey, ...] = ()        # replaced whole, so a request reads it without the lock
        self.raw: bytes | None = None               # the file as this server last read or wrote it
        if self.path is None:
            return
        try:
            self.raw = self._read()
            if self.raw is not None:
                self.keys = _parsed(self.raw)
        except (OSError, ValueError, RecursionError) as e:
            raise ValueError(f"API keys file {self.path}: {e}") from None
        if not os.path.isdir(os.path.dirname(self.path)):
            raise ValueError(f"API keys file {self.path}: its folder does not exist")

    def _read(self) -> bytes | None:
        try:
            with open(self.path, "rb") as f:
                return f.read()
        except FileNotFoundError:
            return None

    def active(self) -> list[NamedKey]:
        return [k for k in self.keys if k.revoked is None]

    def match(self, given: str) -> Caller | None:
        """The caller whose key `given` (a header's value, each byte one character) is, or None. Every active key is
        compared, in constant time, so the answer's time names none."""
        digest, found = key_digest(given.encode("latin-1", "replace")), None
        for key in self.active():
            if hmac.compare_digest(digest, key.sha256):
                found = Caller(key.id, key.name, digest, key.priority)
        return found

    def _write(self, keys: tuple[NamedKey, ...]) -> None:
        """Store `keys`, in memory once the file holds them. Call with the lock held."""
        if self._read() != self.raw:                # written over, a key another server revoked would work again
            raise KeysChanged(f"{self.path} was changed by something else since this server read it: restart the server")
        raw = json.dumps({"version": VERSION, "keys": [asdict(k) for k in keys]}, indent=2, ensure_ascii=False).encode()
        # a server run by another user keeps the file its owner's, who could not read it otherwise
        owner = None if self.raw is None else os.stat(self.path).st_uid
        safe = write_file(self.path, raw, prefix=".basalt-keys-", owner=owner)
        self.keys, self.raw = keys, raw
        if not safe:
            print(f"[server] warning: {self.path} is written, but its folder could not be synced: a power loss now can undo "
                  "this change", flush=True)

    def create(self, name, priority=0) -> tuple[NamedKey, str]:
        """A new key named `name`, its requests no more urgent than `priority`: its record, and the key itself, which is kept
        nowhere."""
        name, priority = _name(name), _priority(priority)
        with self.lock:
            active = self.active()
            if any(k.name == name for k in active):
                raise KeysChanged(f"an active key is already named {name!r}")
            if len(active) >= ACTIVE_MAX:
                raise KeysChanged(f"at most {ACTIVE_MAX} keys can be active: revoke one first")
            secret = "basalt-" + secrets.token_urlsafe(32)
            key = NamedKey("key_" + secrets.token_hex(8), name, int(time.time()), key_digest(secret.encode()), None, priority)
            self._write((*self.keys, key))
        return key, secret

    def revoke(self, key_id) -> NamedKey | None:
        """End a key: no request that arrives from now on passes with it. None for an unknown id."""
        with self.lock:
            key = next((k for k in self.keys if k.id == key_id), None)
            if key is None or key.revoked is not None:
                return key
            ended = replace(key, revoked=int(time.time()))
            self._write(tuple(ended if k is key else k for k in self.keys))
        return ended
