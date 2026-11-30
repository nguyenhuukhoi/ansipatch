"""Single-admin authentication: PBKDF2 password hashes + server-side session cookie."""
from __future__ import annotations

import asyncio
import hashlib
import hmac
import logging
import math
import os
import secrets
import threading
import time
from datetime import timedelta
from pathlib import Path

from fastapi import APIRouter, HTTPException, Request, Response
from starlette.requests import HTTPConnection

from .db import DB
from .models import LoginIn, PasswordChangeIn

log = logging.getLogger("ansipatch.auth")

COOKIE_NAME = "ansipatch_session"
SESSION_TTL = timedelta(hours=12)
PBKDF2_ITERATIONS = 390_000
FAILED_LOGIN_DELAY_S = 1.0  # every failed sign-in answers this much later (tests set it to 0)
ADMIN_USERNAME = "admin"
# Mutating API calls must carry this header: a cross-site form cannot set it (cheap CSRF guard).
CSRF_HEADER = "x-requested-with"
CSRF_VALUE = "ansipatch"
SAFE_METHODS = {"GET", "HEAD", "OPTIONS"}
# Endpoints still usable while the admin is forced to change the initial password.
PASSWORD_CHANGE_ALLOWED = {"/api/me", "/api/password", "/api/logout"}


class LoginThrottle:
    """In-memory brake on password guessing: a lock per client IP, a delay per user name.

    IP keys ("ip:<addr>"): MAX_FAILURES failed sign-ins in a row lock the key for BASE_LOCK_S
    seconds; every further lockout of the same key doubles the wait, up to MAX_LOCK_S (60 s, 120 s,
    240 s, 480 s, then 900 s).
    User keys ("user:<name>"): never locked - otherwise anybody could lock the admin out from any
    address. After MAX_FAILURES failures in a row for a name (from any IP), every sign-in with that
    name, right or wrong, first waits ``user_delay()``: USER_DELAY_BASE_S * 2^(k-5) seconds, k =
    failures in a row, at most USER_DELAY_MAX_S (2 s, 4 s, 8 s, then 10 s). At most
    MAX_DELAYED_LOGINS sign-ins wait at the same time (the others get 429), so a guesser cannot tie
    up the server's connections.
    In-flight cap (2.7, review F-16): a sign-in takes an in-flight slot BEFORE its password is
    hashed and keeps it until it is answered - at most MAX_INFLIGHT_PER_IP per client IP and
    MAX_INFLIGHT_TOTAL in all (the others get 429 at once). Without it N parallel requests from one
    IP all passed the lock check before the first failure was recorded: N hashes instead of 5.
    A successful sign-in clears its IP and user name; a key idle for FORGET_AFTER_S is forgotten.
    State lives in the process: a service restart clears it (see docs/SECURITY.md)."""

    MAX_FAILURES = 5
    BASE_LOCK_S = 60
    MAX_LOCK_S = 15 * 60
    USER_DELAY_BASE_S = 2
    USER_DELAY_MAX_S = 10
    MAX_DELAYED_LOGINS = 20
    MAX_INFLIGHT_PER_IP = 2
    MAX_INFLIGHT_TOTAL = 20
    BUSY_RETRY_AFTER_S = 5
    LOCKING_PREFIX = "ip:"  # only these keys lock
    FORGET_AFTER_S = 60 * 60
    MAX_KEYS = 10_000  # a spray of random user names cannot grow the table without bound

    def __init__(self, clock=time.monotonic) -> None:
        self._clock = clock
        self._mutex = threading.Lock()
        self._keys: dict[str, dict] = {}  # key -> {failures, lockouts, locked_until, seen}
        self._delayed = 0  # sign-ins waiting in user_delay right now
        self._inflight: dict[str, int] = {}  # ip key -> sign-ins being processed now
        self._inflight_total = 0

    @staticmethod
    def keys(ip: str, username: str) -> tuple[str, str]:
        return f"ip:{ip}", f"user:{username.strip().lower()}"

    def _prune(self, now: float) -> None:
        for k in [k for k, v in self._keys.items() if now - v["seen"] > self.FORGET_AFTER_S and v["locked_until"] <= now]:
            del self._keys[k]
        if len(self._keys) > self.MAX_KEYS:  # drop the longest-idle entries that are not locked
            idle = sorted((v["seen"], k) for k, v in self._keys.items() if v["locked_until"] <= now)
            for _, k in idle[: len(self._keys) - self.MAX_KEYS]:
                del self._keys[k]

    def retry_after(self, *keys: str) -> int:
        """Seconds until every given key may try again (0 = none is locked)."""
        now = self._clock()
        with self._mutex:
            waits = [self._keys[k]["locked_until"] - now for k in keys if k in self._keys]
        return max([0] + [math.ceil(w) for w in waits if w > 0])

    def failure(self, *keys: str) -> int:
        """Record a failed sign-in; returns the lock (seconds) it started on an IP key, 0 when none.
        User keys only count their failures in a row (see user_delay)."""
        now = self._clock()
        started = 0
        with self._mutex:
            for k in keys:
                st = self._keys.setdefault(k, {"failures": 0, "lockouts": 0, "locked_until": 0.0, "seen": now})
                st["seen"] = now
                st["failures"] += 1
                if k.startswith(self.LOCKING_PREFIX) and st["failures"] >= self.MAX_FAILURES:
                    lock = min(self.BASE_LOCK_S * 2 ** st["lockouts"], self.MAX_LOCK_S)
                    st.update(failures=0, lockouts=st["lockouts"] + 1, locked_until=now + lock)
                    started = max(started, lock)
            self._prune(now)
        return started

    def user_delay(self, key: str) -> int:
        """Seconds a sign-in for this user key waits before its password is checked (0 = none)."""
        with self._mutex:
            st = self._keys.get(key)
            failures = st["failures"] if st else 0
        if failures < self.MAX_FAILURES:
            return 0
        exponent = min(failures - self.MAX_FAILURES, 16)  # 2^16 * 2 s is far above any sane maximum
        return min(self.USER_DELAY_BASE_S * 2 ** exponent, self.USER_DELAY_MAX_S)

    def begin_delay(self) -> bool:
        """Take one of the MAX_DELAYED_LOGINS waiting slots; False = all taken (answer 429)."""
        with self._mutex:
            if self._delayed >= self.MAX_DELAYED_LOGINS:
                return False
            self._delayed += 1
            return True

    def end_delay(self) -> None:
        with self._mutex:
            self._delayed = max(0, self._delayed - 1)

    def begin_attempt(self, ip_key: str) -> bool:
        """Take an in-flight slot for one sign-in of this IP key; False = too many in progress (429)."""
        with self._mutex:
            if (self._inflight.get(ip_key, 0) >= self.MAX_INFLIGHT_PER_IP
                    or self._inflight_total >= self.MAX_INFLIGHT_TOTAL):
                return False
            self._inflight[ip_key] = self._inflight.get(ip_key, 0) + 1
            self._inflight_total += 1
            return True

    def end_attempt(self, ip_key: str) -> None:
        with self._mutex:
            left = self._inflight.get(ip_key, 0) - 1
            if left > 0:
                self._inflight[ip_key] = left
            else:
                self._inflight.pop(ip_key, None)
            self._inflight_total = max(0, self._inflight_total - 1)

    def success(self, *keys: str) -> None:
        with self._mutex:
            for k in keys:
                self._keys.pop(k, None)


