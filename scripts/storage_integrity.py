"""Stdlib-only control-database verification for host archives and Docker stdin."""
import argparse
import json
from pathlib import Path
import sqlite3

CORE_COLUMNS = {
    'actors': {'id', 'name', 'source', 'last_seen'},
    'team_projects': {'project_key', 'owner_id', 'revision', 'published_view', 'deleted', 'updated_at'},
}
OPTIONAL_COLUMNS = {
    'provider_attempts': {'id','day','actor_id','policy_id','run_id','kind','state','rows_received','created_at','finished_at','detail'},
    'automation_policies': {'id','revision','owner_id','payload','enabled'},
    'automation_runs': {'id','policy_id','state','valid_start','valid_end'},
    'durable_tasks': {'job_id','project_key','actor_id','state','arguments','target_module','target_name'},
    'resource_history': {'id','project_key','resource','resource_id','revision','actor_id','payload','created_at'},
    'review_notes': {'project_key','snapshot_id','layer','object_id','actor_id','revision','note','updated_at'},
    'review_assignments': {'project_key','snapshot_id','layer','object_id','assignee_id','assigned_by','status','revision','updated_at'},
}
COUNT_TABLES = ('actors', 'team_projects', 'provider_attempts', 'automation_policies',
                'automation_runs', 'durable_tasks', 'resource_history', 'review_notes', 'review_assignments')


class StorageDatabaseError(ValueError):
    pass


class StorageDatabaseUnavailable(StorageDatabaseError):
    pass


def _inspect(connection):
    checks = connection.execute('PRAGMA integrity_check').fetchall()
    if checks != [('ok',)]:
        raise StorageDatabaseError('Control database integrity check failed: ' + '; '.join(str(row[0]) for row in checks[:3]))
    if connection.execute('PRAGMA foreign_key_check').fetchone() is not None:
        raise StorageDatabaseError('Control database has broken foreign-key references')
    tables = {row[0] for row in connection.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    required_tables = {**CORE_COLUMNS, **{name: columns for name, columns in OPTIONAL_COLUMNS.items() if name in tables}}
    for name, required in required_tables.items():
        columns = {row[1] for row in connection.execute(f'PRAGMA table_info("{name}")')}
        if not required.issubset(columns):
            raise StorageDatabaseError(f'Control database is missing required {name} schema')
    return {name: connection.execute(f'SELECT COUNT(*) FROM "{name}"').fetchone()[0]
            for name in COUNT_TABLES if name in tables}


def validate_control_database(path, *, checkpoint=False):
    path = Path(path)
    companions = [Path(str(path) + suffix) for suffix in ('-wal', '-shm')]
    if path.is_symlink():
        raise StorageDatabaseError('Control database must not be a symlink')
    if not path.exists():
        if any(item.exists() for item in companions):
            raise StorageDatabaseError('Control database sidecars exist without their main database')
        return {'present': False}
    if path.is_symlink() or not path.is_file() or any(item.is_symlink() for item in companions):
        raise StorageDatabaseError('Control database and sidecars must be regular, non-symlink files')
    with path.open('rb') as handle:
        if handle.read(16) != b'SQLite format 3\x00':
            raise StorageDatabaseError('Control database has an invalid SQLite header')
    connection = None
    try:
        uri = path.resolve().as_uri()
        # Verify before writing a checkpoint, preserving a corrupt source for
        # investigation. Archive verification operates only on private copies.
        connection = sqlite3.connect(uri + '?mode=ro', uri=True, timeout=10)
        counts = _inspect(connection)
        connection.close()
        connection = None
        if checkpoint:
            connection = sqlite3.connect(uri + '?mode=rw', uri=True, timeout=10)
            result = connection.execute('PRAGMA wal_checkpoint(TRUNCATE)').fetchone()
            if not result or result[0] != 0:
                raise StorageDatabaseUnavailable('Control database WAL could not be quiesced; another writer may still be active')
            if _inspect(connection) != counts:
                raise StorageDatabaseUnavailable('Control database changed while quiescing; stop every writer before backup')
        return {'present': True, 'integrity': 'ok', 'checkpointed': checkpoint, 'row_counts': counts}
    except sqlite3.Error as exc:
        error = StorageDatabaseError if (getattr(exc, 'sqlite_errorcode', 0) & 255) in (11, 26) else StorageDatabaseUnavailable
        raise error(f'Control database could not be read: {exc}') from exc
    finally:
        if connection is not None:
            connection.close()


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--checkpoint', action='store_true')
    parser.add_argument('path', type=Path)
    arguments = parser.parse_args()
    try:
        print(json.dumps(validate_control_database(arguments.path, checkpoint=arguments.checkpoint), sort_keys=True))
    except (OSError, StorageDatabaseUnavailable) as exc:
        parser.exit(3, f'Control database could not be quiesced/read: {exc}\n')
    except StorageDatabaseError as exc:
        parser.exit(2, f'Control database validation failed: {exc}\n')
