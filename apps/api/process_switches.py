"""Which processes may open cases by themselves (ONE-231, DATA-CONTRACT §155).

The three processes that bring money from customers a business already has. No row = off: a business that has just loaded
its data gets no case before its owner turns a process on. Organizations older than this table have all three on.
A switch only stops new cases; cases already open go on.
"""
import audit
import collections_p6
import repurchase_p1
import review_asks
from sqlalchemy import text

OPEN = {m.PROCESS_KEY: m.open_due for m in (collections_p6, repurchase_p1, review_asks)}
KEYS = tuple(OPEN)


def on(conn, key):
    return bool(conn.scalar(text("SELECT enabled FROM process_switches WHERE process_key = :k"), {"k": key}))


def would_open(conn, org, key):
    """How many cases the first pass would open: the pass itself runs, then everything it wrote is undone."""
    trial = conn.begin_nested()
    try:
        return OPEN[key](conn, org)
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
