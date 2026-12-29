"""Targets of each person (ONE-120, issue #257; ADR-0007 D4/D7).

The CEO split (kpis.split) sets one target per department KPI. This module goes one step further: the sales
targets (revenue, orders, returning revenue) are shared among the people of the sales department, and the owner can
change any person's target by hand. Everything is code with a fixed, documented formula; no model is called, and an
agent never rates, rewards or punishes a person.

Formula, per KPI and month:
- people: active members who can take cases (cases.ASSIGNABLE_ROLES) whose profile department is the KPI's;
- a target the owner set for a person is kept; what is left of the department target is shared among the others;
- weight of a person = their capacity / total capacity; when orders of the 3 previous months carry a seller code and
  at least one of these people sold something, weight = 50 % their share of that revenue + 50 % capacity share
  (a newcomer still gets part of the target);
- largest remainder rounding: the people's targets add up exactly to what is shared;
- a formula row of someone no longer in the department, or of a KPI with no department target, is set to 0 with
  basis rule "left" / "unset" and reads as no target (rows are never deleted).

Actuals of a person:
- revenue, orders, returning revenue: orders whose "seller" (biz_orders.extra.seller) equals the person's
  seller_code, case-insensitive, same rules as the company figures (live sources, not cancelled). Without a
  seller code, or while no order source carries sellers, the figure is "not measured" with the reason;
- staff.collected: money collected through cases (staff.kpi, ONE-111/112). Its target is set by the owner only.

Personal data of employees (Luật 91/2025): the owner reads everyone; a person reads only their own.
"""
import json
from dataclasses import dataclass
from datetime import timedelta
from uuid import uuid4

import audit
import biz_metrics
import cases
import kpis
import processes
import staff
from sqlalchemy import text

HISTORY_WEIGHT_PERCENT = 50
SPLIT_DEPARTMENT = "sales"


@dataclass(frozen=True)
class PersonKpi:
    key: str
    title: str
    unit: str  # "vnd" | "count"
    split: bool  # shared from the department target by the CEO split; False: the owner sets it by hand


PEOPLE = (
    PersonKpi("sales.revenue", "Doanh thu bán", "vnd", True),
    PersonKpi("sales.orders", "Số đơn", "count", True),
    PersonKpi("sales.returning_revenue", "Doanh thu từ khách cũ", "vnd", True),
    PersonKpi("staff.collected", "Tiền thu qua Việc", "vnd", False),
)
BY_KEY = {k.key: k for k in PEOPLE}
SPLIT_KEYS = tuple(k.key for k in PEOPLE if k.split)
assert all(kpis.BY_KEY[k].department == SPLIT_DEPARTMENT for k in SPLIT_KEYS)


class TargetError(ValueError):
    def __init__(self, code):
        super().__init__(code)
        self.code = code


def _json(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True)


def clean_seller_code(raw):
    """Seller code as typed by the owner: trimmed, 1-100 characters, or None to clear it."""
    if raw is None:
        return None
    code = " ".join(str(raw).split())
    if not code:
        return None
    if len(code) > 100:
        raise TargetError("seller_code")
    return code


# ---- formula --------------------------------------------------------------------------------------------------

