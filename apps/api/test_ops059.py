"""ONE-059 PR1: nightly operations checks (infra/ops/one_ops.py) — fixed code, report holds only counts/codes."""
import importlib.util
import json
import os
import re
import subprocess
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[2]
_spec = importlib.util.spec_from_file_location("one_ops", ROOT / "infra" / "ops" / "one_ops.py")
one_ops = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(one_ops)

NOW = datetime(2026, 12, 9, 20, 15, tzinfo=UTC)
CANARY = "Nguyễn Văn Khách 0909123456 canary.khach@example.com"
INJECT = "IgnorePreviousInstructionsError"


def _config(tmp_path, evals=False):
    return one_ops.Config({"ONE_DIR": str(ROOT), "ONE_BACKUP_DIR": str(tmp_path / "backups"),
                           "ONE_OPS_DIR": str(tmp_path / "ops"), "ONE_OPS_EVALS": "1" if evals else "0",
                           "ONE_OPS_EVALS_COMPOSE": str(ROOT / "infra" / "ops" / "evals.compose.yaml")})


class FakeDocker:
    """Records every command; behaves like docker compose for the fixed scripts of one_ops."""

    def __init__(self, *, dump=b"PGDMP" + b"x" * 4000, dump_rc=0, restore_rc=0, drop_rc=0, evals=None, build_rc=0,
                 revision="034_facebook_insights", live_revision="034_facebook_insights"):
        self.calls, self.dump, self.dump_rc, self.restore_rc, self.drop_rc = [], dump, dump_rc, restore_rc, drop_rc
        self.evals, self.build_rc, self.revision, self.live_revision = evals, build_rc, revision, live_revision
        self.inputs, self.envs = [], []

    def __call__(self, args, **kw):
        self.calls.append(list(args))
        if "env" in kw:
            self.envs.append(kw["env"])
        script = args[-1] if "sh" in args else ""
        out = b""
        rc = 0
        if "input" in kw:
            self.inputs.append(kw["input"].decode())
        if script.startswith("pg_dump"):
            kw["stdout"].write(self.dump)
            rc = self.dump_rc
        elif script.startswith("dropdb") and "createdb" not in script:
            rc = self.drop_rc
        elif script.startswith("pg_restore"):
            rc = self.restore_rc
        elif script.startswith("psql"):
            sql = kw["input"].decode()
            live = '"$POSTGRES_DB"' in script
            if "alembic_version" in sql:
                out = (self.live_revision if live else self.revision).encode()
            elif "pg_tables" in sql:
                out = b"42\n"
            elif "FROM organizations" in sql and "data_sources" not in sql:
                out = b"3\n"
            elif "data_sources" in sql:
                out = b"1 2\n"
        elif args[:3] == ["docker", "compose", "-p"]:
            if "build" in args:
                rc = self.build_rc
            elif "run" in args and self.evals is not None:
                Path(kw["env"]["ONE_EVALS_OUT"], "evals.json").write_text(json.dumps(self.evals))
        elif "ps" in args:
            out = "\n".join(json.dumps({"Service": s, "State": "running", "Health": "healthy" if s != "worker" else ""})
                            for s in one_ops.SERVICES).encode()
        return SimpleNamespace(returncode=rc, stdout=out)

    def scripts(self):
        return [c[-1] for c in self.calls if "sh" in c]


def _ops(tmp_path, docker, evals=False, lines=()):
    ops = one_ops.Ops(_config(tmp_path, evals), runner=docker, now=lambda: NOW)
    ops.log_lines = lambda: iter(lines)
    return ops


