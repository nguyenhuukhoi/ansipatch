"""Host groups (v3): registry table + backfill, /api/groups CRUD, existing-groups-only host API,
bulk add/remove (POST /api/hosts/bulk-groups), INI import auto-create, schedule flagging."""
import sqlite3
import sys

import pytest
from fastapi.testclient import TestClient

from app.auth import hash_password
from app.db import DB
from app.main import create_app, open_db
from app.models import BulkGroupsIn, GroupIn
from conftest import add_host

HDR = {"X-Requested-With": "ansipatch"}


# ----------------------------------------------------------------------------- DB
def test_backfill_from_existing_host_labels(tmp_path):
    path = str(tmp_path / "g.db")
    db = DB(path)
    db.init_schema()
    a = add_host(db, "a", groups=["lab", "web"])
    add_host(db, "b", groups=["lab"])
    db.execute("DROP TABLE host_groups")  # a v2 database had no registry
    db.close()

    db = DB(path)
    db.init_schema()
    groups = {g["name"]: g for g in db.list_groups()}
    assert set(groups) == {"lab", "web"}
    assert groups["lab"]["host_count"] == 2 and groups["web"]["host_count"] == 1
    assert db.get_host(a)["groups"] == ["lab", "web"]  # assignments kept
    db.init_schema()  # idempotent
    assert len(db.list_groups()) == 2
    db.close()


def test_db_registers_labels_and_rename_delete(db):
    a = add_host(db, "a", groups=["lab"])
    b = add_host(db, "b", groups=["lab", "db"])
    assert db.group_names() == {"lab", "db"}  # create_host keeps the registry complete
    db.create_schedule({"name": "Nightly lab", "cron": "0 2 * * *", "kind": "scan",
                        "params": {"groups": ["lab", "db"]}, "enabled": True})
    with pytest.raises(sqlite3.IntegrityError):
        db.create_group("lab")
    lab = next(g for g in db.list_groups() if g["name"] == "lab")
    assert lab["schedules"] == [{"id": 2, "name": "Nightly lab"}]  # id 1 = seeded daily scan

    assert db.rename_group(lab["id"], "lab2", "renamed")
    assert db.get_host(a)["groups"] == ["lab2"] and db.get_host(b)["groups"] == ["db", "lab2"]
    assert db.get_schedule(2)["params"]["groups"] == ["lab2", "db"]
    with pytest.raises(sqlite3.IntegrityError):
        db.rename_group(lab["id"], "db", "")
    assert db.rename_group(999, "x", "") is False

    db_group = next(g for g in db.list_groups() if g["name"] == "db")
    assert db.delete_group(db_group["id"]) == {"name": "db", "hosts": 1}
    assert db.get_host(b)["groups"] == ["lab2"] and db.group_names() == {"lab2"}
    assert db.delete_group(db_group["id"]) is None


def test_db_bulk_update_groups(db):
    a = add_host(db, "a", groups=["lab", "web"])
    b = add_host(db, "b", groups=["lab"])
    c = add_host(db, "c")
    assert db.bulk_update_groups([a, b, c], ["prod", "lab"], ["web"]) == 3
    assert [db.get_host(i)["groups"] for i in (a, b, c)] == [["lab", "prod"], ["lab", "prod"], ["lab", "prod"]]
    assert db.bulk_update_groups([a, b], ["prod"], []) == 0  # already there: nothing changed
    with pytest.raises(KeyError):
        db.bulk_update_groups([a, 999], [], ["lab"])
    assert db.get_host(a)["groups"] == ["lab", "prod"]  # unknown id -> whole call rolled back


