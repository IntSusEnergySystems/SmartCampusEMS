"""Who may give orders on the pages of a local site: accounts, sessions, and the checks
on where a request comes from (docs/local_site.md, "Login").

Reading needs no login. The accounts are in ``data/web_accounts.json`` (mode 600), one
scrypt hash each, made with:

    python3 -m smartcampus_ems.status_page --add-account <name>
"""

from __future__ import annotations

import base64
import getpass
import hashlib
import hmac
import json
import logging
import os
import re
import secrets
import threading
import time
from collections.abc import Mapping
from http.cookies import CookieError, SimpleCookie
from pathlib import Path

log = logging.getLogger("smartcampus_ems.status_page")

COOKIE = "ems_session"
SESSION_S = 30 * 86400
MAX_SESSIONS = 200
MIN_PASSWORD = 10
MAX_PASSWORD = 200
# Wrong passwords in a row before a wait, which doubles each time up to the last value.
FREE_TRIES = 5
MAX_WAIT_S = 300
LOCAL_NAMES = ("127.0.0.1", "localhost")
_N, _R, _P = 2 ** 14, 8, 1                      # 16 MB and some 50 ms per attempt


class LoginRefused(Exception):
    """The text is for the person at the page."""


def _scrypt(password: str, salt: bytes) -> bytes:
    return hashlib.scrypt(password.encode(), salt=salt, n=_N, r=_R, p=_P, dklen=32)


def make_hash(password: str) -> str:
    salt = secrets.token_bytes(16)
    return "scrypt$" + "$".join(base64.b64encode(b).decode() for b in (salt, _scrypt(password, salt)))


def check_hash(password: str, stored: str) -> bool:
    _, salt, digest = stored.split("$")
    return hmac.compare_digest(_scrypt(password, base64.b64decode(salt)), base64.b64decode(digest))


class Accounts:
    """The file is read again at each use: a change needs no restart."""

    def __init__(self, root: Path) -> None:
        self.path = root / "data" / "web_accounts.json"

    def all(self) -> dict[str, str]:
        try:
            return dict(json.loads(self.path.read_text(encoding="utf-8")))
        except FileNotFoundError:
            return {}

    def _save(self, accounts: dict[str, str]) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        tmp.unlink(missing_ok=True)
        with os.fdopen(os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w", encoding="utf-8") as fh:
            json.dump(accounts, fh, indent=1)
        os.replace(tmp, self.path)

    def add(self, name: str, password: str) -> None:
        if not re.fullmatch(r"[a-z0-9._-]{1,40}", name):
            raise ValueError("a name has small letters, digits, « . », « _ » or « - »")
        if not MIN_PASSWORD <= len(password) <= MAX_PASSWORD:
            raise ValueError(f"a password has {MIN_PASSWORD} to {MAX_PASSWORD} characters")
        self._save(self.all() | {name: make_hash(password)})

    def remove(self, name: str) -> None:
        accounts = self.all()
        if name not in accounts:
            raise ValueError(f"no account {name!r}")
        del accounts[name]
        self._save(accounts)


class Origin:
    """Where a request comes from, and whether an order may come from there.

    Any web site open in the same browser could try to send orders here. The header needs
    our agreement across sites (never given), the origin must be ours, and the name used
    must be one of ours: a foreign name made to point here is refused.
    """

    def __init__(self, headers: Mapping[str, str], public_names: tuple[str, ...]) -> None:
        host = (headers.get("Host") or "").lower()
        name = host.split(":")[0]
        self.public = name in public_names
        # The port may differ (SSH tunnel). A proxy that hides the name used by the
        # visitor would make everybody look local.
        local = name in LOCAL_NAMES and not headers.get("X-Forwarded-For")
        origin = headers.get("Origin")
        self.trusted = (
            headers.get("X-Requested-With") == "XMLHttpRequest" and (local or self.public)
            and origin in (None, f"https://{host}" if self.public else f"http://{host}"))


class Login:
    def __init__(self, root: Path) -> None:
        self.accounts = Accounts(root)
        self._sessions: dict[str, tuple[str, str, float]] = {}      # token -> name, hash, end
        self._failures: dict[bool, tuple[int, float]] = {}          # public -> count, wait until
        self._lock = threading.Lock()
        self._dummy = make_hash(secrets.token_hex())

    def needed(self, public: bool) -> bool:
        """Always from outside; on this computer, as soon as there is an account."""
        return public or bool(self.accounts.all())

    def open(self, name: str, password: str, public: bool) -> str:
        """A new session; its token. One attempt at a time, for the memory scrypt takes.
        Attempts from outside never lock out the person on the computer itself."""
        with self._lock:
            count, until = self._failures.get(public, (0, 0.0))
            wait = until - time.monotonic()
            if wait > 0:
                raise LoginRefused(f"trop d'essais : attendre {wait:.0f} s")
            stored = self.accounts.all().get(name)
            # As long for an unknown name as for a wrong password.
            if not check_hash(password[:MAX_PASSWORD], stored or self._dummy) or stored is None:
                count += 1
                wait = min(MAX_WAIT_S, 2.0 ** (count - FREE_TRIES + 1)) if count >= FREE_TRIES else 0.0
                self._failures[public] = (count, time.monotonic() + wait)
                log.warning("login refused (%d in a row)", count)
                raise LoginRefused("nom ou mot de passe incorrect")
            self._failures.pop(public, None)
            now = time.time()
            self._sessions = {t: s for t, s in self._sessions.items() if s[2] > now}
            while len(self._sessions) >= MAX_SESSIONS:
                del self._sessions[next(iter(self._sessions))]
            token = secrets.token_urlsafe(32)
            self._sessions[token] = (name, stored, now + SESSION_S)
            log.info("login of %s", name)
            return token

    def close(self, headers: Mapping[str, str]) -> None:
        with self._lock:
            self._sessions.pop(self._token(headers), None)

    def name(self, headers: Mapping[str, str]) -> str | None:
        """Who is logged in. A removed account, or a new password, ends its sessions."""
        name, stored, end = self._sessions.get(self._token(headers), ("", "", 0.0))
        return name if end > time.time() and self.accounts.all().get(name) == stored else None

    @staticmethod
    def _token(headers: Mapping[str, str]) -> str:
        try:
            morsel = SimpleCookie(headers.get("Cookie") or "").get(COOKIE)
        except CookieError:
            return ""
        return morsel.value if morsel else ""

    @staticmethod
    def cookie(token: str, public: bool) -> str:
        """Empty token: forget it."""
        return (f"{COOKIE}={token}; Path=/; HttpOnly; SameSite=Strict; Max-Age={SESSION_S if token else 0}"
                + ("; Secure" if public else ""))


def manage(root: Path, add: str | None, remove: str | None) -> int:
    """The two command line actions; the password is asked, never an argument."""
    accounts = Accounts(root)
    try:
        if remove:
            accounts.remove(remove)
            print(f"account {remove} removed")
        if add:
            password = getpass.getpass(f"password of {add}: ")
            if password != getpass.getpass("again: "):
                raise ValueError("the two passwords differ")
            accounts.add(add, password)
            print(f"account {add} saved in {accounts.path}; it must belong to the user of the page service")
    except (OSError, ValueError) as exc:
        print(f"nothing changed: {exc}")
        return 1
    return 0
