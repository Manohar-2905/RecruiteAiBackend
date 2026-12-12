"""Local operator-only organization creation. Uses the migration owner's connection."""

import argparse
from getpass import getpass

from pydantic import EmailStr, TypeAdapter
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from app.config import settings
from app.models import Organization, User
from app.security import passwords


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--organization", required=True)
    parser.add_argument("--email", required=True)
    args = parser.parse_args()
    email = str(TypeAdapter(EmailStr).validate_python(args.email)).casefold()
    password = getpass("Administrator password (12+ characters): ")
    if len(password) < 12 or password != getpass("Repeat password: "):
        raise SystemExit("Password must match and contain at least 12 characters")
    cfg = settings()
    if not cfg.migration_database_url:
        raise SystemExit("MIGRATION_DATABASE_URL is required for bootstrap")
    with Session(create_engine(cfg.migration_database_url)) as db, db.begin():
        organization = Organization(name=args.organization)
        db.add(organization)
        db.flush()
        db.add(
            User(
                org_id=organization.id,
                name="Administrator",
                email=email,
                password_hash=passwords.hash(password),
                role="admin",
            )
        )
    print("Organization and administrator created")


if __name__ == "__main__":
    main()
