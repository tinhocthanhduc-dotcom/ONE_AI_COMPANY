"""Repair follow-up over HTTP (ONE-227, DATA-CONTRACT §151): GET /org/repairs (admin+), read only, from synced data."""
import biz_metrics
import cases_api
import repair_p4
from fastapi import APIRouter, Request
from sqlalchemy import text
from tenant import TenantContext

router = APIRouter()


def _engine():
    from main import engine  # imported late: main includes this router
    return engine()


def build(conn):
    open_cases = {(r.process_key, r.subject_ref): str(r.id) for r in conn.execute(text("""SELECT id, process_key, subject_ref
      FROM cases WHERE process_key = ANY(:keys) AND status = 'open'"""), {"keys": list(repair_p4.KEYS)})}

    def jobs(rows, key, ref):
        return [{"number": j["number"], "customer": j["customer"], "days": j["days"], "amount_minor": j["quote_minor"],
                 "valid_until": j["quote_valid_until"], "opened": j["quote_opened"], "repaired": j["repaired"],
                 "due_at": j["due_at"], "case_id": open_cases.get((key, ref(j)))} for j in rows]
    known = conn.scalar(text("SELECT EXISTS (SELECT 1 FROM biz_service_jobs)"))
    stages = dict(conn.execute(text(f"SELECT j.stage, count(*) FROM biz_service_jobs j WHERE {biz_metrics._LIVE.format(t='j')} GROUP BY j.stage")).all())
    return {
        "known": known, "fresh": repair_p4.fresh(conn), "stages": {s: stages.get(s, 0) for s in ("open", "waiting_customer", "ready")},
        "after_days": {"quote": repair_p4.QUOTE_DAYS, "pickup": repair_p4.PICKUP_DAYS, "warranty": repair_p4.WARRANTY_DAYS},
        "quotes": jobs(repair_p4.waiting_quotes(conn), repair_p4.QUOTE, repair_p4.quote_ref),
        "ready": jobs(repair_p4.ready_machines(conn), repair_p4.PICKUP, lambda j: j["external_id"]),
        "late": jobs(repair_p4.late_jobs(conn), repair_p4.LATE, lambda j: j["external_id"]),
        "warranties": [{"customer": w["customer"], "until": w["until"], "machines": w["machines"], "models": w["models"] or [],
                        "case_id": open_cases.get((repair_p4.WARRANTY, repair_p4.warranty_ref(w)))} for w in repair_p4.warranties(conn)],
    }


@router.get("/org/repairs")
@cases_api.access("admin")
def get_repairs(request: Request):
    with biz_metrics.snapshot_transaction(_engine(), TenantContext(request.state.session["organization_id"])) as c:
        return build(c)
