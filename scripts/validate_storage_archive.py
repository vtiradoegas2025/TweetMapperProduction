#!/usr/bin/env python3
"""Validate a TweetMapper /data backup before it is trusted or restored."""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
import tarfile
import tempfile
import shutil
from pathlib import Path, PurePosixPath

try:
    from .storage_integrity import validate_control_database, StorageDatabaseError
except ImportError:
    from storage_integrity import validate_control_database, StorageDatabaseError


SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
REQUIRED_ROOTS = {"projects", "uploads", "archive"}


class ValidationError(Exception):
    """The archive or one of its integrity sidecars is invalid."""


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def read_expected_checksum(path: Path, archive_name: str) -> str:
    try:
        first_line = path.read_text(encoding="utf-8").splitlines()[0]
    except (OSError, IndexError) as exc:
        raise ValidationError(f"Could not read checksum sidecar: {path}") from exc

    parts = first_line.split()
    if not parts or not SHA256_RE.fullmatch(parts[0].lower()):
        raise ValidationError(f"Checksum sidecar has an invalid SHA-256 value: {path}")
    if len(parts) > 1 and parts[-1].lstrip("*") != archive_name:
        raise ValidationError(
            f"Checksum sidecar names {parts[-1]!r}, expected {archive_name!r}"
        )
    return parts[0].lower()


def normalized_member_path(name: str) -> PurePosixPath:
    while name.startswith("./"):
        name = name[2:]
    if not name or name == ".":
        return PurePosixPath(".")
    if name.startswith("/"):
        raise ValidationError(f"Archive contains an absolute path: {name!r}")

    path = PurePosixPath(name)
    if any(part in {"", ".", ".."} for part in path.parts):
        raise ValidationError(f"Archive contains an unsafe path: {name!r}")
    return path


def validate_archive(archive: Path, checksum: Path, *, validate_database=True) -> dict[str, object]:
    if not archive.is_file() or archive.is_symlink():
        raise ValidationError(f"Archive is not a regular file: {archive}")
    if not checksum.is_file() or checksum.is_symlink():
        raise ValidationError(f"Checksum sidecar is missing or unsafe: {checksum}")

    expected = read_expected_checksum(checksum, archive.name)
    actual = sha256_file(archive)
    if actual != expected:
        raise ValidationError(
            f"SHA-256 mismatch for {archive.name}: expected {expected}, got {actual}"
        )

    roots: set[str] = set()
    paths: set[str] = set()
    project_dirs: set[str] = set()
    file_count = 0
    directory_count = 0
    uncompressed_bytes = 0
    control_names = {'.control.sqlite3', '.control.sqlite3-wal', '.control.sqlite3-shm'}
    control_parts = set()

    database_result = {'present': False}
    try:
        with tempfile.TemporaryDirectory(prefix='tweetmapper-archive-integrity-') as directory, tarfile.open(archive, mode="r:gz") as bundle:
            for member in bundle:
                path = normalized_member_path(member.name)
                if path == PurePosixPath("."):
                    if not member.isdir():
                        raise ValidationError("Archive root entry is not a directory")
                    continue

                normalized = str(path)
                if normalized in paths:
                    raise ValidationError(f"Archive contains a duplicate path: {normalized!r}")
                paths.add(normalized)
                if len(path.parts) >= 2 and path.parts[0] == 'projects' and path.parts[1] in control_names:
                    if len(path.parts) != 2 or not member.isfile():
                        raise ValidationError('Control database components must be regular files, not directories or nested paths')
                    control_parts.add(path.parts[1])
                if len(path.parts) == 1 and path.parts[0] in REQUIRED_ROOTS and not member.isdir():
                    raise ValidationError(f'Archive data root must be a directory: {normalized!r}')
                roots.add(path.parts[0])

                if member.issym() or member.islnk():
                    raise ValidationError(
                        f"Archive contains a link, which storage backups forbid: {normalized!r}"
                    )
                if member.isdir():
                    directory_count += 1
                    if len(path.parts) == 2 and path.parts[0] == "projects":
                        project_dirs.add(path.parts[1])
                elif member.isfile():
                    file_count += 1
                    if member.size < 0:
                        raise ValidationError(f"Archive member has a negative size: {normalized!r}")
                    uncompressed_bytes += member.size
                    if normalized in ('projects/.control.sqlite3', 'projects/.control.sqlite3-wal'):
                        # Never extract arbitrary member paths. These fixed
                        # filenames get a private copy for SQLite verification;
                        # SHM is rebuilt from the quiesced DB/WAL, not trusted.
                        destination = Path(directory) / Path(normalized).name
                        with bundle.extractfile(member) as source, destination.open('wb') as target:
                            shutil.copyfileobj(source, target)
                else:
                    raise ValidationError(
                        f"Archive contains a special file, which storage backups forbid: {normalized!r}"
                    )
            if validate_database and control_parts and '.control.sqlite3' not in control_parts:
                raise ValidationError('Control database sidecars exist without their main database')
            database_result = (validate_control_database(Path(directory)/'.control.sqlite3') if validate_database else
                               {'present': (Path(directory)/'.control.sqlite3').exists(), 'integrity': 'not_validated', 'forensic': True})
    except StorageDatabaseError as exc:
        raise ValidationError(str(exc)) from exc
    except (tarfile.TarError, OSError, EOFError) as exc:
        raise ValidationError(f"Archive cannot be decoded as tar.gz: {exc}") from exc

    missing = sorted(REQUIRED_ROOTS - roots)
    if missing:
        raise ValidationError(
            "Archive is not a complete TweetMapper /data backup; missing roots: "
            + ", ".join(missing)
        )

    return {
        "success": True,
        "archive": archive.name,
        "sha256": actual,
        "members": file_count + directory_count,
        "files": file_count,
        "directories": directory_count,
        "projects": len(project_dirs),
        "uncompressed_bytes": uncompressed_bytes,
        "control_database": database_result,
        "forensic": not validate_database,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archive", type=Path)
    parser.add_argument(
        "--checksum",
        type=Path,
        help="SHA-256 sidecar (defaults to ARCHIVE.sha256)",
    )
    parser.add_argument('--forensic-structure-only', action='store_true',
                        help='Inspect quarantine paths/checksum without declaring its control database restorable')
    args = parser.parse_args()

    # Preserve the final path component for the explicit symlink checks above.
    archive = args.archive.expanduser().absolute()
    checksum = (args.checksum or Path(f"{archive}.sha256")).expanduser().absolute()
    try:
        result = validate_archive(archive, checksum, validate_database=not args.forensic_structure_only)
    except ValidationError as exc:
        print(f"storage archive validation failed: {exc}", file=sys.stderr)
        return 1

    print(json.dumps(result, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
