"""2.4 web-layer hardening: security headers, login throttle, Secure cookie, auth on every mutating
route, OPTIONS/HEAD, /openapi.json, static path traversal and a CSP-clean frontend."""
import re
import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app import auth
from app.auth import LoginThrottle, hash_password
from app.main import CONTENT_SECURITY_POLICY, create_app, open_db

ROOT = Path(__file__).resolve().parent.parent
HDR = {"X-Requested-With": "ansipatch"}
PASSWORD = "pw-123456"
EXPECTED_HEADERS = {
    "content-security-policy": (
        "default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data:; font-src 'self'; "
        "connect-src 'self'; object-src 'none'; base-uri 'self'; form-action 'self'; frame-ancestors 'none'"),
    "x-content-type-options": "nosniff",
    "x-frame-options": "DENY",
    "referrer-policy": "same-origin",
    "permissions-policy": "camera=(), microphone=(), geolocation=()",
}


class Clock:
    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setitem(sys.modules, "ansible_runner", None)
    monkeypatch.setattr(auth, "FAILED_LOGIN_DELAY_S", 0)
    waits = []

    async def record_wait(seconds):  # the per-user slow-down, without really sleeping
        waits.append(seconds)

    monkeypatch.setattr(auth, "_slow_down", record_wait)
    db = open_db(tmp_path)
    db.create_user("admin", hash_password(PASSWORD), must_change=False)
    db.create_user("operator1", hash_password(PASSWORD), must_change=False)
    db.close()
    with TestClient(create_app(tmp_path)) as c:
        c.clock = Clock()
        c.waits = waits
        c.app.state.login_throttle = LoginThrottle(clock=c.clock)
        yield c


def login(c, password=PASSWORD, username="admin", **kw):
    return c.post("/api/login", json={"username": username, "password": password}, **kw)


# --------------------------------------------------------------------------- headers
def test_security_headers_on_every_kind_of_response(client):
    assert CONTENT_SECURITY_POLICY == EXPECTED_HEADERS["content-security-policy"]
    responses = {
        "/": client.get("/"),
        "/static/app.js": client.get("/static/app.js"),
        "/static/style.css": client.get("/static/style.css"),
        "/static/missing.js": client.get("/static/missing.js"),
        "/api/me (401)": client.get("/api/me"),
        "/api/login (401)": login(client, "wrong"),
        "/api/nope (404)": client.get("/api/nope"),
    }
    for name, r in responses.items():
        for header, value in EXPECTED_HEADERS.items():
            assert r.headers.get(header) == value, (name, header)
    # the API is never cached; UI and static files are revalidated (ETag), not forbidden
    assert responses["/api/me (401)"].headers["cache-control"] == "no-store"
    assert responses["/api/login (401)"].headers["cache-control"] == "no-store"
    assert responses["/"].headers["cache-control"] == "no-cache"
    assert responses["/static/app.js"].headers["cache-control"] == "no-cache"
    assert login(client).status_code == 200
    for path in ("/api/dashboard", "/api/hosts", "/api/settings"):
        r = client.get(path)
        assert r.status_code == 200 and r.headers["cache-control"] == "no-store", path
        assert r.headers["x-frame-options"] == "DENY", path


def test_websocket_passes_through_the_middleware(client):
    from starlette.websockets import WebSocketDisconnect

    assert login(client).status_code == 200
    with pytest.raises(WebSocketDisconnect) as exc:  # unknown job: the endpoint itself answers 4404
        with client.websocket_connect("/ws/jobs/999999") as ws:
            ws.receive_json()
    assert exc.value.code == 4404


# --------------------------------------------------------------------------- /openapi.json
def test_openapi_schema_requires_login(client):
    assert client.get("/openapi.json").status_code == 401
    assert client.get("/docs").status_code == 404 and client.get("/redoc").status_code == 404
    assert login(client).status_code == 200
    r = client.get("/openapi.json")
    assert r.status_code == 200 and "/api/hosts" in r.json()["paths"]
    assert r.headers["cache-control"] == "no-store"


