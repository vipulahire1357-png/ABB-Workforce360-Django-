from getpass import getpass
from pathlib import Path
import subprocess
import sys

try:
    from argon2 import PasswordHasher
    from sqlalchemy import select
    from backend.config import settings
    from backend.db import init_db, SessionLocal
    from backend.models import Admin
except ModuleNotFoundError as exc:
    project_root = Path(__file__).resolve().parents[1]
    local_python = project_root / (".venv/Scripts/python.exe" if sys.platform == "win32" else ".venv/bin/python")
    current_python = Path(sys.executable).resolve()
    if local_python.is_file() and local_python.resolve() != current_python:
        # Make `python -m backend.create_admin` work even when `python` points
        # to a global interpreter instead of this project's virtual environment.
        completed = subprocess.run([str(local_python), "-m", "backend.create_admin"], cwd=project_root)
        raise SystemExit(completed.returncode)

    missing_package = exc.name or "a required package"
    raise SystemExit(
        f"Missing Python dependency: {missing_package}. "
        "Install the project dependencies with "
        r".\.venv\Scripts\python.exe -m pip install -r requirements.txt "
        "(Windows), or .venv/bin/python -m pip install -r requirements.txt (macOS/Linux)."
    ) from exc


def main():
    settings.validate_secrets()
    init_db()
    username = input("User username: ").strip()
    if not username:
        raise SystemExit("Username is required")
    role_input = input("Role (ADMIN, GATE, CANTEEN) [ADMIN]: ").strip().upper() or "ADMIN"
    if role_input not in ("ADMIN", "GATE", "CANTEEN"):
        raise SystemExit("Invalid role. Must be ADMIN, GATE, or CANTEEN.")
    password = getpass("New password (minimum 14 characters): ")
    if len(password) < 14:
        raise SystemExit("Password must be at least 14 characters")
    db = SessionLocal()
    try:
        if db.scalar(select(Admin).where(Admin.username == username)):
            raise SystemExit("That username already exists")
        db.add(Admin(username=username, password_hash=PasswordHasher().hash(password), role=role_input))
        db.commit()
    finally:
        db.close()
    print(f"User '{username}' with role '{role_input}' created successfully.")


if __name__ == "__main__":
    main()
