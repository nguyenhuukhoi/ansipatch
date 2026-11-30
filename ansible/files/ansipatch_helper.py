#!/usr/bin/env python3
"""AnsiPatch remote helper - copied to managed hosts and run by the AnsiPatch playbooks.

Stdlib only. The helper itself runs on Python 3.6+, but it is started by Ansible modules, whose minimum
Python on the managed host is set by the installed ansible-core (3.8+ today: on RHEL 8 install python3.12;
docs/DEPLOY.md lists the host prerequisites).

Commands
  scan             --pkg-mgr apt|dnf
  prepare          --pkg-mgr X --mode all|security|packages --state FILE
  reboot-required  --pkg-mgr X
  report           --pkg-mgr X --state FILE --kind patch|rollback --dry-run yes|no --rebooted yes|no
                   --failed yes|no
  checkpoint       --pkg-mgr X [--etc-archive FILE]          (patch.yml, before any change)
  rollback-plan    --targets FILE --state FILE [--pkg-mgr apt|dnf] --snapshot-url URL   (rollback.yml)
  rollback-check   --state FILE [--pkg-mgr apt|dnf] [--probe-max N --apt-root DIR --snapshot-url URL]
  status           --pkg-mgr X --rebooted yes|no --skipped yes|no  (reboot.yml)
  etc-report       --archive FILE                             (etc.yml diff: the live /etc was archived)
  fs-snapshot      probe|create|prune|verify|merge|verify-merged [--job-id J --max-gb N --keep J,.. --remove J
                   --plan FILE]                               (patch.yml, scan.yml, rollback-fs.yml)
  boot-select      --plan FILE                                (rollback-fs.yml, before the reboot)
  boot-reconcile   --plan FILE --pkg-mgr X                    (rollback-fs.yml, after the reboot)
  installed-json   --pkg-mgr X                                (rollback-fs.yml: packages before the rollback)
  fs-report        --pkg-mgr X [--before FILE] --dry-run yes|no --merged yes|no --rebooted yes|no
  etc-restore      --archive FILE --backup FILE [--root DIR]  (etc.yml restore: write the selected files)
  dump-packages    --pkg-mgr X --out FILE                     (tasks/packages.yml, fetched to the server)

``scan``, ``report``, ``checkpoint``, ``status``, ``fs-report``, ``etc-report`` and ``etc-restore`` print
exactly one line ``ANSIPATCH_RESULT {json}`` (docs/API.md section 6); ``prepare``, ``rollback-plan`` and ``rollback-check`` print a
plain JSON object read by the playbook.
Extra input comes through environment variables (avoids argv quoting issues):
  ANSIPATCH_WARNINGS        JSON list of warnings collected by the playbook
  ANSIPATCH_EXTRA_WARNINGS  JSON list of warnings added to a report (rollback.yml)
  ANSIPATCH_PACKAGES        JSON list of package names for mode=packages
Fatal problems exit with rc=2 and a message on stderr, which fails the Ansible task.
"""
import argparse
import calendar
import json
import os
import platform
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
import time

MARKER = "ANSIPATCH_RESULT"
CMD_TIMEOUT = 900
DPKG_INFO_DIR = "/var/lib/dpkg/info"
UBUNTU_KEYRING = "/usr/share/keyrings/ubuntu-archive-keyring.gpg"
# snapshot.ubuntu.com serves the primary archive only (ubuntu-ports answers 401).
SNAPSHOT_ARCHES = ("amd64", "i386")
DEB_NAME_RE = re.compile(r"^[a-z0-9][a-z0-9+.-]*(:[a-z0-9-]+)?$")
DEB_VERSION_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9.+~:-]*$")
# rpm: name.arch keys (rpm_installed) and [epoch:]version-release
RPM_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9+._-]*$")
RPM_VERSION_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9.+~^:_-]*$")
RPM_ARCHES = ("x86_64", "noarch", "i686", "i386", "aarch64", "ppc64le", "s390x", "armv7hl")
RPM_KERNEL_RE = re.compile(r"^(kernel|kernel-.+|kmod-.+)$")
SNAPSHOT_RE = re.compile(r"^\d{8}T\d{6}Z$")
KERNEL_RE = re.compile(
    r"^linux-(image|headers|modules|tools|cloud-tools|signed|objects|buildinfo)-|"
    r"^linux-(generic|virtual|kvm|aws|azure|gcp|oracle|ibm|lowlatency|oem-|hwe-|firmware)")
APT_MISSING_RE = re.compile(r"Version '([^']+)' for '([^']+)' was not found|Unable to locate package (\S+)")
# rollback-check --probe-max N: how far back the earlier snapshots of a missing version are tried
PROBE_OFFSETS_DAYS = (1, 3, 7, 14, 30, 60)
APT_UPDATE_TIMEOUT = 600


class HelperError(Exception):
    pass


def run(cmd, ok=(0,), timeout=CMD_TIMEOUT):
    env = dict(os.environ, LANG="C", LC_ALL="C", DEBIAN_FRONTEND="noninteractive")
    try:
        proc = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=env, timeout=timeout)
    except OSError as exc:
        raise HelperError("cannot run %s: %s" % (cmd[0], exc))
    except subprocess.TimeoutExpired:
        raise HelperError("timed out after %ss: %s" % (timeout, " ".join(cmd)))
    out = proc.stdout.decode("utf-8", "replace")
    err = proc.stderr.decode("utf-8", "replace")
    if proc.returncode not in ok:
        detail = (err.strip() or out.strip())[-1500:]
        raise HelperError("%s failed (rc=%s): %s" % (" ".join(cmd), proc.returncode, detail))
    return proc.returncode, out, err


def env_list(name):
    try:
        value = json.loads(os.environ.get(name) or "[]")
    except ValueError:
        return []
    return [str(v) for v in value] if isinstance(value, list) else []


def os_info():
    pretty = None
    try:
        with open("/etc/os-release") as fh:
            for line in fh:
                if line.startswith("PRETTY_NAME="):
                    pretty = line.split("=", 1)[1].strip().strip("\"'")
    except OSError:
        pass
    return pretty or platform.platform(), platform.release()


# ----------------------------------------------------------------------------- apt
APT_INST_RE = re.compile(
    r"^Inst (?P<name>\S+)(?: \[(?P<cur>[^\]]*)\])? \((?P<new>[^\s)]+)"
    r"(?: (?P<origins>.*?))?(?: \[(?P<arch>[^\]]+)\])?\)"
)
APT_REMV_RE = re.compile(r"^Remv (?P<name>\S+)")


def parse_apt_simulation(text):
    """Parse ``apt-get -s dist-upgrade`` output into (updates, removals).

    Inst libc6 [2.35-0ubuntu3.6] (2.35-0ubuntu3.8 Ubuntu:22.04/jammy-updates, Ubuntu:22.04/jammy-security [amd64])
    A package is a security update when one of the candidate's origins is a security
    pocket (jammy-security, Debian-Security, ESM *-security ...).
    """
    updates, removals = [], []
    for line in text.splitlines():
        m = APT_INST_RE.match(line)
        if m:
            origins = [o.strip() for o in (m.group("origins") or "").split(",") if o.strip()]
            updates.append({
                "name": m.group("name"),
                "current_version": m.group("cur"),
                "new_version": m.group("new"),
                "repo": ", ".join(origins) or None,
                "is_security": any("security" in o.lower() for o in origins),
            })
            continue
        m = APT_REMV_RE.match(line)
        if m:
            removals.append(m.group("name"))
    return updates, removals


def apt_pending():
    _, out, _ = run(["apt-get", "-s", "-q", "-o", "Debug::NoLocking=1", "dist-upgrade"])
    return parse_apt_simulation(out)


def parse_dpkg_query(text, native_arch=None):
    """``dpkg-query -W -f '${binary:Package}\\t${Version}\\t${db:Status-Abbrev}\\n'`` -> {name: [version]}."""
    pkgs = {}
    suffix = ":" + native_arch if native_arch else None
    for line in text.splitlines():
        parts = line.split("\t")
        if len(parts) < 3 or len(parts[2]) < 2 or parts[2][1] != "i":
            continue  # not installed (config-files, half-installed, ...)
        name = parts[0]
        if suffix and name.endswith(suffix):
            name = name[: -len(suffix)]
        pkgs.setdefault(name, []).append(parts[1])
    return pkgs


def dpkg_native_arch():
    try:
        return run(["dpkg", "--print-architecture"])[1].strip() or None
    except HelperError:
        return None


def apt_installed():
    native = dpkg_native_arch()
    _, out, _ = run(["dpkg-query", "-W", "-f", "${binary:Package}\t${Version}\t${db:Status-Abbrev}\n"])
    return parse_dpkg_query(out, native)


def dpkg_list_mtimes(info_dir=DPKG_INFO_DIR):
    """{stem: mtime} of dpkg's <pkg>.list / <pkg>:<arch>.list files (rewritten when a version is unpacked)."""
    try:
        entries = os.listdir(info_dir)
    except OSError:
        return {}
    out = {}
    for entry in entries:
        if entry.endswith(".list"):
            try:
                out[entry[:-5]] = int(os.stat(os.path.join(info_dir, entry)).st_mtime)
            except OSError:
                pass
    return out


def install_times_for(names, native, mtimes):
    """{name: epoch} for package names as parse_dpkg_query returns them.

    Native packages come without ':arch' but dpkg names the file <pkg>:<arch>.list when the
    package is Multi-Arch: same; foreign packages already carry their ':arch'.
    """
    out = {}
    for name in names:
        candidates = [name] if ":" in name or not native else [name, "%s:%s" % (name, native)]
        for key in candidates:
            if key in mtimes:
                out[name] = mtimes[key]
                break
    return out


def dpkg_install_times(names, native, info_dir=DPKG_INFO_DIR):
    """{name: epoch} = when the installed version of each package was unpacked."""
    return install_times_for(names, native, dpkg_list_mtimes(info_dir))


def apt_auto_packages():
    try:
        _, out, _ = run(["apt-mark", "showauto"], timeout=300)
    except HelperError:
        return []
    return sorted(set(line.strip() for line in out.splitlines() if line.strip()))


def apt_missing_from_errors(text):
    """Package specs apt-get reported as unknown: ['name=version' or 'name']."""
    missing = []
    for m in APT_MISSING_RE.finditer(text):
        spec = "%s=%s" % (m.group(2), m.group(1)) if m.group(2) else m.group(3)
        if spec not in missing:
            missing.append(spec)
    return missing


# ----------------------------------------------------------------------------- dnf
def parse_dnf_check_update(text):
    """Parse ``dnf -q check-update``: ``name.arch  version  repo``; long names may wrap."""
    updates, buf = [], []
    for line in text.splitlines():
        if line.startswith("Obsoleting Packages"):
            break
        tokens = line.split()
        if not tokens:
            continue
        if len(tokens) == 3:
            buf = tokens
        else:
            buf = buf + tokens if len(buf) < 3 else tokens
        if len(buf) == 3:
            name, version, repo = buf
            buf = []
            if "." in name and not name.endswith(":"):
                updates.append({"name": name, "new_version": version, "repo": repo})
        elif len(buf) > 3:
            buf = []
    return updates


def nevra_to_name_arch(nevra):
    """openssl-libs-1:3.0.7-25.el9_3.x86_64 -> openssl-libs.x86_64"""
    if "." not in nevra:
        return None
    rest, arch = nevra.rsplit(".", 1)
    parts = rest.rsplit("-", 2)
    if len(parts) != 3 or not arch or not parts[0]:
        return None
    return parts[0] + "." + arch


def parse_dnf_security(text):
    """Parse ``dnf -q updateinfo list --security`` (ADVISORY TYPE NEVRA) -> {name.arch}."""
    names = set()
    for line in text.splitlines():
        tokens = line.split()
        if len(tokens) >= 3:
            key = nevra_to_name_arch(tokens[-1])
            if key:
                names.add(key)
    return names


def parse_rpm_query(text):
    """``rpm -qa --qf '%{NAME}.%{ARCH}\\t[epoch:]version-release\\n'`` -> {name.arch: [versions]}."""
    pkgs = {}
    for line in text.splitlines():
        parts = line.split("\t")
        if len(parts) == 2 and not parts[0].endswith(".(none)"):
            pkgs.setdefault(parts[0], []).append(parts[1])
    return pkgs


def rpm_installed():
    _, out, _ = run(["rpm", "-qa", "--qf", "%{NAME}.%{ARCH}\t%|EPOCH?{%{EPOCH}:}:{}|%{VERSION}-%{RELEASE}\n"])
    return parse_rpm_query(out)


