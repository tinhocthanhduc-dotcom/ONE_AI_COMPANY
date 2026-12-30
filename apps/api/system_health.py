"""System health (ONE-217): a broken part of ONE shows on "Hôm nay" and in the morning brief, not only in a log.

Four checks, all by code from data ONE already has, nothing sent out and no model:
- the worker's loop beat (service_health, written about once a minute): silent longer than WORKER_SILENT;
- worker steps that failed inside STEP_WINDOW, for the whole service or for this organization (another organization's
  failures are not visible); the step is the fixed log text of the failing pass, STEP_VI says it in Vietnamese;
- data sources of the organization: key refused by the provider, failed, or late (same rules as biz_metrics._data);
- connected apps of the organization that have not called ONE for APP_SILENT.

The worker never stops because of this module: recording and writing swallow their own errors.
"""
import logging
import os
import re
import sys
import threading
import time
from datetime import timedelta
from uuid import UUID
from zoneinfo import ZoneInfo

import biz_metrics
import plans
from fastapi import APIRouter, Request
from sqlalchemy import text
from tenant import TenantContext, tenant_transaction

router = APIRouter(prefix="/org/health")
LOGGER = logging.getLogger("one.health")  # not "one.worker": a failed write must not count as a worker step
SERVICE, LOOP = "worker", "loop"
BEAT_EVERY = 60  # seconds between two writes of the worker
WORKER_SILENT = timedelta(minutes=10)  # one agent run can hold the loop for minutes
STEP_WINDOW = timedelta(hours=2)  # hourly passes: a step that keeps failing stays listed
APP_SILENT = timedelta(hours=3)  # apps sync at least hourly
MAX_STEPS, MAX_SOURCES, MAX_APPS, MAX_LINES = 10, 30, 20, 3
MAX_CAUSE = 120  # ONE-244: the kind of error and where in ONE's code, never the error's own text
HERE = os.path.dirname(os.path.abspath(__file__))
STEP_RE = re.compile(r"^[a-z][a-z0-9 _-]{0,79}$")
FOR_ORG = " for organization %s"
# The step without its ending ("discovery failed", "pass failed", "failed") -> what it does, in the owner's words.
STEP_VI = {
    "agent staff": "AI làm thay soạn tin", "agent work": "agent làm Việc và kiểm chéo", "auto plan": "tự lập kế hoạch",
    "bank feed": "đối chiếu tiền về ngân hàng", "billing": "hóa đơn tháng của ONE", "brief": "bản tin sáng và chốt ngày",
    "brief review": "chấm kết quả chiến dịch", "case": "nhắc hạn và chuyển bước Việc", "collection": "mở Việc thu nợ",
    "day plan": "kế hoạch ngày", "day plan split": "chia Việc của kế hoạch ngày", "inquiry match": "ghép khách hỏi với đơn đầu",
    "late plan items": "Việc cho bài đăng trễ", "lead case": "Việc khách tiềm năng của ONE",
    "messenger intake": "khách hỏi từ Messenger", "action plan expiry": "kế hoạch quá hạn duyệt",
    "month plan": "kế hoạch tháng", "new customer fee": "phí theo khách mới",
    "platform notice": "email báo thao tác phá hủy ở trang quản trị nền tảng", "prospect": "Việc gọi, ghé doanh nghiệp", "repurchase": "Việc khách đến hạn mua lại",
    "restock": "mở Việc nhập hàng",
    "repair": "mở Việc theo dõi sửa máy",
    "review ask": "Việc xin đánh giá", "sales push": "Việc gọi lại khách cũ và bán thêm", "schedule": "lịch chạy agent",
    "top-up plan": "giao bù bài khi thiếu khách hỏi", "web form": "khách hỏi từ website", "week plan": "kế hoạch tuần",
    "worker polling": "chạy agent và gửi tin đã duyệt", "zns follow-up": "tin ZNS theo dõi",
}


def access(role):
    def mark(fn):
        fn.required_role = role
        return fn
    return mark


def _engine():
    from main import engine  # imported late: main includes this router
    return engine()


