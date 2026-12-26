"""Human staff in the operating model (ONE-081, ADR-0007 D7, C03 PR1).

A staff member is a membership with role operator (or admin/owner who also take cases) plus a profile: department,
skills and capacity. Cases are given by department and load (`cases.suggest_assignee`). Staff see only their own
cases ("Việc của tôi"). Staff KPIs are computed by code from the case timeline and shown to the owner only; an
agent never rates, rewards or punishes a person.
"""
from datetime import date, timedelta
from uuid import uuid4

import audit
import cases
import plans
import processes
from argon2 import PasswordHasher
from onboard import EMAIL_RE, MAX_PASSWORD, MIN_PASSWORD
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError, IntegrityError

ACCOUNT_ROLES = ("operator", "admin")  # never owner from the web (ONE-106)
BULK_LIMIT = 200
MAX_SKILLS = 10
MAX_SKILL = 40
TZ = "Asia/Ho_Chi_Minh"


class StaffError(ValueError):
    def __init__(self, code):
        super().__init__(code)
        self.code = code


def clean_skills(raw):
    out = []
    for item in raw:
        skill = " ".join(str(item).split())
        if not skill:
            continue
        if len(skill) > MAX_SKILL:
            raise StaffError("skills")
        if skill.lower() not in (s.lower() for s in out):
            out.append(skill)
    if len(out) > MAX_SKILLS:
        raise StaffError("skills")
    return out


def members(conn):
    """Members who can take cases, with profile and current load. Names come from org_member_directory (no e-mail)."""
    rows = conn.execute(text("""SELECT d.user_id, d.display_name, d.role, d.active,
        s.department, s.skills, s.capacity, s.updated_at, s.seller_code,
        (SELECT count(*) FROM cases c WHERE c.status = 'open' AND c.assignee_type = 'user'
          AND c.assignee_id = d.user_id) AS open_cases,
        (SELECT count(*) FROM cases c WHERE c.status = 'open' AND c.assignee_type = 'user'
          AND c.assignee_id = d.user_id AND c.step_due_at < now()) AS overdue_cases
      FROM org_member_directory() d LEFT JOIN staff_profiles s ON s.user_id = d.user_id
      WHERE d.role = ANY(:roles)
      ORDER BY d.active DESC, d.display_name, d.user_id LIMIT 500"""),
      {"roles": list(cases.ASSIGNABLE_ROLES)}).mappings().all()
    return [{"user_id": str(r["user_id"]), "name": r["display_name"], "role": r["role"], "active": r["active"],
             "department": r["department"],
             "department_name": processes.DEPARTMENT_NAMES.get(r["department"]) if r["department"] else None,
             "skills": list(r["skills"] or []), "capacity": r["capacity"], "seller_code": r["seller_code"],
             "open_cases": int(r["open_cases"]),
             "overdue_cases": int(r["overdue_cases"])} for r in rows]


KEEP = object()  # set_profile: leave the seller code as it is


def set_profile(conn, org, user_id, department, skills, capacity, *, actor_id, request=None, seller_code=KEEP):
    """seller_code (ONE-120): the person's code in the sales software (str), None to clear it, KEEP to leave it."""
    if department not in processes.DEPARTMENTS or department == "owner":
        raise StaffError("department")
    if not 1 <= capacity <= 100:
        raise StaffError("capacity")
    skills = clean_skills(skills)
    member = conn.execute(text("""SELECT role FROM memberships WHERE organization_id=:org AND user_id=:id
      AND status='active' AND deleted_at IS NULL"""), {"org": org, "id": user_id}).first()
    if member is None or member.role not in cases.ASSIGNABLE_ROLES:
        raise StaffError("member")
    before = conn.execute(text("SELECT department, capacity, seller_code FROM staff_profiles WHERE user_id=:id"),
                          {"id": user_id}).first()
    keep = seller_code is KEEP
    if keep:
        seller_code = before.seller_code if before else None
    elif seller_code is not None:
        seller_code = " ".join(str(seller_code).split()) or None
        if seller_code is not None and len(seller_code) > 100:
            raise StaffError("seller_code")
    try:
        with conn.begin_nested():
            conn.execute(text("""INSERT INTO staff_profiles(id, organization_id, user_id, department, skills, capacity,
                updated_by, seller_code)
              VALUES (:id, :org, :user, :department, CAST(:skills AS varchar(40)[]), :capacity, :by, :seller)
              ON CONFLICT (organization_id, user_id) DO UPDATE SET department = EXCLUDED.department,
                skills = EXCLUDED.skills, capacity = EXCLUDED.capacity, updated_by = EXCLUDED.updated_by,
                seller_code = EXCLUDED.seller_code, updated_at = now(), version = staff_profiles.version + 1"""),
              {"id": uuid4(), "org": org, "user": user_id, "department": department, "skills": skills,
               "capacity": capacity, "by": actor_id, "seller": seller_code})
    except IntegrityError as exc:
        if "staff_profiles_seller" in str(exc.orig):
            raise StaffError("seller_taken") from None
        raise
    audit.record(conn, org, "staff.profile", actor_id=actor_id, target_type="user", target_id=user_id, request=request,
                 metadata={"department": [before.department if before else None, department],
                           "capacity": [before.capacity if before else None, capacity], "skills": len(skills),
                           "seller_code_changed": (before.seller_code if before else None) != seller_code})
    return skills