# ----------------------------------------------------------------------------- models
def test_group_and_bulk_models():
    assert GroupIn(name=" lab-01 ", description="  lab   VMs ").model_dump() == {"name": "lab-01", "description": "lab VMs"}
    for bad in ("", "bad name", "-x", ".x", "x" * 64, "a/b", "a,b"):
        with pytest.raises(ValueError):
            GroupIn(name=bad)
    ok = BulkGroupsIn(hosts=[2, 1, 2], add=[" lab ", "lab", ""], remove=["old"])
    assert ok.hosts == [2, 1] and ok.add == ["lab"] and ok.remove == ["old"]
    for bad in ({"hosts": [1]}, {"hosts": [], "add": ["lab"]}, {"hosts": [1], "add": ["bad group"]},
                {"hosts": [1], "remove": ["-x"]}, {"hosts": [1], "add": ["lab"], "remove": ["lab"]},
                {"hosts": [1], "add": ["lab"], "extra": 1}):
        with pytest.raises(ValueError):
            BulkGroupsIn(**bad)


# ----------------------------------------------------------------------------- API
@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setitem(sys.modules, "ansible_runner", None)
    db = open_db(tmp_path)
    db.create_user("admin", hash_password("pw-123456"), must_change=False)
    db.close()
    with TestClient(create_app(tmp_path)) as c:
        assert c.post("/api/login", json={"username": "admin", "password": "pw-123456"}).status_code == 200
        for name in ("lab", "ubuntu", "prod", "noble"):
            assert c.post("/api/groups", json={"name": name}, headers=HDR).status_code == 201
        for name, groups in (("n1", ["lab", "ubuntu"]), ("n2", ["lab"]), ("n3", [])):
            assert c.post("/api/hosts", json={"name": name, "address": "198.51.100.1", "groups": groups},
                          headers=HDR).status_code == 201
        yield c


def host_groups(client):
    return {h["name"]: h["groups"] for h in client.get("/api/hosts").json()}


def group(client, name):
    return next(g for g in client.get("/api/groups").json() if g["name"] == name)


def test_groups_crud(client):
    listed = {g["name"]: g for g in client.get("/api/groups").json()}
    assert listed["lab"]["host_count"] == 2 and listed["prod"]["host_count"] == 0
    r = client.post("/api/groups", json={"name": " web ", "description": "web tier"}, headers=HDR)
    assert r.status_code == 201 and r.json()["name"] == "web" and r.json()["host_count"] == 0
    assert client.post("/api/groups", json={"name": "web"}, headers=HDR).status_code == 409
    assert client.post("/api/groups", json={"name": "bad name"}, headers=HDR).status_code == 422
    assert client.post("/api/groups", json={"name": "x"}).status_code == 403  # CSRF header

    lab = group(client, "lab")
    r = client.put(f"/api/groups/{lab['id']}", json={"name": "lab-old", "description": "renamed"}, headers=HDR)
    assert r.status_code == 200 and r.json()["host_count"] == 2
    assert host_groups(client)["n1"] == ["lab-old", "ubuntu"]
    assert client.put(f"/api/groups/{lab['id']}", json={"name": "web"}, headers=HDR).status_code == 409
    assert client.put("/api/groups/999", json={"name": "zzz"}, headers=HDR).status_code == 404
    # job targets and history keep working with the new name
    assert client.post("/api/jobs", json={"kind": "scan", "params": {"groups": ["lab-old"]}}, headers=HDR).status_code == 201


def test_delete_group_removes_it_and_flags_schedules(client):
    r = client.post("/api/schedules", json={"name": "Lab scan", "cron": "0 3 * * *", "kind": "scan",
                                            "params": {"groups": ["lab"]}}, headers=HDR)
    sched = r.json()
    assert sched["missing_groups"] == []
    lab = group(client, "lab")
    assert lab["schedules"] == [{"id": sched["id"], "name": "Lab scan"}]  # shown in the delete dialog

    r = client.delete(f"/api/groups/{lab['id']}", headers=HDR)
    assert r.status_code == 200
    assert r.json() == {"ok": True, "name": "lab", "hosts": 2, "schedules": [{"id": sched["id"], "name": "Lab scan"}]}
    assert host_groups(client) == {"n1": ["ubuntu"], "n2": [], "n3": []}
    flagged = next(s for s in client.get("/api/schedules").json() if s["id"] == sched["id"])
    assert flagged["missing_groups"] == ["lab"]
    assert client.delete(f"/api/groups/{lab['id']}", headers=HDR).status_code == 404


