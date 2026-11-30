"""Which managed host is the AnsiPatch server itself (UI test UM-5).

A reboot or patch of the server's own host kills the job that runs it, so the UI marks such a host
("this server") in pickers and confirmations. ``local_addresses()`` = the IPv4/IPv6 addresses of
the server's interfaces (``ip -json addr`` when available, else the addresses its host name resolves
to), cached LOCAL_TTL_S. A host is the server when its ``address`` (an IP, or a name resolved with
getaddrinfo, RESOLVE_TIMEOUT_S, cached per address) is one of them; failures count as "not".
"""
from __future__ import annotations

import ipaddress
import json
import logging
import shutil
import socket
import subprocess
import threading
import time
from concurrent.futures import ThreadPoolExecutor, wait

log = logging.getLogger("ansipatch.netinfo")

LOCAL_TTL_S = 300
RESOLVE_TTL_S = 300
RESOLVE_TIMEOUT_S = 5.0
MAX_RESOLVERS = 16

_lock = threading.Lock()
_local: tuple[float, list[str]] | None = None  # (expires at, addresses)
_resolved: dict[str, tuple[float, frozenset[str]]] = {}  # address -> (expires at, IPs)


def normalize_ip(value: str) -> str | None:
    """Canonical text of an IP address ("[::1]", "fe80::1%eth0" accepted), None when not an IP."""
    text = str(value or "").strip().strip("[]").split("%", 1)[0]
    try:
        return ipaddress.ip_address(text).compressed
    except ValueError:
        return None


def parse_ip_json(text: str) -> list[str]:
    """Addresses of ``ip -json addr`` output (every interface, IPv4 and IPv6, loopback included)."""
    out: list[str] = []
    for iface in json.loads(text or "[]"):
        for info in iface.get("addr_info") or []:
            ip = normalize_ip(info.get("local") or "")
            if ip and ip not in out:
                out.append(ip)
    return out


def _from_ip_command() -> list[str] | None:
    ip = shutil.which("ip")
    if not ip:
        return None
    try:
        res = subprocess.run([ip, "-json", "addr"], capture_output=True, text=True, timeout=RESOLVE_TIMEOUT_S)
        if res.returncode != 0:
            return None
        return parse_ip_json(res.stdout)
    except (OSError, subprocess.SubprocessError, ValueError) as exc:
        log.warning("ip -json addr failed: %s", exc)
        return None


def _from_hostname() -> list[str]:
    out: list[str] = []
    for name in (socket.gethostname(), "localhost"):
        try:
            for info in socket.getaddrinfo(name, None):
                ip = normalize_ip(info[4][0])
                if ip and ip not in out:
                    out.append(ip)
        except OSError:
            continue
    return out


def local_addresses() -> list[str]:
    """IPv4/IPv6 addresses of this server (cached LOCAL_TTL_S)."""
    global _local
    now = time.monotonic()
    with _lock:
        if _local and _local[0] > now:
            return list(_local[1])
    found = _from_ip_command()
    if found is None:
        found = _from_hostname()
    with _lock:
        _local = (now + LOCAL_TTL_S, found)
    return list(found)


def _resolve(address: str) -> frozenset[str]:
    ip = normalize_ip(address)
    if ip:
        return frozenset([ip])
    try:
        return frozenset(filter(None, (normalize_ip(i[4][0]) for i in socket.getaddrinfo(address, None))))
    except (OSError, UnicodeError):
        return frozenset()


def resolve_many(addresses: list[str]) -> dict[str, frozenset[str]]:
    """{address: IPs} - cached ones first, the others resolved in parallel for at most
    RESOLVE_TIMEOUT_S in all (a name not answered in time counts as no IP, cached as such)."""
    now = time.monotonic()
    out: dict[str, frozenset[str]] = {}
    todo: list[str] = []
    with _lock:
        for a in dict.fromkeys(addresses):
            hit = _resolved.get(a)
            if hit and hit[0] > now:
                out[a] = hit[1]
            elif normalize_ip(a):
                out[a] = frozenset([normalize_ip(a)])
            else:
                todo.append(a)
    if todo:
        pool = ThreadPoolExecutor(max_workers=min(MAX_RESOLVERS, len(todo)), thread_name_prefix="ansipatch-dns")
        futures = {a: pool.submit(_resolve, a) for a in todo}
        wait(list(futures.values()), timeout=RESOLVE_TIMEOUT_S)
        pool.shutdown(wait=False)
        with _lock:
            for a, f in futures.items():
                ips = f.result() if f.done() and not f.exception() else frozenset()
                _resolved[a] = (now + RESOLVE_TTL_S, ips)
                out[a] = ips
    return out


def server_flags(addresses: list[str]) -> dict[str, bool]:
    """{address: True when it is one of this server's addresses}."""
    local = set(local_addresses())
    return {a: bool(ips & local) for a, ips in resolve_many(addresses).items()}


def clear_cache() -> None:
    global _local
    with _lock:
        _local = None
        _resolved.clear()