def step_name(message):
    """The step of a worker error: its fixed log text without the organization and the arguments."""
    name = re.sub(r"%[a-z]", " ", str(message).split(FOR_ORG, 1)[0].lower())
    name = " ".join(re.sub(r"[^a-z0-9 _-]+", " ", name).split())[:80].strip()
    return name if STEP_RE.match(name) and name != LOOP else "other"


def step_title(step):
    """What the failing step does, in Vietnamese; the step itself when it has no title yet."""
    return STEP_VI.get(re.sub(r"( discovery| pass)? failed$", "", step), step)


def _organization(record):
    """The organization a pass failed for: the only argument of a "... for organization %s" text."""
    if FOR_ORG not in str(record.msg) or not isinstance(record.args, tuple) or len(record.args) != 1:
        return None
    return UUID(str(record.args[0]))


def cause(exc):
    """ONE-244: what kind of error and where in ONE's own code, e.g. "TypeError review_asks.py:151 expire_followups".
    A database error adds its SQLSTATE. Never the error's message: that can hold customer data or SQL parameters."""
    parts = [type(exc).__name__]
    state = getattr(getattr(exc, "orig", exc), "sqlstate", None)
    if isinstance(state, str):
        parts.append(state)
    where, tb = None, exc.__traceback__
    while tb is not None:  # the deepest frame that is ONE's code, not a library's
        code = tb.tb_frame.f_code
        if os.path.dirname(os.path.abspath(code.co_filename)) == HERE:
            where = f"{os.path.basename(code.co_filename)}:{tb.tb_lineno} {code.co_name}"
        tb = tb.tb_next
    if where:
        parts.append(where)
    return re.sub(r"[^A-Za-z0-9_.:<> -]+", "?", " ".join(parts))[:MAX_CAUSE]


class Recorder(logging.Handler):
    """Counts the worker's error records by (step, organization or None) until the next beat takes them. The record
    of a pass that failed is logged inside its `except`, so the error being handled is its cause (ONE-244)."""

    def __init__(self):
        super().__init__(level=logging.ERROR)
        self._failed, self._causes, self._guard = {}, {}, threading.Lock()

    def emit(self, record):
        try:
            key = (step_name(record.msg), _organization(record))
            exc = sys.exc_info()[1]
            why = cause(exc) if isinstance(exc, Exception) else None
            with self._guard:
                self._failed[key] = self._failed.get(key, 0) + 1
                if why:
                    self._causes[key] = why
            if why:  # "one.health", not the worker's logger: this line must not count as a second failure
                LOGGER.warning("cause of '%s'%s: %s", key[0], f" for organization {key[1]}" if key[1] else "", why)
        except Exception:  # noqa: BLE001
            self.handleError(record)

    def take(self):
        with self._guard:
            failed, self._failed = self._failed, {}
        return failed

    def take_causes(self):
        """The last cause seen for each (step, organization) since the previous call."""
        with self._guard:
            causes, self._causes = self._causes, {}
        return causes

    def give_back(self, failed, causes=None):
        with self._guard:
            for key, n in failed.items():
                self._failed[key] = self._failed.get(key, 0) + n
            for key, why in (causes or {}).items():
                self._causes.setdefault(key, why)  # a newer cause wins


def _add_failures(conn, org, failed, causes=None):
    for (step, of), n in sorted(failed.items(), key=lambda f: f[0][0]):
        if of == org:
            # A failure without a known cause keeps the cause written before it.
            conn.execute(text("""INSERT INTO service_health(service, step, organization_id, last_failed_at, failures,
                last_cause) VALUES (:s, :step, :org, now(), :n, :why)
              ON CONFLICT (service, step, organization_id) DO UPDATE SET last_failed_at = now(),
                failures = service_health.failures + :n,
                last_cause = coalesce(excluded.last_cause, service_health.last_cause)"""),
                         {"s": SERVICE, "step": step, "org": org, "n": n, "why": (causes or {}).get((step, of))})


def write_beat(engine, failed, causes=None):
    """The loop is alive now, and the failures of the service itself (no organization)."""
    with engine.begin() as conn:
        conn.execute(text("""INSERT INTO service_health(service, step, last_ok_at) VALUES (:s, :step, now())
          ON CONFLICT (service, step, organization_id) DO UPDATE SET last_ok_at = now()"""), {"s": SERVICE, "step": LOOP})
        _add_failures(conn, None, failed, causes)


