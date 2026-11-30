"""2.7 review round 2a: concurrent sign-ins (F-16), password change vs. sessions (F-17), throttled
password change (F-35) and the first-run password file (F-31)."""
import asyncio
import os
import stat
import sys
import threading
from datetime import timedelta

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app import auth
from app.auth import LoginThrottle, ensure_admin, hash_password, initial_password_path, reset_admin_password
from app.main import create_app, main, open_db

HDR = {"X-Requested-With": "ansipatch"}
PASSWORD = "pw-123456"


# --------------------------------------------------------------------------- F-16 in-flight slots
def test_inflight_slots_per_ip_and_overall():
    t = LoginThrottle()
    assert t.begin_attempt("ip:a") and t.begin_attempt("ip:a")
    assert not t.begin_attempt("ip:a")  # 2 per IP
    t.MAX_INFLIGHT_TOTAL = 3
    assert t.begin_attempt("ip:b")
    assert not t.begin_attempt("ip:c")  # 3 in all
    t.end_attempt("ip:a")
    assert t.begin_attempt("ip:c")
    for key in ("ip:a", "ip:b", "ip:c", "ip:c", "ip:zzz"):
        t.end_attempt(key)
    assert t._inflight == {} and t._inflight_total == 0  # never below zero, no leftovers


class _Gate:
    """verify_password replacement: blocks until released and counts the hashes really started."""

    def __init__(self):
        self.started = 0
        self.release = threading.Event()
        self.lock = threading.Lock()

    def __call__(self, password, stored):
        with self.lock:
            self.started += 1
        self.release.wait(5)
        return False


def _login_app(tmp_path, throttle):
    db = open_db(tmp_path)
    db.create_user("admin", hash_password(PASSWORD), must_change=False)
    app = FastAPI()
    app.include_router(auth.router)
    app.state.db, app.state.login_throttle = db, throttle
    return app, db


async def _burst(app, gate, clients):
    """One sign-in per (ip) in ``clients``, all at the same time; the hashes are released once every
    request is either hashing or answered."""
    async def one(ip):
        transport = httpx.ASGITransport(app=app, client=(ip, 1234))
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as c:
            return await c.post("/api/login", json={"username": "admin", "password": "wrong"})

    tasks = [asyncio.create_task(one(ip)) for ip in clients]
    for _ in range(200):  # wait until the refused ones answered and the admitted ones are hashing
        await asyncio.sleep(0.01)
        done = sum(1 for t in tasks if t.done())
        if done + gate.started == len(tasks):
            break
    gate.release.set()
    return await asyncio.gather(*tasks)


def test_parallel_logins_from_one_ip_hash_at_most_two(tmp_path, monkeypatch):
    gate = _Gate()
    monkeypatch.setattr(auth, "verify_password", gate)
    monkeypatch.setattr(auth, "FAILED_LOGIN_DELAY_S", 0)
    app, db = _login_app(tmp_path, LoginThrottle())
    try:
        answers = asyncio.run(_burst(app, gate, ["198.51.100.5"] * 25))
    finally:
        db.close()
    codes = sorted(r.status_code for r in answers)
    assert gate.started == 2 and codes == [401, 401] + [429] * 23
    busy = next(r for r in answers if r.status_code == 429)
    assert busy.headers["retry-after"] == "5" and "too many sign-ins in progress" in busy.json()["detail"]


def test_parallel_logins_global_cap(tmp_path, monkeypatch):
    gate = _Gate()
    monkeypatch.setattr(auth, "verify_password", gate)
    monkeypatch.setattr(auth, "FAILED_LOGIN_DELAY_S", 0)
    throttle = LoginThrottle()
    throttle.MAX_INFLIGHT_TOTAL = 4
    app, db = _login_app(tmp_path, throttle)
    try:
        answers = asyncio.run(_burst(app, gate, [f"10.0.1.{i}" for i in range(10)]))
    finally:
        db.close()
    assert gate.started == 4 and sorted(r.status_code for r in answers) == [401] * 4 + [429] * 6
    assert throttle._inflight_total == 0  # every slot given back


def test_lock_is_checked_again_after_the_user_delay(tmp_path, monkeypatch):
    """A sign-in that waited in the per-user delay must not hash when its IP got locked meanwhile."""
    hashed = []
    monkeypatch.setattr(auth, "verify_password", lambda p, s: hashed.append(p) or False)
    monkeypatch.setattr(auth, "FAILED_LOGIN_DELAY_S", 0)
    throttle = LoginThrottle()
    for _ in range(5):
        throttle.failure("user:admin")  # the user name is slowed down (not the IP)

    async def lock_meanwhile(seconds):
        for _ in range(5):
            throttle.failure("ip:198.51.100.7")  # other requests of the same IP failed while this one waited

    monkeypatch.setattr(auth, "_slow_down", lock_meanwhile)
    app, db = _login_app(tmp_path, throttle)

    async def go():
        transport = httpx.ASGITransport(app=app, client=("198.51.100.7", 1))
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as c:
            return await c.post("/api/login", json={"username": "admin", "password": "wrong"})

    try:
        r = asyncio.run(go())
    finally:
        db.close()
    assert r.status_code == 429 and r.headers["retry-after"] == "60" and hashed == []
    assert throttle._inflight_total == 0