def test_host_api_rejects_unknown_groups(client):
    r = client.post("/api/hosts", json={"name": "n4", "address": "198.51.100.4", "groups": ["lab", "nope", "zz"]},
                    headers=HDR)
    assert r.status_code == 400 and "unknown group(s): nope, zz" in r.json()["detail"]
    r = client.put("/api/hosts/1", json={"name": "n1", "address": "198.51.100.1", "groups": ["ghost"]}, headers=HDR)
    assert r.status_code == 400 and "ghost" in r.json()["detail"]
    assert host_groups(client)["n1"] == ["lab", "ubuntu"]
    r = client.put("/api/hosts/1", json={"name": "n1", "address": "198.51.100.1", "groups": ["prod"]}, headers=HDR)
    assert r.status_code == 200 and r.json()["groups"] == ["prod"]


def test_api_bulk_groups(client):
    r = client.post("/api/hosts/bulk-groups", json={"hosts": [1, 2, 3], "add": ["prod", "noble"], "remove": ["ubuntu"]},
                    headers=HDR)
    assert r.status_code == 200
    assert r.json() == {"hosts": 3, "changed": 3, "added": ["prod", "noble"], "removed": ["ubuntu"]}
    assert host_groups(client) == {"n1": ["lab", "noble", "prod"], "n2": ["lab", "noble", "prod"], "n3": ["noble", "prod"]}
    r = client.post("/api/hosts/bulk-groups", json={"hosts": [2, 3], "remove": ["lab"]}, headers=HDR)
    assert r.json()["changed"] == 1  # only n2 was in "lab"
    assert host_groups(client)["n2"] == ["noble", "prod"]
    assert client.post("/api/jobs", json={"kind": "scan", "params": {"groups": ["prod"]}}, headers=HDR).status_code == 201


def test_api_bulk_groups_rejects(client):
    before = host_groups(client)
    url = "/api/hosts/bulk-groups"
    assert client.post(url, json={"hosts": [1], "add": ["prod"]}).status_code == 403  # CSRF header required
    assert client.post(url, json={"hosts": [1], "add": ["bad name"]}, headers=HDR).status_code == 422
    assert client.post(url, json={"hosts": [1]}, headers=HDR).status_code == 422
    assert client.post(url, json={"hosts": [1], "add": ["prod"], "remove": ["prod"]}, headers=HDR).status_code == 422
    r = client.post(url, json={"hosts": [1], "add": ["prod", "newgrp"]}, headers=HDR)
    assert r.status_code == 400 and "unknown group(s): newgrp" in r.json()["detail"]  # existing groups only
    r = client.post(url, json={"hosts": [1, 42], "add": ["prod"]}, headers=HDR)
    assert r.status_code == 404 and "42" in r.json()["detail"]
    assert host_groups(client) == before  # nothing applied
    assert "newgrp" not in {g["name"] for g in client.get("/api/groups").json()}
    client.post("/api/logout", headers=HDR)
    assert client.post(url, json={"hosts": [1], "add": ["prod"]}, headers=HDR).status_code == 401


def test_ini_import_creates_missing_groups(client):
    ini = "[lab]\nn1 ansible_host=198.51.100.1\n[dmz]\nedge1 ansible_host=198.51.100.11\n"
    r = client.post("/api/hosts/import", json={"content": ini, "group": "imported", "update_existing": True},
                    headers=HDR)
    assert r.status_code == 200
    assert r.json()["groups_created"] == ["dmz", "imported"]  # "lab" existed already
    assert r.json()["created"] == ["edge1"] and r.json()["updated"] == ["n1"]
    groups = {g["name"]: g["host_count"] for g in client.get("/api/groups").json()}
    assert groups["dmz"] == 1 and groups["imported"] == 2
    assert host_groups(client)["edge1"] == ["dmz", "imported"]
