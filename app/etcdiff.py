"""/etc compare and restore (2.6): read checkpoint and live /etc archives, never extract them.

Both archives come from a managed host (the checkpoint's etc.tar.gz from patch.yml, the live
one from etc.yml) and are UNTRUSTED: they are only read with ``tarfile`` member by member,
member names are validated (``etc`` or ``etc/...``, relative, no ``..``), sizes are capped, and
nothing is ever written to the AnsiPatch server's file system except the restore archive, which
is built here from the selected regular files of the checkpoint archive.

Limits (review F-19): the archive is read as a STREAM through a counter of decompressed bytes
(_CountingReader), so every byte tarfile consumes - headers, PAX/GNU long-name records, directories,
skipped or rejected members - counts towards MAX_TOTAL_BYTES; every member header counts towards
MAX_ENTRIES; a name longer than MAX_NAME_LEN is rejected.

compare_archives(old, new) -> {entries, diffs, summary, truncated, rejected, diff_truncated}
    entry   {path, status: added|removed|modified|same, type: file|symlink|hardlink|other,
             changes: [content, mode, owner, type, target], size_old/new, mode_old/new,
             owner_old/new, target_old/new, diff: bool, restorable: bool}
    diffs   {path: unified diff} for text files <= MAX_TEXT_BYTES (NUL = binary), <= MAX_DIFF_TOTAL
"""
from __future__ import annotations

import difflib
import gzip
import hashlib
import posixpath
import tarfile
import zlib
from pathlib import Path

MAX_ENTRIES = 20_000                 # member headers of one archive (directories and rejected ones too)
MAX_NAME_LEN = 4096
MAX_TEXT_BYTES = 256 * 1024          # unified diff only for files up to this size
MAX_DIFF_TOTAL = 2 * 1024 * 1024     # all diffs of one host together
MAX_ARCHIVE_BYTES = 64 * 1024 * 1024  # compressed size of an archive we agree to read
MAX_TOTAL_BYTES = 512 * 1024 * 1024  # uncompressed bytes read from one archive (gzip bomb guard)
MAX_RESTORE_FILES = 2000
MAX_REJECTED_LISTED = 50
LIVE_ARCHIVE_NAME = "etc-live.tar.gz"
RESTORE_ARCHIVE_NAME = "restore.tar.gz"


class ArchiveError(ValueError):
    """An archive that cannot be used (too big, not a tar.gz, ...)."""


def member_name_problem(name: str) -> tuple[str | None, str | None]:
    """(normalised name under etc/, None) or (None, why it is refused).

    Accepts ``etc``, ``etc/...`` and ``./etc/...``; refuses empty names, NUL, absolute paths, ``..``
    / ``.`` / empty components, names longer than MAX_NAME_LEN and anything outside etc/.
    A backslash is an ordinary character in a Linux file name (systemd escapes ``-`` in unit names
    as ``\x2d``: ``dev-virtio\x2dports-...device.wants``) and is accepted (UI test B-7)."""
    if not isinstance(name, str) or not name:
        return None, "empty name"
    if "\x00" in name:
        return None, "NUL byte in the name"
    if len(name) > MAX_NAME_LEN:
        return None, f"name longer than {MAX_NAME_LEN} characters"
    if name.startswith("/"):
        return None, "absolute path"
    while name.startswith("./"):
        name = name[2:]
    name = name.rstrip("/")
    parts = name.split("/")
    if ".." in parts:
        return None, "'..' in the path"
    if any(p in ("", ".") for p in parts):
        return None, "unsupported name (empty or '.' component)"
    norm = posixpath.normpath(name)
    if norm != name or not (norm == "etc" or norm.startswith("etc/")):
        return None, "outside etc/"
    return norm, None


def safe_member_name(name: str) -> str | None:
    """Normalised member name under etc/, or None when it is not acceptable (see member_name_problem)."""
    return member_name_problem(name)[0]


class _CountingReader:
    """Read-only stream of the DECOMPRESSED archive that raises ArchiveError once more than ``limit``
    bytes went through it (review F-19: the gzip bomb guard covers every byte tarfile reads)."""

    def __init__(self, raw, limit: int):
        self._gz = gzip.GzipFile(fileobj=raw, mode="rb")
        self._limit = limit
        self.count = 0

    def read(self, size: int = -1) -> bytes:
        data = self._gz.read(size)
        self.count += len(data)
        if self.count > self._limit:
            raise ArchiveError(f"archive expands beyond {self._limit} bytes")
        return data

    def close(self) -> None:
        self._gz.close()


def _owner(m: tarfile.TarInfo) -> str:
    return f"{m.uname or m.uid}:{m.gname or m.gid}"


