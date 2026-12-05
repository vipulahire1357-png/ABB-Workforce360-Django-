"""Explicit database migration commands for development and deployment."""

import argparse

from alembic import command
from alembic.config import Config
from alembic.script import ScriptDirectory
from sqlalchemy import inspect, text
from sqlalchemy.engine import Engine

from backend.config import ROOT
from backend.db import engine as default_engine, init_db


def alembic_config(connection=None) -> Config:
    config = Config(str(ROOT / "alembic.ini"))
    if connection is not None:
        config.attributes["connection"] = connection
    return config


def upgrade_database(engine: Engine = default_engine) -> None:
    with engine.begin() as connection:
        command.upgrade(alembic_config(connection), "head")


def current_revisions(engine: Engine = default_engine) -> tuple[set[str], set[str]]:
    config = alembic_config()
    heads = set(ScriptDirectory.from_config(config).get_heads())
    with engine.connect() as connection:
        if "alembic_version" not in inspect(connection).get_table_names():
            return set(), heads
        current = {row[0] for row in connection.execute(text("SELECT version_num FROM alembic_version"))}
    return current, heads


def check_database(engine: Engine = default_engine) -> None:
    current, heads = current_revisions(engine)
    if current != heads:
        raise RuntimeError(
            "Database schema is not at the current migration revision; back up data and run `python -m backend.migrations.cli upgrade`."
        )


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=("upgrade", "check", "current", "restore"), nargs="?", default="current")
    parser.add_argument("--archive", type=str, help="Verified backup archive used by the isolated restore command")
    parser.add_argument("--target", type=str, help="New, empty directory for an isolated restore")
    args = parser.parse_args()
    if args.command == "upgrade":
        init_db()
        current, _ = current_revisions()
        print(f"Workforce 360 database upgraded to {', '.join(sorted(current))}")
    elif args.command == "check":
        check_database()
        current, _ = current_revisions()
        print(f"Workforce 360 database is at {', '.join(sorted(current))}")
    elif args.command == "restore":
        if not args.archive or not args.target:
            parser.error("restore requires --archive and --target")
        from pathlib import Path
        from backend.backup import restore_backup

        restored = restore_backup(Path(args.archive), Path(args.target))
        print(f"Verified isolated Workforce 360 restore created at: {restored}")
    else:
        current, heads = current_revisions()
        print(f"Current: {', '.join(sorted(current)) or 'base'}; heads: {', '.join(sorted(heads))}")


if __name__ == "__main__":
    main()
