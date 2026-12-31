"""Trusted host operator command. No default credentials or public admin signup."""

from sqlalchemy import select

from .db import Audit, Session, User, init

if __name__ == "__main__":
    init()
    email = input("Registered account to promote (email): ").strip().lower()
    with Session.begin() as db:
        user = db.scalar(select(User).where(User.email == email))
        if not user or not user.active:
            raise SystemExit("No active account found. Register in the web app first.")
        if (
            input(f"Grant admin privileges to {user.name} <{email}>? Type YES: ")
            != "YES"
        ):
            raise SystemExit("No changes.")
        user.admin = True
        db.add(Audit(actor="host operator", action=f"Granted admin to user #{user.id}"))
    print("Done. Refresh the app and select Admin.")
