"""UI test UM-5 (server part): which host is the AnsiPatch server itself."""
import json
import sys
import time

import pytest
from fastapi.testclient import TestClient

from app import netinfo
from app.auth import hash_password
from app.main import create_app, open_db

HDR = {"X-Requested-With": "ansipatch"}

IP_JSON = json.dumps([
    {"ifname": "lo", "addr_info": [{"family": "inet", "local": "127.0.0.1"}, {"family": "inet6", "local": "::1"}]},
    {"ifname": "ens3", "addr_info": [{"family": "inet", "local": "192.0.2.97", "prefixlen": 24},
                                     {"family": "inet6", "local": "fe80::f816:3eff:fe00:1", "prefixlen": 64}]},
    {"ifname": "docker0", "addr_info": []},
])


def test_parse_ip_json_and_normalize():
    assert netinfo.parse_ip_json(IP_JSON) == ["127.0.0.1", "::1", "192.0.2.97", "fe80::f816:3eff:fe00:1"]
    assert netinfo.normalize_ip("[2001:DB8::0001]") == "2001:db8::1" and netinfo.normalize_ip("fe80::1%ens3") == "fe80::1"
    assert netinfo.normalize_ip("lab-ansible") is None


def test_server_flags_resolve_names_and_cache(monkeypatch):
    monkeypatch.setattr(netinfo, "_from_ip_command", lambda: netinfo.parse_ip_json(IP_JSON))
    calls = []

    def resolve(address):
        calls.append(address)
        return {"lab-ansible": frozenset(["192.0.2.97"]), "web1": frozenset(["198.51.100.5"])}.get(address, frozenset())

    monkeypatch.setattr(netinfo, "_resolve", resolve)
    flags = netinfo.server_flags(["192.0.2.97", "lab-ansible", "web1", "ghost", "198.51.100.9", "::1"])
    assert flags == {"192.0.2.97": True, "lab-ansible": True, "web1": False, "ghost": False,
                     "198.51.100.9": False, "::1": True}
    netinfo.server_flags(["lab-ansible", "ghost"])
    assert calls.count("lab-ansible") == 1 and calls.count("ghost") == 1  # cached, failures too


def test_slow_dns_counts_as_not_the_server(monkeypatch):
    monkeypatch.setattr(netinfo, "RESOLVE_TIMEOUT_S", 0.2)
    monkeypatch.setattr(netinfo, "_resolve", lambda a: time.sleep(2) or frozenset(["127.0.0.1"]))
    start = time.monotonic()
    assert netinfo.server_flags(["slow-name"]) == {"slow-name": False}
    assert time.monotonic() - start < 1.5


def test_local_addresses_fall_back_to_the_host_name(monkeypatch):
    monkeypatch.setattr(netinfo, "_from_ip_command", lambda: None)
    monkeypatch.setattr(netinfo, "_from_hostname", lambda: ["192.0.2.50"])
    assert netinfo.local_addresses() == ["192.0.2.50"]


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setitem(sys.modules, "ansible_runner", None)
    db = open_db(tmp_path)
    db.create_user("admin", hash_password("pw-123456"), must_change=False)
    db.close()
    with TestClient(create_app(tmp_path)) as c:
        assert c.post("/api/login", json={"username": "admin", "password": "pw-123456"}).status_code == 200
        yield c


def test_hosts_and_system_report_the_server(client, monkeypatch):
    monkeypatch.setattr(netinfo, "_from_ip_command", lambda: netinfo.parse_ip_json(IP_JSON))
    netinfo.clear_cache()
    assert client.get("/api/system").json()["local_addresses"] == ["127.0.0.1", "::1", "192.0.2.97",
                                                                    "fe80::f816:3eff:fe00:1"]
    me = client.post("/api/hosts", json={"name": "lab-ansible", "address": "192.0.2.97"}, headers=HDR).json()
    other = client.post("/api/hosts", json={"name": "web1", "address": "198.51.100.5"}, headers=HDR).json()
    assert me["is_server"] is True and other["is_server"] is False
    hosts = {h["name"]: h["is_server"] for h in client.get("/api/hosts").json()}
    assert hosts == {"lab-ansible": True, "web1": False}
    assert client.get(f"/api/hosts/{me['id']}").json()["is_server"] is True
