"""ONE-219: errors that came back several times are caught by a test instead of on the owner's machine.

NC-219-01 every API path the web writes down exists in the API, with the method the web uses.
NC-219-02 migration numbers and DATA-CONTRACT section numbers are used once, in one chain.
NC-219-03 test files that fix "today" when they are loaded run first, away from midnight in Vietnam.
"""

import re
from collections import Counter
from datetime import datetime, timedelta
from pathlib import Path

import conftest
import main
import pytest
from alembic.config import Config
from alembic.script import ScriptDirectory

API = Path(__file__).resolve().parent
ROOT = API.parent.parent
WEB = ROOT / "apps" / "web" / "app"
ANY = "\0"  # a ${...} part of a web path: only known when the page runs
CALL = re.compile(r"\b(load|apiGet|apiPost|apiPatch|apiDelete|apiUpload)\(\s*([\"`])(/org/.*?)\2")
QUOTED = re.compile(r"([\"`])(/org/[^\n]*?)\1")
METHOD = {"load": "GET", "apiGet": "GET", "apiPost": "POST", "apiPatch": "PATCH", "apiDelete": "DELETE", "apiUpload": "POST"}


def routes():
    """(method, path parts) of every route; a {parameter} part matches anything."""
    paths = main.app.openapi()["paths"]
    return [(m.upper(), p.strip("/").split("/")) for p, methods in paths.items() for m in methods]


def clean(path):
    """The web path without its query; ${...} becomes ANY. Nested templates only occur in queries."""
    path = re.sub(r"\$\{[^{}]*\}", ANY, path)
    return re.split(r"\?|\$\{", path)[0]


def exists(method, path, known):
    parts = clean(path).strip("/").split("/")

    def same(web, api):
        if api.startswith("{"):
            return web != ""
        if ANY in web:
            return re.fullmatch(".*".join(map(re.escape, web.split(ANY))), api) is not None
        return web == api

    return any(m == method and len(p) == len(parts) and all(map(same, parts, p)) for m, p in known)


def web_paths():
    """(file, method, path). Form builders (app/lib/*.mjs) only build POST paths (NC-211-02 holds them to the allowlist)."""
    for file in sorted([*WEB.rglob("*.js"), *WEB.rglob("*.mjs")]):
        text, name = file.read_text(encoding="utf-8"), str(file.relative_to(WEB))
        if name.startswith("lib/") and name.endswith(".mjs"):
            if name != "lib/api.mjs":
                yield from ((name, "POST", hit[2]) for hit in QUOTED.finditer(text))
            continue
        yield from ((name, METHOD[hit[1]], hit[3]) for hit in CALL.finditer(text))


def test_nc_219_01_web_paths_exist_in_the_api():
    known, found = routes(), list(web_paths())
    assert len(found) >= 170, f"only {len(found)} paths found: the pattern no longer reads the web code"
    missing = [f"{name}: {method} {path}" for name, method, path in found if not exists(method, path, known)]
    assert missing == []


def test_nc_219_01_check_sees_a_wrong_path_and_a_wrong_method():
    known = [("POST", ["org", "cases", "{case_id}", "note"]), ("GET", ["org", "stock"])]
    assert exists("POST", "/org/cases/${id}/note", known)
    assert exists("GET", "/org/stock?month=${m}", known)
    assert not exists("POST", "/org/cases/${id}/notes", known)
    assert not exists("GET", "/org/cases/${id}/note", known)
    assert not exists("POST", "/org/cases/note", known)


def test_nc_219_02_migrations_are_one_chain_with_unique_numbers():
    config = Config(str(API / "alembic.ini"))
    config.set_main_option("script_location", str(API / "migrations"))
    chain = [r.revision for r in ScriptDirectory.from_config(config).walk_revisions()]
    files = [f.stem for f in (API / "migrations" / "versions").glob("[0-9]*.py")]
    assert sorted(files) == sorted(chain), "file name and revision differ, or a file is outside the chain"
    twice = [n for n, count in Counter(name.split("_")[0] for name in files).items() if count > 1]
    assert twice == []
    numbers = [int(name.split("_")[0]) for name in chain]
    assert numbers == sorted(numbers, reverse=True), "a migration follows one with a higher number"


def test_nc_219_02_contract_sections_have_unique_numbers():
    text = (ROOT / "docs" / "DATA-CONTRACT.md").read_text(encoding="utf-8")
    numbers = re.findall(r"^## (\d+)\.", text, flags=re.MULTILINE)
    assert len(numbers) >= 100
    assert [n for n, count in Counter(numbers).items() if count > 1] == []


@pytest.mark.parametrize(("clock", "wait"), [
    ("23:40:00", 0), ("23:55:00", 12 * 60), ("23:59:59", 7 * 60 + 1), ("00:00:00", 7 * 60), ("00:06:59", 1),
    ("00:07:00", 0), ("12:00:00", 0),
])
def test_nc_219_03_run_waits_only_around_midnight(clock, wait):
    now = datetime.fromisoformat(f"2026-12-25T{clock}").replace(tzinfo=conftest.VN)
    assert conftest.midnight_wait(now) == timedelta(seconds=wait)


def test_nc_219_03_files_with_a_fixed_day_come_first(request):
    fixed = [conftest.fixes_day(item) for item in request.session.items]
    assert fixed == sorted(fixed, reverse=True)