# --------------------------------------------------------------------------- F-17 password vs. sessions
def test_change_password_is_atomic_and_compare_and_set(db):
    user_id = db.create_user("admin", "h1", must_change=True)
    for token in ("mine", "other1", "other2"):
        assert db.create_session(token, user_id, timedelta(hours=1))
    assert db.change_password(user_id, "h2", keep_token_hash="mine", expected_password_hash="h1") is True
    assert db.session_user("mine") and db.session_user("other1") is None and db.session_user("other2") is None
    user = db.get_user("admin")
    assert user["password_hash"] == "h2" and user["must_change"] == 0
    # a second change that verified against the OLD hash loses: nothing written, sessions kept
    assert db.change_password(user_id, "h3", keep_token_hash=None, expected_password_hash="h1") is False
    assert db.get_user("admin")["password_hash"] == "h2" and db.session_user("mine")


def test_create_session_only_while_the_checked_hash_is_stored(db):
    user_id = db.create_user("admin", "h1", must_change=False)
    assert db.create_session("t1", user_id, timedelta(hours=1), expected_password_hash="h1") is True
    db.change_password(user_id, "h2")
    assert db.create_session("t2", user_id, timedelta(hours=1), expected_password_hash="h1") is False
    assert db.session_user("t2") is None
    assert db.create_session("t3", user_id, timedelta(hours=1), expected_password_hash="h2") is True


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setitem(sys.modules, "ansible_runner", None)
    monkeypatch.setattr(auth, "FAILED_LOGIN_DELAY_S", 0)
    db = open_db(tmp_path)
    db.create_user("admin", hash_password(PASSWORD), must_change=False)
    db.close()
    with TestClient(create_app(tmp_path)) as c:
        yield c


def login(c, password=PASSWORD):
    return c.post("/api/login", json={"username": "admin", "password": password})


def test_login_overlapping_a_password_change_gets_no_session(client, monkeypatch):
    """The login read the old hash, then the password changed before its session was created."""
    db = client.app.state.db
    real_verify = auth.verify_password

    def verify_then_change(password, stored):
        ok = real_verify(password, stored)
        db.change_password(db.get_user("admin")["id"], hash_password("brand-new-pass"))
        return ok

    monkeypatch.setattr(auth, "verify_password", verify_then_change)
    r = login(client)
    assert r.status_code == 401 and "changed meanwhile" in r.json()["detail"]
    assert "set-cookie" not in r.headers
    monkeypatch.setattr(auth, "verify_password", real_verify)
    assert login(client, "brand-new-pass").status_code == 200


def test_password_change_logs_out_other_sessions(client, tmp_path):
    assert login(client).status_code == 200
    other = TestClient(client.app)
    assert login(other).status_code == 200 and other.get("/api/me").status_code == 200
    r = client.post("/api/password", json={"current_password": PASSWORD, "new_password": "brand-new-pass"}, headers=HDR)
    assert r.status_code == 200
    assert client.get("/api/me").status_code == 200 and other.get("/api/me").status_code == 401


# --------------------------------------------------------------------------- F-35 password change throttled
def test_wrong_current_password_locks_the_ip(client):
    assert login(client).status_code == 200
    body = {"current_password": "wrong", "new_password": "brand-new-pass"}
    for _ in range(5):
        r = client.post("/api/password", json=body, headers=HDR)
        assert r.status_code == 400 and r.json()["detail"] == "current password is wrong"
    r = client.post("/api/password", json={"current_password": PASSWORD, "new_password": "brand-new-pass"},
                    headers=HDR)
    assert r.status_code == 429 and r.headers["retry-after"] == "60"
    assert login(client).status_code == 429  # same IP lock as the sign-in


# --------------------------------------------------------------------------- F-31 first-run password file
def test_first_run_password_goes_to_a_file_not_the_console(db, capsys):
    password = ensure_admin(db)
    out = capsys.readouterr().out
    path = initial_password_path(db)
    assert password not in out and str(path) in out and "sudo cat" in out
    assert path.read_text(encoding="utf-8") == f"username: admin\npassword: {password}\n"
    if os.name == "posix":
        assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert ensure_admin(db) is None


def test_reset_password_cli_writes_the_file(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("ANSIPATCH_DATA_DIR", str(tmp_path))
    db = open_db(tmp_path)
    user_id = db.create_user("admin", hash_password(PASSWORD), must_change=False)
    db.create_session("tok", user_id, timedelta(hours=1))
    db.close()
    main(["reset-password"])
    out = capsys.readouterr().out
    text = (tmp_path / "initial-password.txt").read_text(encoding="utf-8")
    password = text.split("password: ")[1].strip()
    assert password and password not in out and "initial-password.txt" in out
    db = open_db(tmp_path)
    try:
        assert db.session_user("tok") is None and db.get_user("admin")["must_change"] == 1
    finally:
        db.close()


def test_password_file_is_removed_after_the_first_change(tmp_path, monkeypatch, capsys):
    monkeypatch.setitem(sys.modules, "ansible_runner", None)
    with TestClient(create_app(tmp_path)) as c:  # first start: admin + password file
        path = tmp_path / "initial-password.txt"
        password = path.read_text(encoding="utf-8").split("password: ")[1].strip()
        assert password not in capsys.readouterr().out
        assert login(c, password).status_code == 200
        r = c.post("/api/password", json={"current_password": password, "new_password": "brand-new-pass"},
                   headers=HDR)
        assert r.status_code == 200 and not path.exists()