# --------------------------------------------------------------------------- login throttle
def test_throttle_locks_after_five_failures_and_backs_off_exponentially():
    clock = Clock()
    t = LoginThrottle(clock=clock)
    keys = t.keys("198.51.100.9", "Admin ")
    assert keys == ("ip:198.51.100.9", "user:admin")
    expected = [60, 120, 240, 480, 900, 900]
    for lock in expected:
        for _ in range(4):
            assert t.failure(*keys) == 0
        assert t.retry_after(*keys) == 0
        assert t.failure(*keys) == lock  # 5th failure in a row starts the lock
        assert t.retry_after(*keys) == lock
        clock.now += lock - 1
        assert t.retry_after(*keys) == 1
        clock.now += 1
        assert t.retry_after(*keys) == 0
    t.success(*keys)  # a good sign-in forgets everything: next lock is 60 s again
    for _ in range(5):
        t.failure(*keys)
    assert t.retry_after(*keys) == 60
    assert t.retry_after("ip:198.51.100.9") == 60 and t.retry_after("user:admin") == 0  # only the IP locks


def test_user_key_is_delayed_never_locked():
    clock = Clock()
    t = LoginThrottle(clock=clock)
    delays = []
    for _ in range(12):
        delays.append(t.user_delay("user:admin"))
        assert t.failure("user:admin") == 0  # never a lock
        assert t.retry_after("user:admin") == 0
    # k = failures in a row before the attempt: 0-4 none, then 2 s * 2^(k-5) capped at 10 s
    assert delays == [0, 0, 0, 0, 0, 2, 4, 8, 10, 10, 10, 10]
    assert t.user_delay("user:other") == 0
    t.success("user:admin")
    assert t.user_delay("user:admin") == 0
    for _ in range(500):  # a long guessing run stays capped (no overflow)
        t.failure("user:admin")
    assert t.user_delay("user:admin") == LoginThrottle.USER_DELAY_MAX_S
    clock.now += LoginThrottle.FORGET_AFTER_S + 1
    t.failure("user:x")  # prunes idle keys
    assert t.user_delay("user:admin") == 0


def test_delay_slots_are_limited():
    t = LoginThrottle()
    t.MAX_DELAYED_LOGINS = 2
    assert t.begin_delay() and t.begin_delay()
    assert not t.begin_delay()
    t.end_delay()
    assert t.begin_delay()
    t.end_delay(), t.end_delay(), t.end_delay()  # never below zero
    assert t._delayed == 0


def test_throttle_forgets_idle_keys_and_caps_its_size():
    clock = Clock()
    t = LoginThrottle(clock=clock)
    t.MAX_KEYS = 3
    for i in range(3):
        t.failure(f"user:u{i}")
    clock.now += 10
    t.failure("user:u3")  # 4 keys > MAX_KEYS: the longest idle one goes
    assert "user:u0" not in t._keys and len(t._keys) == 3
    clock.now += LoginThrottle.FORGET_AFTER_S + 1
    t.failure("user:new")
    assert set(t._keys) == {"user:new"}


def test_login_user_name_is_delayed_never_locked(client):
    """2.5: 5 failures for 'admin' (from any IP) no longer lock admin out - they slow it down."""
    throttle = client.app.state.login_throttle
    for _ in range(5):
        assert login(client, "wrong").status_code == 401
    assert client.waits == []
    r = login(client)  # this client IP is locked (5 failures), the password is not checked
    assert r.status_code == 429 and r.headers["retry-after"] == "60"
    assert "try again in 60 s" in r.json()["detail"]
    throttle.success("ip:testclient")  # as from another client: the user name alone never refuses
    for expected in (2, 4, 8, 10):
        assert login(client, "wrong").status_code == 401  # waited first, then checked
        assert client.waits[-1] == expected
    assert login(client).status_code == 200  # the right password still works after the wait
    assert client.waits == [2, 4, 8, 10, 10]
    # success reset the counters: no wait any more
    assert login(client, "wrong").status_code == 401
    assert login(client).status_code == 200
    assert client.waits == [2, 4, 8, 10, 10]


def test_login_too_many_delayed_sign_ins(client):
    throttle = client.app.state.login_throttle
    for _ in range(5):
        login(client, "wrong", username="operator1")
    throttle.success("ip:testclient")
    throttle.MAX_DELAYED_LOGINS = 0  # every waiting slot taken
    r = login(client, username="operator1")
    assert r.status_code == 429 and r.headers["retry-after"] == "5"
    assert "too many sign-ins in progress" in r.json()["detail"]
    assert client.waits == []
    assert login(client).status_code == 200  # admin had no failure: no wait, no slot needed


