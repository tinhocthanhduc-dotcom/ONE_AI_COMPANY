"""What each plan of ONE includes (ONE-232, DATA-CONTRACT §156; prices in docs/PRICING.md).

`plan_limits` holds one row per organization that is on a plan; only ONE's platform administrator writes it. No row = no
limit, which is every organization from before this table. A limit only stops adding: whatever an organization already
has keeps working when its plan gets smaller. Agent runs are counted per calendar month in Vietnam: one task run that
called a model is one run, however many calls it made.
"""
from sqlalchemy import text

# code: name, agents, source connections, people, agent runs a month (None = not limited)
PLANS = {
    "KHOIDAU": {"name": "Khởi đầu", "monthly_vnd": 50_000, "agents": 4, "sources": 1, "users": 3, "runs": 200},
    "TANGTRUONG": {"name": "Tăng trưởng", "monthly_vnd": 400_000, "agents": 8, "sources": 3, "users": 10, "runs": 600},
    "DOANHNGHIEP": {"name": "Doanh nghiệp", "monthly_vnd": 1_000_000, "agents": 11, "sources": None, "users": 25, "runs": 1500},
}
# The agents a new organization on the plan starts with (a plan not listed: all of them).
ROLES = {"KHOIDAU": ("sales", "customer_care", "finance", "operations")}
ROLES["TANGTRUONG"] = (*ROLES["KHOIDAU"], "marketing", "auditor", "research", "ceo")
# Pages whose channels the smallest plan does not include; the web leaves them out of the menu, nothing else changes.
HIDDEN = {"KHOIDAU": ("/content-plan", "/channels", "/channel-board", "/ads")}

# One connection = one system the business connected, however many kinds of data it gives; uploaded files are one.
_CONNECTION = """CASE WHEN kind = 'xlsx_upload' THEN kind
  ELSE kind || ':' || coalesce(source_ref, config->>'retailer', config->>'store', config->>'page_id',
    nullif(concat_ws(':', config->>'host', config->>'port', config->>'database'), ''), '') END"""
_USED = {
    "agents": "SELECT count(*) FROM agents WHERE status = 'active'",
    "sources": f"SELECT count(DISTINCT {_CONNECTION}) FROM data_sources WHERE deleted_at IS NULL",
    "users": "SELECT count(*) FROM memberships WHERE status = 'active' AND deleted_at IS NULL",
    "runs": """SELECT count(DISTINCT task_run_id) FROM usage_ledger u WHERE kind = 'reserve'
      AND created_at >= (date_trunc('month', now() AT TIME ZONE 'Asia/Ho_Chi_Minh') AT TIME ZONE 'Asia/Ho_Chi_Minh')
      AND NOT EXISTS (SELECT 1 FROM usage_ledger x WHERE x.organization_id = u.organization_id AND x.call_id = u.call_id
        AND x.kind = 'release')""",
}


class PlanLimit(Exception):
    """The plan has no room; .what is agents, sources, users or runs."""

    def __init__(self, what):
        super().__init__(what)
        self.what = what


def current(conn):
    """{code, name, agents, sources, users, runs} with what was bought on top, or None without a plan."""
    row = conn.execute(text("SELECT plan_code, extra_runs, extra_sources FROM plan_limits")).mappings().first()
    if row is None:
        return None
    plan = {"code": row["plan_code"], **PLANS[row["plan_code"]]}
    plan["runs"] += row["extra_runs"]
    if plan["sources"] is not None:
        plan["sources"] += row["extra_sources"]
    return plan


def used(conn, what):
    return int(conn.scalar(text(_USED[what])))


def view(conn):
    plan = current(conn)
    if plan is None:
        return None
    return {"code": plan["code"], "name": plan["name"],
            "limits": [{"what": w, "used": used(conn, w), "limit": plan[w]} for w in _USED]}


def hidden(conn):
    plan = current(conn)
    return list(HIDDEN.get(plan["code"], ())) if plan else []


def check(conn, what):
    """Raise PlanLimit when what was just added goes over the plan. Call after the insert, in the same transaction."""
    plan = current(conn)
    if plan is None or plan[what] is None:
        return
    # Two additions at the same time: the second one waits here and then counts the first one too.
    conn.execute(text("SELECT pg_advisory_xact_lock(hashtextextended('plan:' || current_setting('app.organization_id'), 0))"))
    if used(conn, what) > plan[what]:
        raise PlanLimit(what)


def runs_left(conn):
    """Is there room for one more agent run this month?"""
    plan = current(conn)
    return plan is None or used(conn, "runs") < plan["runs"]


def run_allowed(conn, task_run_id):
    """May this task run call a model? A run that already called one goes on."""
    return runs_left(conn) or conn.scalar(text("SELECT EXISTS (SELECT 1 FROM usage_ledger WHERE task_run_id = :id)"),
                                          {"id": task_run_id})
