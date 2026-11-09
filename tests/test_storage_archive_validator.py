import hashlib
import io
import tarfile
import subprocess
import sys
from pathlib import Path

import pytest

from scripts.validate_storage_archive import ValidationError, validate_archive


def _write_checksum(archive: Path) -> Path:
    checksum = Path(f"{archive}.sha256")
    checksum.write_text(
        f"{hashlib.sha256(archive.read_bytes()).hexdigest()}  {archive.name}\n",
        encoding="utf-8",
    )
    return checksum


def _write_archive(path: Path, members: list[tuple[tarfile.TarInfo, bytes]]) -> Path:
    with tarfile.open(path, "w:gz") as bundle:
        for info, payload in members:
            bundle.addfile(info, io.BytesIO(payload) if payload else None)
    return _write_checksum(path)


def _directory(name: str) -> tuple[tarfile.TarInfo, bytes]:
    info = tarfile.TarInfo(name)
    info.type = tarfile.DIRTYPE
    info.mode = 0o755
    return info, b""


def _file(name: str, payload: bytes) -> tuple[tarfile.TarInfo, bytes]:
    info = tarfile.TarInfo(name)
    info.size = len(payload)
    info.mode = 0o600
    return info, payload


def test_accepts_complete_checksum_verified_storage_archive(tmp_path):
    archive = tmp_path / "tweetmapper-data_20260815T010203Z.tar.gz"
    checksum = _write_archive(
        archive,
        [
            _directory("./projects"),
            _directory("./projects/incident-a"),
            _file("./projects/incident-a/manifest.json", b"{}"),
            _directory("./uploads"),
            _directory("./archive"),
        ],
    )

    result = validate_archive(archive, checksum)

    assert result["success"] is True
    assert result["projects"] == 1
    assert result["files"] == 1


@pytest.mark.parametrize("unsafe_name", ["../escape", "/absolute", "projects/../escape"])
def test_rejects_unsafe_member_paths(tmp_path, unsafe_name):
    archive = tmp_path / "unsafe.tar.gz"
    checksum = _write_archive(
        archive,
        [
            _directory("projects"),
            _directory("uploads"),
            _directory("archive"),
            _file(unsafe_name, b"bad"),
        ],
    )

    with pytest.raises(ValidationError, match="unsafe|absolute"):
        validate_archive(archive, checksum)


def test_rejects_links(tmp_path):
    link = tarfile.TarInfo("projects/link")
    link.type = tarfile.SYMTYPE
    link.linkname = "/etc/passwd"
    archive = tmp_path / "link.tar.gz"
    checksum = _write_archive(
        archive,
        [_directory("projects"), _directory("uploads"), _directory("archive"), (link, b"")],
    )

    with pytest.raises(ValidationError, match="link"):
        validate_archive(archive, checksum)


def test_rejects_duplicate_paths(tmp_path):
    archive = tmp_path / "duplicate.tar.gz"
    checksum = _write_archive(
        archive,
        [
            _directory("projects"),
            _directory("uploads"),
            _directory("archive"),
            _file("projects/manifest.json", b"one"),
            _file("projects/manifest.json", b"two"),
        ],
    )

    with pytest.raises(ValidationError, match="duplicate path"):
        validate_archive(archive, checksum)


def test_rejects_special_files(tmp_path):
    fifo = tarfile.TarInfo("projects/pipe")
    fifo.type = tarfile.FIFOTYPE
    archive = tmp_path / "special.tar.gz"
    checksum = _write_archive(
        archive,
        [_directory("projects"), _directory("uploads"), _directory("archive"), (fifo, b"")],
    )

    with pytest.raises(ValidationError, match="special file"):
        validate_archive(archive, checksum)


def test_rejects_checksum_mismatch(tmp_path):
    archive = tmp_path / "bad-checksum.tar.gz"
    checksum = _write_archive(
        archive,
        [_directory("projects"), _directory("uploads"), _directory("archive")],
    )
    checksum.write_text(f"{'0' * 64}  {archive.name}\n", encoding="utf-8")

    with pytest.raises(ValidationError, match="SHA-256 mismatch"):
        validate_archive(archive, checksum)


