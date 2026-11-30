import re

import pytest

from app.routes.hosts import parse_ini_inventory

INI = """
# lab stack
[all:vars]
ansible_user=ubuntu

[monitoring]
lab-prometheus ansible_host=192.0.2.92
lab-grafana    ansible_host=192.0.2.93 ansible_port=2222

[security]
lab-wazuh ansible_host=192.0.2.94 ansible_user=root
lab-prometheus

[web]
web[01:03].lab.local
badwolf.example.com:5309

[web:vars]
ansible_user="deploy"

[lab:children]
monitoring
security
"""


def test_parse_ini_inventory():
    hosts, warnings = parse_ini_inventory(INI)
    by_name = {h["name"]: h for h in hosts}
    assert warnings == []
    assert set(by_name) == {"lab-prometheus", "lab-grafana", "lab-wazuh", "web01.lab.local", "web02.lab.local",
                            "web03.lab.local", "badwolf.example.com"}
    prom = by_name["lab-prometheus"]
    assert prom["address"] == "192.0.2.92" and prom["ssh_user"] == "ubuntu" and prom["ssh_port"] == 22
    assert prom["groups"] == ["monitoring", "security"]
    assert by_name["lab-grafana"]["ssh_port"] == 2222
    assert by_name["lab-wazuh"]["ssh_user"] == "root"  # host var beats [all:vars]
    assert by_name["web02.lab.local"]["ssh_user"] == "deploy"  # group var beats [all:vars]
    assert by_name["web02.lab.local"]["address"] == "web02.lab.local"
    assert by_name["badwolf.example.com"]["ssh_port"] == 5309


def test_parse_ini_ungrouped_and_bad_lines():
    hosts, problems = parse_ini_inventory('node0 ansible_host=198.51.100.9\nnode1 ansible_host=198.51.100.1 junk\nnode2 "unterminated\n')
    assert [h["name"] for h in hosts] == ["node0"]
    assert hosts[0]["groups"] == [] and hosts[0]["ssh_user"] is None
    assert len(problems) == 2 and problems[0].startswith("line 2: host not imported - 'junk' is not key=value")


def test_parse_ini_rejects_line_with_stray_tokens():
    """Review 25/11 §2.10c: this line created host 'bad' with two warnings."""
    ini = "[web]\nbad host name! ansible_host=198.51.100.5\nweb[01:02]:2222 ansible_user=deploy\nweb03 ansible_host=x =oops\n"
    hosts, problems = parse_ini_inventory(ini)
    assert [h["name"] for h in hosts] == ["web01", "web02"]  # ranges and host:port still work, together too
    assert all(h["ssh_port"] == 2222 and h["ssh_user"] == "deploy" and h["groups"] == ["web"] for h in hosts)
    assert problems == [
        "line 2: host not imported - 'host', 'name!' are not key=value (a host line is: name [key=value ...])",
        "line 4: host not imported - '=oops' is not key=value (a host line is: name [key=value ...])",
    ]
    # an IPv6 address is not mistaken for host:port
    (v6,), _ = parse_ini_inventory("fd00::5 ansible_user=root\n")
    assert v6["name"] == "fd00::5" and v6["ssh_port"] == 22



# --------------------------------------------------------------------------- 2.7 review F-21 expansion budget
def test_range_count_without_expanding():
    from app.routes.hosts import range_count
    assert range_count("web[01:03]") == 3 and range_count("db[0:10:5]-r[1:2]") == 6
    assert range_count("web[1:999999999999]") == 999999999999  # computed, nothing allocated
    assert range_count("plain") == 1


@pytest.mark.parametrize("text, message", [
    ("web[1:999999]\n", "expands to 999999 hosts"),
    ("web[1:999999][1:999999]\n", "expands to 999998000001 hosts"),
    ("a[1:2]b[1:2]c[1:2]\n", "3 host ranges"),
    ("web[1:3000]\ndb[1:3000]\n", "more than 5000 hosts"),
])
def test_import_expansion_budget(text, message):
    from app.routes.hosts import InventoryTooLarge
    with pytest.raises(InventoryTooLarge, match=re.escape(message)):
        parse_ini_inventory(text)


def test_import_at_the_budget_is_fine():
    hosts, problems = parse_ini_inventory("web[1:2500]\ndb[1:2500]\nweb[1:2500]\n")  # duplicates count once
    assert len(hosts) == 5000 and problems == []