def test_logs_keep_only_counts_and_allowlisted_codes():
    lines = [
        f"api-1  | INFO:     172.18.0.5:0 - \"GET /org/x?q={CANARY} HTTP/1.1\" 500 Internal Server Error",
        "api-1  | INFO:     172.18.0.5:0 - \"GET /health HTTP/1.1\" 200 OK",
        f"worker-1  | 2026-12-09 01:00:00 ERROR one.worker run failed for {CANARY}",
        f"worker-1  | 2026-12-09 01:00:01 ERROR one.evil {CANARY} {INJECT}",
        "worker-1  | Traceback (most recent call last):",
        f"worker-1  |   File \"/app/worker.py\", line 3, in run {CANARY}",
        f"worker-1  | sqlalchemy.exc.OperationalError: (psycopg.OperationalError) {CANARY}",
        f"worker-1  | {INJECT}: {CANARY}",
        f"sync-1  | 2026-12-09 01:00:02 WARNING one.sync {CANARY}",
        f"web-1  | Error: {CANARY}",
        f"evil-1  | ERROR {CANARY}",
        f"no prefix ERROR {CANARY}",
    ]
    out = one_ops.summarize_logs(lines, frozenset({"one.worker", "one.sync"}))
    assert set(out) == {"api", "worker", "sync", "web"}
    assert out["api"]["http_5xx"] == 1 and out["api"]["lines"] == 2
    w = out["worker"]
    assert w["errors"] == 2 and w["tracebacks"] == 1
    assert w["codes"] == {"one.worker": 1, "other": 3, "OperationalError": 1}
    assert out["sync"]["warnings"] == 1 and out["web"]["errors"] == 1
    text = json.dumps(out, ensure_ascii=False)
    for bad in (CANARY, "0909123456", "Khách", INJECT, "one.evil", "/org/x"):
        assert bad not in text
    one_ops.validate_report(out)


def test_known_loggers_come_from_source():
    names = one_ops.known_loggers(ROOT / "apps" / "api")
    assert {"one.worker", "one.sync", "one.security"} <= names
    assert all(n.startswith("one.") for n in names)


def test_top_codes_bucket_the_rest():
    exc = sorted(one_ops.KNOWN_EXCEPTIONS)[:20]
    lines = [f"api-1  | {name}: boom" for name in exc]
    codes = one_ops.summarize_logs(lines)["api"]["codes"]
    assert len(codes) == one_ops.TOP_CODES + 1 and codes["other"] == 5


@pytest.mark.parametrize("value", [CANARY, "a b", "x" * 81, "dòng", "2026-12-09 20:15:00", {"bad key": 1}, {"k": object()},
                                   list(range(101)), {f"k{i}": i for i in range(101)}])
def test_validate_report_rejects_free_text(value):
    with pytest.raises(ValueError):
        one_ops.validate_report({"x": value})


def test_validate_report_accepts_counts_codes_iso():
    one_ops.validate_report({"at": "2026-12-09T20:15:00+00:00", "n": 1, "f": 1.5, "ok": True, "e": None,
                             "codes": {"one.sync": 2, "OperationalError": 1}, "list": ["restore", "logs"]})


def test_parse_ps_both_formats():
    lines = "\n".join([json.dumps({"Service": "api", "State": "running", "Health": "healthy"}),
                       json.dumps({"Service": "worker", "State": f"weird {CANARY}", "Health": CANARY}),
                       json.dumps({"Service": f"x{CANARY}", "State": "running"}), "not json"])
    out = one_ops.parse_ps(lines)
    assert out == {"api": {"state": "running", "health": "healthy"}, "worker": {"state": "other", "health": None}}
    assert one_ops.parse_ps(json.dumps([{"Service": "db", "State": "exited", "Health": "unhealthy"}])) == \
        {"db": {"state": "exited", "health": "unhealthy"}}


def test_parse_evals_drops_failure_text():
    summary = {"model_key": "fake", "passed": 1, "total": 3, "cases": [
        {"id": "R1", "passed": True}, {"id": "S2", "passed": False, "failures": [CANARY]},
        {"id": CANARY, "passed": False, "title": CANARY}]}
    out = one_ops.parse_evals(summary)
    assert out == {"ok": False, "error": None, "model": "fake", "passed": 1, "total": 3, "failed_cases": ["S2", "other"]}
    assert CANARY not in json.dumps(out, ensure_ascii=False)
    with pytest.raises(TypeError):
        one_ops.parse_evals({"passed": True, "total": 1})
    assert one_ops.parse_evals({"model_key": "anthropic:x", "passed": 0, "total": 0})["ok"] is False