def _kind(m: tarfile.TarInfo) -> str:
    if m.isreg():
        return "file"
    if m.issym():
        return "symlink"
    if m.islnk():
        return "hardlink"
    return "other"


_READ_ERRORS = (tarfile.TarError, OSError, EOFError, zlib.error)


class _Archive:
    """Context manager: a tar.gz opened as a forward-only stream behind a _CountingReader."""

    def __init__(self, path: Path):
        path = Path(path)
        try:
            size = path.stat().st_size
        except OSError as exc:
            raise ArchiveError(f"archive not readable: {exc}")
        if size > MAX_ARCHIVE_BYTES:
            raise ArchiveError(f"archive too large ({size} bytes, limit {MAX_ARCHIVE_BYTES})")
        try:
            self._raw = open(path, "rb")
        except OSError as exc:
            raise ArchiveError(f"archive not readable: {exc}")
        self._reader = _CountingReader(self._raw, MAX_TOTAL_BYTES)
        try:
            self.tar = tarfile.open(fileobj=self._reader, mode="r|")
        except ArchiveError:
            self.close()
            raise
        except _READ_ERRORS as exc:
            self.close()
            raise ArchiveError(f"not a tar.gz archive: {exc}")

    def close(self) -> None:
        for f in (getattr(self, "tar", None), self._reader, self._raw):
            try:
                if f is not None:
                    f.close()
            except _READ_ERRORS:
                pass

    def __enter__(self) -> tarfile.TarFile:
        return self.tar

    def __exit__(self, *exc) -> None:
        self.close()


def _open(path: Path) -> _Archive:
    return _Archive(path)


def _rejection(name: str, reason: str) -> str:
    return f"{str(name)[:300]} ({reason})"


def read_archive(path: Path, keep_text: bool = True) -> dict:
    """{entries: {path: info}, rejected: ["name (reason)"], truncated: bool}. Directories are skipped.

    info: type, size, mode, owner, uid, gid, target (links), sha256 + data (regular files; data only
    up to MAX_TEXT_BYTES and when keep_text). ``truncated``: more than MAX_ENTRIES member headers."""
    entries: dict[str, dict] = {}
    rejected: list[str] = []
    truncated = False
    headers = 0
    with _open(path) as tf:
        try:
            for m in tf:
                headers += 1
                if headers > MAX_ENTRIES:
                    truncated = True
                    break
                if m.isdir():
                    continue
                name, why = member_name_problem(m.name)
                if name == "etc":
                    name, why = None, "not a file under etc/"
                if name is None or name in entries:
                    text = _rejection(m.name, why or "duplicate member")
                    if len(rejected) < MAX_REJECTED_LISTED and text not in rejected:
                        rejected.append(text)
                    continue
                info = {"type": _kind(m), "size": m.size if m.isreg() else 0, "mode": m.mode & 0o7777,
                        "owner": _owner(m), "uid": m.uid, "gid": m.gid,
                        "target": m.linkname if (m.issym() or m.islnk()) else None, "sha256": None, "data": None}
                if m.isreg():
                    digest = hashlib.sha256()
                    keep = keep_text and m.size <= MAX_TEXT_BYTES
                    chunks = []
                    f = tf.extractfile(m)
                    while f is not None:
                        chunk = f.read(65536)  # counted by _CountingReader
                        if not chunk:
                            break
                        digest.update(chunk)
                        if keep:
                            chunks.append(chunk)
                    info["sha256"] = digest.hexdigest()
                    if keep:
                        info["data"] = b"".join(chunks)
                entries[name] = info
        except _READ_ERRORS as exc:
            raise ArchiveError(f"broken archive: {exc}")
    return {"entries": entries, "rejected": rejected, "truncated": truncated}


def _is_text(data: bytes | None) -> bool:
    return data is not None and b"\x00" not in data


def _diff(path: str, old: bytes | None, new: bytes | None) -> str:
    a = (old or b"").decode("utf-8", "replace").splitlines(keepends=True)
    b = (new or b"").decode("utf-8", "replace").splitlines(keepends=True)
    lines = difflib.unified_diff(a, b, fromfile=f"checkpoint/{path}" if old is not None else "/dev/null",
                                 tofile=f"live/{path}" if new is not None else "/dev/null")
    return "".join(line if line.endswith("\n") else line + "\n\\ No newline at end of file\n" for line in lines)


