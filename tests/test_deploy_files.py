"""2.5 (design D): the sample nginx site and systemd unit in deploy/ that the README points to."""
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def test_systemd_unit_binds_localhost_and_trusts_only_nginx():
    unit = (ROOT / "deploy" / "ansipatch.service").read_text()
    exec_start = next(line for line in unit.splitlines() if line.startswith("ExecStart="))
    assert "--host 127.0.0.1" in exec_start and "--forwarded-allow-ips 127.0.0.1" in exec_start
    assert "--workers 1" in exec_start and "app.main:app" in exec_start
    assert "app.idle" in unit  # the upgrade check is next to the restart command


def test_nginx_site():
    conf = (ROOT / "deploy" / "nginx" / "ansipatch.conf").read_text()
    body = "\n".join(line.split("#", 1)[0] for line in conf.splitlines())  # directives only
    assert "return 301 https://$host$request_uri;" in body
    assert re.search(r"listen 443 ssl", body) and "ssl_protocols TLSv1.2 TLSv1.3;" in body
    assert body.count("proxy_pass http://127.0.0.1:8080;") == 2
    assert "proxy_set_header X-Forwarded-Proto https;" in body
    assert "proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;" in body
    ws = body[body.index("location /ws/"):]
    assert "proxy_http_version 1.1;" in ws and "proxy_set_header Upgrade $http_upgrade;" in ws
    assert 'proxy_set_header Connection "upgrade";' in ws and "proxy_read_timeout 3600s;" in ws
    assert 'add_header Strict-Transport-Security "max-age=86400" always;' in body
    assert "client_max_body_size 2m;" in body
    assert "/etc/ansipatch/tls/ansipatch.crt" in body and "/etc/ansipatch/tls/ansipatch.key" in body
    # the app sends the security headers itself: nginx must not duplicate them
    for header in ("Content-Security-Policy", "X-Frame-Options", "X-Content-Type-Options", "Referrer-Policy"):
        assert header not in body


def test_deploy_guide_points_to_the_samples():
    # the install procedure lives in docs/DEPLOY.md (README only links it)
    guide = (ROOT / "docs" / "DEPLOY.md").read_text(encoding="utf-8")
    assert "deploy/nginx/ansipatch.conf" in guide and "deploy/ansipatch.service" in guide
    assert "python -m app.idle" in guide
    assert "(docs/DEPLOY.md)" in (ROOT / "README.md").read_text(encoding="utf-8")


def _unit_directives() -> dict[str, str]:
    unit = (ROOT / "deploy" / "ansipatch.service").read_text()
    out = {}
    for line in unit.splitlines():
        if line and not line.startswith(("#", "[")) and "=" in line:
            key, value = line.split("=", 1)
            out[key.strip()] = value.strip()
    return out


def test_systemd_unit_runs_as_dedicated_user_with_umask_and_hardening():
    """F-02/F-28: owner-only files, own user, stop budget, hardening (no ProtectClock/ProtectHome)."""
    d = _unit_directives()
    assert d["User"] == "ansipatch" and d["UMask"] == "0077" and d["TimeoutStopSec"] == "60"
    for key in ("NoNewPrivileges", "PrivateTmp", "ProtectKernelTunables", "ProtectControlGroups",
                "RestrictSUIDSGID", "LockPersonality"):
        assert d[key] == "true", key
    assert d["ProtectSystem"] == "full"
    assert "ProtectClock" not in d and "ProtectHome" not in d
    unit = (ROOT / "deploy" / "ansipatch.service").read_text()
    assert "useradd --system" in unit  # how to create the user is documented in the header


def test_secure_data_dir_restricts_db_files(tmp_path, monkeypatch):
    """F-02: data/ 0700 and ansipatch.db* 0600 (also sidecars and backups), nothing else touched."""
    from app import main

    for name in ("ansipatch.db", "ansipatch.db-wal", "ansipatch.db.bak", "other.txt"):
        (tmp_path / name).write_text("x")
    calls = []
    monkeypatch.setattr(main.os, "chmod", lambda path, mode: calls.append((Path(path).name, mode)))
    monkeypatch.setattr(main.stat, "S_IMODE", lambda mode: 0o644)  # as created by an old 022 umask
    changed = main.secure_data_dir(tmp_path, posix=True)
    assert (tmp_path.name, 0o700) in calls
    assert sorted(c for c in calls if c[0] != tmp_path.name) == [
        ("ansipatch.db", 0o600), ("ansipatch.db-wal", 0o600), ("ansipatch.db.bak", 0o600)]
    assert len(changed) == 4


def test_secure_data_dir_tolerates_chmod_failure_and_non_posix(tmp_path, monkeypatch):
    from app import main

    (tmp_path / "ansipatch.db").write_text("x")

    def deny(path, mode):
        raise PermissionError("not the owner")

    monkeypatch.setattr(main.os, "chmod", deny)
    monkeypatch.setattr(main.stat, "S_IMODE", lambda mode: 0o644)
    assert main.secure_data_dir(tmp_path, posix=True) == []  # warned, did not raise
    assert main.secure_data_dir(tmp_path, posix=False) == []


def test_open_db_enforces_modes_on_posix(tmp_path):
    import os
    import stat

    import pytest

    from app.main import open_db

    if os.name != "posix":
        pytest.skip("POSIX permissions")
    os.chmod(tmp_path, 0o755)
    db = open_db(tmp_path)
    try:
        assert stat.S_IMODE(tmp_path.stat().st_mode) == 0o700
        for p in tmp_path.glob("ansipatch.db*"):
            assert stat.S_IMODE(p.stat().st_mode) == 0o600, p
    finally:
        db.close()