def kpi(conn, month):
    """Per person, for one month (Vietnam time): steps finished, on time, declined, money collected, plus open and
    overdue cases now. Owner only (ADR-0007 D7, Luật 91/2025 personal data of employees).

    Money collected (ONE-111, review #240): never a figure someone typed and nobody checked.
    - Debt collection: the amount the synced data shows paid when the case closed "paid" (or the owner's
      "partly_paid"), credited to the person the case was assigned to, in the month it closed; when it closed on
      the owner's step or unassigned, to the last person who finished a reminder step. paid_minor may include what
      the customer paid before the case opened.
    - Manual work: the amount of the doer's last "Xong", only once the person who gave the work accepted it (case
      closed "completed"), credited to the doer, in the month it closed."""
    if not isinstance(month, date) or month.day != 1:
        raise StaffError("month")
    stop = (month.replace(day=28) + timedelta(days=4)).replace(day=1)
    rows = conn.execute(text(f"""WITH ev AS (
        SELECT actor_id, kind, due_at, created_at, amount_minor FROM case_events
        WHERE actor_type = 'user' AND kind IN ('step', 'closed', 'decline')
          AND created_at >= (CAST(:start AS date)::timestamp AT TIME ZONE '{TZ}')
          AND created_at < (CAST(:stop AS date)::timestamp AT TIME ZONE '{TZ}')),
      closed AS (
        SELECT * FROM cases WHERE status = 'done'
          AND closed_at >= (CAST(:start AS date)::timestamp AT TIME ZONE '{TZ}')
          AND closed_at < (CAST(:stop AS date)::timestamp AT TIME ZONE '{TZ}')),
      money AS (
        -- Manual work: the amount of the doer's LAST "Xong" on the "do" step (review #241 L1: work sent back and
        -- done again is counted once).
        SELECT last.actor_id AS user_id, last.amount_minor AS amount FROM closed c
          CROSS JOIN LATERAL (SELECT e.actor_id, e.amount_minor FROM case_events e WHERE e.case_id = c.id
            AND e.actor_type = 'user' AND e.kind IN ('step', 'closed') AND e.from_step = 'do'
            ORDER BY e.created_at DESC, e.id DESC LIMIT 1) last
          WHERE c.process_key = 'manual' AND c.outcome_code = 'completed' AND last.amount_minor IS NOT NULL
        UNION ALL
        -- Debt collection: the person in charge when the debt was settled; when it closed on the owner's step or
        -- with nobody in charge, the last person who finished a reminder step before (review #241 I1, I2).
        SELECT coalesce(
            CASE WHEN c.step_key <> 'owner' AND c.assignee_type = 'user' THEN c.assignee_id END,
            (SELECT e.actor_id FROM case_events e WHERE e.case_id = c.id AND e.actor_type = 'user'
               AND e.kind = 'step' AND e.from_step <> 'owner' ORDER BY e.created_at DESC, e.id DESC LIMIT 1),
            CASE WHEN c.assignee_type = 'user' THEN c.assignee_id END), c.outcome_amount_minor FROM closed c
          WHERE c.process_key = 'collect' AND c.outcome_code IN ('paid', 'partly_paid')
            AND c.outcome_amount_minor IS NOT NULL)
      SELECT d.user_id, d.display_name,
        count(*) FILTER (WHERE ev.kind IN ('step', 'closed')) AS finished,
        count(*) FILTER (WHERE ev.kind IN ('step', 'closed') AND (ev.due_at IS NULL OR ev.created_at <= ev.due_at))
          AS on_time,
        count(*) FILTER (WHERE ev.kind = 'decline') AS declined,
        coalesce((SELECT sum(m.amount) FROM money m WHERE m.user_id = d.user_id), 0) AS collected_minor
      FROM org_member_directory() d LEFT JOIN ev ON ev.actor_id = d.user_id
      WHERE d.role = ANY(:roles)
      GROUP BY d.user_id, d.display_name ORDER BY d.display_name, d.user_id LIMIT 500"""),
      {"start": month, "stop": stop, "roles": list(cases.ASSIGNABLE_ROLES)}).mappings().all()
    load = {m["user_id"]: m for m in members(conn)}
    out = []
    for r in rows:
        uid = str(r["user_id"])
        finished = int(r["finished"])
        out.append({"user_id": uid, "name": r["display_name"], "finished": finished, "on_time": int(r["on_time"]),
                    "on_time_percent": int(r["on_time"]) * 100 // finished if finished else None,
                    "declined": int(r["declined"]), "collected_minor": int(r["collected_minor"]),
                    "open_cases": load.get(uid, {}).get("open_cases", 0),
                    "overdue_cases": load.get(uid, {}).get("overdue_cases", 0)})
    return out


