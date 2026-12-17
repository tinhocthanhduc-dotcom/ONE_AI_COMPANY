"""Standard onboarding of a new customer organization (ONE-031).

One command creates, in a single database transaction (all or nothing):
  1. the organization, its owner account (argon2id password) and owner membership,
     using the bootstrap role only for these identity rows;
  2. then, after SET LOCAL ROLE one_app with the tenant set (RLS enforced): policy version 1
     (same default as the web setup page), business profile version 1 (name only; the owner
     fills in the rest on the web), the standard agent set on the fake model, a monthly
     budget for the organization and for every agent (default 0 = fail-closed until the owner
     raises it), and one audit event org.onboard.

Nothing is specific to any one customer. The owner password is typed hidden, twice; it is never
a command-line argument. An existing email or slug is refused, never reused or overwritten.

Usage (inside the api container, BOOTSTRAP_DATABASE_URL exported in the shell, see
docs/ONBOARDING.md):
  python -m onboard --org-name "Cong ty ABC" --owner-email chu@abc.vn [--slug abc]
                    [--owner-name "Nguyen Van A"] [--monthly-vnd 0]
"""
import argparse
import getpass
import json
import os
import re
import sys
import unicodedata
from dataclasses import dataclass, field
from datetime import datetime
from uuid import uuid4
from zoneinfo import ZoneInfo

import audit
import business_profile
from argon2 import PasswordHasher
from sqlalchemy import create_engine, text

VN = ZoneInfo("Asia/Ho_Chi_Minh")
ROLES = ("research", "ceo", "finance", "auditor", "sales", "marketing", "operations", "strategy", "product", "engineering", "customer_care")
MAX_BUDGET_MINOR = 1_000_000_000  # same cap as the API (main.MAX_BUDGET_MINOR)
MIN_PASSWORD, MAX_PASSWORD = 12, 1024
SLUG_RE = re.compile(r"^[a-z0-9](?:[a-z0-9-]{1,38}[a-z0-9])$")
EMAIL_RE = re.compile(r"^[^@\s]{1,64}@[a-z0-9-]+(?:\.[a-z0-9-]+)+$")
DEFAULT_POLICY = {
    "name": "default",
    "created_via": "onboard",
    "note": "Mọi task con của CEO và mọi hành động ra ngoài cần người duyệt.",
}


class OnboardError(ValueError):
    """Input refused or a precondition failed; nothing was written."""


@dataclass
class Request:
    org_name: str
    owner_email: str
    password: str = field(repr=False)
    slug: str | None = None
    owner_name: str | None = None
    monthly_vnd: int = 0
    sales_model: str = ""


def slugify(name):
    """Readable ASCII slug from any name (Vietnamese diacritics removed)."""
    plain = unicodedata.normalize("NFKD", name.replace("đ", "d").replace("Đ", "D"))
    plain = "".join(ch for ch in plain if not unicodedata.combining(ch)).lower()
    slug = re.sub(r"[^a-z0-9]+", "-", plain).strip("-")[:40].strip("-")
    return slug if SLUG_RE.match(slug) else f"org-{uuid4().hex[:8]}"


def validate(req):
    """Normalized copy of the request, or OnboardError naming the bad field (never its value)."""
    org_name = " ".join((req.org_name or "").split())
    if not 1 <= len(org_name) <= 200:
        raise OnboardError("org-name: 1 to 200 characters required")
    email = (req.owner_email or "").strip().lower()
    if len(email) > 254 or not EMAIL_RE.match(email):
        raise OnboardError("owner-email: not a valid email address")
    slug = (req.slug or "").strip().lower() or slugify(org_name)
    if not SLUG_RE.match(slug):
        raise OnboardError("slug: 3 to 40 characters, a-z 0-9 and '-', not starting or ending with '-'")
    owner_name = " ".join((req.owner_name or "").split()) or "Owner"
    if len(owner_name) > 200:
        raise OnboardError("owner-name: at most 200 characters")
    if type(req.monthly_vnd) is not int or not 0 <= req.monthly_vnd <= MAX_BUDGET_MINOR:
        raise OnboardError(f"monthly-vnd: whole number from 0 to {MAX_BUDGET_MINOR}")
    if req.sales_model not in business_profile.SALES_MODELS:
        raise OnboardError("sales-model: marketplace or empty")
    if not isinstance(req.password, str) or not MIN_PASSWORD <= len(req.password) <= MAX_PASSWORD:
        raise OnboardError(f"password: {MIN_PASSWORD} to {MAX_PASSWORD} characters required")
    return Request(org_name=org_name, owner_email=email, password=req.password, slug=slug,
                   owner_name=owner_name, monthly_vnd=req.monthly_vnd, sales_model=req.sales_model)