def test_login_rate_limit_per_client_ip(client):
    for i in range(5):  # five different (unknown) user names from the same client
        assert login(client, "wrong", username=f"guess{i}").status_code == 401
    r = login(client)  # admin itself never failed, but this IP is locked
    assert r.status_code == 429 and int(r.headers["retry-after"]) == 60
    client.clock.now += 60
    assert login(client).status_code == 200


def test_login_lock_grows_on_repeat(client):
    for _ in range(5):
        login(client, "wrong")
    client.clock.now += 60
    for _ in range(5):
        assert login(client, "wrong").status_code == 401
    assert login(client).headers["retry-after"] == "120"


def test_login_attempts_are_logged(client, caplog):
    # the app logger "ansipatch" does not propagate to the root logger: listen on auth.log itself
    auth.log.addHandler(caplog.handler)
    caplog.set_level("INFO", logger="ansipatch.auth")
    try:
        login(client, "wrong")
        login(client)
        for _ in range(5):
            login(client, "wrong", username="operator1")
        client.app.state.login_throttle.success("ip:testclient")
        login(client, username="operator1")
    finally:
        auth.log.removeHandler(caplog.handler)
    text = caplog.text
    assert "failed login for 'admin' from testclient" in text and "login 'admin' from testclient" in text
    assert "failed login for 'operator1' from testclient - locked for 60 s" in text  # the IP lock
    assert "slowed login for 'operator1' from testclient: waited 2 s" in text


# --------------------------------------------------------------------------- cookie
def test_session_cookie_flags_and_secure_behind_tls(client):
    r = login(client)
    cookie = r.headers["set-cookie"].lower()
    assert "httponly" in cookie and "samesite=lax" in cookie and "secure" not in cookie
    r = login(client, headers={"X-Forwarded-Proto": "https"})
    assert "; secure" in r.headers["set-cookie"].lower()
    r = login(client, headers={"X-Forwarded-Proto": "https, http"})  # first hop counts
    assert "; secure" in r.headers["set-cookie"].lower()
    out = client.post("/api/logout", headers={**HDR, "X-Forwarded-Proto": "https"})
    assert "; secure" in out.headers["set-cookie"].lower() and "max-age=0" in out.headers["set-cookie"].lower()


def test_session_cookie_secure_on_direct_https(tmp_path, monkeypatch):
    monkeypatch.setitem(sys.modules, "ansible_runner", None)
    db = open_db(tmp_path)
    db.create_user("admin", hash_password(PASSWORD), must_change=False)
    db.close()
    with TestClient(create_app(tmp_path), base_url="https://testserver") as c:
        r = login(c)
        assert r.status_code == 200 and "; secure" in r.headers["set-cookie"].lower()


# --------------------------------------------------------------------------- password
def test_new_password_must_not_equal_user_name(client):
    assert login(client, username="operator1").status_code == 200
    for bad in ("operator1", "Operator1", " OPERATOR1 "):
        r = client.post("/api/password", json={"current_password": PASSWORD, "new_password": bad}, headers=HDR)
        assert r.status_code == 400 and r.json()["detail"] == "new password must not be the user name", bad
    r = client.post("/api/password", json={"current_password": PASSWORD, "new_password": "short"}, headers=HDR)
    assert r.status_code == 422  # minimum stays 8 characters
    r = client.post("/api/password", json={"current_password": PASSWORD, "new_password": "operator1-x"}, headers=HDR)
    assert r.status_code == 200


# --------------------------------------------------------------------------- routes
UNGUARDED = {"/api/login", "/api/logout", "/api/password"}  # password: require_user() inside the handler


def _concrete(path):
    return re.sub(r"\{[^}]+\}", "1", path)


def _api_operations(app):
    """(METHOD, path) of every /api operation, from the schema (FastAPI-version independent)."""
    return [(m.upper(), p) for p, ops in app.openapi()["paths"].items() if p.startswith("/api/") for m in ops]