class Beat:
    """Called at the end of every worker loop; writes at most every BEAT_EVERY seconds."""

    def __init__(self, engine, recorder, every=BEAT_EVERY, clock=time.monotonic):
        self.engine, self.recorder, self.every, self.clock, self.next = engine, recorder, every, clock, 0.0

    def tick(self):
        if self.clock() < self.next:
            return False
        self.next = self.clock() + self.every
        failed, causes = self.recorder.take(), self.recorder.take_causes()
        try:
            write_beat(self.engine, failed, causes)
        except Exception:  # noqa: BLE001
            self.recorder.give_back(failed, causes)
            LOGGER.warning("health beat not written")
            return False
        for org in {of for _, of in failed if of is not None}:
            try:
                with tenant_transaction(self.engine, TenantContext(org)) as conn:
                    _add_failures(conn, org, failed, causes)
            except Exception:  # noqa: BLE001
                # Not kept: an organization that cannot take its row (purged meanwhile) must not pile up here.
                LOGGER.warning("health of one organization not written")
        return True


def _clock(moment, tz):
    local = moment.astimezone(ZoneInfo(tz))
    return local.strftime("%H:%M %d/%m")


def _worker(conn, now, tz, problems):
    rows = conn.execute(text("""SELECT step, last_ok_at, last_failed_at, failures, last_cause FROM service_health
      WHERE service = :s ORDER BY step, organization_id NULLS FIRST"""), {"s": SERVICE}).mappings().all()
    beat = next((r["last_ok_at"] for r in rows if r["step"] == LOOP), None)
    alive = beat is not None and beat > now - WORKER_SILENT
    if not alive:
        since = f" từ {_clock(beat, tz)}" if beat else ""
        problems.append({"key": "worker_silent", "text": f"Bộ chạy nền không báo nhịp{since}: Việc, lịch và tin chờ gửi "
                                                         "có thể đang đứng"})
    failing = sorted((r for r in rows if r["step"] != LOOP and r["last_failed_at"] is not None
                      and r["last_failed_at"] > now - STEP_WINDOW), key=lambda r: r["last_failed_at"], reverse=True)
    steps = [{"step": r["step"], "title": step_title(r["step"]), "last_failed_at": r["last_failed_at"].isoformat(),
              "failures": int(r["failures"]), "cause": r["last_cause"]} for r in failing[:MAX_STEPS]]
    for r in failing[:MAX_STEPS]:
        problems.append({"key": "worker_step", "text": f"Bộ chạy nền báo lỗi ở phần {step_title(r['step'])}, lần cuối "
                                                       f"{_clock(r['last_failed_at'], tz)}"})
    return {"alive": alive, "last_beat_at": beat.isoformat() if beat else None}, steps


def _sources(conn, problems):
    # The same three states as biz_metrics._data (ONE-208), with the sources' names for the page.
    rows = conn.execute(text("""WITH s AS (SELECT d.name, d.entity, d.status, d.last_synced_at,
          d.status = 'active' AND coalesce((SELECT r.status = 'failed' AND r.error_code = 'provider_auth_failed'
            FROM sync_runs r WHERE r.source_id = d.id ORDER BY r.created_at DESC, r.id DESC LIMIT 1), false) AS rejected,
          d.status = 'active' AND d.kind <> 'xlsx_upload' AND (d.last_synced_at IS NULL
            OR d.last_synced_at < now() - make_interval(mins => 2 * d.schedule_minutes)) AS late
        FROM data_sources d WHERE d.status <> 'deleted' AND d.deleted_at IS NULL)
      SELECT name, entity, last_synced_at,
        CASE WHEN rejected THEN 'key_rejected' WHEN status = 'failed' THEN 'failed' ELSE 'late' END AS state
      FROM s WHERE rejected OR status = 'failed' OR late
      ORDER BY 4, last_synced_at NULLS FIRST, name""")).mappings().all()
    count = {state: sum(1 for r in rows if r["state"] == state) for state in ("key_rejected", "failed", "late")}
    if count["key_rejected"]:
        problems.append({"key": "sources_key_rejected", "text": f"Khóa kết nối bị từ chối ở {count['key_rejected']} nguồn "
                         "dữ liệu: số liệu dừng ở lần đồng bộ cuối, đổi khóa ở Nguồn dữ liệu"})
    if count["failed"]:
        problems.append({"key": "sources_failed", "text": f"{count['failed']} nguồn dữ liệu đang lỗi"})
    if count["late"]:
        problems.append({"key": "sources_late", "text": f"{count['late']} nguồn dữ liệu chậm đồng bộ: số liệu có thể đã cũ"})
    return [{"name": r["name"], "entity": r["entity"], "state": r["state"],
             "last_synced_at": r["last_synced_at"].isoformat() if r["last_synced_at"] else None}
            for r in rows[:MAX_SOURCES]], count