def documents(req):
    """Policy v1 and business profile v1 of a new organization (shared with the platform admin, ONE-172)."""
    profile = business_profile.ProfileDocument(name=req.org_name, sales_model=req.sales_model).model_dump()
    return DEFAULT_POLICY, profile


def onboard(admin, req, *, roles=ROLES, now=None):
    """Create the organization and its standard setup. Returns a summary without secrets."""
    req = validate(req)
    hashed = PasswordHasher().hash(req.password)
    org, user, membership, policy = uuid4(), uuid4(), uuid4(), uuid4()
    month = (now or datetime.now(VN)).astimezone(VN).date().replace(day=1)
    agents = {role: uuid4() for role in roles}
    with admin.begin() as c:
        role = c.execute(text("""SELECT r.rolsuper, r.rolbypassrls, pg_has_role(current_user, 'one_app', 'MEMBER')
          FROM pg_roles r WHERE r.rolname = current_user""")).one()
        if not (role[0] or role[1]):
            raise OnboardError("BOOTSTRAP_DATABASE_URL must use the bootstrap role (bypasses RLS)")
        if not role[2]:
            raise OnboardError("bootstrap role must be allowed to SET ROLE one_app")
        # Advisory lock: two operators onboarding the same email or slug at once serialize here.
        c.execute(text("SELECT pg_advisory_xact_lock(hashtext('one.onboard'))"))
        if c.scalar(text("SELECT 1 FROM users WHERE lower(email)=:e"), {"e": req.owner_email}):
            raise OnboardError("owner-email: an account with this email already exists")
        if c.scalar(text("SELECT 1 FROM organizations WHERE slug=:s"), {"s": req.slug}):
            raise OnboardError("slug: an organization with this slug already exists")
        c.execute(text("INSERT INTO organizations(id,name,slug,status) VALUES (:id,:name,:slug,'active')"),
                  {"id": org, "name": req.org_name, "slug": req.slug})
        c.execute(text("INSERT INTO users(id,email,display_name,status) VALUES (:id,:email,:name,'active')"),
                  {"id": user, "email": req.owner_email, "name": req.owner_name})
        c.execute(text("INSERT INTO user_credentials(user_id,password_hash) VALUES (:id,:hash)"),
                  {"id": user, "hash": hashed})
        c.execute(text("INSERT INTO memberships(id,organization_id,user_id,role,status) VALUES (:id,:org,:user,'owner','active')"),
                  {"id": membership, "org": org, "user": user})

        # Everything below runs as one_app inside the tenant, so RLS applies exactly as in the API.
        c.execute(text("SET LOCAL ROLE one_app"))
        c.execute(text("SELECT set_config('app.organization_id', :org, true)"), {"org": str(org)})
        if c.scalar(text("SELECT current_user")) != "one_app":
            raise OnboardError("could not switch to one_app")
        policy_doc, profile = documents(req)
        c.execute(text("INSERT INTO policy_versions(id,organization_id,version,document,created_by) VALUES (:id,:org,1,CAST(:doc AS jsonb),:user)"),
                  {"id": policy, "org": org, "user": user, "doc": json.dumps(policy_doc, ensure_ascii=False)})
        c.execute(text("INSERT INTO business_profiles(id,organization_id,version,document,created_by) VALUES (:id,:org,1,CAST(:doc AS jsonb),:user)"),
                  {"id": uuid4(), "org": org, "user": user, "doc": json.dumps(profile, ensure_ascii=False)})
        accounts = [("org", org)]
        for role_key, agent in agents.items():
            c.execute(text("INSERT INTO agents(id,organization_id,role_key,status) VALUES (:id,:org,:role,'active')"),
                      {"id": agent, "org": org, "role": role_key})
            accounts.append(("agent", agent))
        for scope, scope_id in accounts:
            c.execute(text("""INSERT INTO budget_accounts(id,organization_id,scope,scope_id,period,period_start,limit_minor)
              VALUES (:id,:org,:scope,:sid,'month',:start,:limit)"""),
                      {"id": uuid4(), "org": org, "scope": scope, "sid": scope_id, "start": month, "limit": req.monthly_vnd})
        audit.record(c, org, "org.onboard", actor_type="system", target_type="organization", target_id=org,
                     metadata={"via": "onboard", "policy_version": 1, "profile_version": 1, "roles": list(roles),
                               "budget_month": month.isoformat(), "monthly_limit_minor": req.monthly_vnd})
    return {"organization_id": str(org), "slug": req.slug, "name": req.org_name,
            "owner_user_id": str(user), "owner_email": req.owner_email, "policy_version": 1,
            "agents": {k: str(v) for k, v in agents.items()}, "budget_month": month.isoformat(),
            "monthly_limit_minor": req.monthly_vnd, "sales_model": req.sales_model}


