"""Repair follow-up as cases (ONE-227, PROCESSES.md P4; DATA-CONTRACT §151).

The business's own software runs the repair itself (who does what, hour by hour). ONE only opens a case where money or a
customer is being forgotten, after the software's own reminders had their time:

  repair_quote   a repair quote sent QUOTE_DAYS ago without an answer: call -> wait 3 days -> call again -> done
  repair_pickup  a machine ready for PICKUP_DAYS and still here: call -> wait 4 days -> call again -> done
  repair_late    the promised time passed LATE_AFTER ago: agree a new day with the customer (the business's own delay)
  warranty_end   machines of one customer whose warranty ends within WARRANTY_DAYS: tell them

A check reads the synced tickets and closes the case when the customer answered, took the machine or the ticket moved on.
People call; nothing here sends anything, calls a model or writes back to the software.
"""
from datetime import timedelta

import biz_metrics
import cases
import processes
import support
from processes import DONE, CheckResult, Process, Step
from sqlalchemy import text

QUOTE, PICKUP, LATE, WARRANTY = KEYS = ("repair_quote", "repair_pickup", "repair_late", "warranty_end")
JOB, CUSTOMER = "service_job", "customer"
STALE = timedelta(hours=24)
QUOTE_DAYS, PICKUP_DAYS, WARRANTY_DAYS = 3, 3, 14
LATE_AFTER = timedelta(hours=24)
QUOTE_WAIT, PICKUP_WAIT = timedelta(days=3), timedelta(days=4)
PICKUP_COOLDOWN, LATE_COOLDOWN = timedelta(days=14), timedelta(days=3)
MAX_OPEN = 10  # per process: a backlog must not bury the staff
_LIVE = biz_metrics._LIVE


def fresh(conn, entity="service_tickets"):
    """Every live source was read in the last STALE hours: old tickets neither open nor close anything."""
    return bool(conn.scalar(text("""SELECT count(*) > 0 AND bool_and(coalesce(last_synced_at > now() - :stale, false))
      FROM data_sources WHERE entity = :entity AND deleted_at IS NULL AND status IN ('active', 'failed')"""),
                            {"stale": STALE, "entity": entity}))


def _job(conn, external_id):
    return conn.execute(text(f"""SELECT j.*, coalesce(j.due_at < now() - :late, false) AS late FROM biz_service_jobs j
      WHERE j.external_id = :x AND {_LIVE.format(t="j")} ORDER BY j.synced_at DESC LIMIT 1"""),
                        {"x": external_id, "late": timedelta(0)}).mappings().first()


# ---- data checks --------------------------------------------------------------------------------------------------

def answered(conn, row):
    if not fresh(conn):
        return None
    external_id, _, quote_no = row["subject_ref"].rpartition("#")
    job = _job(conn, external_id)
    if job is None:
        return CheckResult(DONE, "Phiếu đã xong hoặc đã hủy trong phần mềm.", "resolved")
    if job["stage"] == "waiting_customer" and str(job["quote_no"] or 0) == quote_no:
        return None
    if job["stage"] == "ready" and job["repaired"] is False:
        return CheckResult(DONE, "Phần mềm ghi khách không sửa.", "refused")
    if job["approved"] and job["stage"] != "waiting_customer":
        return CheckResult(DONE, "Phần mềm ghi khách đã đồng ý sửa.", "agreed")
    return CheckResult(DONE, "Báo giá này không còn chờ khách trả lời.", "resolved")


def collected(conn, row):
    if not fresh(conn):
        return None
    job = _job(conn, row["subject_ref"])
    if job is None or job["stage"] != "ready":
        return CheckResult(DONE, "Phần mềm ghi máy không còn chờ trả.", "collected")
    return None


def on_time(conn, row):
    if not fresh(conn):
        return None
    job = _job(conn, row["subject_ref"])
    if job is None or not job["late"]:
        return CheckResult(DONE, "Phiếu đã xong hoặc đã có hẹn mới trong phần mềm.", "resolved")
    return None


def _then(check, wait, note):
    """A waiting step: closed by the data, otherwise back to a person when the time is up."""
    def waited(conn, row):
        result = check(conn, row)
        if result is not None:
            return result
        now = conn.scalar(text("SELECT clock_timestamp()"))
        return CheckResult("again", note) if now >= row["step_started_at"] + wait else None
    return waited


