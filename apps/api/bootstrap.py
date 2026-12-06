"""Create a local development organization and owner using bootstrap DB credentials."""
import getpass
import os
from uuid import uuid4

from argon2 import PasswordHasher
from sqlalchemy import create_engine, text


def main():
    if os.environ.get("ONE_LOCAL_BOOTSTRAP") != "yes":
        raise SystemExit("Set ONE_LOCAL_BOOTSTRAP=yes for local development only")
    url = os.environ["BOOTSTRAP_DATABASE_URL"]
    email = input("Owner email: ").strip().lower()
    name = input("Organization name: ").strip()
    password = getpass.getpass("Password: ")
    if not email or not name or len(password) < 12:
        raise SystemExit("Email, organization name, and password of at least 12 characters required")
    if password != getpass.getpass("Confirm password: "):
        raise SystemExit("Passwords do not match")
    user, org, membership = uuid4(), uuid4(), uuid4()
    hashed = PasswordHasher().hash(password)
    engine = create_engine(url)
    with engine.begin() as c:
        role = c.execute(text("SELECT rolsuper, rolbypassrls FROM pg_roles WHERE rolname=current_user")).one()
        if not any(role):
            raise SystemExit("Bootstrap role must bypass RLS")
        c.execute(text("INSERT INTO organizations(id,name,slug,status) VALUES (:id,:name,:slug,'active')"), {"id": org, "name": name, "slug": str(org)})
        c.execute(text("INSERT INTO users(id,email,display_name,status) VALUES (:id,:email,'Owner','active')"), {"id": user, "email": email})
        c.execute(text("INSERT INTO user_credentials(user_id,password_hash) VALUES (:id,:hash)"), {"id": user, "hash": hashed})
        c.execute(text("INSERT INTO memberships(id,organization_id,user_id,role,status) VALUES (:id,:org,:user,'owner','active')"), {"id": membership, "org": org, "user": user})
    engine.dispose()
    print("Local organization and owner created.")


if __name__ == "__main__":
    main()
