"""ONE-059 PR2: nightly operations report (infra/ops/one_ops.py) as counted facts for ONE's own Engineering agent.

The report is written by a fixed root script on the server (no model) and mounted read-only into the worker
(ONE_OPS_REPORT, default /ops/latest.json). It describes the whole server, so only the Engineering agent of
ONE's own organization (ONE_HOUSE_ORG_ID) receives it; customer organizations never do.

The file is re-checked here, not trusted: known kind/version, size cap, and only numbers, booleans and codes
from fixed lists become facts. Keys are built from fixed names; service and check names must be in fixed
sets, log codes must match the same shape the script allows. Anything else is dropped.
"""
import json
import os
import re
from datetime import UTC, datetime
from pathlib import Path

DEFAULT_PATH = "/ops/latest.json"
MAX_BYTES = 65536
STALE_HOURS = 36
CHECKS = ("backup", "restore", "logs", "disk", "containers", "sources", "evals")
SERVICES = ("db", "api", "worker", "sync", "web", "migrate")
DISKS = ("root", "docker", "backups")
LOG_FIELDS = ("errors", "warnings", "tracebacks", "http_5xx")
# Same list as infra/ops/one_ops.py KNOWN_EXCEPTIONS (a test keeps them equal): a code that the nightly script
# would never write is dropped here too, even if latest.json were edited (review #136 L1).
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
""".split())  # noqa: SIM905
LOGGER_CODE = re.compile(r"^one\.[a-z_]{1,30}$")


def known_code(code):
    return isinstance(code, str) and (code == "other" or code in KNOWN_EXCEPTIONS or LOGGER_CODE.match(code) is not None)


def _num(value):
    if isinstance(value, bool):
        return int(value)
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        return round(value, 1)
    return None


def _put(facts, key, value):
    n = _num(value)
    if n is not None:
        facts[key] = n


def load(path=None):
    """The parsed report, or None when missing, too large or not a ONE ops report."""
    path = Path(path or os.environ.get("ONE_OPS_REPORT", DEFAULT_PATH))
    try:
        with open(path, "rb") as f:
            raw = f.read(MAX_BYTES + 1)
    except OSError:
        return None
    if len(raw) > MAX_BYTES:
        return None
    try:
        data = json.loads(raw)
    except ValueError:
        return None
    if not isinstance(data, dict) or data.get("kind") != "one_ops_report" or data.get("version") != 1:
        return None
    return data


def facts(report, now=None):
    """Flat `ops.*` facts (numbers only). A missing or stale report is itself a fact."""
    now = now or datetime.now(UTC)
    if report is None:
        return {"ops.report_missing": 1}
    try:
        at = datetime.fromisoformat(report.get("at"))
    except (TypeError, ValueError):
        return {"ops.report_missing": 1}
    if at.tzinfo is None:
        return {"ops.report_missing": 1}
    age = round((now - at).total_seconds() / 3600, 1)
    out = {"ops.report_missing": 0, "ops.report_age_hours": age, "ops.report_stale": int(age > STALE_HOURS or age < -1)}
    _put(out, "ops.ok", report.get("ok") is True)
    consecutive = report.get("consecutive_failures")
    if isinstance(consecutive, int) and not isinstance(consecutive, bool) and 0 <= consecutive < 10_000:
        out["ops.consecutive_failures"] = consecutive
    failed = report.get("failed_checks") if isinstance(report.get("failed_checks"), list) else []
    for name in CHECKS:
        out[f"ops.failed.{name}"] = int(name in failed)
    checks = report.get("checks") if isinstance(report.get("checks"), dict) else {}

    def section(name):
        value = checks.get(name)
        return value if isinstance(value, dict) else {}

    b = section("backup")
    for key in ("count", "age_hours", "bytes"):
        _put(out, f"ops.backup.{key}", b.get(key))
    _put(out, "ops.backup.last_run_ok", b.get("last_run_ok") is True)
    r = section("restore")
    _put(out, "ops.restore.ok", r.get("ok") is True)
    _put(out, "ops.restore.revision_matches", r.get("revision_matches") is True)
    for key in ("seconds", "tables"):
        _put(out, f"ops.restore.{key}", r.get(key))
    paths = section("disk").get("paths")
    for name in DISKS:
        p = paths.get(name) if isinstance(paths, dict) else None
        if isinstance(p, dict):
            _put(out, f"ops.disk.{name}.used_percent", p.get("used_percent"))
            _put(out, f"ops.disk.{name}.free_gb", p.get("free_gb"))
    services = section("containers").get("services")
    for name in SERVICES:
        s = services.get(name) if isinstance(services, dict) else None
        if isinstance(s, dict) and name != "migrate":
            out[f"ops.container.{name}.running"] = int(s.get("state") == "running")
            out[f"ops.container.{name}.restarting"] = int(s.get("state") == "restarting")
            out[f"ops.container.{name}.unhealthy"] = int(s.get("health") == "unhealthy")
    logs = section("logs").get("services")
    for name in SERVICES:
        s = logs.get(name) if isinstance(logs, dict) else None
        if not isinstance(s, dict):
            continue
        for field in LOG_FIELDS:
            _put(out, f"ops.logs.{name}.{field}", s.get(field))
        codes = s.get("codes") if isinstance(s.get("codes"), dict) else {}
        for code, n in list(codes.items())[:20]:
            if known_code(code):
                _put(out, f"ops.logs.{name}.code.{code}", n)
    src = section("sources")
    _put(out, "ops.sources.failed", src.get("failed"))
    _put(out, "ops.sources.stale", src.get("stale"))
    e = section("evals")
    if e:
        _put(out, "ops.evals.ok", e.get("ok") is True)
        _put(out, "ops.evals.passed", e.get("passed"))
        _put(out, "ops.evals.total", e.get("total"))
        cases = e.get("failed_cases")
        if isinstance(cases, list):
            out["ops.evals.failed_cases"] = len(cases)
    return out