def test_rejects_incomplete_data_root(tmp_path):
    archive = tmp_path / "incomplete.tar.gz"
    checksum = _write_archive(archive, [_directory("projects"), _directory("archive")])

    with pytest.raises(ValidationError, match="missing roots: uploads"):
        validate_archive(archive, checksum)


def test_rejects_regular_files_masquerading_as_required_data_roots(tmp_path):
    archive = tmp_path/'files.tar.gz'
    checksum = _write_archive(archive, [_file(name, b'not a directory') for name in ('projects','uploads','archive')])
    with pytest.raises(ValidationError, match='root must be a directory'):
        validate_archive(archive, checksum)


def test_validator_cli_rejects_symlinked_checksum_sidecar(tmp_path):
    archive = tmp_path/'complete.tar.gz'
    checksum = _write_archive(archive, [_directory(name) for name in ('projects','uploads','archive')])
    alias = tmp_path/'checksum-link'
    alias.symlink_to(checksum)
    validator = Path(__file__).resolve().parents[1]/'scripts/validate_storage_archive.py'
    result = subprocess.run([sys.executable, str(validator), str(archive), '--checksum', str(alias)], text=True, capture_output=True)
    assert result.returncode != 0
    assert 'unsafe' in result.stderr


def test_rejects_corrupt_control_database_even_with_matching_archive_checksum(tmp_path):
    archive = tmp_path/'corrupt-control.tar.gz'
    checksum = _write_archive(archive, [
        *[_directory(name) for name in ('projects','uploads','archive')],
        _file('projects/.control.sqlite3', b'corrupt SQLite content'),
    ])
    with pytest.raises(ValidationError, match='Control database'):
        validate_archive(archive, checksum)


def test_archive_verification_reads_committed_control_rows_from_quiesced_wal(tmp_path):
    database = tmp_path/'.control.sqlite3'
    program = '''import os,sqlite3,sys
connection=sqlite3.connect(sys.argv[1])
connection.execute('PRAGMA journal_mode=WAL')
connection.execute('PRAGMA wal_autocheckpoint=0')
connection.executescript('CREATE TABLE actors(id TEXT,name TEXT,source TEXT,last_seen REAL); CREATE TABLE team_projects(project_key TEXT,owner_id TEXT,revision INTEGER,published_view TEXT,deleted INTEGER,updated_at REAL);')
connection.execute("INSERT INTO actors VALUES('analyst:fixture','Synthetic analyst','browser',0)")
connection.execute("INSERT INTO team_projects VALUES('fixture','analyst:fixture',7,'{}',0,0)")
connection.commit()
os._exit(0)
'''
    subprocess.run([sys.executable,'-c',program,str(database)], check=True)
    wal = Path(str(database)+'-wal')
    assert wal.is_file() and wal.stat().st_size > 0
    archive = tmp_path/'wal-control.tar.gz'
    checksum = _write_archive(archive, [
        *[_directory(name) for name in ('projects','uploads','archive')],
        _file('projects/.control.sqlite3', database.read_bytes()),
        _file('projects/.control.sqlite3-wal', wal.read_bytes()),
    ])
    verified = validate_archive(archive, checksum)
    assert verified['control_database']['integrity'] == 'ok'
    assert verified['control_database']['row_counts'] == {'actors': 1, 'team_projects': 1}


@pytest.mark.parametrize('component', [_directory('projects/.control.sqlite3'), _file('projects/.control.sqlite3-shm', b'orphan')])
def test_rejects_invalid_control_component_layout(tmp_path, component):
    archive = tmp_path/'invalid-control-layout.tar.gz'
    checksum = _write_archive(archive, [*[_directory(name) for name in ('projects','uploads','archive')], component])
    with pytest.raises(ValidationError, match='Control database'):
        validate_archive(archive, checksum)
