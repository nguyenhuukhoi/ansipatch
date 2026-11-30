"""Documentation stays honest: links resolve, the settings and API references are complete, and the
living documents carry no lab data (lab addresses, internal proxy names, local machine paths).

Living documents = README.md and docs/*.md, except the reports of a release (review, test, UI test,
documentation audit) which quote the lab on purpose, and docs/history/ (kept as written).
"""
import re
from pathlib import Path

from app.db import SETTING_DEFAULTS
from app.routes import dashboard, groups, hosts, jobs, packages, schedules, settings
from conftest import ROOT

DOCS = ROOT / "docs"
REPORT_PREFIXES = ("REVIEW-", "TEST-", "UI-TEST-", "UI-VERIFY-", "DOC-AUDIT-")
LINK_RE = re.compile(r"!?\[[^\]]*\]\(([^)\s]+)(?:\s+\"[^\"]*\")?\)")
FENCE_RE = re.compile(r"^```.*?^```", re.S | re.M)
FORBIDDEN = ("172.28.", "fpt.", "proxy.", r"c:\users")  # compared lower-case


def markdown_files() -> list[Path]:
    return [ROOT / "README.md"] + sorted(DOCS.rglob("*.md"))


def living_docs() -> list[Path]:
    return [ROOT / "README.md"] + [p for p in sorted(DOCS.glob("*.md")) if not p.name.startswith(REPORT_PREFIXES)]


def relative_links(path: Path) -> list[str]:
    text = FENCE_RE.sub("", path.read_text(encoding="utf-8"))  # code blocks are examples, not links
    links = []
    for target in LINK_RE.findall(text):
        if re.match(r"^[a-z][a-z0-9+.-]*:", target, re.I) or target.startswith("#"):
            continue  # http(s), mailto, same-page anchors
        links.append(target.split("#", 1)[0])
    return links


def test_every_relative_link_resolves():
    broken = []
    for path in markdown_files():
        for target in relative_links(path):
            if not (path.parent / target).exists():
                broken.append(f"{path.relative_to(ROOT)} -> {target}")
    assert not broken, "broken links:\n" + "\n".join(broken)


def test_features_lists_every_setting():
    text = (DOCS / "FEATURES.md").read_text(encoding="utf-8")
    missing = [key for key in SETTING_DEFAULTS if f"`{key}`" not in text]
    assert not missing, f"settings missing from docs/FEATURES.md: {missing}"


def test_api_reference_lists_every_route():
    text = (DOCS / "API.md").read_text(encoding="utf-8")
    missing = []
    for module in (dashboard, groups, hosts, jobs, packages, schedules, settings):
        for route in module.router.routes:
            path = "/api" + re.sub(r":[a-z]+\}", "}", route.path)  # {path:path} is written {path}
            if f"`{path}`" not in text:
                missing.append(f"{sorted(route.methods)} {path}")
    assert not missing, "routes missing from docs/API.md:\n" + "\n".join(missing)


def test_living_docs_have_no_lab_data():
    hits = []
    for path in living_docs():
        for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
            lowered = line.lower()
            hits += [f"{path.relative_to(ROOT)}:{number}: {needle!r}" for needle in FORBIDDEN if needle in lowered]
    assert not hits, "lab data in living docs:\n" + "\n".join(hits)


def test_living_docs_exist_and_are_linked_from_readme():
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    for name in ("ARCHITECTURE", "FEATURES", "DEPLOY", "OPERATIONS", "API", "DATABASE", "SECURITY",
                 "DEVELOPER-GUIDE", "UI-GUIDE", "BACKLOG"):
        assert (DOCS / f"{name}.md").is_file(), name
        assert f"(docs/{name}.md)" in readme, f"README does not link docs/{name}.md"