# ---- accounts (ONE-106): the owner adds, locks and resets staff on the web ------------------------------------------
# users/user_credentials are written only through the SECURITY DEFINER functions of migration 062, which check
# again that the actor is an active owner of the tenant set for the transaction.

def _db_refusal(exc):
    """'staff:<code>' raised by a migration-062 function -> StaffError(code); anything else is re-raised."""
    diag = getattr(getattr(exc, "orig", None), "diag", None)
    message = getattr(diag, "message_primary", None) or ""
    if message.startswith("staff:"):
        return StaffError(message[6:])
    return None


def _password(password):
    if not isinstance(password, str) or not MIN_PASSWORD <= len(password) <= MAX_PASSWORD:
        raise StaffError("password")
    return PasswordHasher().hash(password)


def add_account(conn, org, *, actor_id, actor_session, email, name, role, department, password, request=None):
    email = (email or "").strip().lower()
    if len(email) > 254 or not EMAIL_RE.match(email):
        raise StaffError("email_format")
    name = " ".join((name or "").split())
    if not 1 <= len(name) <= 200:
        raise StaffError("name")
    if role not in ACCOUNT_ROLES:
        raise StaffError("role")
    if department is not None and (department not in processes.DEPARTMENTS or department == "owner"):
        raise StaffError("department")
    hashed = _password(password)
    try:
        with conn.begin_nested():
            user_id = conn.scalar(text("SELECT staff_account_create(:actor, :email, :name, :hash, :role)"),
                                  {"actor": actor_session, "email": email, "name": name, "hash": hashed, "role": role})
    except DBAPIError as exc:
        refusal = _db_refusal(exc)
        if refusal is None:
            raise
        raise refusal from None
    plans.check(conn, "users")
    if department is not None:
        set_profile(conn, org, user_id, department, [], 10, actor_id=actor_id, request=request)
    audit.record(conn, org, "staff.account_add", actor_id=actor_id, target_type="user", target_id=user_id,
                 request=request, metadata={"via": "web", "role": role, "department": department})
    return str(user_id)


def _target(conn, org, user_id, actor_id):
    """Lock the membership of an operator/admin of this organization other than the actor."""
    if user_id == actor_id:
        raise StaffError("self")
    conn.execute(text("SELECT pg_advisory_xact_lock(hashtextextended(:org, 0))"), {"org": str(org)})
    row = conn.execute(text("""SELECT id, role, status FROM memberships WHERE organization_id=:org AND user_id=:id
      AND deleted_at IS NULL"""), {"org": org, "id": user_id}).mappings().first()
    if row is None or row["role"] not in ACCOUNT_ROLES:
        raise StaffError("member")
    return row