def test_every_api_route_requires_login_and_mutations_need_csrf(client):
    ops = _api_operations(client.app)
    mutating = [(m, p) for m, p in ops if m in ("POST", "PUT", "PATCH", "DELETE") and p not in UNGUARDED]
    assert len(mutating) >= 15 and len(ops) >= 30
    # anonymous: 401 for every route (password: covered by test_api::test_auth_flow, body validated first)
    for method, path in ops:
        if path in UNGUARDED:
            continue
        r = client.request(method, _concrete(path), json={} if method != "GET" else None, headers=HDR)
        assert r.status_code == 401, (method, path, r.status_code)
    assert login(client).status_code == 200
    for method, path in mutating:  # signed in, no X-Requested-With: 403 before validation or any work
        r = client.request(method, _concrete(path), json={})
        assert r.status_code == 403 and "X-Requested-With" in r.json()["detail"], (method, path, r.status_code)


def test_options_and_head_do_not_bypass_auth(client):
    # CSRF exempts HEAD/OPTIONS (safe methods): no API route may answer them
    assert not [op for op in _api_operations(client.app) if op[0] in ("HEAD", "OPTIONS")]
    for path in ("/api/hosts", "/api/settings", "/api/jobs", "/api/hosts/1", "/api/jobs/1/cancel"):
        for method in ("OPTIONS", "HEAD"):
            r = client.request(method, path)
            assert r.status_code in (401, 405), (method, path, r.status_code)
            assert not r.content or b"ssh" not in r.content
    assert login(client).status_code == 200
    for method in ("OPTIONS", "HEAD"):
        r = client.request(method, "/api/hosts", headers=HDR)
        assert r.status_code == 405, method
        r = client.request(method, "/api/jobs/1/cancel")  # a mutating route, without CSRF header
        assert r.status_code == 405, method


def test_static_path_traversal_is_refused(client):
    for path in ("/static/../app/db.py", "/static/%2e%2e/app/db.py", "/static/..%2fapp%2fdb.py",
                 "/static/%2e%2e%2fapp%2fdb.py", "/static/..%5capp%5cdb.py", "/static/....//app/db.py",
                 "/static/%2e%2e/data/ansipatch.db"):
        r = client.get(path)
        assert r.status_code == 404, (path, r.status_code)
        assert b"CREATE TABLE" not in r.content and b"SQLite format" not in r.content, path
        assert r.headers["x-content-type-options"] == "nosniff", path


# --------------------------------------------------------------------------- CSP-clean frontend
def test_frontend_is_csp_clean():
    js = (ROOT / "static" / "app.js").read_text(encoding="utf-8")
    html = (ROOT / "static" / "index.html").read_text(encoding="utf-8")
    code = re.sub(r"^\s*//.*$", "", js, flags=re.M)  # comments may name the forbidden APIs
    forbidden = {
        "setAttribute style": r"setAttribute\(\s*['\"]style['\"]",
        "innerHTML": r"\.innerHTML\b", "outerHTML": r"\.outerHTML\b", "insertAdjacentHTML": r"insertAdjacentHTML",
        "document.write": r"document\.write", "eval": r"\beval\(", "new Function": r"new\s+Function\b",
        "javascript: URL": r"javascript:", "string setTimeout": r"setTimeout\(\s*['\"`]",
        "style attribute via h()": r"\bstyle:\s*['\"`]",
    }
    for name, pattern in forbidden.items():
        assert not re.search(pattern, code), name
    # index.html: external scripts and stylesheets only
    assert not re.search(r"<script(?![^>]*\bsrc=)", html), "inline <script>"
    assert "<style" not in html and not re.search(r"\sstyle=", html) and not re.search(r"\son[a-z]+=", html)
    assert '<link rel="stylesheet" href="/static/style.css' in html


def test_frontend_keeps_reviewer_hooks():
    """DOM hooks the reviewer's UI scripts use (selectors must keep their meaning)."""
    js = (ROOT / "static" / "app.js").read_text(encoding="utf-8")
    css = (ROOT / "static" / "style.css").read_text(encoding="utf-8")
    for cls in ("tiles", "tile", "label", "page-head", "toolbar", "sticky-list", "panel", "modal", "modal-foot",
                "err-text", "toast", "console", "ln", "kv", "badge", "rb-host", "chips-pick", "pick-list",
                "page-size", "cell-err", "sidebar-foot"):
        assert re.search(rf"[\"` ]{cls}[\"` ]", js) or f'"{cls}"' in js, cls
        assert f".{cls}" in css, cls
    html = (ROOT / "static" / "index.html").read_text(encoding="utf-8")
    assert 'id="modal-root"' in html and 'name="ansipatch-version"' in html