def compare_archives(old_path: Path, new_path: Path) -> dict:
    """Compare the checkpoint /etc (old) with the live /etc (new). See the module docstring."""
    old, new = read_archive(old_path), read_archive(new_path)
    oe, ne = old["entries"], new["entries"]
    entries: list[dict] = []
    diffs: dict[str, str] = {}
    diff_total, diff_truncated = 0, False
    counts = {"added": 0, "removed": 0, "modified": 0, "same": 0}
    for path in sorted(set(oe) | set(ne)):
        a, b = oe.get(path), ne.get(path)
        entry: dict = {"path": path, "changes": [], "diff": False,
                       "type": (a or b)["type"], "restorable": bool(a and a["type"] == "file")}
        if a is not None:
            entry.update(size_old=a["size"], mode_old=f"{a['mode']:04o}", owner_old=a["owner"])
            if a["target"] is not None:
                entry["target_old"] = a["target"]
        if b is not None:
            entry.update(size_new=b["size"], mode_new=f"{b['mode']:04o}", owner_new=b["owner"])
            if b["target"] is not None:
                entry["target_new"] = b["target"]
        if a is None:
            entry["status"] = "added"
        elif b is None:
            entry["status"] = "removed"
        else:
            if a["type"] != b["type"]:
                entry["changes"].append("type")
            elif a["type"] == "file" and a["sha256"] != b["sha256"]:
                entry["changes"].append("content")
            elif a["target"] != b["target"]:
                entry["changes"].append("target")
            if a["mode"] != b["mode"]:
                entry["changes"].append("mode")
            if a["owner"] != b["owner"]:
                entry["changes"].append("owner")
            entry["status"] = "modified" if entry["changes"] else "same"
        counts[entry["status"]] += 1
        wants_diff = entry["status"] in ("added", "removed") or "content" in entry["changes"]
        if wants_diff and entry["type"] == "file":
            da, db_ = (a or {}).get("data"), (b or {}).get("data")
            sides_ok = (a is None or _is_text(da)) and (b is None or _is_text(db_))
            if sides_ok:
                text = _diff(path, da if a else None, db_ if b else None)
                if diff_total + len(text) <= MAX_DIFF_TOTAL:
                    diffs[path] = text
                    diff_total += len(text)
                    entry["diff"] = True
                else:
                    diff_truncated = True
        entries.append(entry)
    return {"entries": entries, "diffs": diffs, "summary": counts,
            "truncated": old["truncated"] or new["truncated"], "diff_truncated": diff_truncated,
            "rejected": list(dict.fromkeys(old["rejected"] + new["rejected"]))[:MAX_REJECTED_LISTED]}


def check_restore_files(archive: Path, files: list[str]) -> tuple[list[str], list[str]]:
    """(normalised wanted paths, problems) - each must be a regular file of the checkpoint archive."""
    wanted, problems = [], []
    for f in files:
        name, why = member_name_problem(f)
        if name is None or name == "etc":
            problems.append(f"{f!r}: {why or 'not a file under etc/'}")
        elif name not in wanted:
            wanted.append(name)
    if problems:
        return wanted, problems
    found = read_archive(archive, keep_text=False)["entries"]
    for name in wanted:
        info = found.get(name)
        if info is None:
            problems.append(f"{name}: not in the checkpoint archive")
        elif info["type"] != "file":
            problems.append(f"{name}: not a regular file in the checkpoint archive ({info['type']})")
    return wanted, problems


def build_restore_archive(checkpoint_archive: Path, files: list[str], dest: Path) -> list[str]:
    """Copy the selected regular files (data, mode, uid/gid, names, mtime) from the checkpoint archive
    into a new tar.gz for etc.yml. Raises ArchiveError when a file is missing or not regular."""
    wanted, problems = check_restore_files(checkpoint_archive, files)
    if problems:
        raise ArchiveError("; ".join(problems[:20]))
    if not wanted or len(wanted) > MAX_RESTORE_FILES:
        raise ArchiveError(f"between 1 and {MAX_RESTORE_FILES} files can be restored")
    written: list[str] = []
    dest = Path(dest)
    dest.parent.mkdir(parents=True, exist_ok=True)
    with _open(checkpoint_archive) as src, tarfile.open(str(dest), mode="w:gz", format=tarfile.PAX_FORMAT) as out:
        try:
            for m in src:
                name = safe_member_name(m.name)
                if name not in wanted or name in written or not m.isreg():
                    continue
                info = tarfile.TarInfo(name)
                info.size, info.mode, info.mtime = m.size, m.mode & 0o7777, m.mtime
                info.uid, info.gid, info.uname, info.gname = m.uid, m.gid, m.uname, m.gname
                out.addfile(info, src.extractfile(m))
                written.append(name)
        except _READ_ERRORS as exc:
            raise ArchiveError(f"broken archive: {exc}")
    missing = sorted(set(wanted) - set(written))
    if missing:
        raise ArchiveError(f"not found in the checkpoint archive: {', '.join(missing[:20])}")
    return written


def live_archive_path(job_dir: Path, host: str) -> Path:
    return Path(job_dir) / host / LIVE_ARCHIVE_NAME
