"""Which processes may open cases by themselves (ONE-231, DATA-CONTRACT §155; ONE-243, §164).

Every pass of the worker that opens cases without a person asking has a switch here, per organization. No row = off: a
business that has just loaded its data gets no case before its owner turns a process on. An organization older than a
switch has it on, so nothing changes for it. A switch only stops new cases; cases already open go on.

ONE-243: the same server runs businesses with their own apps (which do part of this work themselves) and businesses
with none, so "off for one" can no longer be a setting of the server.
"""
import audit
import collections_p6
import repair_p4
import repurchase_p1
import restock_p7
import review_asks
import sales_push
from sqlalchemy import text
from tenant import TenantContext, tenant_transaction

SALES_PUSH, REPAIR = "sales_push", "repair"  # win-back + upsell cases; warranty cases
AUTO_PLAN, DAY_PLAN = "auto_plan", "day_plan"  # month, week and top-up plans; the CEO's plan of each day
# Passes that can be tried: they only read the organization's data and open cases.
OPEN = {collections_p6.PROCESS_KEY: collections_p6.open_due, repurchase_p1.PROCESS_KEY: repurchase_p1.open_due,
        review_asks.PROCESS_KEY: review_asks.open_due, SALES_PUSH: sales_push.open_due,
        restock_p7.PROCESS_KEY: restock_p7.open_due, REPAIR: repair_p4.open_due}
# Plans ONE makes by itself ask an agent and depend on the hour: they have a switch but no trial run.
KEYS = (*OPEN, AUTO_PLAN, DAY_PLAN)


def on(conn, key):
    return bool(conn.scalar(text("SELECT enabled FROM process_switches WHERE process_key = :k"), {"k": key}))


def on_for(engine, org, key):
    """`on` for a pass that opens its own transactions."""
    with tenant_transaction(engine, TenantContext(org)) as conn:
        return on(conn, key)


def would_open(conn, org, key):
    """How many cases the first pass would open: the pass itself runs, then everything it wrote is undone.
    None for a process that cannot be tried."""
    if key not in OPEN:
        return None
    trial = conn.begin_nested()
    try:
        opened = OPEN[key](conn, org)
        return sum(opened.values()) if isinstance(opened, dict) else opened
    finally:
        trial.rollback()


def switch(conn, org, user, key, enabled, request=None):
    """Returns whether anything changed."""
    changed = conn.execute(text("""INSERT INTO process_switches(organization_id, process_key, enabled, updated_by)
        VALUES (:org, :k, :on, :user) ON CONFLICT (organization_id, process_key) DO UPDATE
        SET enabled = :on, updated_by = :user, updated_at = now() WHERE process_switches.enabled <> :on"""),
                           {"org": org, "k": key, "on": enabled, "user": user}).rowcount > 0
    if changed:
        audit.record(conn, org, "process.switch", actor_id=user, target_type="process", request=request,
                     metadata={"process": key, "enabled": enabled})
    return changed