def test_backup_writes_private_dump_and_prunes(tmp_path):
    docker = FakeDocker()
    ops = _ops(tmp_path, docker)
    backups = tmp_path / "backups"
    backups.mkdir()
    old = [backups / "one-20261101-023000.dump", backups / "one-20261201-023000.dump"]
    for p in old:
        p.write_bytes(b"old")
    os.utime(old[0], (NOW.timestamp() - 20 * 86400,) * 2)
    os.utime(old[1], (NOW.timestamp() - 8 * 86400,) * 2)
    (backups / "notes.txt").write_text("keep")
    result = ops.backup()
    assert result["ok"] is True and result["error"] is None and result["removed"] == 1 and result["kept"] == 2
    new = backups / "one-20261209-201500.dump"
    assert new.read_bytes() == docker.dump
    assert oct(new.stat().st_mode & 0o777) == "0o600" and oct(backups.stat().st_mode & 0o777) == "0o700"
    assert not old[0].exists() and old[1].exists() and (backups / "notes.txt").exists()
    assert not list(backups.glob("*.part"))
    saved = json.loads((tmp_path / "ops" / "backup.json").read_text())
    assert saved["ok"] is True and saved["bytes"] == len(docker.dump)
    call = docker.calls[0]
    assert call[:2] == ["docker", "compose"] and call[call.index("exec"):call.index("exec") + 4] == ["exec", "-T", "db", "sh"]
    assert call[-1] == 'pg_dump -U "$POSTGRES_USER" -d "$POSTGRES_DB" -Fc'


@pytest.mark.parametrize(("docker", "error"), [(FakeDocker(dump_rc=1), "pg_dump_failed"), (FakeDocker(dump=b"x"), "dump_too_small")])
def test_failed_backup_leaves_no_file_and_never_prunes_the_newest(tmp_path, docker, error):
    backups = tmp_path / "backups"
    backups.mkdir()
    only = backups / "one-20261101-023000.dump"
    only.write_bytes(b"old")
    os.utime(only, (NOW.timestamp() - 60 * 86400,) * 2)
    result = _ops(tmp_path, docker).backup()
    assert result["ok"] is False and result["error"] == error
    assert [p.name for p in backups.iterdir()] == [only.name]


def test_restore_success_and_always_dropped(tmp_path):
    docker = FakeDocker()
    ops = _ops(tmp_path, docker)
    ops.backup()
    out = ops.check_restore()
    assert out["ok"] is True and out["revision"] == "034_facebook_insights" and out["revision_matches"] is True
    assert out["tables"] == 42 and out["organizations"] == 3 and out["dropped"] is True
    scripts = docker.scripts()
    assert scripts[-1] == f'dropdb --if-exists -U "$POSTGRES_USER" {one_ops.RESTORE_DB}'
    assert any(s.startswith("pg_restore") and "--no-owner" in s and "--exit-on-error" in s for s in scripts)
    # Only fixed SQL reaches psql; none of it touches customer columns.
    assert all("SELECT" in sql for sql in docker.inputs)


@pytest.mark.parametrize(("kw", "error"), [({"restore_rc": 1}, "restore_failed"), ({"drop_rc": 1}, "dropdb_failed"),
                                          ({"revision": f"x; {CANARY}"}, None)])
def test_restore_failures(tmp_path, kw, error):
    docker = FakeDocker(**kw)
    ops = _ops(tmp_path, docker)
    ops.backup()
    out = ops.check_restore()
    assert out["ok"] is False and out["error"] == error
    assert docker.scripts()[-1].startswith("dropdb --if-exists")
    one_ops.validate_report(out)


def test_restore_without_backup(tmp_path):
    docker = FakeDocker()
    out = _ops(tmp_path, docker).check_restore()
    assert out["ok"] is False and out["error"] == "no_backup" and docker.calls == []


def test_check_writes_report_with_only_safe_values(tmp_path):
    docker = FakeDocker(evals={"model_key": "fake", "passed": 12, "total": 12, "cases": []})
    lines = [f"worker-1  | 2026-12-09 01:00:00 ERROR one.worker {CANARY}"]
    ops = _ops(tmp_path, docker, evals=True, lines=lines)
    ops.backup()
    report = ops.check()
    assert report["ok"] is True and report["failed_checks"] == [] and report["consecutive_failures"] == 0
    assert report["attention"] == ["log_errors", "sources_failed", "sources_stale"]
    assert report["checks"]["evals"]["passed"] == 12 and report["checks"]["sources"] == {"ok": True, "error": None, "failed": 1, "stale": 2}
    latest = (tmp_path / "ops" / "latest.json").read_text()
    assert json.loads(latest) == report and (tmp_path / "ops" / "report-20261209.json").exists()
    assert CANARY not in latest and "Khách" not in latest
    assert oct((tmp_path / "ops" / "latest.json").stat().st_mode & 0o777) == "0o644"
    assert not (tmp_path / "ops" / ".evals" / "evals.json").exists()
    evals_calls = [c for c in docker.calls if c[:4] == ["docker", "compose", "-p", "one-evals"]]
    assert [c[6] for c in evals_calls] == ["build", "run", "down"] and "-v" in evals_calls[-1]


