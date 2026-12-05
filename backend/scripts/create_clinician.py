"""Create (or reset) a clinician account without putting the password in .env.

Run from backend/:  python scripts/create_clinician.py
Prompts for the username, display name and password (typed twice, not echoed)."""
import getpass
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from dotenv import load_dotenv  # noqa: E402

load_dotenv(os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), ".env"))

from src.api.auth import ROLE_CLINICIAN  # noqa: E402
from src.db.models import User  # noqa: E402
from src.db.session import SessionLocal, create_tables  # noqa: E402
from src.security.passwords import WeakPassword, hash_password, validate_password_strength  # noqa: E402


def main() -> int:
    create_tables()
    username = input("Clinician username: ").strip().lower()
    if not username:
        print("A username is required.")
        return 1
    display = input("Display name (optional): ").strip() or username
    password = getpass.getpass("Password (10+ characters): ")
    if password != getpass.getpass("Repeat password: "):
        print("The passwords do not match.")
        return 1
    try:
        validate_password_strength(password)
    except WeakPassword as e:
        print(e)
        return 1
    with SessionLocal() as db:
        user = db.query(User).filter(User.username == username).first()
        if user and user.role != ROLE_CLINICIAN:
            print(f"'{username}' already exists as a {user.role} account; pick another username.")
            return 1
        if user:
            user.password_hash = hash_password(password)
            user.display_name = display
            user.is_active = True
            user.must_change_password = False
            user.failed_logins = 0
            user.locked_until = None
            user.token_version = (user.token_version or 0) + 1
            action = "updated"
        else:
            db.add(User(username=username, display_name=display, password_hash=hash_password(password),
                        role=ROLE_CLINICIAN))
            action = "created"
        db.commit()
    print(f"Clinician '{username}' {action}.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
