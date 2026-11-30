"""2.7 review round 2a: job console WebSocket - close codes after accept (F-34), session re-checked
while open (F-18), paged replay without the 20 000 event limit, gap on hub overflow and the full
log download (F-27)."""
import asyncio
import sys
import time

import pytest
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from app.auth import hash_password
from app.main import create_app, open_db
from app.routes import jobs as jobs_routes
from app.runner import EventHub
from conftest import add_host

PASSWORD = "pw-123456"


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setitem(sys.modules, "ansible_runner", None)
    db = open_db(tmp_path)
    db.create_user("admin", hash_password(PASSWORD), must_change=False)
    db.close()
    with TestClient(create_app(tmp_path)) as c:
        yield c


def login(c):
    assert c.post("/api/login", json={"username": "admin", "password": PASSWORD}).status_code == 200


def _job(db, status="success", events=0):
    host = db.get_host(add_host(db, f"h{time.time_ns()}"))
    job_id = db.create_job("scan", {"all_hosts": True}, [host])
    if status != "queued":
        db.mark_job_running(job_id)
    if status not in ("queued", "running"):
        db.finish_job(job_id, status, {})
    for i in range(events):
        db.add_event(job_id, None, "verbose", None, f"line {i}")
    return job_id


def _close_code(ws):
    with pytest.raises(WebSocketDisconnect) as exc:
        while True:
            ws.receive_json()
    return exc.value.code


# --------------------------------------------------------------------------- F-34 close codes after accept
def test_close_codes_reach_the_client(client):
    with client.websocket_connect("/ws/jobs/1") as ws:  # not signed in
        assert _close_code(ws) == 4401
    login(client)
    with client.websocket_connect("/ws/jobs/999999") as ws:
        assert _close_code(ws) == 4404
    with client.websocket_connect("/ws/jobs/1", headers={"origin": "https://evil.example"}) as ws:
        assert _close_code(ws) == 4401


# --------------------------------------------------------------------------- F-18 session re-checked
def test_open_console_is_closed_after_logout(client, monkeypatch):
    monkeypatch.setattr(jobs_routes, "WS_REVALIDATE_S", 0.1)
    login(client)
    db = client.app.state.db
    job_id = _job(db, "running")
    with client.websocket_connect(f"/ws/jobs/{job_id}") as ws:
        assert ws.receive_json() == {"type": "job", "status": "running", "summary": {}}
        db.delete_user_sessions(db.get_user("admin")["id"])  # logout elsewhere / password change
        assert _close_code(ws) == 4401


def test_open_console_stays_while_the_session_is_valid(client, monkeypatch):
    monkeypatch.setattr(jobs_routes, "WS_REVALIDATE_S", 0.05)
    login(client)
    db = client.app.state.db
    job_id = _job(db, "running")
    with client.websocket_connect(f"/ws/jobs/{job_id}") as ws:
        ws.receive_json()
        time.sleep(0.3)  # several re-checks
        client.app.state.runner.publish(job_id, {"type": "job", "status": "success", "summary": {}})
        assert ws.receive_json()["status"] == "success"
        assert _close_code(ws) == 1000


# --------------------------------------------------------------------------- F-27 replay, gap, download
def test_replay_pages_through_every_event(client, monkeypatch):
    monkeypatch.setattr(jobs_routes, "EVENT_PAGE", 3)
    login(client)
    job_id = _job(client.app.state.db, "success", events=10)
    with client.websocket_connect(f"/ws/jobs/{job_id}") as ws:
        lines = [ws.receive_json() for _ in range(11)]
        assert [m["stdout"] for m in lines[:10]] == [f"line {i}" for i in range(10)]
        assert lines[10]["type"] == "job" and lines[10]["status"] == "success"
        assert _close_code(ws) == 1000


def test_hub_overflow_leaves_a_gap_marker():
    async def go():
        hub = EventHub()
        hub.QUEUE_SIZE = 3
        q = hub.subscribe(1)
        for i in range(5):
            hub.publish(1, {"type": "event", "id": i})
        return [q.get_nowait() for _ in range(q.qsize())]

    assert asyncio.run(go()) == [{"type": "gap"}, {"type": "event", "id": 3}, {"type": "event", "id": 4}]


def test_gap_resends_the_stored_events(client):
    login(client)
    db = client.app.state.db
    job_id = _job(db, "running", events=1)
    with client.websocket_connect(f"/ws/jobs/{job_id}") as ws:
        assert ws.receive_json()["stdout"] == "line 0"
        assert ws.receive_json()["type"] == "job"
        for i in (1, 2):  # stored, but their live messages were dropped
            db.add_event(job_id, None, "verbose", None, f"lost {i}")
        client.app.state.runner.publish(job_id, {"type": "gap"})
        assert [ws.receive_json()["stdout"] for _ in range(2)] == ["lost 1", "lost 2"]
        assert ws.receive_json() == {"type": "gap"}
        db.finish_job(job_id, "success", {})  # its terminal message was lost too
        client.app.state.runner.publish(job_id, {"type": "gap"})
        assert ws.receive_json() == {"type": "gap"}
        assert ws.receive_json()["status"] == "success"
        assert _close_code(ws) == 1000


def test_log_download_is_complete(client, monkeypatch):
    monkeypatch.setattr(jobs_routes, "EVENT_PAGE", 4)
    login(client)
    db = client.app.state.db
    job_id = _job(db, "success", events=9)
    r = client.get(f"/api/jobs/{job_id}/log")
    assert r.status_code == 200 and r.headers["content-type"].startswith("text/plain")
    assert r.headers["content-disposition"] == f'attachment; filename="ansipatch-job-{job_id}.log"'
    lines = r.text.splitlines()
    assert len(lines) == 9 and lines[0].endswith(" line 0") and lines[-1].endswith(" line 8")
    assert client.get("/api/jobs/999999/log").status_code == 404