def format_summary(s):
    lines = [f"Da tao to chuc: {s['name']} (slug {s['slug']}, id {s['organization_id']})",
             f"Chu so huu: {s['owner_email']}",
             f"Chinh sach: phien ban {s['policy_version']} (task con CEO va hanh dong ra ngoai can nguoi duyet)",
             "Ho so doanh nghiep: phien ban 1 (chu so huu dien them o trang Ho so)"
             + (", chi ban tren san TMDT (an trang khong can)" if s.get("sales_model") == "marketplace" else ""),
             "Agent (model fake): " + ", ".join(s["agents"]),
             f"Ngan sach thang {s['budget_month']}: {s['monthly_limit_minor']:,} d cho to chuc va moi agent"]
    if s["monthly_limit_minor"] == 0:
        lines.append("Ngan sach = 0: agent chua chay duoc cho toi khi chu so huu nang han muc o trang Thiet lap.")
    return "\n".join(lines)


def main(argv=None, *, ask=getpass.getpass):
    parser = argparse.ArgumentParser(description="Onboard a new customer organization into ONE.")
    parser.add_argument("--org-name", required=True)
    parser.add_argument("--owner-email", required=True)
    parser.add_argument("--slug", help="short unique id (default: from the organization name)")
    parser.add_argument("--owner-name", help="display name of the owner")
    parser.add_argument("--monthly-vnd", type=int, default=0,
                        help="monthly budget for the organization and each agent (default 0 = fail-closed)")
    parser.add_argument("--sales-model", choices=["marketplace"], default="",
                        help="marketplace: sells only on Shopee / TikTok Shop (the web hides pages it does not need)")
    args = parser.parse_args(argv)
    if "BOOTSTRAP_DATABASE_URL" not in os.environ:
        parser.error("export BOOTSTRAP_DATABASE_URL first (see docs/ONBOARDING.md)")
    req = Request(org_name=args.org_name, owner_email=args.owner_email, password="x" * MIN_PASSWORD,
                  slug=args.slug, owner_name=args.owner_name, monthly_vnd=args.monthly_vnd, sales_model=args.sales_model)
    try:
        validate(req)  # refuse bad input before asking for the password
        req.password = ask("Mat khau chu so huu (>= 12 ky tu): ")
        if req.password != ask("Nhap lai mat khau: "):
            raise OnboardError("password: the two entries do not match")
        engine = create_engine(os.environ["BOOTSTRAP_DATABASE_URL"], pool_pre_ping=True, hide_parameters=True)
        try:
            summary = onboard(engine, req)
        finally:
            engine.dispose()
    except OnboardError as exc:
        print(f"Tu choi, khong ghi gi: {exc}", file=sys.stderr)
        return 2
    print(format_summary(summary))
    return 0


if __name__ == "__main__":
    sys.exit(main())
