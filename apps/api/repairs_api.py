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
    open_cases = {r.subject_ref: str(r.id) for r in conn.execute(text("""SELECT id, subject_ref FROM cases
      WHERE process_key = :key AND status = 'open'"""), {"key": repair_p4.WARRANTY})}

    def jobs(rows):
        return [{"number": j["number"], "customer": j["customer"], "days": j["days"], "amount_minor": j["quote_minor"],
                 "valid_until": j["quote_valid_until"], "opened": j["quote_opened"], "repaired": j["repaired"],
                 "due_at": j["due_at"]} for j in rows]
    known = biz_metrics.part_read_at(conn, "jobs") is not None
    stages = dict(conn.execute(text(f"SELECT j.stage, count(*) FROM biz_service_jobs j WHERE {biz_metrics._LIVE.format(t='j')} GROUP BY j.stage")).all())
    return {
        "known": known, "fresh": repair_p4.fresh_jobs(conn), "stages": {s: stages.get(s, 0) for s in ("open", "waiting_customer", "ready")},
        "after_days": {"quote": repair_p4.QUOTE_DAYS, "pickup": repair_p4.PICKUP_DAYS, "warranty": repair_p4.WARRANTY_DAYS},
        "quotes": jobs(repair_p4.waiting_quotes(conn)),
        "ready": jobs(repair_p4.ready_machines(conn)),
        "late": jobs(repair_p4.late_jobs(conn)),
        "warranties": [{"customer": w["customer"], "until": w["until"], "machines": w["machines"], "models": w["models"] or [],
                        "case_id": open_cases.get(repair_p4.warranty_ref(w))} for w in repair_p4.warranties(conn)],
    }


@router.get("/org/repairs")
@cases_api.access("admin")
def get_repairs(request: Request):
    with biz_metrics.snapshot_transaction(_engine(), TenantContext(request.state.session["organization_id"])) as c:
        return build(c)
