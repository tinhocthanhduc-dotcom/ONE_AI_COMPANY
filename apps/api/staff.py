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
import processes
from sqlalchemy import text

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
        s.department, s.skills, s.capacity, s.updated_at,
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
             "skills": list(r["skills"] or []), "capacity": r["capacity"], "open_cases": int(r["open_cases"]),
             "overdue_cases": int(r["overdue_cases"])} for r in rows]


def set_profile(conn, org, user_id, department, skills, capacity, *, actor_id, request=None):
    if department not in processes.DEPARTMENTS or department == "owner":
        raise StaffError("department")
    if not 1 <= capacity <= 100:
        raise StaffError("capacity")
    skills = clean_skills(skills)
    member = conn.execute(text("""SELECT role FROM memberships WHERE organization_id=:org AND user_id=:id
      AND status='active' AND deleted_at IS NULL"""), {"org": org, "id": user_id}).first()
    if member is None or member.role not in cases.ASSIGNABLE_ROLES:
        raise StaffError("member")
    before = conn.execute(text("SELECT department, capacity FROM staff_profiles WHERE user_id=:id"),
                          {"id": user_id}).first()
    conn.execute(text("""INSERT INTO staff_profiles(id, organization_id, user_id, department, skills, capacity, updated_by)
      VALUES (:id, :org, :user, :department, CAST(:skills AS varchar(40)[]), :capacity, :by)
      ON CONFLICT (organization_id, user_id) DO UPDATE SET department = EXCLUDED.department, skills = EXCLUDED.skills,
        capacity = EXCLUDED.capacity, updated_by = EXCLUDED.updated_by, updated_at = now(),
        version = staff_profiles.version + 1"""),
      {"id": uuid4(), "org": org, "user": user_id, "department": department, "skills": skills, "capacity": capacity,
       "by": actor_id})
    audit.record(conn, org, "staff.profile", actor_id=actor_id, target_type="user", target_id=user_id, request=request,
                 metadata={"department": [before.department if before else None, department],
                           "capacity": [before.capacity if before else None, capacity], "skills": len(skills)})
    return skills


def kpi(conn, month):
    """Per person, for one month (Vietnam time): steps finished, on time, declined, money recorded as collected,
    plus open and overdue cases now. Owner only (ADR-0007 D7, Luật 91/2025 personal data of employees)."""
    if not isinstance(month, date) or month.day != 1:
        raise StaffError("month")
    stop = (month.replace(day=28) + timedelta(days=4)).replace(day=1)
    rows = conn.execute(text(f"""WITH ev AS (
        SELECT actor_id, kind, due_at, created_at, amount_minor FROM case_events
        WHERE actor_type = 'user' AND kind IN ('step', 'closed', 'decline')
          AND created_at >= (CAST(:start AS date)::timestamp AT TIME ZONE '{TZ}')
          AND created_at < (CAST(:stop AS date)::timestamp AT TIME ZONE '{TZ}'))
      SELECT d.user_id, d.display_name,
        count(*) FILTER (WHERE ev.kind IN ('step', 'closed')) AS finished,
        count(*) FILTER (WHERE ev.kind IN ('step', 'closed') AND (ev.due_at IS NULL OR ev.created_at <= ev.due_at))
          AS on_time,
        count(*) FILTER (WHERE ev.kind = 'decline') AS declined,
        coalesce(sum(ev.amount_minor), 0) AS collected_minor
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