def dnf_pending(warnings):
    _, out, _ = run(["dnf", "-q", "--refresh", "check-update"], ok=(0, 100))
    updates = parse_dnf_check_update(out)
    installed = rpm_installed()
    try:
        _, sec_out, _ = run(["dnf", "-q", "updateinfo", "list", "--security"])
        security = parse_dnf_security(sec_out)
    except HelperError as exc:
        warnings.append("could not read security advisories: %s" % exc)
        security = set()
    for u in updates:
        u["current_version"] = ", ".join(sorted(installed.get(u["name"], []))) or None
        u["is_security"] = u["name"] in security
    return updates


# ----------------------------------------------------------------------------- common
def installed(pkg_mgr):
    return apt_installed() if pkg_mgr == "apt" else rpm_installed()


NEEDS_RESTARTING_HINT = "install dnf-plugins-core: dnf-command(needs-restarting)"


REBOOT_UNKNOWN = "cannot tell if a reboot is needed"


def reboot_state(pkg_mgr, warnings):
    """(required, known): ``known`` is False when the check could not tell (dnf without the
    needs-restarting plugin, a failed check, another package manager) - the "cannot tell" warning is
    appended to ``warnings`` then, and ``required`` is False unless the reboot-required file says so."""
    if pkg_mgr == "apt":
        return os.path.exists("/var/run/reboot-required") or os.path.exists("/run/reboot-required"), True
    if pkg_mgr != "dnf":
        warnings.append("%s on a '%s' host" % (REBOOT_UNKNOWN, pkg_mgr))
        flagged = os.path.exists("/var/run/reboot-required") or os.path.exists("/run/reboot-required")
        return flagged, flagged
    try:
        rc, out, err = run(["dnf", "-q", "needs-restarting", "-r"], ok=(0, 1), timeout=120)
    except HelperError as exc:
        warnings.append("%s (%s): %s" % (REBOOT_UNKNOWN, NEEDS_RESTARTING_HINT, exc))
        return False, False
    # Without the plugin dnf exits 1 too ("No such command: needs-restarting. Please use /bin/dnf --help",
    # measured on the lab): the same code as "reboot required". run() forces LC_ALL=C, so the message is
    # stable. Only a clean rc 1 means a reboot is required.
    if rc == 1 and "no such command" in (err + "\n" + out).lower():
        warnings.append("%s (%s)" % (REBOOT_UNKNOWN, NEEDS_RESTARTING_HINT))
        return False, False
    return rc == 1, True


def reboot_required(pkg_mgr, warnings):
    return reboot_state(pkg_mgr, warnings)[0]


def collect(pkg_mgr, warnings):
    if pkg_mgr == "apt":
        updates, removals = apt_pending()
        if removals:
            warnings.append("a full upgrade would remove %d package(s): %s" % (len(removals), ", ".join(removals[:20])))
    else:
        updates, removals = dnf_pending(warnings), []
    os_name, kernel = os_info()
    return {
        "pkg_mgr": pkg_mgr,
        "os": os_name,
        "kernel": kernel,
        "updates": updates,
        "removals": removals,
        "reboot_required": reboot_required(pkg_mgr, warnings),
    }


def base_name(name):
    """libfoo:i386 -> libfoo ; openssl.x86_64 -> openssl"""
    if ":" in name:
        return name.split(":", 1)[0]
    if "." in name:
        return name.rsplit(".", 1)[0]
    return name


def select_targets(updates, mode, wanted, warnings):
    if mode == "all":
        return [u["name"] for u in updates]
    if mode == "security":
        return [u["name"] for u in updates if u["is_security"]]
    wanted = set(wanted)
    targets, matched = [], set()
    for u in updates:
        for key in (u["name"], base_name(u["name"])):
            if key in wanted:
                targets.append(u["name"])
                matched.add(key)
                break
    missing = sorted(wanted - matched)
    if missing:
        warnings.append("not upgradable (not installed or already current): %s" % ", ".join(missing))
    return targets


def diff_installed(before, after):
    """Compare two {name: [versions]} snapshots -> [{name, from, to}]."""
    changes = []
    for name in sorted(set(before) | set(after)):
        old, new = set(before.get(name, [])), set(after.get(name, []))
        if old == new:
            continue
        gone, added = sorted(old - new), sorted(new - old)
        changes.append({
            "name": name,
            "from": ", ".join(gone) or ", ".join(sorted(old)) or None,
            "to": ", ".join(added) or None,
        })
    return changes


def emit(result):
    sys.stdout.write(MARKER + " " + json.dumps(result, separators=(",", ":"), sort_keys=True) + "\n")
    sys.stdout.flush()


def os_release(path="/etc/os-release"):
    values = {}
    try:
        with open(path) as fh:
            for line in fh:
                key, sep, value = line.strip().partition("=")
                if sep:
                    values[key] = value.strip("\"'")
    except OSError:
        pass
    return values


def installed_kernels(boot_dir="/boot"):
    """Kernel versions with an image in /boot (vmlinuz-<version>), rescue images excluded."""
    try:
        names = os.listdir(boot_dir)
    except OSError:
        return []
    return sorted(n[len("vmlinuz-"):] for n in names
                  if n.startswith("vmlinuz-") and len(n) > len("vmlinuz-") and "rescue" not in n)


def snapshot_id(epoch=None):
    return time.strftime("%Y%m%dT%H%M%SZ", time.gmtime(time.time() if epoch is None else epoch))


def rpm_split_arch(key):
    """curl.x86_64 -> ("curl", "x86_64"); a key without a known arch -> (key, None)."""
    if "." in key:
        stem, arch = key.rsplit(".", 1)
        if stem and arch in RPM_ARCHES:
            return stem, arch
    return key, None


def is_kernel_package(name):
    if KERNEL_RE.match(name.split(":", 1)[0]):
        return True
    return bool(RPM_KERNEL_RE.match(rpm_split_arch(name)[0]))


def dnf_spec(key, evr):
    """Target name.arch + [epoch:]version-release -> the NEVRA dnf takes: curl-7.61.1-34.el8_10.18.x86_64,
    openssl-libs-1:3.0.7-24.el9.x86_64 (dnf accepts name-epoch:version-release.arch)."""
    name, arch = rpm_split_arch(key)
    return "%s-%s.%s" % (name, evr, arch) if arch else "%s-%s" % (name, evr)


def snapshot_sources(snapshots, codename, base_url, archive="ubuntu", keyring=None, job_id="manual"):
    """deb822 sources of the snapshot-only package universe used by a rollback.

    One stanza per snapshot ID with the -updates pocket (Ubuntu copies every -security upload to
    -updates, so -security is not needed for exact-version installs). The release pocket never
    changes after release: it is listed once, in the newest snapshot's stanza (its universe
    index alone is ~20 MB). The host's normal mirror is NOT part of this universe.
    """
    stanzas = []
    newest = max(snapshots) if snapshots else None
    for i, ts in enumerate(snapshots):
        lines = []
        if i == 0:
            lines.append("# Snapshot-only sources of AnsiPatch rollback job %s (not under /etc/apt)." % job_id)
        suites = "%s %s-updates" % (codename, codename) if ts == newest else "%s-updates" % codename
        lines += [
            "Types: deb",
            "URIs: %s/%s/%s/" % (base_url.rstrip("/"), archive, ts),
            "Suites: %s" % suites,
            "Components: main restricted universe multiverse",
        ]
        if keyring:
            lines.append("Signed-By: " + keyring)
        stanzas.append("\n".join(lines))
    return "\n\n".join(stanzas) + "\n" if stanzas else ""


def snapshot_shift(ts, days):
    """Snapshot id ``days`` before ``ts`` (both YYYYMMDDTHHMMSSZ, UTC)."""
    return snapshot_id(calendar.timegm(time.strptime(ts, "%Y%m%dT%H%M%SZ")) - days * 86400)


def probe_candidates(missing_actions, probe_max):
    """Earlier snapshots to try for the actions apt could not find, in probing order.

    Each action gets its own snapshot minus 1, 3, 7, 14, 30, 60 days (the first ``probe_max``);
    the order is "every action's first candidate, then every action's second ..." with duplicates
    merged. Returns (ordered snapshot ids, {action name: set of its candidates})."""
    offsets = PROBE_OFFSETS_DAYS[:max(0, probe_max)]
    per_action = {}
    for a in missing_actions:
        per_action[a["name"]] = [snapshot_shift(a["snapshot"], d) for d in offsets]
    order = []
    for i in range(len(offsets)):
        for a in missing_actions:
            ts = per_action[a["name"]][i]
            if ts not in order:
                order.append(ts)
    return order, dict((name, set(c)) for name, c in per_action.items())


def probe_source(ts, codename, base_url, keyring=None, job_id="manual"):
    """deb822 stanza for one probed snapshot: the -updates pocket only (the release pocket, which
    never changes, is already in the newest planned snapshot's stanza)."""
    lines = [
        "# AnsiPatch rollback job %s: snapshot probed because a version was missing" % job_id,
        "Types: deb",
        "URIs: %s/ubuntu/%s/" % (base_url.rstrip("/"), ts),
        "Suites: %s-updates" % codename,
        "Components: main restricted universe multiverse",
    ]
    if keyring:
        lines.append("Signed-By: " + keyring)
    return "\n".join(lines) + "\n"


def load_json_file(path, what):
    try:
        with open(path) as fh:
            return json.load(fh)
    except (OSError, ValueError) as exc:
        raise HelperError("cannot read %s %s: %s" % (what, path, exc))


def write_json_file(path, data):
    with open(path, "w") as fh:
        json.dump(data, fh)


def load_targets(path, pkg_mgr="apt"):
    """Rollback targets written by the playbook: [{name, version, from, snapshot, auto}] (validated).
    ``from`` (AnsiPatch 2.7+): the version(s) the patch installed, ", "-joined; null = the patch removed
    the package. Kept only when the server sent it (older queued plans have no ``from``)."""
    data = load_json_file(path, "rollback targets")
    if not isinstance(data, list):
        raise HelperError("rollback targets must be a JSON list")
    name_re, version_re = (DEB_NAME_RE, DEB_VERSION_RE) if pkg_mgr == "apt" else (RPM_NAME_RE, RPM_VERSION_RE)
    targets = []
    for t in data:
        name, version = str(t.get("name") or ""), str(t.get("version") or "")
        snap = t.get("snapshot")
        if not name_re.match(name) or not version_re.match(version):
            raise HelperError("invalid rollback target %r=%r" % (name, version))
        if snap is not None and not SNAPSHOT_RE.match(str(snap)):
            raise HelperError("invalid snapshot id %r for %s" % (snap, name))
        target = {"name": name, "version": version, "snapshot": snap, "auto": bool(t.get("auto"))}
        if "from" in t:
            frm = t["from"]
            if frm is not None and not all(version_re.match(v) for v in str(frm).split(", ")):
                raise HelperError("invalid expected version %r for %s" % (frm, name))
            target["from"] = None if frm is None else str(frm)
        targets.append(target)
    return targets


def drift(target, current):
    """Why ``current`` (live versions) is neither what the patch installed nor the target, or None."""
    if "from" not in target or current == [target["version"]]:
        return None
    expected = set(target["from"].split(", ")) if target["from"] else set()
    if (expected and expected <= set(current)) or (not expected and not current):
        return None
    return "%s: %s installed, expected %s" % (target["name"], ", ".join(current) or "not installed",
                                             target["from"] or "not installed (the patch removed it)")


def plan_rollback(targets, installed_now, allow_drift=False):
    """Split targets into actions / already at the checkpoint version / kernels (never touched).

    Every action is served from its snapshot (no "still published, use the normal mirror"
    shortcut: a flaky mirror broke a real rollback at the download stage, after the
    simulation had passed). Returns (actions, already, kernels); actions carry the current version.
    A package changed since the patch (live version neither ``from`` nor the target) makes the whole
    host fail with "drifted: ..." unless ``allow_drift`` (review F-22: never downgrade a later upgrade
    the operator did not see in the preview)."""
    actions, already, kernels, drifted = [], [], [], []
    for t in targets:
        if is_kernel_package(t["name"]):
            kernels.append(t["name"])
            continue
        current = installed_now.get(t["name"], [])
        if current == [t["version"]]:
            already.append(t["name"])
            continue
        why = drift(t, current)
        if why:
            drifted.append(why)
        actions.append(dict(t, current=", ".join(current) or None))
    if drifted and not allow_drift:
        raise HelperError("drifted since the patch (run a new preview, or roll back with allow_drift): %s"
                          % "; ".join(drifted[:20]))
    return actions, already, kernels


def missing_by_snapshot(missing, actions):
    """'name=version' / 'name' specs apt could not find -> "not found in snapshot <ts>: a=1, b=2; ..."."""
    snap_of = {}
    for a in actions:
        snap_of["%s=%s" % (a["name"], a["version"])] = a.get("snapshot")
        snap_of.setdefault(a["name"], a.get("snapshot"))
    groups = {}
    for spec in missing:
        groups.setdefault(snap_of.get(spec) or "?", []).append(spec)
    return "; ".join("not found in snapshot %s: %s" % (ts, ", ".join(specs)) for ts, specs in sorted(groups.items()))


