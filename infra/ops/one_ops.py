#!/usr/bin/env python3
"""ONE-059: nightly operations checks for a ONE server, as fixed code without any model (ADR-0006 D10, #107 M1/M2).

Runs as root from systemd (install.sh copies this file to a root-owned path), never from a model or CLI agent.

  backup  pg_dump -Fc inside the compose service "db" into BACKUP_DIR (dir 0700, files 0600), keep KEEP_DAYS days.
  check   restore the newest backup into a throwaway database and drop it, count log errors of the last
          24 hours by code, disk usage, container state, stopped data sources and (optionally) the agent
          evaluation suite on the fake model in its own compose project with its own Postgres on tmpfs.

The report (OUT_DIR/latest.json) holds only numbers, booleans, timestamps and codes from fixed allowlists:
no log line, no customer value, no database content. validate_report enforces this before any write, so a
later reader (the one-runner CLI of PR2, the Engineering agent) never sees untrusted text.

Passwords stay inside the db container ("$POSTGRES_USER" expands there); this script never reads .env.
Python standard library only.
"""
import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

VERSION = 1
RESTORE_DB = "one_restore_check"
SERVICES = ("db", "api", "worker", "sync", "web")
LOG_SERVICES = ("api", "worker", "sync", "web", "migrate", "db")
MAX_BACKUP_AGE_HOURS = 26
MIN_BACKUP_BYTES = 1024
MIN_TABLES = 10
DISK_LIMIT_PERCENT = 85
TOP_CODES = 15
KEEP_REPORTS = 30
# Exception names that may appear as codes. Anything else counts as "other"; a name taken from a log line
# is never copied unless it is in this list, so a customer value cannot reach the report through a code.
KNOWN_EXCEPTIONS = frozenset("""
ArithmeticError AssertionError AttributeError BlockingIOError BrokenPipeError BufferError ConnectionAbortedError
ConnectionError ConnectionRefusedError ConnectionResetError EOFError FileExistsError FileNotFoundError
FloatingPointError ImportError IndexError InterruptedError IsADirectoryError KeyError LookupError MemoryError
ModuleNotFoundError NameError NotADirectoryError NotImplementedError OSError OverflowError PermissionError
ProcessLookupError RecursionError ReferenceError RuntimeError StopIteration SyntaxError SystemError TimeoutError
TypeError UnboundLocalError UnicodeDecodeError UnicodeEncodeError UnicodeError ValueError ZeroDivisionError
CancelledError InvalidStateError IncompleteReadError BadZipFile
OperationalError IntegrityError ProgrammingError DataError InternalError InterfaceError DatabaseError
DBAPIError NoResultFound MultipleResultsFound PendingRollbackError StatementError ResourceClosedError
SerializationFailure DeadlockDetected QueryCanceled LockNotAvailable UniqueViolation ForeignKeyViolation
CheckViolation InsufficientPrivilege UndefinedTable UndefinedColumn
ConnectError ConnectTimeout ReadTimeout WriteTimeout PoolTimeout TimeoutException HTTPStatusError HTTPError
RemoteProtocolError ProxyError TooManyRedirects
ValidationError UnexpectedModelBehavior ModelHTTPError UsageLimitExceeded
APIError APIConnectionError APITimeoutError RateLimitError AuthenticationError PermissionDeniedError
BadRequestError NotFoundError InternalServerError OverloadedError
SMTPException SMTPAuthenticationError SMTPServerDisconnected SMTPRecipientsRefused SMTPDataError
JSONDecodeError CryptoError
""".split())  # noqa: SIM905 - one name per word, easy to extend
LOGGER_IN_SOURCE = re.compile(r"""getLogger\(\s*["'](one\.[a-z_]{1,30})["']\s*\)""")
PREFIX = re.compile(r"^([a-z0-9_]+?)-\d+\s+\|\s?(.*)$")
LEVEL = re.compile(r"\b(ERROR|CRITICAL|WARNING)\b")
LOGGER_AFTER_LEVEL = re.compile(r"\b(?:ERROR|CRITICAL|WARNING)\s+(one\.[a-z_]{1,30})\b")
TRACE_END = re.compile(r"^((?:[a-z_][a-z0-9_]*\.)*[A-Z][A-Za-z0-9]{2,40})(?::|$)")
WORD = re.compile(r"\b[A-Z][A-Za-z0-9]{2,40}\b")
HTTP_5XX = re.compile(r'"\s?[A-Z]{3,7} [^"]{0,2000} HTTP/[0-9.]+"\s+5\d\d\b')
REVISION = re.compile(r"^[0-9]{3}_[a-z0-9_]{1,60}$")
CASE_ID = re.compile(r"^[A-Z][0-9]{1,2}$")
CODE = re.compile(r"^[A-Za-z0-9_.:-]{1,80}$")
ISO = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\+00:00$")
DUMP = re.compile(r"^one-\d{8}-\d{6}\.dump$")