def hash_password(password: str) -> str:
    salt = secrets.token_bytes(16)
    digest = hashlib.pbkdf2_hmac("sha256", password.encode(), salt, PBKDF2_ITERATIONS)
    return f"pbkdf2_sha256${PBKDF2_ITERATIONS}${salt.hex()}${digest.hex()}"


def verify_password(password: str, stored: str) -> bool:
    try:
        algo, iterations, salt_hex, digest_hex = stored.split("$")
        if algo != "pbkdf2_sha256":
            return False
        digest = hashlib.pbkdf2_hmac("sha256", password.encode(), bytes.fromhex(salt_hex), int(iterations))
    except (ValueError, TypeError):
        return False
    return hmac.compare_digest(digest.hex(), digest_hex)


def _token_hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


INITIAL_PASSWORD_FILE = "initial-password.txt"


def initial_password_path(db: DB) -> Path:
    """<data dir>/initial-password.txt: the data dir is the directory of the database file."""
    return Path(db.path).resolve().parent / INITIAL_PASSWORD_FILE


def _write_initial_password(path: Path, password: str) -> None:
    """Write the one-time password to a 0600 file (review F-31: never to stdout/journald)."""
    fd = os.open(str(path), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        fh.write(f"username: {ADMIN_USERNAME}\npassword: {password}\n")
    try:
        os.chmod(path, 0o600)  # an older file keeps its mode with O_CREAT
    except OSError:
        pass


def _announce_password(path: Path, reason: str) -> None:
    """Console message (journald under systemd): WHERE the password is, never the password itself."""
    banner = "=" * 64
    msg = (f"\n{banner}\n AnsiPatch {reason}\n   username: {ADMIN_USERNAME}\n"
           f"   password: in {path} (mode 0600)\n"
           f" Read it with: sudo cat {path}\n"
           f" Sign in and change it - the file is deleted after the change.\n{banner}\n")
    print(msg, flush=True)


def remove_initial_password(db: DB) -> None:
    path = initial_password_path(db)
    try:
        path.unlink()
    except FileNotFoundError:
        pass
    except OSError as exc:
        log.warning("cannot remove %s: %s", path, exc)


def ensure_admin(db: DB) -> str | None:
    """Create the admin user on first run. Returns the generated password (or None); the console only
    says which file holds it."""
    if db.count_users() > 0:
        return None
    password = secrets.token_urlsafe(12)
    db.create_user(ADMIN_USERNAME, hash_password(password), must_change=True)
    path = initial_password_path(db)
    _write_initial_password(path, password)
    _announce_password(path, "first run: admin account created")
    return password


def reset_admin_password(db: DB) -> str:
    password = secrets.token_urlsafe(12)
    user = db.get_user(ADMIN_USERNAME)
    if user:
        db.change_password(user["id"], hash_password(password), must_change=True)  # + every session gone
    else:
        db.create_user(ADMIN_USERNAME, hash_password(password), must_change=True)
    path = initial_password_path(db)
    _write_initial_password(path, password)
    _announce_password(path, "admin password reset")
    return password


def user_from_connection(conn: HTTPConnection) -> dict | None:
    token = conn.cookies.get(COOKIE_NAME)
    if not token:
        return None
    return conn.app.state.db.session_user(_token_hash(token))


def require_user(request: Request) -> dict:
    """Router dependency guarding every /api endpoint except login."""
    user = user_from_connection(request)
    if not user:
        raise HTTPException(401, "not authenticated")
    if request.method not in SAFE_METHODS and request.headers.get(CSRF_HEADER) != CSRF_VALUE:
        raise HTTPException(403, "missing X-Requested-With header")
    if user["must_change"] and request.url.path not in PASSWORD_CHANGE_ALLOWED:
        raise HTTPException(403, "password change required")
    return user


def is_https(request: Request) -> bool:
    """The browser talks TLS: to uvicorn directly, or to a reverse proxy that says so in
    X-Forwarded-Proto. (uvicorn already rewrites the scheme for proxies in --forwarded-allow-ips;
    the header check also covers a proxy outside that list. A forged header can only make the
    sender's own cookie Secure, i.e. break its own plain-HTTP session.)"""
    forwarded = request.headers.get("x-forwarded-proto", "").split(",")[0].strip().lower()
    return request.url.scheme == "https" or forwarded == "https"


def _client_ip(request: Request) -> str:
    return request.client.host if request.client else "?"


async def _slow_down(seconds: float) -> None:
    """asyncio.sleep, behind a name the tests can replace."""
    await asyncio.sleep(seconds)


def _refuse_if_locked(throttle: LoginThrottle, ip_key: str, username: str, ip: str) -> None:
    wait = throttle.retry_after(ip_key)
    if wait:  # this client is locked: the password is not even checked
        log.warning("login refused for %r from %s: locked for another %d s", username, ip, wait)
        raise HTTPException(429, f"too many failed sign-ins - try again in {wait} s", headers={"Retry-After": str(wait)})


def _busy(throttle: LoginThrottle) -> None:
    retry = str(throttle.BUSY_RETRY_AFTER_S)
    raise HTTPException(429, f"too many sign-ins in progress - try again in {retry} s", headers={"Retry-After": retry})


router = APIRouter(prefix="/api", tags=["auth"])


@router.post("/login")
async def login(body: LoginIn, request: Request, response: Response) -> dict:
    db: DB = request.app.state.db
    throttle: LoginThrottle = request.app.state.login_throttle
    ip = _client_ip(request)
    keys = throttle.keys(ip, body.username)
    ip_key, user_key = keys
    _refuse_if_locked(throttle, ip_key, body.username, ip)
    if not throttle.begin_attempt(ip_key):  # review F-16: bounded hashing work per IP and overall
        log.warning("login refused for %r from %s: too many sign-ins in progress", body.username, ip)
        _busy(throttle)
    try:
        delay = throttle.user_delay(user_key)
        if delay:  # this user name was guessed at: slow down, never lock (anyone could lock admin out)
            if not throttle.begin_delay():
                log.warning("login refused for %r from %s: too many slowed sign-ins in progress", body.username, ip)
                _busy(throttle)
            try:
                await _slow_down(delay)
            finally:
                throttle.end_delay()
            log.warning("slowed login for %r from %s: waited %d s", body.username, ip, delay)
            _refuse_if_locked(throttle, ip_key, body.username, ip)  # locked while this one waited
        user = await asyncio.to_thread(db.get_user, body.username)
        ok = user is not None and await asyncio.to_thread(verify_password, body.password, user["password_hash"])
        if not ok:
            lock = throttle.failure(*keys)
            log.warning("failed login for %r from %s%s", body.username, ip, f" - locked for {lock} s" if lock else "")
            await asyncio.sleep(FAILED_LOGIN_DELAY_S)  # slow down guessing (the slot is still held)
            raise HTTPException(401, "invalid username or password")
        throttle.success(*keys)
        token = secrets.token_urlsafe(32)
        # review F-17: only while the password checked above is still the stored one
        created = await asyncio.to_thread(db.create_session, _token_hash(token), user["id"], SESSION_TTL,
                                          user["password_hash"])
    finally:
        throttle.end_attempt(ip_key)
    if not created:
        log.warning("login %r from %s refused: the password was changed while signing in", user["username"], ip)
        raise HTTPException(401, "the password was changed meanwhile - sign in again")
    log.info("login %r from %s", user["username"], ip)
    response.set_cookie(
        COOKIE_NAME, token, max_age=int(SESSION_TTL.total_seconds()), httponly=True, samesite="lax",
        secure=is_https(request), path="/",
    )
    return {"username": user["username"], "must_change": bool(user["must_change"])}


@router.post("/logout")
def logout(request: Request, response: Response) -> dict:
    token = request.cookies.get(COOKIE_NAME)
    if token:
        request.app.state.db.delete_session(_token_hash(token))
    response.delete_cookie(COOKIE_NAME, path="/", httponly=True, samesite="lax", secure=is_https(request))
    return {"ok": True}


@router.get("/me")
def me(request: Request) -> dict:
    user = user_from_connection(request)
    if not user:
        raise HTTPException(401, "not authenticated")
    return {"username": user["username"], "must_change": bool(user["must_change"])}


@router.post("/password")
def change_password(body: PasswordChangeIn, request: Request) -> dict:
    """A wrong current password counts as a failed sign-in of the client IP (review F-35): 5 in a row
    lock the IP (429 with Retry-After, the same lock as /api/login)."""
    user = require_user(request)
    db: DB = request.app.state.db
    throttle: LoginThrottle = request.app.state.login_throttle
    ip = _client_ip(request)
    ip_key = throttle.keys(ip, user["username"])[0]
    wait = throttle.retry_after(ip_key)
    if wait:
        log.warning("password change refused for %r from %s: locked for another %d s", user["username"], ip, wait)
        raise HTTPException(429, f"too many failed attempts - try again in {wait} s", headers={"Retry-After": str(wait)})
    full = db.get_user(user["username"])
    if not verify_password(body.current_password, full["password_hash"]):
        lock = throttle.failure(ip_key)
        log.warning("password change for %r from %s: wrong current password%s", full["username"], ip,
                    f" - locked for {lock} s" if lock else "")
        raise HTTPException(400, "current password is wrong")
    if body.new_password == body.current_password:
        raise HTTPException(400, "new password must differ from the current one")
    if body.new_password.strip().lower() == full["username"].lower():
        raise HTTPException(400, "new password must not be the user name")
    token = request.cookies.get(COOKIE_NAME, "")
    # review F-17: new hash + other sessions logged out in one transaction, only if nobody changed it meanwhile
    if not db.change_password(full["id"], hash_password(body.new_password), keep_token_hash=_token_hash(token),
                              must_change=False, expected_password_hash=full["password_hash"]):
        raise HTTPException(409, "the password was changed meanwhile - sign in again")
    if full["must_change"]:
        remove_initial_password(db)  # the one-time password is spent (review F-31)
    log.info("password changed for %r from %s", full["username"], ip)
    return {"ok": True}