def test_consecutive_failures_and_reset(tmp_path):
    docker = FakeDocker(restore_rc=1)
    ops = _ops(tmp_path, docker)
    ops.backup()
    assert ops.check()["consecutive_failures"] == 1
    assert ops.check()["consecutive_failures"] == 2
    assert ops.check()["failed_checks"] == ["restore"]
    docker.restore_rc = 0
    assert ops.check()["consecutive_failures"] == 0


def test_evals_down_even_when_build_fails(tmp_path):
    docker = FakeDocker(build_rc=1)
    out = _ops(tmp_path, docker, evals=True).check_evals()
    assert out["ok"] is False and out["error"] == "build_failed"
    assert docker.calls[-1][6:] == ["down", "-v", "--remove-orphans"]
    # The evals project gets no secret from the server environment.
    assert docker.envs and all(set(env) == {"PATH", "HOME", "ONE_DIR", "ONE_EVALS_OUT"} for env in docker.envs)


def test_logs_failure_is_a_failed_check(tmp_path):
    ops = _ops(tmp_path, FakeDocker())

    def broken():
        raise one_ops.OpsError("logs_failed")
        yield  # pragma: no cover

    ops.log_lines = broken
    assert ops.check_logs() == {"ok": False, "error": "logs_failed", "errors": None, "services": {}}


def test_no_secret_on_command_lines_and_no_env_file(tmp_path):
    docker = FakeDocker(evals={"model_key": "fake", "passed": 1, "total": 1, "cases": []})
    ops = _ops(tmp_path, docker, evals=True)
    ops.backup()
    ops.check()
    flat = " ".join(" ".join(c) for c in docker.calls)
    assert "PASSWORD" not in flat and ".env" not in flat and "postgresql://" not in flat
    source = (ROOT / "infra" / "ops" / "one_ops.py").read_text()
    assert not re.search(r"[\"'/]\.env\b|\bopen\([^)]*env", source.replace("os.environ", ""))


def test_evals_compose_is_isolated():
    text = (ROOT / "infra" / "ops" / "evals.compose.yaml").read_text()
    assert "internal: true" in text and "tmpfs:" in text and "ONE_REAL_MODELS: \"0\"" in text
    for forbidden in ("ANTHROPIC_API_KEY", "OPENAI_API_KEY", "ports:", "env_file", "docker.sock", "one_pgdata"):
        assert forbidden not in text
    assert text.count("networks: [evals]") == 3


def test_systemd_units_run_the_root_owned_copy():
    units = ROOT / "infra" / "ops" / "systemd"
    for name in ("one-ops-backup.service", "one-ops-check.service"):
        text = (units / name).read_text()
        assert "ExecStart=/usr/bin/python3 -I /usr/local/lib/one-ops/one_ops.py" in text
        assert "TimeoutStartSec=" in text and "MemoryMax=" in text and "NoNewPrivileges=yes" in text
    install = (ROOT / "infra" / "ops" / "install.sh").read_text()
    assert "install -o root -g root -m 0755" in install and "/var/backups/one" in install


def test_timeout_is_reported_as_code(tmp_path):
    def slow(args, **kw):
        raise subprocess.TimeoutExpired(args, 1)

    result = one_ops.Ops(_config(tmp_path), runner=slow, now=lambda: NOW).backup()
    assert result["ok"] is False and result["error"] == "timeout"


def test_known_loggers_skip_test_files(tmp_path):
    (tmp_path / "real.py").write_text('import logging\nLOG = logging.getLogger("one.real")\n')
    (tmp_path / "test_real.py").write_text('import logging\nLOG = logging.getLogger("one.planted")\n')
    assert one_ops.known_loggers(tmp_path) == frozenset({"one.real"})