def apt_opts():
    """Extra apt-get options from the playbook (the snapshot-only universe), JSON list in ANSIPATCH_APT_OPTS."""
    return env_list("ANSIPATCH_APT_OPTS")


# ----------------------------------------------------------------------------- commands
def cmd_scan(args):
    warnings = env_list("ANSIPATCH_WARNINGS")
    result = collect(args.pkg_mgr, warnings)
    result.update(kind="scan", warnings=warnings)
    try:  # scan.yml: filesystem snapshots removed by fs-snapshot prune (job ids)
        pruned = json.loads(os.environ.get("ANSIPATCH_FS_PRUNE") or "null")
    except ValueError:
        pruned = None
    if isinstance(pruned, dict):
        result["fs_removed"] = [int(j) for j in pruned.get("removed") or [] if str(j).isdigit()]
        warnings.extend(str(w) for w in pruned.get("warnings") or [] if w)
    emit(result)


def cmd_prepare(args):
    warnings = env_list("ANSIPATCH_WARNINGS")
    current = collect(args.pkg_mgr, warnings)
    targets = select_targets(current["updates"], args.mode, env_list("ANSIPATCH_PACKAGES"), warnings)
    state = {
        "mode": args.mode,
        "targets": targets,
        "updates": current["updates"],
        "installed": installed(args.pkg_mgr),
        "warnings": warnings,
    }
    with open(args.state, "w") as fh:
        json.dump(state, fh)
    print(json.dumps({"targets": targets, "count": len(targets)}))


def cmd_reboot_required(args):
    warnings = []
    print(json.dumps({"reboot_required": reboot_required(args.pkg_mgr, warnings), "warnings": warnings}))


def cmd_report(args):
    state = load_json_file(args.state, "state file")
    warnings = list(state.get("warnings", [])) + env_list("ANSIPATCH_EXTRA_WARNINGS")
    current = collect(args.pkg_mgr, warnings)
    if args.failed == "yes":
        # a failed run reports what really changed - never the plan it could not carry out (a failed
        # dry run used to list every planned package as "would be rolled back")
        changed = diff_installed(state.get("installed", {}), installed(args.pkg_mgr))
    elif args.dry_run == "yes" and "actions" in state:  # rollback: what would be installed
        changed = [{"name": a["name"], "from": a.get("current"), "to": a["version"]} for a in state["actions"]]
    elif args.dry_run == "yes":
        by_name = dict((u["name"], u) for u in state.get("updates", []))
        changed = [{"name": n, "from": by_name[n].get("current_version"), "to": by_name[n].get("new_version")}
                   for n in state.get("targets", []) if n in by_name]
    else:
        changed = diff_installed(state.get("installed", {}), installed(args.pkg_mgr))
    current.update(kind=args.kind, changed=changed, warnings=warnings, dry_run=args.dry_run == "yes",
                   rebooted=args.rebooted == "yes", failed=args.failed == "yes")
    if args.kind == "rollback" and "actions" in state:
        # the snapshot that really served each version (snapshot probing may have moved it)
        current["snapshots_used"] = dict((a["name"], a["snapshot"]) for a in state["actions"] if a.get("snapshot"))
    emit(current)