def _apps(conn, now, tz, problems):
    rows = conn.execute(text("""SELECT name, coalesce(last_used_at, created_at) AS seen, last_used_at
      FROM connected_apps WHERE status = 'active' ORDER BY name, id LIMIT :n"""), {"n": MAX_APPS}).mappings().all()
    out = []
    for r in rows:
        silent = r["seen"] < now - APP_SILENT
        out.append({"name": r["name"], "last_used_at": r["last_used_at"].isoformat() if r["last_used_at"] else None,
                    "silent": silent})
        if silent:
            since = f"từ {_clock(r['last_used_at'], tz)}" if r["last_used_at"] else "lần nào"
            problems.append({"key": "app_silent", "text": f"App «{r['name']}» chưa gọi về ONE {since}"})
    return out


def _plan(conn, problems):
    """ONE-232: the month's agent runs are used up, so agents stand still."""
    plan = plans.current(conn)
    if plan and plans.used(conn, "runs") >= plan["runs"]:
        problems.append({"key": "plan_runs", "text": f"Đã dùng hết {plan['runs']} lượt chạy agent tháng này của gói "
                                                     f"{plan['name']}: agent dừng đến đầu tháng sau"})


def status(conn):
    """Health as the connection's tenant sees it. Read only; call inside a tenant transaction."""
    now, tz, problems = conn.scalar(text("SELECT now()")), biz_metrics._timezone(conn), []
    worker, steps = _worker(conn, now, tz, problems)
    sources, source_counts = _sources(conn, problems)
    apps = _apps(conn, now, tz, problems)
    _plan(conn, problems)
    return {"ok": not problems, "checked_at": now.isoformat(), "timezone": tz, "problems": problems, "worker": worker,
            "steps": steps, "sources": sources, "source_counts": source_counts, "apps": apps}


def summary(conn):
    """For "Hôm nay" and the morning brief: how many problems and the first MAX_LINES texts."""
    problems = status(conn)["problems"]
    return {"total": len(problems), "lines": [p["text"] for p in problems[:MAX_LINES]]}


URGENT = ("worker_silent", "sources_key_rejected", "sources_failed", "app_silent")
MAX_ALERT = 300


def urgent(conn):
    """ONE-220: problems worth a message at once, for the sales app; one item per key, so the app can tell the owner
    once a day per key. Late sources and single failed steps often pass by themselves and stay in the morning brief."""
    texts = {}
    for p in status(conn)["problems"]:
        if p["key"] in URGENT:
            texts.setdefault(p["key"], []).append(p["text"])
    return [{"key": key, "text": "; ".join(lines)[:MAX_ALERT]} for key, lines in texts.items()]


def zalo_lines(health):
    """Lines of the morning Zalo text; [] when everything works or the brief is older than this check."""
    lines = (health or {}).get("lines") if isinstance(health, dict) else None
    if not isinstance(lines, list) or not lines:
        return []
    more = (health.get("total") or 0) - len(lines)
    return [f"⚠️ {line}" for line in lines if isinstance(line, str)] + ([f"⚠️ +{more} vấn đề hệ thống nữa"] if more > 0 else [])


@router.get("")
@access("admin")
def get_health(request: Request):
    s = request.state.session
    with biz_metrics.snapshot_transaction(_engine(), TenantContext(s["organization_id"])) as c:
        return status(c)