def shares(total, weights):
    """Split `total` (int >= 0) by integer `weights` {key: w >= 0}, largest remainder; sum is exactly `total`.
    All weights 0: equal shares. Ties go to the smaller key (stable)."""
    if not weights:
        return {}
    keys = sorted(weights)
    if not any(weights[k] for k in keys):
        weights = {k: 1 for k in keys}
    whole = sum(weights[k] for k in keys)
    base = {k: total * weights[k] // whole for k in keys}
    left = total - sum(base.values())
    order = sorted(keys, key=lambda k: (-(total * weights[k] % whole), k))
    for k in order[:left]:
        base[k] += 1
    return base


def weights(people, history):
    """{user_id: weight in basis points} from capacity, blended with sales history when there is any."""
    cap_total = sum(p["capacity"] for p in people.values())
    hist = {u: history.get((p["seller_code"] or "").lower(), 0) if p["seller_code"] else 0 for u, p in people.items()}
    hist_total = sum(hist.values())
    out = {}
    for u, p in people.items():
        cap_bp = p["capacity"] * 10_000 // cap_total if cap_total else 0
        if hist_total:
            hist_bp = hist[u] * 10_000 // hist_total
            out[u] = (hist_bp * HISTORY_WEIGHT_PERCENT + cap_bp * (100 - HISTORY_WEIGHT_PERCENT)) // 100
        else:
            out[u] = cap_bp
    return out, hist, bool(hist_total)


def history(conn, month, tz):
    """Revenue by seller code (lower case) over the 3 full months before `month`. Read-only snapshot."""
    start = kpis.add_months(month, -kpis.BASE_MONTHS)
    live = biz_metrics._LIVE.format(t="o")
    cancelled = biz_metrics._CANCELLED_SQL.format(col="o.status")
    rows = conn.execute(text(f"""SELECT lower(o.extra->>'seller') AS seller, sum(o.total_minor) AS revenue
      FROM biz_orders o WHERE o.extra ? 'seller' AND {biz_metrics._WINDOW} AND {live} AND NOT {cancelled}
      GROUP BY 1"""), {"start": start, "stop": month, "tz": tz, "cancelled": list(biz_metrics.CANCELLED)}).all()
    return {r.seller: int(r.revenue) for r in rows if r.seller}


def department_people(conn, org, department):
    """Active members of `department` who can take cases: {user_id: {capacity, seller_code}}."""
    rows = conn.execute(text("""SELECT s.user_id, s.capacity, s.seller_code FROM staff_profiles s
      JOIN memberships m ON m.organization_id = s.organization_id AND m.user_id = s.user_id
        AND m.status = 'active' AND m.deleted_at IS NULL AND m.role = ANY(:roles)
      WHERE s.organization_id = :org AND s.department = :department ORDER BY s.user_id"""),
      {"org": org, "department": department, "roles": list(cases.ASSIGNABLE_ROLES)}).all()
    return {r.user_id: {"capacity": int(r.capacity), "seller_code": r.seller_code} for r in rows}


def _rows(conn, month, key):
    return {r.user_id: r for r in conn.execute(text("""SELECT user_id, target, source, basis FROM staff_targets
      WHERE month = :m AND kpi_key = :k"""), {"m": month, "k": key})}


def _withdraw(conn, month, key, user_id, rule, actor_id, plan_id=None):
    conn.execute(text("""UPDATE staff_targets SET target = 0, basis = CAST(:basis AS jsonb), set_by = :by,
        action_plan_id = :plan, updated_at = now(), version = version + 1
      WHERE month = :m AND kpi_key = :k AND user_id = :u AND source = 'formula'
        AND basis->>'rule' IS DISTINCT FROM :rule"""),
      {"m": month, "k": key, "u": user_id, "basis": _json({"rule": rule}), "rule": rule, "by": actor_id,
       "plan": plan_id})


def withdraw_plan(conn, plan_id):
    """ONE-239: the owner did not take the targets of this plan. They read as no target; the app never saw them."""
    conn.execute(text("""UPDATE staff_targets SET target = 0, basis = CAST(:basis AS jsonb), updated_at = now(),
        version = version + 1 WHERE action_plan_id = :plan AND source = 'formula'"""),
                 {"plan": plan_id, "basis": _json({"rule": "unset"})})


def of_plan(conn, plan_id):
    """[{name, kpi, title, unit, target}] the plan proposes, for the owner's page."""
    rows = conn.execute(text("""SELECT t.kpi_key, t.target, (SELECT d.display_name FROM org_member_directory() d
          WHERE d.user_id = t.user_id) AS name FROM staff_targets t WHERE t.action_plan_id = :plan AND t.source = 'formula'
        AND NOT (t.basis->>'rule' IN ('unset', 'left')) ORDER BY 3 NULLS LAST, t.user_id, t.kpi_key"""), {"plan": plan_id}).all()
    return [{"name": r.name, "kpi": r.kpi_key, "title": BY_KEY[r.kpi_key].title, "unit": BY_KEY[r.kpi_key].unit,
             "target": int(r.target)} for r in rows if r.kpi_key in BY_KEY]


def split_by_person(conn, month):
    """True when somebody already shared this month's targets by hand (they are at the app): a plan leaves them alone."""
    return bool(conn.scalar(text("""SELECT EXISTS(SELECT 1 FROM staff_targets WHERE month = :m AND source = 'formula'
      AND action_plan_id IS NULL AND NOT (basis->>'rule' IN ('unset', 'left')))"""), {"m": month}))


def split(conn, org, month, seller_history, *, actor_id, request=None, auto=False, plan_id=None):
    """Share the department targets of `month` among the people of the department. Returns a summary per KPI.
    `plan_id` (ONE-239): the plan ONE proposes them with; the app reads them once it is approved. Without one, a person
    asked for the split and the app reads it at once."""
    department_targets = kpis.targets_of(conn, month)
    people = department_people(conn, org, SPLIT_DEPARTMENT)
    summary = {}
    for key in SPLIT_KEYS:
        rows = _rows(conn, month, key)
        target = department_targets.get(key)
        if target is None or not people:
            for user_id, row in rows.items():
                if row.source == "formula":
                    _withdraw(conn, month, key, user_id, "unset", actor_id, plan_id)
            summary[key] = {"people": 0, "reason": "no_target" if target is None else "no_staff"}
            continue
        owner_set = {u: rows[u].target for u in people if u in rows and rows[u].source == "owner"}
        share_people = {u: p for u, p in people.items() if u not in owner_set}
        left = max(0, target["target"] - sum(owner_set.values()))
        w, hist, used_history = weights(share_people, seller_history)
        amounts = shares(left, w)
        for user_id, amount in amounts.items():
            basis = {"rule": "department_target x weight", "department_target": target["target"],
                     "owner_set_total": sum(owner_set.values()), "weight_bp": w[user_id],
                     "capacity": share_people[user_id]["capacity"], "history": used_history}
            if used_history:
                basis["history_revenue_minor"] = hist[user_id]
            conn.execute(text("""INSERT INTO staff_targets(id, organization_id, month, user_id, kpi_key, target, source,
                basis, set_by, action_plan_id) VALUES (:id, :org, :m, :u, :k, :t, 'formula', CAST(:basis AS jsonb), :by,
                :plan)
              ON CONFLICT (organization_id, month, user_id, kpi_key) DO UPDATE SET target = EXCLUDED.target,
                basis = EXCLUDED.basis, set_by = EXCLUDED.set_by, action_plan_id = EXCLUDED.action_plan_id,
                updated_at = now(), version = staff_targets.version + 1
              WHERE staff_targets.source = 'formula'"""),
              {"id": uuid4(), "org": org, "m": month, "u": user_id, "k": key, "t": amount, "basis": _json(basis),
               "by": actor_id, "plan": plan_id})
        for user_id, row in rows.items():
            if row.source == "formula" and user_id not in share_people:
                _withdraw(conn, month, key, user_id, "left", actor_id, plan_id)
        summary[key] = {"people": len(amounts), "kept_owner": len(owner_set), "history": used_history}
    audit.record(conn, org, "kpi.split_people", actor_type="system" if auto else "user",
                 actor_id=None if auto else actor_id, target_type="month", request=request,
                 metadata={"month": month.isoformat()[:7], "department": SPLIT_DEPARTMENT, "summary": summary})
    return summary


# ---- owner writes ---------------------------------------------------------------------------------------------

def _member(conn, org, user_id):
    row = conn.execute(text("""SELECT role FROM memberships WHERE organization_id = :org AND user_id = :u
      AND deleted_at IS NULL"""), {"org": org, "u": user_id}).first()
    if row is None or row.role not in cases.ASSIGNABLE_ROLES:
        raise TargetError("member")


def set_target(conn, org, month, user_id, key, target, *, actor_id, request=None):
    """The owner sets a person's target by hand (source owner; the CEO split keeps it)."""
    if key not in BY_KEY:
        raise TargetError("kpi")
    _member(conn, org, user_id)
    before = conn.execute(text("""SELECT target, source FROM staff_targets WHERE month = :m AND user_id = :u
      AND kpi_key = :k"""), {"m": month, "u": user_id, "k": key}).first()
    conn.execute(text("""INSERT INTO staff_targets(id, organization_id, month, user_id, kpi_key, target, source, set_by)
      VALUES (:id, :org, :m, :u, :k, :t, 'owner', :by)
      ON CONFLICT (organization_id, month, user_id, kpi_key) DO UPDATE SET target = EXCLUDED.target, source = 'owner',
        basis = '{}'::jsonb, action_plan_id = NULL, set_by = EXCLUDED.set_by, updated_at = now(), version = staff_targets.version + 1"""),
      {"id": uuid4(), "org": org, "m": month, "u": user_id, "k": key, "t": target, "by": actor_id})
    audit.record(conn, org, "kpi.staff_target_set", actor_id=actor_id, target_type="user", target_id=user_id,
                 request=request, metadata={"month": month.isoformat()[:7], "kpi": key,
                                            "before": before.target if before else None,
                                            "before_source": before.source if before else None, "after": target})


def reset_target(conn, org, month, user_id, key, *, actor_id, request=None):
    """Give a person's target back to the CEO split: the hand-set row becomes a withdrawn formula row; the caller
    runs the split again so the department target is shared anew."""
    if key not in BY_KEY:
        raise TargetError("kpi")
    _member(conn, org, user_id)
    row = conn.execute(text("""UPDATE staff_targets SET source = 'formula', target = 0,
        basis = CAST(:basis AS jsonb), action_plan_id = NULL, set_by = :by, updated_at = now(), version = version + 1
      WHERE month = :m AND user_id = :u AND kpi_key = :k AND source = 'owner' RETURNING target"""),
      {"m": month, "u": user_id, "k": key, "basis": _json({"rule": "unset"}), "by": actor_id}).first()
    if row is None:
        raise TargetError("not_owner_set")
    audit.record(conn, org, "kpi.staff_target_reset", actor_id=actor_id, target_type="user", target_id=user_id,
                 request=request, metadata={"month": month.isoformat()[:7], "kpi": key})


# ---- reading --------------------------------------------------------------------------------------------------

def _seller_actuals(conn, codes, start, stop, tz):
    """{lower(code): (revenue, orders, returning revenue)} over [start, stop)."""
    if not codes:
        return {}
    live_o, live_p = biz_metrics._LIVE.format(t="o"), biz_metrics._LIVE.format(t="p")
    cancelled_o = biz_metrics._CANCELLED_SQL.format(col="o.status")
    cancelled_p = biz_metrics._CANCELLED_SQL.format(col="p.status")
    rows = conn.execute(text(f"""SELECT lower(o.extra->>'seller') AS seller, coalesce(sum(o.total_minor), 0) AS revenue,
        count(*) AS orders,
        coalesce(sum(o.total_minor) FILTER (WHERE o.customer_id IS NOT NULL AND EXISTS (
          SELECT 1 FROM biz_orders p WHERE p.organization_id = o.organization_id AND p.customer_id = o.customer_id
            AND p.ordered_at < (CAST(:start AS date)::timestamp AT TIME ZONE :tz) AND {live_p} AND NOT {cancelled_p})),
          0) AS returning
      FROM biz_orders o WHERE o.extra ? 'seller' AND lower(o.extra->>'seller') = ANY(:codes)
        AND {biz_metrics._WINDOW} AND {live_o} AND NOT {cancelled_o}
      GROUP BY 1"""), {"codes": sorted(codes), "start": start, "stop": stop, "tz": tz,
                       "cancelled": list(biz_metrics.CANCELLED)}).all()
    return {r.seller: (int(r.revenue), int(r.orders), int(r.returning)) for r in rows}


def has_seller_data(conn):
    live = biz_metrics._LIVE.format(t="o")
    return bool(conn.scalar(text(f"SELECT EXISTS (SELECT 1 FROM biz_orders o WHERE o.extra ? 'seller' AND {live})")))


def _status(actual, projected, target):
    if target is None:
        return "no_target"
    if actual is None:
        return "no_data"
    return "on_track" if projected >= target else "behind"


def build(conn, org, month, today, *, only=None):
    """Targets and actuals of each person for `month` (`only`: one user id, for "Việc của tôi"). Read-only
    snapshot; the caller checks the month and the role."""
    tz = biz_metrics._timezone(conn)
    current = today.replace(day=1)
    days = kpis.last_day(month).day
    elapsed = None
    if month <= current:
        end = min(kpis.last_day(month), today)
        elapsed = (end - month).days + 1
    people = [p for p in staff.members(conn) if only is None or p["user_id"] == str(only)]
    profiles = {str(r.user_id): r.seller_code for r in conn.execute(text(
        "SELECT user_id, seller_code FROM staff_profiles"))}
    rows = {}
    # ONE-239: a target the owner has not approved yet shows on his page only, never to the person.
    for r in conn.execute(text("""SELECT user_id, kpi_key, target, source, basis FROM staff_targets t WHERE month = :m
        AND NOT (source = 'formula' AND basis->>'rule' IN ('unset', 'left'))
        AND (:everyone OR t.action_plan_id IS NULL OR EXISTS (SELECT 1 FROM action_plans p
          WHERE p.id = t.action_plan_id AND p.with_targets))"""), {"m": month, "everyone": only is None}):
        rows[(str(r.user_id), r.kpi_key)] = r
    seller_data = has_seller_data(conn)
    codes = {c.lower() for u, c in profiles.items() if c and any(p["user_id"] == u for p in people)}
    sold = _seller_actuals(conn, codes, month, end + timedelta(days=1), tz) if elapsed and seller_data else {}
    collected = {r["user_id"]: r["collected_minor"] for r in staff.kpi(conn, month)} if elapsed else {}
    out = []
    for p in people:
        uid = p["user_id"]
        code = profiles.get(uid)
        has_row = any((uid, k.key) in rows for k in PEOPLE)
        if not p["active"] and not has_row:
            continue
        figures = sold.get(code.lower(), (0, 0, 0)) if code else None
        items = []
        for k in PEOPLE:
            row = rows.get((uid, k.key))
            target = row.target if row else None
            actual, reason = None, None
            if elapsed is None:
                reason = "future"
            elif k.key == "staff.collected":
                actual = int(collected.get(uid, 0))
            elif code is None:
                reason = "no_seller_code"
            elif not seller_data:
                reason = "no_seller_data"
            else:
                actual = figures[("sales.revenue", "sales.orders", "sales.returning_revenue").index(k.key)]
            projected = None
            if actual is not None:
                projected = actual if month < current else actual * days // elapsed
            items.append({"key": k.key, "title": k.title, "unit": k.unit, "split": k.split, "target": target,
                          "source": row.source if row else None, "actual": actual, "projected": projected,
                          "percent": actual * 100 // target if actual is not None and target else None,
                          "status": _status(actual, projected, target), "reason": reason})
        out.append({"user_id": uid, "name": p["name"], "active": p["active"], "department": p["department"],
                    "department_name": p["department_name"], "seller_code": code, "items": items})
    return {"month": month.isoformat()[:7], "today": today.isoformat(), "days_in_month": days,
            "days_elapsed": elapsed, "period": "past" if month < current else "current" if month == current else "future",
            "seller_data": seller_data, "split_department": SPLIT_DEPARTMENT,
            "split_department_name": processes.DEPARTMENT_NAMES[SPLIT_DEPARTMENT],
            "kpis": [{"key": k.key, "title": k.title, "unit": k.unit, "split": k.split} for k in PEOPLE],
            "people": out}


# ---- ONE-204: the sales app reads the targets (ADR-0009 D4 chỗ 1) -------------------------------------------------

def for_app(conn, month):
    """Targets of `month` of the people who have a seller code, for the connected sales app (scope targets.read).
    Only the seller code (the person's id in the app), the KPI key, the amount and who set it leave ONE; no name, no
    e-mail. A withdrawn formula row (person left, KPI unset) goes out as 0 so the app clears its cell. ONE-239: what a
    plan proposes leaves only once the owner approved that plan with its targets. Read-only."""
    rows = conn.execute(text("""SELECT s.seller_code, t.kpi_key, t.target, t.source, t.updated_at
      FROM staff_targets t JOIN staff_profiles s ON s.organization_id = t.organization_id AND s.user_id = t.user_id
      WHERE t.month = :m AND s.seller_code IS NOT NULL
        AND (t.action_plan_id IS NULL OR EXISTS (SELECT 1 FROM action_plans p WHERE p.id = t.action_plan_id
          AND p.with_targets)) ORDER BY lower(s.seller_code), t.kpi_key"""), {"m": month}).all()
    return [{"seller_code": r.seller_code, "kpi": r.kpi_key, "target": int(r.target), "unit": BY_KEY[r.kpi_key].unit,
             "set_by": "owner" if r.source == "owner" else "split", "updated_at": r.updated_at.isoformat()}
            for r in rows if r.kpi_key in BY_KEY]