def cmd_checkpoint(args):
    """Pre-patch checkpoint: manifest, unpack times, auto marks, kernels, snapshot timestamp."""
    warnings = []
    pkgs = installed(args.pkg_mgr)
    if args.pkg_mgr == "apt":
        native = dpkg_native_arch()
        install_times = dpkg_install_times(pkgs, native)
        auto = apt_auto_packages()
        if len(install_times) < len(pkgs):
            warnings.append("install time unknown for %d package(s)" % (len(pkgs) - len(install_times)))
    else:
        native, install_times, auto = platform.machine(), {}, []
    rel = os_release()
    result = {
        "kind": "checkpoint",
        "pkg_mgr": args.pkg_mgr,
        "os": os_info()[0],
        "codename": rel.get("VERSION_CODENAME") or rel.get("UBUNTU_CODENAME"),
        "arch": native,
        "ts_snapshot": snapshot_id(),
        "manifest": sorted("%s=%s" % (n, v) for n, versions in pkgs.items() for v in versions),
        "install_times": install_times,
        "auto": auto,
        "kernels": installed_kernels(),
        "running_kernel": platform.release(),
        "warnings": warnings,
    }
    if args.etc_archive:
        try:
            result["etc_archive_bytes"] = os.path.getsize(args.etc_archive)
        except OSError:
            warnings.append("/etc archive %s not found" % args.etc_archive)
    try:  # filesystem snapshot step of patch.yml (fs-snapshot create|probe), passed as JSON
        fs = json.loads(os.environ.get("ANSIPATCH_FS_SNAPSHOT") or "null")
    except ValueError:
        fs = None
    if isinstance(fs, dict):
        result["fs_snapshot"] = fs
        warnings.extend(str(w) for w in fs.get("warnings") or [] if w)
    if args.json_out:
        # patch.yml fetches this copy to the AnsiPatch server before any package change: the server
        # stores it when it could not store the marker (database error), review F-05.
        fd = os.open(args.json_out, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w") as fh:
            json.dump(result, fh, separators=(",", ":"), sort_keys=True)
    emit(result)


def rollback_plan_dnf(args):
    """dnf: compare the live rpm database with the targets; old versions come from the enabled
    repositories (no snapshot). Actions carry the NEVRA spec; ``reinstall`` = removed by the patch."""
    targets = load_targets(args.targets, "dnf")
    warnings = []
    now = rpm_installed()
    actions, already, kernels = plan_rollback(targets, now, args.allow_drift == "yes")
    if already:
        warnings.append("%d package(s) already at the checkpoint version: %s"
                        % (len(already), ", ".join(already[:30])))
    if kernels:
        warnings.append("kernel packages are never rolled back: %s" % ", ".join(kernels))
    for a in actions:
        a["nevra"] = dnf_spec(a["name"], a["version"])
        a["reinstall"] = a.get("current") is None
        a["snapshot"] = None
    write_json_file(args.state, {"kind": "rollback", "pkg_mgr": "dnf", "installed": now, "actions": actions,
                                 "warnings": warnings})
    print(json.dumps({"count": len(actions), "install": [a["nevra"] for a in actions], "snapshots": [],
                      "sources": "", "already": len(already)}))


def cmd_rollback_plan(args):
    """Compare live versions with the targets and write the snapshot-only sources for ALL of them."""
    if args.pkg_mgr == "dnf":
        return rollback_plan_dnf(args)
    targets = load_targets(args.targets)
    warnings = []
    now = apt_installed()
    actions, already, kernels = plan_rollback(targets, now, args.allow_drift == "yes")
    if already:
        warnings.append("%d package(s) already at the checkpoint version: %s"
                        % (len(already), ", ".join(already[:30])))
    if kernels:
        warnings.append("kernel packages are never rolled back: %s" % ", ".join(kernels))
    snapshots, sources = [], ""
    if actions:
        no_snapshot = [a["name"] for a in actions if not a.get("snapshot")]
        if no_snapshot:
            raise HelperError("no snapshot id for: %s (plan created by an older AnsiPatch?)" % ", ".join(no_snapshot))
        arch = dpkg_native_arch()
        rel = os_release()
        codename = rel.get("VERSION_CODENAME") or rel.get("UBUNTU_CODENAME")
        if arch not in SNAPSHOT_ARCHES or not codename:
            raise HelperError("snapshot.ubuntu.com cannot serve this host (arch=%s, codename=%s): it covers the "
                              "Ubuntu primary archive (amd64/i386) only - roll back by hand" % (arch, codename))
        snapshots = sorted(set(a["snapshot"] for a in actions))
        keyring = UBUNTU_KEYRING if os.path.exists(UBUNTU_KEYRING) else None
        sources = snapshot_sources(snapshots, codename, args.snapshot_url, "ubuntu", keyring, args.job_id)
    write_json_file(args.state, {"kind": "rollback", "installed": now, "actions": actions, "warnings": warnings,
                                 "codename": codename if actions else None})
    print(json.dumps({
        "count": len(actions),
        "install": ["%s=%s" % (a["name"], a["version"]) for a in actions],
        "snapshots": snapshots,
        "sources": sources,
        "already": len(already),
    }))


def simulate_rollback(specs):
    """apt-get -s install of the exact versions in the snapshot-only universe -> (rc, out, err)."""
    return run(["apt-get", "-s", "-q", "-o", "Debug::NoLocking=1"] + apt_opts()
               + ["--allow-downgrades", "--no-remove", "--no-install-recommends", "install"] + specs,
               ok=(0, 100))


def probe_snapshots(actions, missing, specs, args, codename, warnings):
    """Add earlier snapshots to the universe, one at a time, until apt finds every missing version
    or the candidates run out (BACKLOG #15). Found actions get their real snapshot (state) and a
    warning. Returns (snapshots probed, last simulation (rc, out, err))."""
    by_spec = {}
    for a in actions:
        by_spec["%s=%s" % (a["name"], a["version"])] = a
        by_spec.setdefault(a["name"], a)
    still = [by_spec[s] for s in missing if s in by_spec and by_spec[s].get("snapshot")]
    order, candidates = probe_candidates(still, args.probe_max)
    planned = set(a.get("snapshot") for a in actions)
    keyring = UBUNTU_KEYRING if os.path.exists(UBUNTU_KEYRING) else None
    parts = os.path.join(args.apt_root, "sources.list.d")
    probed, result = [], None
    for ts in order:
        if not still:
            break
        if ts in planned or not any(ts in candidates[a["name"]] for a in still):
            continue
        with open(os.path.join(parts, "probe-%s.sources" % ts), "w") as fh:
            fh.write(probe_source(ts, codename, args.snapshot_url, keyring, args.job_id))
        os.chmod(os.path.join(parts, "probe-%s.sources" % ts), 0o644)
        # only this snapshot's -updates index is new: the planned snapshots are immutable (apt: Hit)
        run(["apt-get", "-q"] + apt_opts() + ["update"], ok=(0, 100), timeout=APT_UPDATE_TIMEOUT)
        probed.append(ts)
        result = simulate_rollback(specs)
        rc, out, err = result
        now_missing = set(apt_missing_from_errors(err + "\n" + out)) if rc != 0 else set()
        if rc != 0 and not now_missing:
            break  # every version exists now; something else is wrong - the caller reports it
        for a in list(still):
            if "%s=%s" % (a["name"], a["version"]) not in now_missing and a["name"] not in now_missing:
                warnings.append("snapshot probing: %s=%s found at %s (hint %s was wrong)"
                                % (a["name"], a["version"], ts, a["snapshot"]))
                a["snapshot"] = ts
                still.remove(a)
    return probed, result


DNF_SECTIONS = (
    ("downgrad", "downgrade"), ("reinstall", "reinstall"), ("install", "install"), ("upgrad", "upgrade"),
    ("remov", "remove"), ("erasing", "remove"), ("obsolet", "obsolete"),
)
DNF_MISSING_RES = (
    re.compile(r"No match for argument:?\s+(\S+)"),
    re.compile(r"No package (\S+) available"),
    re.compile(r"Package (\S+) (?:is )?not available"),
    re.compile(r"Packages for argument (\S+) available, but not installed"),
    re.compile(r"Package (\S+) of lower version already installed"),
    re.compile(r"Unable to find a match:?\s+(\S+)"),
)
# the only error line dnf prints for a missing version when the informative line was suppressed
DNF_NOTHING_MARKED_RE = re.compile(r"No packages marked for (?:downgrade|installation|install|reinstall)")


def parse_dnf_transaction(text):
    """Parse the transaction table dnf prints before "Operation aborted." (--assumeno).

    Section headers ("Downgrading:", "Installing dependencies:", "Removing dependent packages:" ...)
    are followed by " name  arch  version  repo  size" rows; a long name may be alone on its line
    with the rest on the next one; " replacing  x.arch ver" rows belong to the row before.
    Returns {"downgrade"|"install"|"reinstall"|"upgrade"|"remove"|"obsolete": ["name.arch version"]}.
    """
    out = {}
    section, pending = None, None
    for line in text.splitlines():
        stripped = line.strip()
        if not stripped or set(stripped) <= set("=-"):
            continue
        if not line.startswith(" ") and stripped.endswith(":"):
            header = stripped[:-1].lower()
            section = None
            for prefix, key in DNF_SECTIONS:
                if header.startswith(prefix):
                    section = key
                    break
            pending = None
            continue
        if not line.startswith(" "):
            section, pending = None, None  # "Transaction Summary", "Total download size: ..." ...
            continue
        if section is None:
            continue
        tokens = stripped.split()
        if tokens[0] == "replacing":
            continue
        if pending is not None:
            tokens = pending + tokens
            pending = None
        if len(tokens) == 1:
            pending = tokens  # wrapped name: arch/version/repo on the next line
            continue
        if len(tokens) >= 3:
            out.setdefault(section, []).append("%s.%s %s" % (tokens[0], tokens[1], tokens[2]))
    return out


def dnf_missing(text):
    found = []
    for pattern in DNF_MISSING_RES:
        for m in pattern.finditer(text):
            spec = m.group(1).rstrip(".,")
            if spec not in found:
                found.append(spec)
    return found


def rollback_check_dnf(args):
    """dnf --assumeno simulation of the downgrade (and of the reinstall of removed packages): every
    version must be in the enabled repositories and nothing may be removed."""
    state = load_json_file(args.state, "state file")
    actions = state.get("actions", [])
    warnings = list(state.get("warnings", []))
    downgrade = [a["nevra"] for a in actions if not a.get("reinstall")]
    reinstall = [a["nevra"] for a in actions if a.get("reinstall")]
    extra = []
    for verb, specs in (("downgrade", downgrade), ("install", reinstall)):
        if not specs:
            continue
        # no -q: quiet mode suppresses the transaction table (removals!) and the "No package ...
        # available" lines - only "Operation aborted." would be left (measured on AlmaLinux 8.10)
        rc, out, err = run(["dnf", "--refresh", "--assumeno", verb] + specs, ok=(0, 1))
        text = out + "\n" + err
        missing = dnf_missing(text)
        if not missing and DNF_NOTHING_MARKED_RE.search(text):
            missing = list(specs)  # dnf did not say which one: name them all
        if missing:
            raise HelperError(
                "%s %s not in the enabled repositories (an earlier point release? those versions live on the "
                "vault repository, which AnsiPatch does not use) - roll back by hand or add them to Rollback "
                "exclusions" % (", ".join(missing), "is" if len(missing) == 1 else "are"))
        if rc != 0 and "Operation aborted" not in text:
            lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
            errors = [ln for ln in lines if ln.startswith(("Error", "Problem", "- "))] or lines
            raise HelperError("dnf cannot apply the rollback: %s" % " | ".join(errors[:8])[:1500])
        table = parse_dnf_transaction(out)
        if table.get("remove"):
            raise HelperError("the rollback would remove packages: %s" % ", ".join(table["remove"]))
        targets = set(a["name"] for a in actions)
        for key in ("install", "upgrade", "downgrade", "reinstall"):
            for row in table.get(key, []):
                if row.split(" ", 1)[0] not in targets:
                    extra.append(row)
    if extra:
        warnings.append("dnf also installs or changes: %s" % ", ".join(extra[:30]))
    state["warnings"] = warnings
    write_json_file(args.state, state)
    print(json.dumps({"install": downgrade + reinstall, "downgrade": downgrade, "reinstall": reinstall,
                      "count": len(actions), "extra": extra, "probed": [], "auto": []}))


def cmd_rollback_check(args):
    """apt simulation of the downgrade: every version must exist and nothing may be removed.

    Runs in the same snapshot-only universe as the install (ANSIPATCH_APT_OPTS from the playbook).
    With --probe-max N (and --apt-root), a version missing from its snapshot is looked for in up to
    N earlier snapshots before giving up (probe_snapshots).
    """
    if args.pkg_mgr == "dnf":
        return rollback_check_dnf(args)
    state = load_json_file(args.state, "state file")
    actions = state.get("actions", [])
    warnings = list(state.get("warnings", []))
    specs = ["%s=%s" % (a["name"], a["version"]) for a in actions]
    extra, probed = [], []
    if specs:
        rc, out, err = simulate_rollback(specs)
        missing = apt_missing_from_errors(err + "\n" + out) if rc != 0 else []
        if missing and args.probe_max > 0 and args.apt_root:
            rel = os_release()
            codename = state.get("codename") or rel.get("VERSION_CODENAME") or rel.get("UBUNTU_CODENAME")
            probed, last = probe_snapshots(actions, missing, specs, args, codename, warnings)
            if last is not None:
                rc, out, err = last
                missing = apt_missing_from_errors(err + "\n" + out) if rc != 0 else []
        if rc != 0:
            if missing:
                raise HelperError(
                    "%s%s - the version exists in the Ubuntu archive at another date; AnsiPatch could not "
                    "determine when (enable Settings > Snapshot lookup, or add them to Rollback exclusions / "
                    "downgrade by hand)" % (missing_by_snapshot(missing, actions),
                                            " after probing %d earlier snapshot(s)" % len(probed) if probed else ""))
            lines = [ln.strip() for ln in (err or out).splitlines() if ln.strip()]
            errors = [ln for ln in lines if ln.startswith("E:")] or lines
            raise HelperError("apt cannot apply the rollback without removing or breaking packages: %s"
                              % " | ".join(errors[:8])[:1500])
        updates, removals = parse_apt_simulation(out)
        if removals:
            raise HelperError("the rollback would remove packages: %s" % ", ".join(removals))
        targets = set(a["name"] for a in actions)
        extra = ["%s %s" % (u["name"], u["new_version"]) for u in updates if u["name"] not in targets]
        if extra:
            warnings.append("apt also installs or changes: %s" % ", ".join(extra[:30]))
    state["warnings"] = warnings
    write_json_file(args.state, state)
    print(json.dumps({"install": specs, "count": len(specs), "extra": extra, "probed": probed,
                      "auto": [a["name"] for a in actions if a.get("auto")]}))


DPKG_DUMP_FORMAT = "${binary:Package}\t${Version}\t${Architecture}\t${db:Status-Abbrev}\n"
RPM_DUMP_FORMAT = "%{NAME}\t%|EPOCH?{%{EPOCH}:}:{}|%{VERSION}-%{RELEASE}\t%{ARCH}\n"


def cmd_dump_packages(args):
    """Write the installed-package list to a file the playbook fetches (app/packages.py parses it)."""
    if args.pkg_mgr == "apt":
        _, out, _ = run(["dpkg-query", "-W", "-f", DPKG_DUMP_FORMAT])
    else:
        _, out, _ = run(["rpm", "-qa", "--qf", RPM_DUMP_FORMAT])
    with open(args.out, "w") as fh:
        fh.write("# ansipatch-packages 1 %s\n" % args.pkg_mgr)
        fh.write(out)
    print(json.dumps({"lines": out.count("\n"), "file": args.out}))


# ----------------------------------------------------------------------------- filesystem snapshots (2.6 #6)
# Root on LVM (thin or thick) or on a btrfs subvolume mounted BY NAME: before a patch the root is
# snapshotted (ansipatch-<job> LV, or a read-only btrfs snapshot <top>/.ansipatch/snap-<job> on the
# TOP level of the btrfs filesystem, so it is not part of the root subvolume). A rollback merges
# the LV snapshot (deferred until the next activation = reboot) or swaps the root subvolume for a
# writable snapshot of it, then reboots. Only one AnsiPatch snapshot is kept per host.
FS_TYPES = ("lvm-thin", "lvm-thick", "btrfs", "none")
GIB = 1024 ** 3
FS_MIN_FREE = GIB                 # lvm-thick: no snapshot with less free space in the VG
MERGE_WAIT_S = 120
LV_SEP = "|"
LVS_FIELDS = "vg_name,lv_name,lv_attr,pool_lv,lv_size,vg_free,origin"
LVM_NAME_RE = re.compile(r"^[A-Za-z0-9+_.-]{1,127}$")
SUBVOL_RE = re.compile(r"^(?!\.\.?(/|$))[A-Za-z0-9@._+-]+(/(?!\.\.?(/|$))[A-Za-z0-9@._+-]+)*$")  # no . / .. parts
VIRTUAL_FS = ("proc", "sysfs", "devtmpfs", "devpts", "tmpfs", "securityfs", "cgroup", "cgroup2", "pstore",
              "bpf", "debugfs", "tracefs", "hugetlbfs", "mqueue", "configfs", "fusectl", "autofs", "efivarfs",
              "binfmt_misc", "rpc_pipefs", "nsfs", "squashfs", "overlay", "ramfs", "selinuxfs", "fuse.lxcfs",
              "fuse.gvfsd-fuse", "fuse.portal", "nfsd")
NETWORK_FS = ("nfs", "nfs4", "cifs", "smb3", "glusterfs", "ceph", "fuse.sshfs")
# mounts that are not part of the root snapshot but are expected to be separate
BOOT_MOUNTS = ("/boot", "/boot/efi", "/efi")
SPLIT_REFUSED = ("/usr", "/var")


def lvm_snapshot_name(job_id):
    return "ansipatch-%s" % job_id


def btrfs_snapshot_name(job_id):
    return "snap-%s" % job_id


def parse_findmnt_root(text):
    """``findmnt -no SOURCE,FSTYPE,OPTIONS /`` -> (source, fstype, options) (None when empty)."""
    tokens = text.split()
    if len(tokens) < 2:
        return None
    return tokens[0], tokens[1], tokens[2] if len(tokens) > 2 else ""


def btrfs_source(source):
    """/dev/vda2[/@] -> ("/dev/vda2", "@"); /dev/vda2 -> ("/dev/vda2", None)."""
    if source.endswith("]") and "[" in source:
        dev, sub = source[:-1].split("[", 1)
        return dev, sub.strip("/") or None
    return source, None


def parse_fstab_root(text):
    """The / entry of /etc/fstab -> (spec, fstype, options) or None."""
    for line in text.splitlines():
        fields = line.split("#", 1)[0].split()
        if len(fields) >= 3 and fields[1] == "/":
            return fields[0], fields[2], fields[3] if len(fields) > 3 else "defaults"
    return None


def mount_option(options, key):
    for opt in options.split(","):
        k, sep, v = opt.partition("=")
        if k == key:
            return v if sep else ""
    return None


def split_dm_name(name):
    """device-mapper name vg0-root -> ("vg0", "root"); "--" is an escaped "-" (my--vg-lv--a)."""
    i = 0
    while i < len(name):
        if name[i] == "-":
            if i + 1 < len(name) and name[i + 1] == "-":
                i += 2
                continue
            vg, lv = name[:i], name[i + 1:]
            if vg and lv:
                return vg.replace("--", "-"), lv.replace("--", "-")
            return None
        i += 1
    return None


def lvm_from_source(source):
    """/dev/mapper/vg0-root or /dev/vg0/root -> ("vg0", "root"); anything else -> None."""
    if source.startswith("/dev/mapper/"):
        return split_dm_name(source[len("/dev/mapper/"):])
    parts = source.split("/")
    if len(parts) == 4 and parts[1] == "dev" and parts[2] not in ("mapper", "disk") and parts[2] and parts[3]:
        return parts[2], parts[3]
    return None


def _size(value):
    value = value.strip().rstrip("Bb")
    try:
        return int(float(value)) if value else None
    except ValueError:
        return None


def parse_lvs(text):
    """``lvs --noheadings --units b --nosuffix --separator '|' -o LVS_FIELDS`` -> [dict] (sizes in bytes;
    a "B" suffix, when --nosuffix is missing, is accepted)."""
    rows = []
    names = LVS_FIELDS.split(",")
    for line in text.splitlines():
        if not line.strip():
            continue
        parts = [p.strip() for p in line.strip().split(LV_SEP)]
        if len(parts) < len(names):
            continue
        row = dict(zip(names, parts))
        row["lv_size"], row["vg_free"] = _size(row["lv_size"]), _size(row["vg_free"])
        rows.append(row)
    return rows


def lv_invalid(attr):
    """lv_attr 5th character (state): I = invalid snapshot (it ran full), S = invalid suspended snapshot.
    (1st character S is a snapshot being MERGED, not an invalid one.)"""
    return len(attr) >= 5 and attr[4] in "IS"


def parse_mounts(text):
    """``findmnt -rn -o TARGET,SOURCE,FSTYPE`` -> [(target, source, fstype)] (\\x20 escapes decoded)."""
    out = []
    for line in text.splitlines():
        parts = line.split()
        if len(parts) >= 3:
            out.append(tuple(p.replace("\\x20", " ") for p in parts[:3]))
    return out


def real_mount(source, fstype):
    if fstype in VIRTUAL_FS or fstype.startswith("fuse.") and fstype not in NETWORK_FS:
        return False
    return source.startswith("/dev/") or fstype in NETWORK_FS or fstype in ("zfs", "btrfs", "xfs", "ext4")


def classify_mounts(mounts):
    """Real mounts other than / -> (boot_separate, refused split mounts (/usr, /var), other mounts)."""
    boot_separate, split, other = False, [], []
    for target, source, fstype in mounts:
        if target == "/" or not real_mount(source, fstype):
            continue
        if target == "/boot":
            boot_separate = True
        elif target in BOOT_MOUNTS:
            continue
        elif target in SPLIT_REFUSED:
            split.append(target)
        elif target.startswith(("/proc", "/sys", "/dev", "/run")):
            continue
        else:
            other.append(target)
    return boot_separate, sorted(set(split)), sorted(set(other))[:50]


def fs_probe(run_fn=None, fstab_path="/etc/fstab", boot_dir="/boot", top_base="/run"):
    """What kind of root this host has and whether AnsiPatch can snapshot it."""
    run_fn = run_fn or run
    info = {"type": "none", "supported": False, "reason": None, "vg": None, "lv": None, "pool": None,
            "lv_size": None, "vg_free": None, "subvol": None, "device": None, "boot_separate": False,
            "running_kernel": platform.release(), "boot_kernels": installed_kernels(boot_dir),
            "split_mounts": [], "other_mounts": [], "warnings": []}
    try:
        _, out, _ = run_fn(["findmnt", "-no", "SOURCE,FSTYPE,OPTIONS", "/"])
        root = parse_findmnt_root(out)
        _, out, _ = run_fn(["findmnt", "-rn", "-o", "TARGET,SOURCE,FSTYPE"])
        mounts = parse_mounts(out)
    except HelperError as exc:
        info["reason"] = "cannot read the mount table: %s" % exc
        return info
    if root is None:
        info["reason"] = "cannot find the root filesystem (findmnt)"
        return info
    info["boot_separate"], info["split_mounts"], info["other_mounts"] = classify_mounts(mounts)
    source, fstype, options = root
    if fstype == "btrfs":
        info["type"] = "btrfs"
        device, subvol = btrfs_source(source)
        info["device"] = device
        try:
            with open(fstab_path) as fh:
                entry = parse_fstab_root(fh.read())
        except OSError:
            entry = None
        fstab_opts = entry[2] if entry else ""
        # the kernel always shows subvolid= AND subvol= in the live options: /etc/fstab decides
        if mount_option(fstab_opts, "subvolid") is not None:
            info["reason"] = "btrfs root is mounted by subvolid= in /etc/fstab: a rollback would need an fstab change"
            return info
        by_name = mount_option(fstab_opts, "subvol")
        if not by_name:
            info["reason"] = "btrfs root without subvol=<name> in /etc/fstab (default subvolume): not supported"
            return info
        live = (subvol or "").strip("/")
        subvol = (subvol or by_name).strip("/")
        if not subvol or not SUBVOL_RE.match(subvol):
            info["reason"] = "unexpected btrfs subvolume name %r" % subvol
            return info
        info["subvol"] = subvol
        configured = by_name.strip("/")
        if live and configured != live and SUBVOL_RE.match(configured):
            # the running root was renamed away: a filesystem rollback waits for its reboot, or was
            # interrupted between its two renames (review F-08) - finish that one if so
            try:
                with TopMount(device, "probe", run_fn, top_base) as top:
                    note = btrfs_finish_switch(top, configured)
            except (HelperError, OSError) as exc:
                note = "cannot check the btrfs top level: %s" % exc
            if note:
                info["warnings"].append(note)
            info["reason"] = ("the running root subvolume is %s but /etc/fstab mounts %s: a filesystem rollback "
                              "waits for its reboot - reboot first" % (live, configured))
            return info
        # snapshots are not recursive: subvolumes below the root would vanish from their place after a
        # rollback (container storage, /var/lib/machines ...) - refuse instead (review F-09)
        try:
            _, out, _ = run_fn(["btrfs", "subvolume", "list", "-o", "/"])
        except HelperError as exc:
            info["reason"] = "cannot list the subvolumes below the btrfs root: %s" % exc
            return info
        nested = nested_subvolumes(out)
        if nested:
            info["reason"] = ("nested subvolumes under the root (%s%s): a root snapshot would not include them"
                              % (", ".join(nested[:5]), ", ..." if len(nested) > 5 else ""))
            return info
    else:
        vg_lv = lvm_from_source(source)
        if vg_lv is None:
            info["reason"] = "root is %s on %s - not LVM or btrfs: package rollback only" % (fstype, source)
            return info
        vg, lv = vg_lv
        try:
            _, out, _ = run_fn(["lvs", "--noheadings", "--units", "b", "--nosuffix", "--separator", LV_SEP,
                                "-o", LVS_FIELDS, "%s/%s" % (vg, lv)])
        except HelperError as exc:
            info["reason"] = "root %s looks like LVM but lvs failed: %s" % (source, exc)
            return info
        rows = parse_lvs(out)
        if not rows:
            info["reason"] = "lvs does not know %s/%s" % (vg, lv)
            return info
        row = rows[0]
        info.update(vg=row["vg_name"], lv=row["lv_name"], pool=row["pool_lv"] or None, lv_size=row["lv_size"],
                    vg_free=row["vg_free"], device=source,
                    type="lvm-thin" if row["pool_lv"] else "lvm-thick")
        if not (LVM_NAME_RE.match(info["vg"] or "") and LVM_NAME_RE.match(info["lv"] or "")):
            info["reason"] = "unexpected LVM names %r/%r" % (info["vg"], info["lv"])
            return info
    if info["split_mounts"]:
        info["reason"] = ("%s %s on another volume: a root snapshot would revert only part of the system"
                          % (", ".join(info["split_mounts"]), "is" if len(info["split_mounts"]) == 1 else "are"))
        return info
    if info["other_mounts"]:
        info["warnings"].append("not part of the root snapshot (not reverted by a filesystem rollback): %s"
                                % ", ".join(info["other_mounts"][:10]))
    info["supported"] = True
    return info


def is_snapshot_of(row, origin_lv):
    """An LVM snapshot (thick s, merging S, thin V with an origin) of ``origin_lv``."""
    return (row.get("lv_attr") or " ")[0] in "sSV" and bool(row.get("origin")) and row["origin"] == origin_lv


def lvm_snapshots(vg, origin_lv, run_fn=None):
    """AnsiPatch snapshots of the root LV: (rows, foreign). Only a snapshot named ansipatch-<digits> whose
    origin is ``origin_lv`` counts (review F-10: lvremove must never hit an ordinary LV, or a snapshot of
    another LV, that happens to carry such a name); other LVs with that name are ``foreign``."""
    run_fn = run_fn or run
    _, out, _ = run_fn(["lvs", "--noheadings", "--units", "b", "--nosuffix", "--separator", LV_SEP,
                        "-o", LVS_FIELDS, vg])
    named = [r for r in parse_lvs(out) if re.match(r"^ansipatch-\d+$", r["lv_name"])]
    return [r for r in named if is_snapshot_of(r, origin_lv)], [r for r in named if not is_snapshot_of(r, origin_lv)]


def foreign_warning(row, origin_lv):
    return "LV %s is not an AnsiPatch snapshot of %s: left alone" % (row["lv_name"], origin_lv)


class TopMount(object):
    """The btrfs top level (subvolid=5) mounted on /run/ansipatch-top-<job> while in use."""

    def __init__(self, device, job_id, run_fn=None, base="/run"):
        self.device, self.run = device, run_fn or run
        self.path = os.path.join(base, "ansipatch-top-%s" % job_id)

    def __enter__(self):
        if not os.path.isdir(self.path):
            os.makedirs(self.path, 0o700)
        self.run(["mount", "-o", "subvolid=5", self.device, self.path])
        return self.path

    def __exit__(self, *exc):
        try:
            self.run(["umount", self.path])
            os.rmdir(self.path)
        except (HelperError, OSError):
            pass
        return False


def btrfs_snapshot_dirs(top):
    snap_dir = os.path.join(top, ".ansipatch")
    try:
        names = os.listdir(snap_dir)
    except OSError:
        return []
    return sorted(n for n in names if re.match(r"^snap-\d+$", n))


def fs_snapshot_create(info, job_id, max_gb, run_fn=None, top_base="/run"):
    """Snapshot the root (info = fs_probe()). Returns (snapshot dict or None, removed old names, warnings).
    Old AnsiPatch snapshots are removed only after the new one exists."""
    run_fn = run_fn or run
    warnings = []
    if not info["supported"]:
        return None, [], [info["reason"]] if info["reason"] else []
    snap = {"type": info["type"], "vg": info["vg"], "lv": info["lv"], "subvol": info["subvol"],
            "device": info["device"], "size_bytes": None}
    removed = []
    if info["type"] in ("lvm-thin", "lvm-thick"):
        name = lvm_snapshot_name(job_id)
        origin = "%s/%s" % (info["vg"], info["lv"])
        if info["type"] == "lvm-thin":
            run_fn(["lvcreate", "-s", "-n", name, origin])
            snap["size_bytes"] = info["lv_size"]
        else:
            free = info["vg_free"] or 0
            if free < FS_MIN_FREE:
                return None, [], ["LVM: only %.1f GiB free in VG %s - no filesystem snapshot (the patch runs anyway)"
                                  % (free / float(GIB), info["vg"])]
            size = min(free, int(max_gb) * GIB) // (1024 * 1024) * (1024 * 1024)
            run_fn(["lvcreate", "-s", "-L", "%dm" % (size // (1024 * 1024)), "-n", name, origin])
            snap["size_bytes"] = size
        snap["name"] = name
        snapshots, foreign = lvm_snapshots(info["vg"], info["lv"], run_fn)
        for row in snapshots:
            if row["lv_name"] != name:
                try:
                    run_fn(["lvremove", "-y", "%s/%s" % (row["vg_name"], row["lv_name"])])
                    removed.append(row["lv_name"])
                except HelperError as exc:
                    warnings.append("could not remove the old snapshot %s: %s" % (row["lv_name"], exc))
        warnings.extend(foreign_warning(row, info["lv"]) for row in foreign)
    else:
        name = btrfs_snapshot_name(job_id)
        with TopMount(info["device"], job_id, run_fn, top_base) as top:
            snap_dir = os.path.join(top, ".ansipatch")
            if not os.path.isdir(snap_dir):
                os.mkdir(snap_dir, 0o700)
            run_fn(["btrfs", "subvolume", "snapshot", "-r", os.path.join(top, info["subvol"]),
                    os.path.join(snap_dir, name)])
            for old in btrfs_snapshot_dirs(top):
                if old != name:
                    try:
                        run_fn(["btrfs", "subvolume", "delete", os.path.join(snap_dir, old)])
                        removed.append(old)
                    except HelperError as exc:
                        warnings.append("could not remove the old snapshot %s: %s" % (old, exc))
        snap["name"] = name
    return snap, removed, warnings


def fs_record(info, snap, removed, warnings):
    """The fs_snapshot object of the checkpoint marker (normalised again by the server). ``reason`` =
    why there is no snapshot: the probe's reason, else (supported but none taken: VG without free
    space, lvcreate/btrfs failed) the first warning (review F-33)."""
    reason = info["reason"]
    if not reason and snap is None and warnings:
        reason = warnings[0]
    out = {"type": info["type"], "supported": info["supported"], "reason": reason, "name": None,
           "vg": info["vg"], "lv": info["lv"], "pool": info["pool"], "subvol": info["subvol"],
           "device": info["device"], "size_bytes": None, "boot_separate": info["boot_separate"],
           "running_kernel": info["running_kernel"], "boot_kernels": info["boot_kernels"],
           "split_mounts": info["split_mounts"], "other_mounts": info["other_mounts"], "replaced": removed,
           "warnings": info["warnings"] + warnings}
    if snap:
        out.update(name=snap["name"], size_bytes=snap["size_bytes"])
    return out


def cmd_fs_snapshot(args):
    """fs-snapshot probe|create|verify|merge|verify-merged|prune (plain JSON on stdout)."""
    if args.action == "probe":
        info = fs_probe()
        print(json.dumps(fs_record(info, None, [], [])))
        return
    if args.action == "create":
        info = fs_probe()
        try:
            snap, removed, warnings = fs_snapshot_create(info, args.job_id, args.max_gb)
        except HelperError as exc:  # never fail the patch because of the snapshot
            snap, removed, warnings = None, [], ["filesystem snapshot failed: %s" % exc]
        print(json.dumps(fs_record(info, snap, removed, warnings)))
        return
    if args.action == "prune":
        print(json.dumps(fs_prune(fs_probe(), args.job_id, args.keep, args.remove)))
        return
    plan = load_fs_plan(args.plan)
    if args.action == "verify":
        print(json.dumps(fs_verify(plan, args.job_id)))
    elif args.action == "merge":
        print(json.dumps(fs_merge(plan, args.job_id)))
    elif args.action == "verify-merged":
        print(json.dumps(fs_verify_merged(plan, args.job_id)))


def load_fs_plan(path):
    """The fs rollback plan written by rollback-fs.yml: {type, vg, lv, name, subvol, device,
    boot_separate, kernel} - validated (it ends up in lvconvert / btrfs command lines)."""
    plan = load_json_file(path, "filesystem rollback plan")
    if not isinstance(plan, dict) or plan.get("type") not in ("lvm-thin", "lvm-thick", "btrfs"):
        raise HelperError("invalid filesystem rollback plan")
    if not re.match(r"^(ansipatch|snap)-\d+$", str(plan.get("name") or "")):
        raise HelperError("invalid snapshot name %r" % plan.get("name"))
    if plan["type"] == "btrfs":
        if not SUBVOL_RE.match(str(plan.get("subvol") or "")) or not re.match(r"^/dev/[A-Za-z0-9/_.:+-]+$",
                                                                                str(plan.get("device") or "")):
            raise HelperError("invalid btrfs subvolume/device in the plan")
    elif not (LVM_NAME_RE.match(str(plan.get("vg") or "")) and LVM_NAME_RE.match(str(plan.get("lv") or ""))):
        raise HelperError("invalid LVM names in the plan")
    return plan


def _lv_row(plan, name, run_fn):
    """The lvs row named ``name`` (AnsiPatch snapshot of the plan's LV or not: fs_verify says which)."""
    if not name.startswith("ansipatch-"):
        return None
    snapshots, foreign = lvm_snapshots(plan["vg"], plan["lv"], run_fn)
    for row in snapshots + foreign:
        if row["lv_name"] == name:
            return row
    return None


def btrfs_switch_names(top, subvol, job_id):
    """(current, the writable copy being prepared, the old root kept aside) for a btrfs root switch."""
    current = os.path.join(top, subvol)
    return current, "%s.new-%s" % (current, job_id), "%s.pre-rollback-%s" % (current, job_id)


def btrfs_finish_switch(top, subvol):
    """Recovery of a switch killed between its two renames (review F-08): the root subvolume name is
    missing and exactly one ``<subvol>.new-<job>`` copy is there -> give it the name. Returns a warning
    (None when nothing was left over)."""
    current = os.path.join(top, subvol)
    if os.path.isdir(current):
        return None
    parent, base = os.path.split(current)
    try:
        leftovers = sorted(n for n in os.listdir(parent) if re.match(r"^%s\.new-\d+$" % re.escape(base), n))
    except OSError:
        leftovers = []
    if len(leftovers) != 1:
        raise HelperError("btrfs root subvolume %s is missing%s - repair by hand"
                          % (subvol, " (copies: %s)" % ", ".join(leftovers) if leftovers else ""))
    os.rename(os.path.join(parent, leftovers[0]), current)
    return "finished an interrupted root switch: %s renamed to %s" % (leftovers[0], base)


def fs_verify(plan, job_id, run_fn=None, top_base="/run"):
    """The snapshot of the plan still exists, is valid and belongs to the root."""
    run_fn = run_fn or run
    info = fs_probe(run_fn, top_base=top_base)
    if info["type"] != plan["type"]:
        raise HelperError("the root is %s now, the snapshot is %s" % (info["type"], plan["type"]))
    if info["split_mounts"]:
        raise HelperError(info["reason"])
    if plan["type"] == "btrfs":
        if info["subvol"] != plan["subvol"]:
            raise HelperError("the root subvolume is %s, the snapshot was taken of %s" % (info["subvol"], plan["subvol"]))
        if (info["reason"] or "").startswith("nested subvolumes"):  # created after the snapshot (F-09)
            raise HelperError(info["reason"] + " - a rollback would lose them")
        with TopMount(plan["device"], job_id, run_fn, top_base) as top:
            note = btrfs_finish_switch(top, plan["subvol"])
            if note:
                info["warnings"].append(note)
            path = os.path.join(top, ".ansipatch", plan["name"])
            if not os.path.isdir(path):
                raise HelperError("btrfs snapshot %s is gone (replaced by a later patch or removed)" % plan["name"])
            run_fn(["btrfs", "subvolume", "show", path])
        return {"ok": True, "detail": "btrfs snapshot .ansipatch/%s of subvolume %s" % (plan["name"], plan["subvol"]),
                "warnings": info["warnings"]}
    if (info["vg"], info["lv"]) != (plan["vg"], plan["lv"]):
        raise HelperError("the root is %s/%s, the snapshot was taken of %s/%s" % (info["vg"], info["lv"],
                                                                                 plan["vg"], plan["lv"]))
    row = _lv_row(plan, plan["name"], run_fn)
    if row is None:
        raise HelperError("snapshot %s/%s is gone (replaced by a later patch or removed)" % (plan["vg"], plan["name"]))
    if row["origin"] != plan["lv"]:
        raise HelperError("snapshot %s/%s belongs to %s, not to the root %s" % (plan["vg"], plan["name"],
                                                                               row["origin"] or "nothing", plan["lv"]))
    if not is_snapshot_of(row, plan["lv"]):
        raise HelperError("%s/%s is not a snapshot (lv_attr %s)" % (plan["vg"], plan["name"], row["lv_attr"]))
    if lv_invalid(row["lv_attr"]):
        raise HelperError("snapshot %s/%s is invalid (it ran out of space): it cannot be merged"
                          % (plan["vg"], plan["name"]))
    return {"ok": True, "detail": "%s snapshot %s/%s of %s" % (plan["type"], plan["vg"], plan["name"], plan["lv"]),
            "warnings": info["warnings"]}


def fs_merge(plan, job_id, run_fn=None, top_base="/run"):
    """Point the next boot at the snapshot: lvconvert --merge (deferred while the root is open) or
    swap the btrfs root subvolume for a writable snapshot of the read-only one.

    btrfs order (review F-08): the writable copy <subvol>.new-<job> is made FIRST, then two renames
    (current -> .pre-rollback-<job>, copy -> current) - no slow step runs while the root name is
    missing; a switch killed between the renames is finished by btrfs_finish_switch()."""
    run_fn = run_fn or run
    if plan["type"] == "btrfs":
        with TopMount(plan["device"], job_id, run_fn, top_base) as top:
            btrfs_finish_switch(top, plan["subvol"])
            current, new, aside = btrfs_switch_names(top, plan["subvol"], job_id)
            snap = os.path.join(top, ".ansipatch", plan["name"])
            if os.path.exists(aside):
                raise HelperError("%s already exists" % aside)
            if os.path.exists(new):  # an earlier attempt of this job stopped after the copy
                run_fn(["btrfs", "subvolume", "delete", new])
            run_fn(["btrfs", "subvolume", "snapshot", snap, new])
            os.rename(current, aside)
            try:
                os.rename(new, current)
            except OSError as exc:
                os.rename(aside, current)
                raise HelperError("cannot switch the root subvolume: %s (old root kept, copy left in %s)"
                                  % (exc, new))
        return {"merged": True, "detail": "subvolume %s replaced by a writable copy of .ansipatch/%s (old root kept "
                                          "as %s.pre-rollback-%s until the reboot is verified)"
                                          % (plan["subvol"], plan["name"], plan["subvol"], job_id)}
    _, out, err = run_fn(["lvconvert", "--merge", "%s/%s" % (plan["vg"], plan["name"])])
    return {"merged": True, "detail": " ".join((out + " " + err).split())[:500]}


def parse_subvolume_show(text):
    """``btrfs subvolume show <path>`` -> {"path": first line, "name", "uuid", "parent_uuid"}."""
    out = {"path": None, "name": None, "uuid": None, "parent_uuid": None}
    lines = [ln.rstrip() for ln in text.splitlines() if ln.strip()]
    if lines:
        out["path"] = lines[0].strip()
    for ln in lines[1:]:
        key, sep, value = ln.strip().partition(":")
        if not sep:
            continue
        key, value = key.strip().lower(), value.strip()
        if key == "name":
            out["name"] = value
        elif key == "uuid":
            out["uuid"] = value
        elif key == "parent uuid":
            out["parent_uuid"] = value
    return out


def nested_subvolumes(text):
    """``btrfs subvolume list -o <path>`` -> [paths]."""
    out = []
    for line in text.splitlines():
        if " path " in line:
            out.append(line.split(" path ", 1)[1].strip())
    return out


def fs_verify_merged(plan, job_id, run_fn=None, sleep=time.sleep, top_base="/run"):
    """After the reboot: the root is the snapshot; clean up what is left (btrfs: the old root and the
    used snapshot). A merge still running after MERGE_WAIT_S is only a warning (it finishes in the
    background)."""
    run_fn = run_fn or run
    warnings = []
    if plan["type"] == "btrfs":
        _, out, _ = run_fn(["btrfs", "subvolume", "show", "/"])
        root = parse_subvolume_show(out)
        if (root["name"] or "").strip("/") != plan["subvol"].split("/")[-1]:
            raise HelperError("the root subvolume after the reboot is %r, expected %r" % (root["name"], plan["subvol"]))
        with TopMount(plan["device"], job_id, run_fn, top_base) as top:
            note = btrfs_finish_switch(top, plan["subvol"])
            if note:
                warnings.append(note)
            snap = os.path.join(top, ".ansipatch", plan["name"])
            aside = "%s.pre-rollback-%s" % (os.path.join(top, plan["subvol"]), job_id)
            if os.path.isdir(snap):
                _, out, _ = run_fn(["btrfs", "subvolume", "show", snap])
                if root["parent_uuid"] and parse_subvolume_show(out)["uuid"] not in (None, root["parent_uuid"]):
                    raise HelperError("the root subvolume is not the copy of %s" % plan["name"])
            if os.path.isdir(aside):
                _, out, _ = run_fn(["btrfs", "subvolume", "list", "-o", aside])
                nested = nested_subvolumes(out)
                if nested:
                    warnings.append("the old root %s.pre-rollback-%s holds nested subvolumes (%s): kept - move "
                                    "their data and delete it by hand" % (plan["subvol"], job_id, ", ".join(nested[:5])))
                else:
                    run_fn(["btrfs", "subvolume", "delete", aside])
            if os.path.isdir(snap):
                run_fn(["btrfs", "subvolume", "delete", snap])  # used up
        return {"ok": True, "warnings": warnings}
    waited = 0
    while True:
        rows = dict((r["lv_name"], r) for r in parse_lvs(run_fn(
            ["lvs", "--noheadings", "--units", "b", "--nosuffix", "--separator", LV_SEP, "-o", LVS_FIELDS,
             plan["vg"]])[1]))
        if plan["name"] not in rows:
            return {"ok": True, "warnings": warnings}
        origin = rows.get(plan["lv"], {})
        merging = (origin.get("lv_attr") or " ")[0] == "O" or (rows[plan["name"]]["lv_attr"] or " ")[0] == "S"
        if not merging:
            raise HelperError("snapshot %s/%s still exists and is not merging: the root was NOT reverted"
                              % (plan["vg"], plan["name"]))
        if waited >= MERGE_WAIT_S:
            try:
                status = run_fn(["dmsetup", "status", "%s-%s" % (plan["vg"].replace("-", "--"),
                                                               plan["lv"].replace("-", "--"))])[1].strip()
            except HelperError:
                status = "?"
            warnings.append("the snapshot merge is still running after %ds (dmsetup: %s) - it completes in the "
                            "background" % (waited, status[:200]))
            return {"ok": True, "warnings": warnings}
        sleep(5)
        waited += 5


def fs_prune(info, job_id, keep, remove=None, run_fn=None, top_base="/run"):
    """Remove AnsiPatch snapshots the server no longer knows (job not in ``keep``) or asked to remove.
    Snapshots of jobs newer than this one (``job_id``) are kept: a patch may be taking one right now."""
    run_fn = run_fn or run
    keep = set(int(k) for k in keep or [])
    removed, warnings = [], []
    if not info["supported"] and info["type"] == "none":
        return {"removed": removed, "warnings": warnings}

    def doomed(snap_job):
        if remove is not None:
            return snap_job == int(remove)
        return snap_job not in keep and snap_job < int(job_id)

    try:
        if info["type"] in ("lvm-thin", "lvm-thick") and info["vg"] and info["lv"]:
            snapshots, foreign = lvm_snapshots(info["vg"], info["lv"], run_fn)
            warnings.extend(foreign_warning(row, info["lv"]) for row in foreign)
            for row in snapshots:
                snap_job = int(row["lv_name"].split("-", 1)[1])
                if doomed(snap_job):
                    run_fn(["lvremove", "-y", "%s/%s" % (row["vg_name"], row["lv_name"])])
                    removed.append(snap_job)
        elif info["type"] == "btrfs" and info["device"]:
            with TopMount(info["device"], job_id, run_fn, top_base) as top:
                for name in btrfs_snapshot_dirs(top):
                    snap_job = int(name.split("-", 1)[1])
                    if doomed(snap_job):
                        run_fn(["btrfs", "subvolume", "delete", os.path.join(top, ".ansipatch", name)])
                        removed.append(snap_job)
    except HelperError as exc:
        warnings.append("filesystem snapshot cleanup failed: %s" % exc)
    return {"removed": removed, "warnings": warnings}


# ----------------------------------------------------------------------------- boot after an fs rollback
MENU_ID_RE = re.compile(r"\$menuentry_id_option\s+'([^']+)'")
LINUX_RE = re.compile(r"^\s*linux(?:efi)?\s+(\S+)")


def grub_entry_for_kernel(grub_cfg, version):
    """The grub-reboot target of the (non-recovery) entry booting vmlinuz-<version>: "<submenu id>><entry id>"
    or "<entry id>" at the top level; None when there is none."""
    stack = []          # [(submenu id, depth inside it)]
    depth = 0
    entry = None        # (id, recovery, path of submenu ids) of the menuentry being read
    entry_depth = None
    for raw in grub_cfg.splitlines():
        line = raw.strip()
        opens, closes = line.count("{"), line.count("}")
        if line.startswith("submenu "):
            m = MENU_ID_RE.search(line)
            depth += opens - closes
            stack.append((m.group(1) if m else None, depth))
            continue
        if line.startswith("menuentry "):
            m = MENU_ID_RE.search(line)
            title = line.split("'")[1] if line.count("'") >= 2 else ""
            entry = (m.group(1) if m else None, "recovery" in title.lower() or (m and "-recovery-" in m.group(1)),
                     [s[0] for s in stack])
            depth += opens - closes
            entry_depth = depth
            continue
        if entry is not None:
            lm = LINUX_RE.match(line)
            if lm and lm.group(1).rsplit("/", 1)[-1] == "vmlinuz-" + version and not entry[1] and entry[0]:
                if None in entry[2]:
                    return None
                return ">".join(entry[2] + [entry[0]])
        depth += opens - closes
        if entry is not None and depth < entry_depth:
            entry, entry_depth = None, None
        while stack and depth < stack[-1][1]:
            stack.pop()
    return None


def boot_select(kernel, boot_separate, running=None, grub_cfg="/boot/grub/grub.cfg", run_fn=None, boot_dir="/boot"):
    """Make the next boot use the checkpoint's kernel when /boot is not part of the snapshot.
    Debian/Ubuntu: grub-reboot (one boot); RHEL family (BLS): grubby --set-default unless it already
    is the default. Returns warnings.

    The kernel RUNNING now says nothing about the one GRUB boots next: a patch that installed a
    kernel without rebooting leaves the old one running and the new one as the default - whose
    modules are gone from the reverted root (job #103: Rocky booted without modules, emergency mode).
    So the boot entry is always selected explicitly. ``running`` is only reported."""
    run_fn = run_fn or run
    running = running or platform.release()
    if not boot_separate:
        return {"action": "none", "detail": "/boot is part of the root snapshot", "warnings": []}
    if not kernel:
        return {"action": "none", "detail": "", "warnings": [
            "the checkpoint did not record its kernel - the next boot uses the default entry"]}
    if not os.path.exists(os.path.join(boot_dir, "vmlinuz-" + kernel)):
        return {"action": "none", "detail": "", "warnings": [
            "the checkpoint kernel %s is no longer in /boot: the host boots the newest kernel (its modules are "
            "gone with the rollback - boot-reconcile removes it afterwards)" % kernel]}
    if os.path.exists(grub_cfg):
        try:
            with open(grub_cfg) as fh:
                target = grub_entry_for_kernel(fh.read(), kernel)
        except OSError:
            target = None
        if target is None:
            return {"action": "none", "detail": "", "warnings": [
                "no GRUB entry boots vmlinuz-%s - the next boot uses the default entry" % kernel]}
        run_fn(["grub-reboot", target])  # one-shot; harmless when it already is the default
        return {"action": "grub-reboot", "detail": target, "warnings": []}
    image = os.path.join(boot_dir, "vmlinuz-" + kernel)
    try:
        current = run_fn(["grubby", "--default-kernel"])[1].strip()
    except HelperError:
        current = ""
    if current == image:
        return {"action": "none", "detail": "default kernel already %s" % kernel, "warnings": []}
    try:
        run_fn(["grubby", "--set-default", image])
    except HelperError as exc:
        return {"action": "none", "detail": "", "warnings": ["cannot select kernel %s: %s" % (kernel, exc)]}
    return {"action": "grubby", "detail": "%s (default was %s)" % (kernel, current or "?"), "warnings": []}


BOOT_FILE_PATTERNS = ("vmlinuz-%s", "initrd.img-%s", "initramfs-%s.img", "initramfs-%skdump.img", "config-%s",
                      "System.map-%s", "symvers-%s.gz", ".vmlinuz-%s.hmac")


def kernel_boot_files(boot_dir, version):
    """Files of one kernel version in /boot (+ its BLS entries). Symlinks (vmlinuz, initrd.img.old)
    are never returned."""
    names = set(p % version for p in BOOT_FILE_PATTERNS)
    out = []
    for name in sorted(os.listdir(boot_dir)):
        path = os.path.join(boot_dir, name)
        if name in names and not os.path.islink(path) and os.path.isfile(path):
            out.append(path)
    entries = os.path.join(boot_dir, "loader", "entries")
    if os.path.isdir(entries):
        for name in sorted(os.listdir(entries)):
            path = os.path.join(entries, name)
            if (name.endswith("-%s.conf" % version) or name == "%s.conf" % version) and not os.path.islink(path):
                out.append(path)
    return out


KERNEL_RELEASE_RE = re.compile(r"^\d+\.\d+\.\d+")


def boot_orphans(boot_dir, owned, keep):
    """Kernel versions in /boot whose package is gone (``owned(version)`` False), except ``keep``.
    Only real kernel releases (5.14.0-..., 6.8.0-...): the RHEL rescue kernel
    (vmlinuz-0-rescue-<machine id>) belongs to no package and must stay."""
    return [v for v in installed_kernels(boot_dir)
            if v not in keep and not v.startswith("0-rescue") and KERNEL_RELEASE_RE.match(v) and not owned(v)]


def kernel_owned(version, pkg_mgr, run_fn=None, boot_dir="/boot"):
    run_fn = run_fn or run
    paths = [os.path.join(boot_dir, "vmlinuz-" + version), "/lib/modules/%s/vmlinuz" % version]
    cmd = ["dpkg", "-S"] if pkg_mgr == "apt" else ["rpm", "-qf"]
    for path in paths if pkg_mgr != "apt" else paths[:1]:
        try:
            rc, _, _ = run_fn(cmd + [path], ok=(0, 1))
        except HelperError:
            return True  # cannot tell: keep it
        if rc == 0:
            return True
    return False


def boot_reconcile(pkg_mgr, boot_separate, checkpoint_kernel, running=None, boot_dir="/boot", run_fn=None):
    """After an fs rollback with a separate /boot: remove the kernels whose package went away with the
    root (vmlinuz/initrd/config/System.map + BLS entries) and regenerate grub.cfg (Debian family)."""
    run_fn = run_fn or run
    running = running or platform.release()
    warnings, removed = [], []
    if not boot_separate:
        return {"removed": removed, "warnings": warnings}
    keep = set([running, checkpoint_kernel])
    orphans = boot_orphans(boot_dir, lambda v: kernel_owned(v, pkg_mgr, run_fn, boot_dir), keep)
    real = [v for v in installed_kernels(boot_dir) if KERNEL_RELEASE_RE.match(v)]
    if orphans and len(real) - len(orphans) < 1:
        return {"removed": removed, "warnings": ["no kernel would be left in /boot - nothing removed"]}
    for version in orphans:
        for path in kernel_boot_files(boot_dir, version):
            try:
                os.unlink(path)
            except OSError as exc:
                warnings.append("cannot remove %s: %s" % (path, exc))
        removed.append(version)
    if removed and pkg_mgr == "apt" and os.path.exists(os.path.join(boot_dir, "grub", "grub.cfg")):
        try:
            run_fn(["update-grub"], timeout=300)
        except HelperError as exc:
            warnings.append("update-grub failed: %s" % exc)
    if checkpoint_kernel and running != checkpoint_kernel:
        warnings.append("running kernel %s, the checkpoint ran %s" % (running, checkpoint_kernel))
    return {"removed": removed, "warnings": warnings}


def cmd_boot_select(args):
    plan = load_json_file(args.plan, "filesystem rollback plan")
    print(json.dumps(boot_select(str(plan.get("kernel") or ""), bool(plan.get("boot_separate")))))


def cmd_boot_reconcile(args):
    plan = load_json_file(args.plan, "filesystem rollback plan")
    print(json.dumps(boot_reconcile(args.pkg_mgr, bool(plan.get("boot_separate")), str(plan.get("kernel") or ""))))


def cmd_installed_json(args):
    """The installed packages as JSON (rollback-fs.yml keeps it in a fact across the reboot)."""
    print(json.dumps(installed(args.pkg_mgr), separators=(",", ":")))


def cmd_fs_report(args):
    """Marker of a filesystem rollback: what changed (before vs. now), the usual scan data."""
    warnings = env_list("ANSIPATCH_EXTRA_WARNINGS")
    current = collect(args.pkg_mgr, warnings)
    changed = []
    if args.dry_run != "yes" and args.before:
        before = load_json_file(args.before, "package list before the rollback")
        changed = diff_installed(before if isinstance(before, dict) else {}, installed(args.pkg_mgr))
    current.update(kind="rollback", method="fs", changed=changed, warnings=warnings, dry_run=args.dry_run == "yes",
                   rebooted=args.rebooted == "yes", failed=args.failed == "yes",
                   fs_merged=args.merged == "yes" and args.dry_run != "yes")
    emit(current)


# ----------------------------------------------------------------------------- /etc restore (2.6)
ETC_RESTORE_MAX_FILES = 2000
ETC_RESTORE_MAX_BYTES = 64 * 1024 * 1024  # per file
ETC_MEMBER_NAME_MAX = 4096


def etc_member_name(name):
    """``etc/...`` member name normalised, or None (absolute, ``..``, outside etc/, NUL, too long).
    Same rules as the server (app/etcdiff.py member_name_problem): a backslash is an ordinary
    character (systemd unit names such as dev-virtio\x2dports-...)."""
    if (not isinstance(name, str) or not name or "\x00" in name or name.startswith("/")
            or len(name) > ETC_MEMBER_NAME_MAX):
        return None
    while name.startswith("./"):
        name = name[2:]
    name = name.rstrip("/")
    parts = name.split("/")
    if len(parts) < 2 or parts[0] != "etc" or any(p in ("", ".", "..") for p in parts):
        return None
    return name


def check_restore_members(tf):
    """Validate every member of a restore archive BEFORE anything is written: regular files only,
    names under etc/, no duplicates, size caps. Never relies on tarfile's extraction filters
    (Python < 3.12 / 3.8 hosts do not have them). Returns [(name, member)]."""
    out, seen = [], set()
    for m in tf.getmembers():
        name = etc_member_name(m.name)
        if name is None:
            raise HelperError("restore archive member outside etc/: %r" % m.name)
        if not m.isreg():
            raise HelperError("restore archive member is not a regular file: %s" % name)
        if m.size > ETC_RESTORE_MAX_BYTES:
            raise HelperError("restore archive member too large: %s (%d bytes)" % (name, m.size))
        if name in seen:
            raise HelperError("duplicate restore archive member: %s" % name)
        seen.add(name)
        out.append((name, m))
    if not out or len(out) > ETC_RESTORE_MAX_FILES:
        raise HelperError("a restore archive holds 1 to %d files (got %d)" % (ETC_RESTORE_MAX_FILES, len(out)))
    return out


def check_parents(root, name):
    """Every existing directory between ``root`` and ``root/name`` must be a real directory (a
    symlinked directory could point outside /etc). Returns the parent path; creates nothing."""
    path = root
    for part in name.split("/")[:-1]:
        path = os.path.join(path, part)
        if os.path.islink(path):
            raise HelperError("refusing to write through a symbolic link: %s" % path)
        if os.path.lexists(path) and not os.path.isdir(path):
            raise HelperError("not a directory: %s" % path)
    return path


def safe_parent(root, name):
    """Directory to write ``root/name`` into (checked again right before writing); missing
    components are created 0755."""
    path = root
    for part in name.split("/")[:-1]:
        path = os.path.join(path, part)
        if os.path.islink(path):
            raise HelperError("refusing to write through a symbolic link: %s" % path)
        if os.path.exists(path):
            if not os.path.isdir(path):
                raise HelperError("not a directory: %s" % path)
        else:
            os.mkdir(path, 0o755)
    return path


def preflight_restore(root, targets):
    """Check EVERY destination before the first byte is written (review F-26): under root/etc,
    parents are real directories (or missing), the target is absent, a regular file or a symbolic
    link (the link itself is replaced, never followed) - not a directory or a special file."""
    etc = os.path.join(root, "etc")
    for name, _, target in targets:
        if os.path.commonpath([os.path.abspath(target), etc]) != etc:
            raise HelperError("not under %s: %s" % (etc, target))
        check_parents(root, name)
        if os.path.islink(target) or not os.path.lexists(target):
            continue
        if os.path.isdir(target):
            raise HelperError("a directory exists where the file goes: %s" % target)
        if not os.path.isfile(target):
            raise HelperError("not a regular file (device, fifo or socket): %s" % target)


def fsync_dir(path):
    """Make a rename in ``path`` durable (POSIX only: directories cannot be opened on Windows)."""
    if os.name != "posix":
        return
    fd = os.open(path, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def write_restored_file(tf, m, parent, target, as_root):
    """One file: temp file in its directory, data + owner/mode/mtime, fsync, rename over the target,
    fsync the directory."""
    fd, tmp = tempfile.mkstemp(prefix=".ansipatch-restore-", dir=parent)
    try:
        with os.fdopen(fd, "wb") as out:
            src = tf.extractfile(m)
            while True:
                chunk = src.read(65536)
                if not chunk:
                    break
                out.write(chunk)
            if as_root and hasattr(os, "fchown"):
                os.fchown(out.fileno(), m.uid, m.gid)
            if hasattr(os, "fchmod"):
                os.fchmod(out.fileno(), m.mode & 0o7777)
            out.flush()
            os.fsync(out.fileno())
        if not hasattr(os, "fchmod"):
            os.chmod(tmp, m.mode & 0o7777)
        os.utime(tmp, (m.mtime, m.mtime))
        os.replace(tmp, target)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise
    fsync_dir(parent)


SELINUX_ENFORCE = "/sys/fs/selinux/enforce"  # exists while SELinux is enabled (enforcing or permissive)


def selinux_relabel(paths, run_fn=None, enforce_path=None, which=None):
    """Give restored files the SELinux label the policy wants for their path (review F-11).

    A file written to a temporary name and moved with os.replace gets the default label of its
    directory (etc_t), not the one of its path: /etc/shadow needs shadow_t, or logins/sshd break on an
    enforcing host. ``restorecon -F`` per file; failures are warnings (the files are written already)."""
    run_fn = run_fn or run
    enforce_path = enforce_path or SELINUX_ENFORCE
    if not paths or not os.path.exists(enforce_path):
        return []
    restorecon = (which or shutil.which)("restorecon")
    if not restorecon:
        return ["SELinux is enabled but restorecon was not found: check the labels of the restored files "
                "(ls -Z) - a wrong label on /etc/shadow breaks logins"]
    warnings = []
    for path in paths:
        try:
            run_fn([restorecon, "-F", path])
        except HelperError as exc:
            warnings.append("restorecon -F %s failed: %s" % (path, exc))
    return warnings


def cmd_etc_restore(args):
    """Write the selected /etc files from the checkpoint (2.6 #7). Never deletes a file: files added
    since the checkpoint stay. Every destination is checked first (preflight_restore): one bad
    destination and nothing is written. The current version of every file about to be replaced goes
    to ``--backup`` (tar.gz, 0600, in a 0700 directory). Each file is written to a temporary file in
    its directory, gets the archive's mode/uid/gid/mtime, is fsynced, then replaces the target with
    os.replace (directory fsynced) - a symbolic link at the target is replaced itself, never followed.
    A failure part-way stops the restore: the marker still lists ``restored`` (written so far) and
    ``failed`` ({file: reason}) and the command exits 2. On an SELinux host the written files are
    relabelled (restorecon -F). ACLs and other extended attributes of the replaced files are not kept
    (the archive does not carry them)."""
    root = os.path.abspath(args.root or "/")
    warnings = []
    try:
        tf = tarfile.open(args.archive, "r:gz")
    except (tarfile.TarError, OSError) as exc:
        raise HelperError("cannot open restore archive: %s" % exc)
    with tf:
        members = check_restore_members(tf)
        targets = [(name, m, os.path.join(root, *name.split("/"))) for name, m in members]
        preflight_restore(root, targets)
        backup_dir = os.path.dirname(os.path.abspath(args.backup))
        if not os.path.isdir(backup_dir):
            os.makedirs(backup_dir, 0o700)
        existing = [(name, target) for name, _, target in targets if os.path.lexists(target)]
        fd = os.open(args.backup, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "wb") as fh:
            with tarfile.open(fileobj=fh, mode="w:gz") as bt:
                for name, target in existing:
                    bt.add(target, arcname=name, recursive=False)  # symlinks are stored as links
        restored, failed = [], {}
        as_root = hasattr(os, "geteuid") and os.geteuid() == 0
        for name, m, target in targets:
            try:
                write_restored_file(tf, m, safe_parent(root, name), target, as_root)
            except (HelperError, OSError, tarfile.TarError) as exc:
                failed[name] = str(exc)[:500]
                break
            restored.append(name)
        warnings.extend(selinux_relabel([target for name, _, target in targets if name in restored]))
    if not as_root:
        warnings.append("not running as root: file owners were not restored")
    os_name, kernel = os_info()
    emit({"kind": "etc-restore", "restored": restored, "failed": failed, "backup": args.backup, "os": os_name,
          "kernel": kernel, "warnings": warnings})
    if failed:
        name = next(iter(failed))
        raise HelperError("restore stopped at %s: %s - %d file(s) written before it, %d not written; previous "
                          "versions are in %s" % (name, failed[name], len(restored),
                                                  len(targets) - len(restored) - 1, args.backup))


def cmd_etc_report(args):
    """etc.yml diff mode: the live /etc archive was fetched; the server compares it."""
    try:
        size = os.path.getsize(args.archive)
    except OSError as exc:
        raise HelperError("live /etc archive missing: %s" % exc)
    os_name, kernel = os_info()
    emit({"kind": "etc-diff", "archive_bytes": size, "os": os_name, "kernel": kernel, "warnings": []})


def cmd_status(args):
    """After a reboot job's reboot step: kernel and reboot-required state (pending updates are not touched).

    ``--skipped yes``: the host was not rebooted because it did not need it (reboot.yml without force);
    ``reason`` = "no reboot required", or "cannot tell if a reboot is needed" when the check could not tell."""
    warnings = env_list("ANSIPATCH_WARNINGS")
    os_name, kernel = os_info()
    required, known = reboot_state(args.pkg_mgr, warnings)
    result = {"kind": "reboot", "pkg_mgr": args.pkg_mgr, "os": os_name, "kernel": kernel,
              "reboot_required": required, "rebooted": args.rebooted == "yes", "warnings": warnings}
    if args.skipped == "yes":
        # skipped because the check said "no" - or because it could not tell (the warning says why)
        result.update(skipped=True, reason="no reboot required" if known else REBOOT_UNKNOWN)
    emit(result)


def main(argv=None):
    parser = argparse.ArgumentParser(description="AnsiPatch remote helper")
    sub = parser.add_subparsers(dest="command")
    sub.required = True
    yes_no = ("yes", "no")

    p = sub.add_parser("scan")
    p.add_argument("--pkg-mgr", required=True, choices=("apt", "dnf"))
    p.set_defaults(func=cmd_scan)

    p = sub.add_parser("prepare")
    p.add_argument("--pkg-mgr", required=True, choices=("apt", "dnf"))
    p.add_argument("--mode", required=True, choices=("all", "security", "packages"))
    p.add_argument("--state", required=True)
    p.set_defaults(func=cmd_prepare)

    p = sub.add_parser("reboot-required")
    p.add_argument("--pkg-mgr", required=True, choices=("apt", "dnf"))
    p.set_defaults(func=cmd_reboot_required)

    p = sub.add_parser("report")
    p.add_argument("--pkg-mgr", required=True, choices=("apt", "dnf"))
    p.add_argument("--state", required=True)
    p.add_argument("--kind", choices=("patch", "rollback"), default="patch")
    p.add_argument("--dry-run", choices=yes_no, default="no")
    p.add_argument("--rebooted", choices=yes_no, default="no")
    p.add_argument("--failed", choices=yes_no, default="no")
    p.set_defaults(func=cmd_report)

    p = sub.add_parser("checkpoint")
    p.add_argument("--pkg-mgr", required=True, choices=("apt", "dnf"))
    p.add_argument("--etc-archive")
    p.add_argument("--json-out", help="also write the checkpoint (same JSON as the marker) to this file")
    p.set_defaults(func=cmd_checkpoint)

    p = sub.add_parser("rollback-plan")
    p.add_argument("--pkg-mgr", choices=("apt", "dnf"), default="apt")
    p.add_argument("--targets", required=True)
    p.add_argument("--state", required=True)
    p.add_argument("--snapshot-url", default="https://snapshot.ubuntu.com")
    p.add_argument("--job-id", default="manual")
    p.add_argument("--allow-drift", choices=yes_no, default="no",
                   help="roll back packages changed since the patch too (default: refuse the host)")
    p.set_defaults(func=cmd_rollback_plan)

    p = sub.add_parser("rollback-check")
    p.add_argument("--pkg-mgr", choices=("apt", "dnf"), default="apt")
    p.add_argument("--state", required=True)
    p.add_argument("--probe-max", type=int, default=0, choices=range(len(PROBE_OFFSETS_DAYS) + 1),
                   metavar="0-%d" % len(PROBE_OFFSETS_DAYS),
                   help="earlier snapshots tried for a missing version (0 = off)")
    p.add_argument("--apt-root", help="the snapshot-only universe (probed snapshots go to its sources.list.d)")
    p.add_argument("--snapshot-url", default="https://snapshot.ubuntu.com")
    p.add_argument("--job-id", default="manual")
    p.set_defaults(func=cmd_rollback_check)

    p = sub.add_parser("status")
    p.add_argument("--pkg-mgr", required=True)
    p.add_argument("--rebooted", choices=yes_no, default="no")
    p.add_argument("--skipped", choices=yes_no, default="no",
                   help="the reboot was skipped because the host did not need one")
    p.set_defaults(func=cmd_status)

    p = sub.add_parser("fs-snapshot")
    p.add_argument("action", choices=("probe", "create", "prune", "verify", "merge", "verify-merged"))
    p.add_argument("--job-id", type=int, default=0)
    p.add_argument("--max-gb", type=int, default=4)
    p.add_argument("--keep", default="", type=lambda v: [int(x) for x in v.split(",") if x.strip().isdigit()],
                   help="prune: job ids whose snapshot the server still knows")
    p.add_argument("--remove", type=int, default=None, help="prune: remove only this job's snapshot")
    p.add_argument("--plan", help="verify/merge/verify-merged: filesystem rollback plan (JSON)")
    p.set_defaults(func=cmd_fs_snapshot)

    p = sub.add_parser("boot-select")
    p.add_argument("--plan", required=True)
    p.set_defaults(func=cmd_boot_select)

    p = sub.add_parser("boot-reconcile")
    p.add_argument("--plan", required=True)
    p.add_argument("--pkg-mgr", required=True, choices=("apt", "dnf"))
    p.set_defaults(func=cmd_boot_reconcile)

    p = sub.add_parser("installed-json")
    p.add_argument("--pkg-mgr", required=True, choices=("apt", "dnf"))
    p.set_defaults(func=cmd_installed_json)

    p = sub.add_parser("fs-report")
    p.add_argument("--pkg-mgr", required=True, choices=("apt", "dnf"))
    p.add_argument("--before")
    p.add_argument("--dry-run", choices=yes_no, default="no")
    p.add_argument("--merged", choices=yes_no, default="no")
    p.add_argument("--rebooted", choices=yes_no, default="no")
    p.add_argument("--failed", choices=yes_no, default="no")
    p.set_defaults(func=cmd_fs_report)

    p = sub.add_parser("etc-report")
    p.add_argument("--archive", required=True)
    p.set_defaults(func=cmd_etc_report)

    p = sub.add_parser("etc-restore")
    p.add_argument("--archive", required=True)
    p.add_argument("--backup", required=True)
    p.add_argument("--root", default="/", help="write below this directory instead of / (tests)")
    p.set_defaults(func=cmd_etc_restore)

    p = sub.add_parser("dump-packages")
    p.add_argument("--pkg-mgr", required=True, choices=("apt", "dnf"))
    p.add_argument("--out", required=True)
    p.set_defaults(func=cmd_dump_packages)

    args = parser.parse_args(argv)
    try:
        args.func(args)
    except HelperError as exc:
        sys.stderr.write("ansipatch helper error: %s\n" % exc)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
