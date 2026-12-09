"""Add a staff account to an existing organization (ONE-080, ADR-0007 D7).

One command, one transaction: a user (argon2id password typed hidden, twice; never a command-line argument), an
active membership with role operator (or admin) in the organization named by its slug, optionally a staff profile
(department), and one audit event staff.account_add. An existing e-mail is refused, never reused.

Changing who can sign in is a permission change: the owner runs it on the server (same as onboarding).

Usage (inside the api container, BOOTSTRAP_DATABASE_URL exported, see docs/ONBOARDING.md):
  python -m staff_cli add --org-slug abc --email nv@abc.vn --name "Nguyen Van B" [--role operator]
                          [--department service]
"""
import argparse
import getpass
import os
import sys
from uuid import uuid4

import audit
import processes
from argon2 import PasswordHasher
from onboard import EMAIL_RE, MAX_PASSWORD, MIN_PASSWORD, SLUG_RE
from sqlalchemy import create_engine, text

STAFF_ROLES = ("operator", "admin")


class StaffCliError(ValueError):
    """Input refused or a precondition failed; nothing was written."""


def validate(slug, email, name, role, department, password):
    slug = (slug or "").strip().lower()
    if not SLUG_RE.match(slug):
        raise StaffCliError("org-slug: not a valid slug")
    email = (email or "").strip().lower()
    if len(email) > 254 or not EMAIL_RE.match(email):
        raise StaffCliError("email: not a valid email address")
    name = " ".join((name or "").split())
    if not 1 <= len(name) <= 200:
        raise StaffCliError("name: 1 to 200 characters required")
    if role not in STAFF_ROLES:
        raise StaffCliError("role: operator or admin")
    if department is not None and (department not in processes.DEPARTMENTS or department == "owner"):
        raise StaffCliError("department: one of " + ", ".join(d for d in processes.DEPARTMENTS if d != "owner"))
    if not isinstance(password, str) or not MIN_PASSWORD <= len(password) <= MAX_PASSWORD:
        raise StaffCliError(f"password: {MIN_PASSWORD} to {MAX_PASSWORD} characters required")
    return slug, email, name


def add(admin, *, slug, email, name, role="operator", department=None, password):
    slug, email, name = validate(slug, email, name, role, department, password)
    hashed = PasswordHasher().hash(password)
    user, membership = uuid4(), uuid4()
    with admin.begin() as c:
        bypass = c.execute(text("""SELECT r.rolsuper OR r.rolbypassrls, pg_has_role(current_user, 'one_app', 'MEMBER')
          FROM pg_roles r WHERE r.rolname = current_user""")).one()
        if not bypass[0] or not bypass[1]:
            raise StaffCliError("BOOTSTRAP_DATABASE_URL must use the bootstrap role")
        c.execute(text("SELECT pg_advisory_xact_lock(hashtext('one.onboard'))"))
        org = c.execute(text("SELECT id, status FROM organizations WHERE slug=:s AND deleted_at IS NULL"),
                        {"s": slug}).first()
        if org is None or org.status != "active":
            raise StaffCliError("org-slug: no active organization with this slug")
        if c.scalar(text("SELECT 1 FROM users WHERE lower(email)=:e"), {"e": email}):
            raise StaffCliError("email: an account with this email already exists")
        c.execute(text("INSERT INTO users(id,email,display_name,status) VALUES (:id,:email,:name,'active')"),
                  {"id": user, "email": email, "name": name})
        c.execute(text("INSERT INTO user_credentials(user_id,password_hash) VALUES (:id,:hash)"),
                  {"id": user, "hash": hashed})
        c.execute(text("""INSERT INTO memberships(id,organization_id,user_id,role,status)
          VALUES (:id,:org,:user,:role,'active')"""), {"id": membership, "org": org.id, "user": user, "role": role})
        # The profile and the audit event are written as one_app inside the tenant (RLS applies).
        c.execute(text("SET LOCAL ROLE one_app"))
        c.execute(text("SELECT set_config('app.organization_id', :org, true)"), {"org": str(org.id)})
        if department is not None:
            c.execute(text("""INSERT INTO staff_profiles(id, organization_id, user_id, department, updated_by)
              VALUES (:id, :org, :user, :department, :user)"""),
                      {"id": uuid4(), "org": org.id, "user": user, "department": department})
        audit.record(c, org.id, "staff.account_add", actor_type="system", target_type="user", target_id=user,
                     metadata={"via": "staff_cli", "role": role, "department": department})
    return {"organization_id": str(org.id), "user_id": str(user), "email": email, "role": role,
            "department": department}


def main(argv=None, *, ask=getpass.getpass):
    parser = argparse.ArgumentParser(description="Add a staff account to an organization.")
    sub = parser.add_subparsers(dest="command", required=True)
    p = sub.add_parser("add")
    p.add_argument("--org-slug", required=True)
    p.add_argument("--email", required=True)
    p.add_argument("--name", required=True)
    p.add_argument("--role", default="operator", choices=STAFF_ROLES)
    p.add_argument("--department")
    args = parser.parse_args(argv)
    if "BOOTSTRAP_DATABASE_URL" not in os.environ:
        parser.error("export BOOTSTRAP_DATABASE_URL first (see docs/ONBOARDING.md)")
    try:
        validate(args.org_slug, args.email, args.name, args.role, args.department, "x" * MIN_PASSWORD)
        password = ask("Mat khau nhan vien (>= 12 ky tu): ")
        if password != ask("Nhap lai mat khau: "):
            raise StaffCliError("password: the two entries do not match")
        engine = create_engine(os.environ["BOOTSTRAP_DATABASE_URL"], pool_pre_ping=True, hide_parameters=True)
        try:
            out = add(engine, slug=args.org_slug, email=args.email, name=args.name, role=args.role,
                      department=args.department, password=password)
        finally:
            engine.dispose()
    except StaffCliError as exc:
        print(f"Tu choi, khong ghi gi: {exc}", file=sys.stderr)
        return 2
    print(f"Da tao tai khoan {out['email']} (vai tro {out['role']}) trong to chuc {args.org_slug}.")
    print("Nhan vien dang nhap web ONE va mo trang 'Viec cua toi'.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
