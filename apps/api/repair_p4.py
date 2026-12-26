"""Open repairs and ending warranties (ONE-227, PROCESSES.md P4; DATA-CONTRACT §151).

The sales software runs the repair itself and already reminds its own staff about quotes without an answer, machines
waiting to be collected and late tickets, so ONE opens no case for those: it only reads the open tickets to answer the
owner's question and show one page. What nobody follows is a warranty about to end:

  warranty_end   machines of one customer whose warranty ends within WARRANTY_DAYS: a person tells them, once a month

People call; nothing here sends anything, calls a model or writes back to the software.
"""
from datetime import timedelta

import biz_metrics
import cases
import processes
import support
from processes import DONE, Process, Step
from sqlalchemy import text

WARRANTY = "warranty_end"
CUSTOMER = "customer"
STALE = timedelta(hours=24)
QUOTE_DAYS, PICKUP_DAYS, WARRANTY_DAYS = 3, 3, 14
LATE_AFTER = timedelta(hours=24)
MAX_OPEN = 10  # a backlog must not bury the staff
_LIVE = biz_metrics._LIVE


def fresh_equipment(conn):
    """Every live source of machines was read in the last STALE hours: old data opens nothing."""
    return bool(conn.scalar(text("""SELECT count(*) > 0 AND bool_and(coalesce(last_synced_at > now() - :stale, false))
      FROM data_sources WHERE entity = 'equipment' AND deleted_at IS NULL AND status IN ('active', 'failed')"""),
                            {"stale": STALE}))


def fresh_jobs(conn):
    """The open tickets themselves were read in the last STALE hours: they come with the ticket source, but the app may
    refuse them while it still serves the tickets."""
    at = biz_metrics.part_read_at(conn, "jobs")
    return at is not None and at > conn.scalar(text("SELECT now()")) - STALE


P_WARRANTY = processes.register(Process(
    key=WARRANTY, version=1, title="Máy sắp hết bảo hành", outcomes=("informed", "not_reached", "no_need"),
    steps=(
        Step("tell", "Báo khách máy sắp hết bảo hành, hỏi có lỗi gì cần xử lý", "customer_care", "person",
             timedelta(days=3), (DONE,), staff_outcomes=("informed", "not_reached", "no_need")),
    )))


# ---- the open tickets and the warranties, as synced ---------------------------------------------------------------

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


def warranty_ref(w):
    return f"{w['customer_id']}#{w['month']}"


def _name(value):
    return support.mask(" ".join(str(value or "khách chưa khớp").split())[:80])[0]


def _warranty_item(w):
    models = support.mask(", ".join(w["models"] or []))[0]
    return (warranty_ref(w), f"Sắp hết bảo hành: {_name(w['customer'])}, {w['machines']} máy",
            f"Hết sớm nhất {w['until']:%d/%m/%Y}." + (f" Máy: {models}." if models else ""))


def open_due(conn, org):
    """Open the warranty cases needed now, once per customer and month. Returns the number opened; call in a tenant
    transaction."""
    if not fresh_equipment(conn):
        return 0
    known = conn.execute(text("SELECT subject_ref, status FROM cases WHERE process_key = :p"), {"p": WARRANTY}).all()
    taken, room = {r.subject_ref for r in known}, MAX_OPEN - sum(r.status == "open" for r in known)
    opened = 0
    for ref, title, note in map(_warranty_item, warranties(conn, MAX_OPEN * 20)):  # enough to look past those handled
        if opened >= room:
            break
        if ref in taken:
            continue
        who = cases.suggest_assignee(conn, org, "customer_care")
        _id, created = cases.open_case(conn, org, P_WARRANTY, title=title[:200], assignee_type="user" if who else None,
                                       assignee_id=who, subject_type=CUSTOMER, subject_ref=ref, note=note)
        opened += int(created)
    return opened


def briefs(conn, case_ids):
    """Why each warranty case was opened (its first note), for the card of the person who calls."""
    if not case_ids:
        return {}
    return dict(conn.execute(text("""SELECT DISTINCT ON (case_id) case_id, note FROM case_events
      WHERE case_id = ANY(:ids) AND kind = 'created' ORDER BY case_id, created_at, id"""), {"ids": list(case_ids)}).tuples().all())


def due_organizations(engine):
    with engine.connect() as conn:
        return conn.execute(text("SELECT organization_id FROM repair_due_organizations()")).scalars().all()