def set_status(conn, org, user_id, status, *, actor_id, actor_session, request=None):
    """Lock (suspended) or unlock (active) a staff account in this organization. Locking revokes the person's
    sessions in this organization and takes their open cases back (unassigned), so they can be given again."""
    if status not in ("active", "suspended"):
        raise StaffError("status")
    row = _target(conn, org, user_id, actor_id)
    if row["status"] == status:
        return 0
    # ONE-108: one_app cannot write memberships; membership_update checks the session and, on suspension, ends the
    # person's sessions in this organization.
    try:
        with conn.begin_nested():
            conn.execute(text("SELECT * FROM membership_update(:actor, :id, NULL, :s)"),
                         {"actor": actor_session, "id": row["id"], "s": status})
    except DBAPIError as exc:
        if "membership:" not in str(getattr(exc, "orig", exc)):
            raise
        raise StaffError("forbidden") from None
    if status == "active":
        plans.check(conn, "users")
    released = 0
    if status == "suspended":
        for case in conn.execute(text("""SELECT * FROM cases WHERE status='open' AND assignee_type='user'
            AND assignee_id=:u ORDER BY id FOR UPDATE"""), {"u": user_id}).mappings().all():
            cases.assign(conn, org, case, None, None, actor_id=actor_id)
            released += 1
    audit.record(conn, org, "staff.account_status", actor_id=actor_id, target_type="user", target_id=user_id,
                 request=request, metadata={"status": [row["status"], status], "cases_released": released})
    return released


def reset_password(conn, org, user_id, password, *, actor_id, actor_session, request=None):
    _target(conn, org, user_id, actor_id)
    hashed = _password(password)
    try:
        with conn.begin_nested():
            conn.execute(text("SELECT staff_password_set(:actor, :user, :hash)"),
                         {"actor": actor_session, "user": user_id, "hash": hashed})
    except DBAPIError as exc:
        refusal = _db_refusal(exc)
        if refusal is None:
            raise
        raise refusal from None
    audit.record(conn, org, "staff.password_reset", actor_id=actor_id, target_type="user", target_id=user_id,
                 request=request, metadata={"via": "web"})


def emails(conn, actor_session):
    """user_id -> e-mail for the owner's page (the function refuses anyone but the session of an active owner)."""
    return {str(r.user_id): r.email for r in conn.execute(text("SELECT user_id, email FROM staff_account_emails(:a)"),
                                                           {"a": actor_session})}


def unassigned(conn):
    """Open cases with nobody on them, by department."""
    rows = conn.execute(text("""SELECT department, count(*) AS n FROM cases WHERE status='open' AND assignee_type IS NULL
      GROUP BY department ORDER BY department""")).all()
    return [{"department": r.department, "department_name": processes.DEPARTMENT_NAMES.get(r.department, r.department),
             "count": int(r.n)} for r in rows]


def assign_unassigned(conn, org, *, actor_id, request=None):
    """Give each open case that has nobody to the person of its department with the lightest load, under capacity
    (same rule as auto-assign). Cases whose department has nobody free stay unassigned."""
    rows = conn.execute(text("""SELECT * FROM cases WHERE status='open' AND assignee_type IS NULL
      ORDER BY step_due_at NULLS LAST, created_at, id LIMIT :limit FOR UPDATE SKIP LOCKED"""),
      {"limit": BULK_LIMIT}).mappings().all()
    assigned = 0
    for row in rows:
        who = cases.suggest_assignee(conn, org, row["department"])
        if who is None:
            continue
        cases.assign(conn, org, row, "user", who, actor_id=actor_id)
        assigned += 1
    left = conn.scalar(text("SELECT count(*) FROM cases WHERE status='open' AND assignee_type IS NULL"))
    audit.record(conn, org, "case.bulk_assign", actor_id=actor_id, request=request,
                 metadata={"assigned": assigned, "left": int(left)})
    return {"assigned": assigned, "left": int(left)}