H, DAY = timedelta(hours=1), timedelta(hours=24)
P_QUOTE = processes.register(Process(
    key=QUOTE, version=1, title="Báo giá sửa chờ khách", outcomes=("agreed", "refused", "resolved", "not_reached", "no_need"),
    steps=(
        Step("call", "Gọi khách hỏi báo giá sửa, ghi câu trả lời vào phần mềm", "sales", "person", DAY, ("wait",),
             check=answered, check_every=H),
        Step("wait", "Chờ khách trả lời (3 ngày)", "sales", "A", None, ("again",),
             check=_then(answered, QUOTE_WAIT, "Khách vẫn chưa trả lời."), check_every=H),
        Step("again", "Gọi khách lần 2, chốt sửa hay không", "sales", "person", DAY, (DONE,), check=answered,
             check_every=H, assign_to="department", staff_outcomes=("not_reached", "no_need")),
    )))
P_PICKUP = processes.register(Process(
    key=PICKUP, version=1, title="Máy sửa xong chưa trả", outcomes=("collected", "kept", "not_reached"),
    steps=(
        Step("call", "Gọi khách hẹn lấy máy hoặc hẹn giờ giao", "service", "person", DAY, ("wait",), check=collected,
             check_every=H),
        Step("wait", "Chờ khách lấy máy (4 ngày)", "service", "A", None, ("again",),
             check=_then(collected, PICKUP_WAIT, "Máy vẫn chưa về tay khách."), check_every=H),
        Step("again", "Gọi khách lần 2, chốt ngày trả máy", "service", "person", DAY, (DONE,), check=collected,
             check_every=H, assign_to="department", staff_outcomes=("kept", "not_reached")),
    )))
P_LATE = processes.register(Process(
    key=LATE, version=1, title="Phiếu dịch vụ trễ hẹn", outcomes=("completed", "resolved"),
    steps=(
        Step("fix", "Xử lý phiếu trễ, báo khách và ghi hẹn mới vào phần mềm", "service", "person", DAY, (DONE,),
             check=on_time, check_every=H),
    )))
P_WARRANTY = processes.register(Process(
    key=WARRANTY, version=1, title="Máy sắp hết bảo hành", outcomes=("informed", "not_reached", "no_need"),
    steps=(
        Step("tell", "Báo khách máy sắp hết bảo hành, hỏi có lỗi gì cần xử lý", "customer_care", "person",
             timedelta(days=3), (DONE,), staff_outcomes=("informed", "not_reached", "no_need")),
    )))


# ---- what needs a person ------------------------------------------------------------------------------------------

_JOBS = f"""SELECT j.external_id, j.number, j.quote_no, j.quote_minor, j.quote_valid_until, j.quote_opened, j.repaired,
    j.waiting_since, j.due_at, c.display_name AS customer,
    floor(extract(epoch FROM now() - coalesce(j.waiting_since, j.due_at)) / 86400)::int AS days
  FROM biz_service_jobs j LEFT JOIN biz_customers c ON c.organization_id = j.organization_id AND c.id = j.customer_id
  WHERE {_LIVE.format(t="j")} AND """


def waiting_quotes(conn, limit=100):
    return conn.execute(text(_JOBS + """j.stage = 'waiting_customer' AND j.waiting_since <= now() - make_interval(days => :d)
      ORDER BY j.quote_minor DESC NULLS LAST, j.waiting_since, j.external_id LIMIT :n"""),
                        {"d": QUOTE_DAYS, "n": limit}).mappings().all()


def ready_machines(conn, limit=100):
    return conn.execute(text(_JOBS + """j.stage = 'ready' AND j.waiting_since <= now() - make_interval(days => :d)
      ORDER BY j.waiting_since, j.external_id LIMIT :n"""), {"d": PICKUP_DAYS, "n": limit}).mappings().all()


def late_jobs(conn, limit=100):
    return conn.execute(text(_JOBS + "j.stage = 'open' AND j.due_at <= now() - :late ORDER BY j.due_at, j.external_id LIMIT :n"),
                        {"late": LATE_AFTER, "n": limit}).mappings().all()


def warranties(conn, limit=100):
    """One row per customer and month: the machines whose warranty ends within WARRANTY_DAYS."""
    today = "(now() AT TIME ZONE :tz)::date"
    return conn.execute(text(f"""SELECT c.id AS customer_id, c.display_name AS customer, min(e.warranty_until) AS until,
        to_char(e.warranty_until, 'YYYY-MM') AS month, count(*)::int AS machines,
        (array_agg(DISTINCT e.model_name) FILTER (WHERE e.model_name IS NOT NULL))[1:5] AS models
      FROM biz_equipment e JOIN biz_customers c ON c.organization_id = e.organization_id AND c.id = e.customer_id
      WHERE {_LIVE.format(t="e")} AND e.active AND e.warranty_until BETWEEN {today} AND {today} + :d
      GROUP BY c.id, c.display_name, to_char(e.warranty_until, 'YYYY-MM') ORDER BY min(e.warranty_until), c.id LIMIT :n"""),
                        {"tz": biz_metrics._timezone(conn), "d": WARRANTY_DAYS, "n": limit}).mappings().all()