class OpsError(Exception):
    """A failed step; the message is a fixed code, never command output."""


def _env_int(name, default, low, high):
    try:
        value = int(os.environ.get(name, default))
    except ValueError:
        return default
    return min(max(value, low), high)


class Config:
    def __init__(self, env=None):
        env = os.environ if env is None else env
        self.one_dir = Path(env.get("ONE_DIR", "/opt/one"))
        self.backup_dir = Path(env.get("ONE_BACKUP_DIR", "/var/backups/one"))
        self.out_dir = Path(env.get("ONE_OPS_DIR", "/var/lib/one-ops"))
        self.keep_days = _env_int("ONE_BACKUP_KEEP_DAYS", 14, 1, 90)
        self.evals = env.get("ONE_OPS_EVALS", "0") == "1"
        self.evals_compose = Path(env.get("ONE_OPS_EVALS_COMPOSE", "/usr/local/lib/one-ops/evals.compose.yaml"))


def _run(args, **kw):
    return subprocess.run(args, check=False, **kw)


class Ops:
    def __init__(self, config, runner=_run, now=None):
        self.c = config
        self.run = runner
        self.now = now or (lambda: datetime.now(timezone.utc))

    # --- docker compose helpers (fixed argument lists, no host shell) ---
    def compose(self, *args):
        return ["docker", "compose", "--project-directory", str(self.c.one_dir), "-f", str(self.c.one_dir / "compose.yaml"), *args]

    def db_sh(self, script, *, stdin=None, stdout=subprocess.PIPE, timeout=600, input_text=None):
        """Run a fixed script in the db container; "$POSTGRES_USER"/"$POSTGRES_DB" expand inside it."""
        kw = {"stdout": stdout, "stderr": subprocess.DEVNULL, "timeout": timeout}
        if input_text is not None:
            kw["input"] = input_text.encode()
        elif stdin is not None:
            kw["stdin"] = stdin
        return self.run(self.compose("exec", "-T", "db", "sh", "-c", script), **kw)

    def psql(self, database, sql):
        """database is RESTORE_DB or the live "$POSTGRES_DB"; sql is a fixed string from this file."""
        r = self.db_sh(f'psql -U "$POSTGRES_USER" -d {database} -tAX -v ON_ERROR_STOP=1', input_text=sql, timeout=120)
        if r.returncode != 0:
            raise OpsError("psql_failed")
        return r.stdout.decode("utf-8", "replace").strip()

    # --- backup ---
    def backup(self):
        start = time.monotonic()
        result = {"kind": "one_ops_backup", "version": VERSION, "at": self._iso(), "ok": False, "error": None,
                  "bytes": 0, "seconds": 0, "kept": 0, "removed": 0}
        self.c.backup_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
        os.chmod(self.c.backup_dir, 0o700)
        final = self.c.backup_dir / f"one-{self.now():%Y%m%d-%H%M%S}.dump"
        part = final.with_name(final.name + ".part")
        try:
            fd = os.open(part, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            with os.fdopen(fd, "wb") as f:
                r = self.db_sh('pg_dump -U "$POSTGRES_USER" -d "$POSTGRES_DB" -Fc', stdout=f, timeout=3600)
                f.flush()
                os.fsync(f.fileno())
            size = part.stat().st_size
            if r.returncode != 0:
                raise OpsError("pg_dump_failed")
            if size < MIN_BACKUP_BYTES:
                raise OpsError("dump_too_small")
            os.replace(part, final)
            result.update(ok=True, bytes=size)
        except subprocess.TimeoutExpired:
            result["error"] = "timeout"
        except OpsError as e:
            result["error"] = str(e)
        except OSError:
            result["error"] = "io_error"
        finally:
            if part.exists():
                part.unlink()
        result["kept"], result["removed"] = self.prune()
        result["seconds"] = round(time.monotonic() - start, 1)
        self.write("backup.json", result)
        return result

    def dumps(self):
        if not self.c.backup_dir.is_dir():
            return []
        return sorted((p for p in self.c.backup_dir.iterdir() if p.is_file() and DUMP.match(p.name)), key=lambda p: p.name)

    def prune(self):
        """Delete dumps older than keep_days, never the newest one; also stale .part files."""
        files = self.dumps()
        cutoff = self.now().timestamp() - self.c.keep_days * 86400
        removed = 0
        for p in files[:-1]:
            if p.stat().st_mtime < cutoff:
                p.unlink()
                removed += 1
        if self.c.backup_dir.is_dir():
            for p in self.c.backup_dir.glob("one-*.dump.part"):
                if p.stat().st_mtime < self.now().timestamp() - 86400:
                    p.unlink()
        return len(files) - removed, removed

    # --- checks ---
    def check_backup(self):
        files = self.dumps()
        if not files:
            return {"ok": False, "count": 0, "age_hours": None, "bytes": 0, "last_run_ok": self._last_backup_ok()}
        newest = files[-1]
        st = newest.stat()
        age = round((self.now().timestamp() - st.st_mtime) / 3600, 1)
        ok = age <= MAX_BACKUP_AGE_HOURS and st.st_size >= MIN_BACKUP_BYTES
        return {"ok": ok, "count": len(files), "age_hours": age, "bytes": st.st_size, "last_run_ok": self._last_backup_ok()}

    def _last_backup_ok(self):
        try:
            data = json.loads((self.c.out_dir / "backup.json").read_text())
        except (OSError, ValueError):
            return None
        return data.get("ok") is True

    def check_restore(self):
        files = self.dumps()
        out = {"ok": False, "error": None, "seconds": 0, "revision": None, "live_revision": None,
               "revision_matches": False, "tables": 0, "organizations": 0}
        if not files:
            out["error"] = "no_backup"
            return out
        start = time.monotonic()
        drop = f'dropdb --if-exists -U "$POSTGRES_USER" {RESTORE_DB}'
        try:
            if self.db_sh(f'{drop} && createdb -U "$POSTGRES_USER" {RESTORE_DB}', timeout=300).returncode != 0:
                raise OpsError("createdb_failed")
            with open(files[-1], "rb") as f:
                r = self.db_sh(f'pg_restore -U "$POSTGRES_USER" -d {RESTORE_DB} --no-owner --no-privileges --exit-on-error',
                               stdin=f, stdout=subprocess.DEVNULL, timeout=3600)
            if r.returncode != 0:
                raise OpsError("restore_failed")
            out["revision"] = clean_revision(self.psql(RESTORE_DB, "SELECT version_num FROM alembic_version"))
            out["live_revision"] = clean_revision(self.psql('"$POSTGRES_DB"', "SELECT version_num FROM alembic_version"))
            out["tables"] = _int(self.psql(RESTORE_DB, "SELECT count(*) FROM pg_tables WHERE schemaname = 'public'"))
            out["organizations"] = _int(self.psql(RESTORE_DB, "SELECT count(*) FROM organizations"))
            out["revision_matches"] = out["revision"] is not None and out["revision"] == out["live_revision"]
            out["ok"] = out["revision"] is not None and out["tables"] >= MIN_TABLES
        except subprocess.TimeoutExpired:
            out["error"] = "timeout"
        except OpsError as e:
            out["error"] = str(e)
        except OSError:
            out["error"] = "io_error"
        finally:
            try:
                dropped = self.db_sh(drop, timeout=300).returncode == 0
            except (subprocess.TimeoutExpired, OSError):
                dropped = False
            out["dropped"] = dropped
            if not dropped:
                out["ok"] = False
                out["error"] = out["error"] or "dropdb_failed"
            out["seconds"] = round(time.monotonic() - start, 1)
        return out

    def log_lines(self):
        """Stream `docker compose logs` for the last 24 hours (tests replace this method)."""
        p = subprocess.Popen(self.compose("logs", "--since", "24h", "--no-color", *LOG_SERVICES),
                             stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
        try:
            for raw in p.stdout:
                yield raw.decode("utf-8", "replace")
            if p.wait(timeout=600) != 0:
                raise OpsError("logs_failed")
        finally:
            if p.poll() is None:
                p.kill()

    def check_logs(self):
        """Informational: ok means the logs were read; error counts go to "attention"."""
        try:
            summary = summarize_logs(self.log_lines(), known_loggers(self.c.one_dir / "apps" / "api"))
        except (OpsError, subprocess.TimeoutExpired, OSError):
            return {"ok": False, "error": "logs_failed", "errors": None, "services": {}}
        errors = sum(s["errors"] + s["http_5xx"] for s in summary.values())
        return {"ok": True, "error": None, "errors": errors, "services": summary}

    def check_disk(self):
        seen, paths = set(), {}
        for name, path in (("root", Path("/")), ("docker", Path("/var/lib/docker")), ("backups", self.c.backup_dir)):
            try:
                dev = path.stat().st_dev
            except OSError:
                continue
            if dev in seen:
                continue
            seen.add(dev)
            u = shutil.disk_usage(path)
            paths[name] = {"used_percent": round(100 * u.used / u.total, 1) if u.total else 0, "free_gb": round(u.free / 2**30, 1)}
        return {"ok": all(v["used_percent"] < DISK_LIMIT_PERCENT for v in paths.values()), "paths": paths}

    def check_containers(self):
        try:
            r = self.run(self.compose("ps", "--all", "--format", "json"), stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=60)
        except (subprocess.TimeoutExpired, OSError):
            return {"ok": False, "error": "ps_failed", "services": {}}
        if r.returncode != 0:
            return {"ok": False, "error": "ps_failed", "services": {}}
        services = parse_ps(r.stdout.decode("utf-8", "replace"))
        ok = all(services.get(s, {}).get("state") == "running" and services[s].get("health") != "unhealthy" for s in SERVICES)
        return {"ok": ok, "error": None, "services": services}

    def check_sources(self):
        sql = """SELECT count(*) FILTER (WHERE s.status = 'failed') || ' ' ||
            count(*) FILTER (WHERE s.status = 'active' AND s.kind <> 'xlsx_upload' AND (s.last_synced_at IS NULL
              OR s.last_synced_at < now() - make_interval(mins => 2 * s.schedule_minutes)))
            FROM data_sources s JOIN organizations o ON o.id = s.organization_id
            WHERE o.status = 'active' AND o.deleted_at IS NULL AND s.deleted_at IS NULL"""
        try:
            failed, stale = (int(x) for x in self.psql('"$POSTGRES_DB"', sql).split())
        except (OpsError, ValueError, subprocess.TimeoutExpired, OSError):
            return {"ok": False, "error": "query_failed", "failed": None, "stale": None}
        # Informational: a customer's source failing is not a server failure; it goes to "attention".
        return {"ok": True, "error": None, "failed": failed, "stale": stale}

    def check_evals(self):
        """Fake-model evals in project "one-evals": own Postgres on tmpfs, internal network, no model key."""
        work = self.c.out_dir / ".evals"
        work.mkdir(mode=0o700, parents=True, exist_ok=True)
        os.chmod(work, 0o700)
        raw = work / "evals.json"
        if raw.exists():
            raw.unlink()
        base = ["docker", "compose", "-p", "one-evals", "-f", str(self.c.evals_compose)]
        env = {"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "HOME": os.environ.get("HOME", "/root"), "ONE_DIR": str(self.c.one_dir), "ONE_EVALS_OUT": str(work)}
        start = time.monotonic()
        try:
            if self.run([*base, "build"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=1800, env=env).returncode != 0:
                raise OpsError("build_failed")
            self.run([*base, "run", "--rm", "evals"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=1800, env=env)
            out = parse_evals(json.loads(raw.read_text()))
        except subprocess.TimeoutExpired:
            out = {"ok": False, "error": "timeout"}
        except OpsError as e:
            out = {"ok": False, "error": str(e)}
        except (OSError, ValueError, TypeError):
            out = {"ok": False, "error": "no_result"}
        finally:
            try:
                self.run([*base, "down", "-v", "--remove-orphans"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=300, env=env)
            except (subprocess.TimeoutExpired, OSError):
                pass
            if raw.exists():
                raw.unlink()
        out["seconds"] = round(time.monotonic() - start, 1)
        return out

    def check(self):
        checks = {"backup": self.check_backup(), "restore": self.check_restore(), "logs": self.check_logs(),
                  "disk": self.check_disk(), "containers": self.check_containers(), "sources": self.check_sources()}
        if self.c.evals:
            checks["evals"] = self.check_evals()
        failed = sorted(k for k, v in checks.items() if not v.get("ok"))
        attention = sorted(k for k, n in (("log_errors", checks["logs"].get("errors")),
                                          ("sources_failed", checks["sources"].get("failed")),
                                          ("sources_stale", checks["sources"].get("stale"))) if n)
        previous = self._read_state()
        state = {"consecutive_failures": previous + 1 if failed else 0}
        report = {"kind": "one_ops_report", "version": VERSION, "at": self._iso(), "ok": not failed,
                  "failed_checks": failed, "attention": attention, "consecutive_failures": state["consecutive_failures"], "checks": checks}
        self.write(f"report-{self.now():%Y%m%d}.json", report)
        self.write("latest.json", report)
        self.write("state.json", state)
        for old in sorted(self.c.out_dir.glob("report-*.json"))[:-KEEP_REPORTS]:
            old.unlink()
        return report

    def _read_state(self):
        try:
            value = json.loads((self.c.out_dir / "state.json").read_text()).get("consecutive_failures", 0)
        except (OSError, ValueError, AttributeError):
            return 0
        return value if isinstance(value, int) and 0 <= value < 10_000 else 0

    # --- output ---
    def write(self, name, data):
        validate_report(data)
        self.c.out_dir.mkdir(mode=0o755, parents=True, exist_ok=True)
        tmp = self.c.out_dir / f".{name}.tmp"
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o644)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=True, indent=2, sort_keys=True)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, self.c.out_dir / name)

    def _iso(self):
        return self.now().astimezone(timezone.utc).replace(microsecond=0).isoformat()


# --- pure helpers (tested) ---
def _int(value):
    try:
        return int(value)
    except (TypeError, ValueError):
        raise OpsError("bad_number") from None


def clean_revision(value):
    return value if isinstance(value, str) and REVISION.match(value) else None


def known_loggers(api_dir):
    """Logger names declared in ONE's own source code; only these may appear as codes."""
    names = set()
    try:
        for path in Path(api_dir).glob("*.py"):
            if not path.name.startswith("test_"):
                names.update(LOGGER_IN_SOURCE.findall(path.read_text(encoding="utf-8", errors="replace")))
    except OSError:
        pass
    return frozenset(names)


def _code(name, loggers):
    if name in KNOWN_EXCEPTIONS or name in loggers:
        return name
    return "other"


def summarize_logs(lines, loggers=frozenset()):
    """Counts per service from `docker compose logs` lines. Only counters and allowlisted codes leave."""
    out = {}
    for raw in lines:
        m = PREFIX.match(raw.rstrip("\n"))
        if not m or m.group(1) not in LOG_SERVICES:
            continue
        service, line = m.group(1), m.group(2)
        s = out.setdefault(service, {"lines": 0, "errors": 0, "warnings": 0, "tracebacks": 0, "http_5xx": 0, "codes": {}})
        s["lines"] += 1
        level = LEVEL.search(line)
        error = level is not None and level.group(1) in ("ERROR", "CRITICAL")
        if service == "web" and not error and re.search(r"(?:^|\s)(?:Error|error):", line):
            error = True
        if level is not None and level.group(1) == "WARNING":
            s["warnings"] += 1
        if line.startswith("Traceback (most recent call last)"):
            s["tracebacks"] += 1
        if HTTP_5XX.search(line):
            s["http_5xx"] += 1
        codes = []
        if error:
            s["errors"] += 1
            lg = LOGGER_AFTER_LEVEL.search(line)
            if lg:
                codes.append(_code(lg.group(1), loggers))
        head = TRACE_END.match(line)
        name = head.group(1).rsplit(".", 1)[-1] if head else ""
        if name in KNOWN_EXCEPTIONS or name.endswith(("Error", "Exception")):
            # The last line of a traceback: "pkg.module.SomeError: message".
            codes.append(_code(name, loggers))
        elif error:
            words = WORD.findall(line)
            known = next((w for w in words if w in KNOWN_EXCEPTIONS), None)
            if known:
                codes.append(known)
            elif any(w.endswith(("Error", "Exception")) for w in words):
                codes.append("other")
        for code in codes:
            s["codes"][code] = s["codes"].get(code, 0) + 1
    for s in out.values():
        top = sorted(s["codes"].items(), key=lambda kv: (-kv[1], kv[0]))
        kept = dict(top[:TOP_CODES])
        rest = sum(n for _, n in top[TOP_CODES:])
        if rest:
            kept["other"] = kept.get("other", 0) + rest
        s["codes"] = kept
    return out


def parse_ps(text):
    """`docker compose ps --format json`: one object per line (new) or one array (old)."""
    text = text.strip()
    items = []
    if text.startswith("["):
        try:
            items = json.loads(text)
        except ValueError:
            items = []
    else:
        for line in text.splitlines():
            try:
                items.append(json.loads(line))
            except ValueError:
                continue
    out = {}
    for item in items:
        if not isinstance(item, dict):
            continue
        service = item.get("Service")
        if service not in SERVICES and service != "migrate":
            continue
        state = str(item.get("State", "")).lower()
        health = str(item.get("Health", "")).lower()
        out[service] = {"state": state if state in ("running", "exited", "restarting", "paused", "dead", "created", "removing") else "other",
                        "health": health if health in ("healthy", "unhealthy", "starting") else None}
    return out


def parse_evals(summary):
    """evals.py --out summary → counts and failed case ids/roles only (no failure text)."""
    if not isinstance(summary, dict):
        raise TypeError("bad evals summary")
    cases = summary.get("cases") if isinstance(summary.get("cases"), list) else []
    failed = []
    for case in cases:
        if isinstance(case, dict) and case.get("passed") is not True:
            cid = case.get("id")
            failed.append(cid if isinstance(cid, str) and CASE_ID.match(cid) else "other")
    passed, total = summary.get("passed"), summary.get("total")
    if not (isinstance(passed, int) and isinstance(total, int)) or isinstance(passed, bool) or isinstance(total, bool):
        raise TypeError("bad evals counts")
    model = summary.get("model_key")
    return {"ok": total > 0 and passed == total, "error": None, "model": "fake" if model == "fake" else "other",
            "passed": passed, "total": total, "failed_cases": sorted(failed)[:50]}


def validate_report(value, path="report"):
    """Allow only numbers, booleans, null, ISO timestamps and code-shaped strings; keys must be codes too."""
    if value is None or isinstance(value, bool):
        return
    if isinstance(value, (int, float)):
        return
    if isinstance(value, str):
        if CODE.match(value) or ISO.match(value):
            return
        raise ValueError(f"{path}: string not allowed")
    if isinstance(value, list):
        if len(value) > 100:
            raise ValueError(f"{path}: list too long")
        for i, v in enumerate(value):
            validate_report(v, f"{path}[{i}]")
        return
    if isinstance(value, dict):
        if len(value) > 100:
            raise ValueError(f"{path}: too many keys")
        for k, v in value.items():
            if not isinstance(k, str) or not CODE.match(k):
                raise ValueError(f"{path}: key not allowed")
            validate_report(v, f"{path}.{k}")
        return
    raise ValueError(f"{path}: type not allowed")


def main(argv=None):
    parser = argparse.ArgumentParser(description="ONE nightly operations checks (ONE-059).")
    parser.add_argument("command", choices=("backup", "check"))
    args = parser.parse_args(argv)
    ops = Ops(Config())
    if args.command == "backup":
        result = ops.backup()
        print(f"backup ok={result['ok']} error={result['error']} bytes={result['bytes']} kept={result['kept']}")
        return 0 if result["ok"] else 1
    report = ops.check()
    print(f"check ok={report['ok']} failed={','.join(report['failed_checks']) or '-'} "
          f"consecutive_failures={report['consecutive_failures']}")
    return 0 if report["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
