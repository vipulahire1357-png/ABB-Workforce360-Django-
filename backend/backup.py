"""Create and verify a portable SQLite + photo backup archive."""

from __future__ import annotations

import os
import json
import hashlib
import shutil
import sqlite3
import tempfile
import zipfile
from contextlib import closing
from datetime import datetime, timedelta, timezone
from pathlib import Path, PurePosixPath

from sqlalchemy.engine import make_url

from backend.config import ROOT, settings


def _sqlite_path(database_url: str) -> Path:
    url = make_url(database_url)
    if not url.drivername.startswith("sqlite") or not url.database:
        raise RuntimeError("The backup command currently supports the configured SQLite database only")
    path = Path(url.database)
    return path if path.is_absolute() else (ROOT / path).resolve()


def _verify_database(path: Path) -> None:
    with closing(sqlite3.connect(path)) as db:
        result = db.execute("PRAGMA integrity_check").fetchone()
    if not result or result[0] != "ok":
        raise RuntimeError("SQLite integrity_check failed for the backup")


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as file:
        for chunk in iter(lambda: file.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def create_backup(
    database_file: Path,
    associate_upload_dir: Path,
    visitor_upload_dir: Path,
    backup_dir: Path,
    retention_days: int = 30,
) -> Path:
    """Create an online-consistent DB snapshot and archive uploads; retain recent archives."""
    database_file = database_file.resolve()
    associate_upload_dir = associate_upload_dir.resolve()
    visitor_upload_dir = visitor_upload_dir.resolve()
    backup_dir = backup_dir.resolve()
    protected_paths = (database_file.parent, associate_upload_dir, visitor_upload_dir)
    if any(backup_dir == path or path in backup_dir.parents for path in protected_paths):
        raise ValueError("Backup destination must be outside live database and photo directories")
    if retention_days < 1:
        raise ValueError("Backup retention must be at least one day")
    if not database_file.is_file():
        raise FileNotFoundError("Configured SQLite database was not found")

    backup_dir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
    archive_path = backup_dir / f"workforce360-{stamp}.zip"
    with tempfile.TemporaryDirectory(prefix="workforce360-backup-") as staging_name:
        staging = Path(staging_name)
        staged_db = staging / "wir.sqlite3"
        with closing(sqlite3.connect(database_file)) as source, closing(sqlite3.connect(staged_db)) as target:
            source.backup(target)
        _verify_database(staged_db)

        staged_archive = staging / archive_path.name
        manifest = {"format": 1, "files": {"database/wir.sqlite3": _sha256_file(staged_db)}}
        with zipfile.ZipFile(staged_archive, "w", compression=zipfile.ZIP_DEFLATED) as archive:
            archive.write(staged_db, "database/wir.sqlite3")
            for folder_name, folder in (("associates", associate_upload_dir), ("visitors", visitor_upload_dir)):
                if not folder.exists():
                    continue
                for source_file in folder.rglob("*"):
                    if source_file.is_file() and not source_file.is_symlink():
                        member = (Path("uploads") / folder_name / source_file.relative_to(folder)).as_posix()
                        archive.write(source_file, member)
                        manifest["files"][member] = _sha256_file(source_file)
            archive.writestr("manifest.json", json.dumps(manifest, sort_keys=True, separators=(",", ":")))
        with zipfile.ZipFile(staged_archive) as archive:
            bad_member = archive.testzip()
            if bad_member:
                raise RuntimeError("Backup archive verification failed")
        with zipfile.ZipFile(staged_archive) as archive, tempfile.TemporaryDirectory(dir=backup_dir) as verify_dir:
            member = "database/wir.sqlite3"
            archive.extract(member, verify_dir)
            _verify_database(Path(verify_dir) / member)
        shutil.move(str(staged_archive), str(archive_path))

    if os.name != "nt":
        archive_path.chmod(0o600)
    cutoff = datetime.now(timezone.utc) - timedelta(days=retention_days)
    for old_archive in backup_dir.glob("workforce360-*.zip"):
        if old_archive != archive_path and datetime.fromtimestamp(old_archive.stat().st_mtime, timezone.utc) < cutoff:
            old_archive.unlink()
    return archive_path


def restore_backup(archive_path: Path, restore_dir: Path) -> Path:
    """Restore a verified archive into a new isolated directory; never overwrite existing data."""
    archive_path = archive_path.resolve()
    restore_dir = restore_dir.resolve()
    if restore_dir.exists():
        raise FileExistsError("Restore target already exists; choose a new isolated directory")
    if not archive_path.is_file():
        raise FileNotFoundError("Backup archive was not found")
    restore_dir.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(archive_path) as archive:
        if archive.testzip():
            raise RuntimeError("Backup archive failed its CRC check")
        try:
            manifest = json.loads(archive.read("manifest.json"))
        except (KeyError, ValueError, UnicodeDecodeError) as exc:
            raise RuntimeError("Backup archive has no valid integrity manifest") from exc
        expected = manifest.get("files") if manifest.get("format") == 1 else None
        if not isinstance(expected, dict) or "database/wir.sqlite3" not in expected:
            raise RuntimeError("Backup archive manifest is incomplete")
        members = set(archive.namelist())
        for member, digest in expected.items():
            path = PurePosixPath(member)
            if path.is_absolute() or ".." in path.parts or member not in members or not isinstance(digest, str):
                raise RuntimeError("Backup archive contains an invalid manifest path")
            content_hash = hashlib.sha256()
            with archive.open(member) as source:
                for chunk in iter(lambda: source.read(1024 * 1024), b""):
                    content_hash.update(chunk)
            if content_hash.hexdigest() != digest:
                raise RuntimeError("Backup archive file integrity verification failed")

        staging = Path(tempfile.mkdtemp(prefix="workforce360-restore-", dir=restore_dir.parent))
        try:
            for member in expected:
                destination = staging.joinpath(*PurePosixPath(member).parts)
                destination.parent.mkdir(parents=True, exist_ok=True)
                with archive.open(member) as source, destination.open("wb") as target:
                    shutil.copyfileobj(source, target)
            database = staging / "database" / "wir.sqlite3"
            _verify_database(database)
            (staging / "uploads" / "associates").mkdir(parents=True, exist_ok=True)
            (staging / "uploads" / "visitors").mkdir(parents=True, exist_ok=True)
            os.replace(staging, restore_dir)
        finally:
            if staging.exists():
                shutil.rmtree(staging)
    return restore_dir


def main() -> None:
    import argparse

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("backup", "restore"), nargs="?", default="backup")
    parser.add_argument("archive", nargs="?", type=Path)
    parser.add_argument("--target", type=Path, help="New isolated directory used for a restore")
    args = parser.parse_args()
    if args.action == "restore":
        if not args.archive or not args.target:
            parser.error("restore requires an archive path and --target")
        restored = restore_backup(args.archive, args.target)
        print(f"Verified Workforce360 restore created at: {restored}")
        return
    if not settings.backup_dir:
        raise SystemExit("Set WIR_BACKUP_DIR to a restricted off-host or separate-volume location")
    backup_dir = settings.backup_dir
    if not backup_dir.is_absolute():
        backup_dir = ROOT / backup_dir
    archive = create_backup(
        _sqlite_path(settings.database_url),
        settings.upload_dir,
        settings.visitor_upload_dir,
        backup_dir,
        settings.backup_retention_days,
    )
    print(f"Verified Workforce360 backup created: {archive}")


if __name__ == "__main__":
    main()