def quote_ref(job):
    return f"{job['external_id']}#{job['quote_no'] or 0}"


def warranty_ref(w):
    return f"{w['customer_id']}#{w['month']}"


def _vnd(minor):
    return f"{int(minor):,}".replace(",", ".") + " đ"


def _name(value):
    return support.mask(" ".join(str(value or "khách chưa khớp").split())[:80])[0]


def _taken(conn, key, cooldown):
    """Subjects with an open case, or one closed too recently (cooldown None: ever)."""
    return set(conn.execute(text("""SELECT subject_ref FROM cases WHERE process_key = :p AND (status = 'open'
        OR CAST(:rest AS interval) IS NULL OR closed_at > now() - CAST(:rest AS interval))"""),
                            {"p": key, "rest": cooldown}).scalars())


def _open(conn, org, process, department, subject, found, cooldown):
    """found: (ref, title, note), the most pressing first."""
    taken = _taken(conn, process.key, cooldown)
    room = MAX_OPEN - conn.scalar(text("SELECT count(*) FROM cases WHERE process_key = :p AND status = 'open'"), {"p": process.key})
    opened = 0
    for ref, title, note in found:
        if opened >= room:
            break
        if ref in taken:
            continue
        who = cases.suggest_assignee(conn, org, department)
        _id, created = cases.open_case(conn, org, process, title=title[:200], assignee_type="user" if who else None,
                                       assignee_id=who, subject_type=subject, subject_ref=ref, note=note)
        opened += int(created)
    return opened


def _quote_item(j):
    amount = f", {_vnd(j['quote_minor'])}" if j["quote_minor"] else ""
    seen = {True: " Khách đã mở xem.", False: " Khách chưa mở xem."}.get(j["quote_opened"], "") if j["quote_no"] else ""
    until = f" Báo giá có hiệu lực tới {j['quote_valid_until']:%d/%m/%Y}." if j["quote_valid_until"] else ""
    return (quote_ref(j), f"Hỏi báo giá sửa {j['number'] or ''}: {_name(j['customer'])}{amount}",
            f"Khách chưa trả lời {j['days']} ngày.{seen}{until}")


def _ready_item(j):
    what = "Khách không sửa, máy chờ trả" if j["repaired"] is False else "Máy đã sửa xong"
    return (j["external_id"], f"Trả máy {j['number'] or ''}: {_name(j['customer'])}", f"{what} {j['days']} ngày, chưa về tay khách.")


def _late_item(j):
    return (j["external_id"], f"Phiếu trễ hẹn {j['number'] or ''}: {_name(j['customer'])}",
            f"Trễ {j['days']} ngày so với hẹn. Báo khách trước khi khách gọi hỏi.")


def _warranty_item(w):
    models = support.mask(", ".join(w["models"] or []))[0]
    return (warranty_ref(w), f"Sắp hết bảo hành: {_name(w['customer'])}, {w['machines']} máy",
            f"Hết sớm nhất {w['until']:%d/%m/%Y}." + (f" Máy: {models}." if models else ""))


def open_due(conn, org):
    """Open the cases needed now. Returns {process: opened}; call in a tenant transaction."""
    opened = dict.fromkeys(KEYS, 0)
    look = MAX_OPEN * 20  # enough to look past the ones already handled
    if fresh(conn):
        opened[QUOTE] = _open(conn, org, P_QUOTE, "sales", JOB, map(_quote_item, waiting_quotes(conn, look)), None)
        opened[PICKUP] = _open(conn, org, P_PICKUP, "service", JOB, map(_ready_item, ready_machines(conn, look)), PICKUP_COOLDOWN)
        opened[LATE] = _open(conn, org, P_LATE, "service", JOB, map(_late_item, late_jobs(conn, look)), LATE_COOLDOWN)
    if fresh(conn, "equipment"):
        opened[WARRANTY] = _open(conn, org, P_WARRANTY, "customer_care", CUSTOMER, map(_warranty_item, warranties(conn, look)), None)
    return opened


def briefs(conn, case_ids):
    """Why each repair case was opened (its first note), for the card of the person who calls."""
    if not case_ids:
        return {}
    return dict(conn.execute(text("""SELECT DISTINCT ON (case_id) case_id, note FROM case_events
      WHERE case_id = ANY(:ids) AND kind = 'created' ORDER BY case_id, created_at, id"""), {"ids": list(case_ids)}).tuples().all())


def due_organizations(engine):
    with engine.connect() as conn:
        return conn.execute(text("SELECT organization_id FROM repair_due_organizations()")).scalars().all()
