"""Durable team control metadata. GIS evidence remains in project files."""
from contextlib import contextmanager, nullcontext
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import threading
import time
import uuid
from backend_api.utils.artifact_retention import retention_guard, artifact_retention_lock, validate_view_artifacts

from flask import current_app, g, has_request_context, request, session
from backend_api.utils.identity_settings import identity_settings
from backend_api.utils.project_config import get_project_dir, get_projects_base_dir

_schema_lock = threading.RLock()
EMPTY_FEATURES = {'type': 'FeatureCollection', 'features': []}


class ControlError(Exception):
    def __init__(self, message, status=409, **details):
        super().__init__(message)
        self.status = status
        self.details = details


@dataclass(frozen=True)
class Actor:
    id: str
    name: str
    source: str = 'browser'
    is_admin: bool = False

    def to_dict(self):
        return asdict(self)


def database_path():
    override = os.getenv('TWEETMAPPER_CONTROL_DB')
    return Path(override).expanduser().resolve() if override else get_projects_base_dir() / '.control.sqlite3'


@contextmanager
def db(*, write=False):
    """Yield a transactional Row connection; callers may create their own tables."""
    path = database_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    connection = sqlite3.connect(str(path), timeout=10, isolation_level=None)
    connection.row_factory = sqlite3.Row
    connection.execute('PRAGMA busy_timeout=10000')
    connection.execute('PRAGMA foreign_keys=ON')
    with _schema_lock:
        if connection.execute('PRAGMA journal_mode').fetchone()[0] != 'wal':
            connection.execute('PRAGMA journal_mode=WAL')
        needs_schema = connection.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='review_assignments'").fetchone() is None
        if needs_schema:
            connection.executescript('''
        CREATE TABLE IF NOT EXISTS actors(id TEXT PRIMARY KEY,name TEXT NOT NULL,source TEXT NOT NULL,last_seen REAL NOT NULL);
        CREATE TABLE IF NOT EXISTS team_projects(project_key TEXT PRIMARY KEY,owner_id TEXT,revision INTEGER NOT NULL DEFAULT 1,
          published_view TEXT NOT NULL DEFAULT '{}',deleted INTEGER NOT NULL DEFAULT 0,updated_at REAL NOT NULL);
        CREATE TABLE IF NOT EXISTS project_leases(project_key TEXT PRIMARY KEY,actor_id TEXT NOT NULL,token TEXT NOT NULL,
          expires_at REAL NOT NULL,fence INTEGER NOT NULL DEFAULT 1);
        CREATE TABLE IF NOT EXISTS annotation_layers(id TEXT PRIMARY KEY,project_key TEXT NOT NULL,owner_id TEXT,shared INTEGER NOT NULL,
          name TEXT NOT NULL,revision INTEGER NOT NULL DEFAULT 1,features TEXT NOT NULL,updated_at REAL NOT NULL);
        CREATE INDEX IF NOT EXISTS layers_project ON annotation_layers(project_key);
        CREATE TABLE IF NOT EXISTS personal_views(project_key TEXT NOT NULL,actor_id TEXT NOT NULL,view TEXT NOT NULL,
          revision INTEGER NOT NULL DEFAULT 1,updated_at REAL NOT NULL,PRIMARY KEY(project_key,actor_id));
        CREATE TABLE IF NOT EXISTS resource_history(id INTEGER PRIMARY KEY AUTOINCREMENT,project_key TEXT NOT NULL,resource TEXT NOT NULL,
          resource_id TEXT,revision INTEGER NOT NULL,actor_id TEXT NOT NULL,payload TEXT NOT NULL,created_at REAL NOT NULL);
        CREATE INDEX IF NOT EXISTS history_project ON resource_history(project_key,id);
        CREATE TABLE IF NOT EXISTS presence(project_key TEXT NOT NULL,actor_id TEXT NOT NULL,tab_id TEXT NOT NULL,
          viewing TEXT,editing_layer_id TEXT,last_seen REAL NOT NULL,PRIMARY KEY(project_key,actor_id,tab_id));
        CREATE TABLE IF NOT EXISTS review_notes(project_key TEXT NOT NULL,snapshot_id TEXT NOT NULL,layer TEXT NOT NULL,object_id TEXT NOT NULL,actor_id TEXT NOT NULL,revision INTEGER NOT NULL,note TEXT NOT NULL,updated_at REAL NOT NULL,PRIMARY KEY(project_key,snapshot_id,layer,object_id,actor_id));
        CREATE TABLE IF NOT EXISTS review_assignments(project_key TEXT NOT NULL,snapshot_id TEXT NOT NULL,layer TEXT NOT NULL,object_id TEXT NOT NULL,
          assignee_id TEXT,assigned_by TEXT NOT NULL,status TEXT NOT NULL,revision INTEGER NOT NULL,updated_at REAL NOT NULL,
          PRIMARY KEY(project_key,snapshot_id,layer,object_id));
        CREATE TABLE IF NOT EXISTS artifact_pins(id TEXT PRIMARY KEY,project_key TEXT NOT NULL,kind TEXT NOT NULL,
          artifact_id TEXT NOT NULL,actor_id TEXT NOT NULL,reason TEXT NOT NULL,expires_at REAL NOT NULL);
        ''')
    try:
        connection.execute('BEGIN IMMEDIATE' if write else 'BEGIN')
        yield connection
        connection.commit()
    except Exception:
        connection.rollback()
        raise
    finally:
        connection.close()


class ControlStore:
    connection = staticmethod(db)


def current_actor():
    if not has_request_context():
        return Actor('service:system', 'System', 'service', True)
    if getattr(g, 'team_actor', None) is not None:
        return g.team_actor
    if current_app.config.get('GATEWAY_ONLY'):
        # Pin strict gateway identity at startup: it can never degrade to a
        # cookie identity inside a running keyless application.
        header = current_app.config['IDENTITY_HEADER']
    else:
        header = identity_settings().header
    if header:
        principal = request.headers.get(header, '').strip()
        if (not principal or len(principal) > 256 or any(ord(char) < 32 for char in principal)
                or principal.lower().startswith(('bearer ', 'basic '))):
            raise ControlError('A trusted upstream analyst identity is required', 401)
        actor_id, name, source = 'upstream:' + principal, principal, 'upstream'
    else:
        session.permanent=True
        principal = session.get('analyst_id')
        if not isinstance(principal, str) or len(principal) != 32:
            principal = uuid.uuid4().hex
            session['analyst_id'] = principal
        actor_id = 'analyst:' + principal
        name, source = session.get('analyst_name') or 'Analyst ' + principal[:6], 'browser'
    administrators = {value.strip() for value in os.getenv('TWEETMAPPER_ADMIN_ACTORS', '').split(',') if value.strip()}
    actor = Actor(actor_id, str(name)[:80], source, actor_id in administrators or principal in administrators)
    g.team_actor = actor
    with db(write=True) as connection:
        connection.execute('INSERT INTO actors VALUES(?,?,?,?) ON CONFLICT(id) DO UPDATE SET name=excluded.name,source=excluded.source,last_seen=excluded.last_seen',
                           (actor.id, actor.name, actor.source, time.time()))
    return actor


def _project(connection, project_key):
    if not (get_project_dir(project_key) / 'manifest.json').is_file():
        raise ControlError('Project not found', 404)
    connection.execute('INSERT OR IGNORE INTO team_projects(project_key,updated_at) VALUES(?,?)', (project_key, time.time()))
    row = connection.execute('SELECT * FROM team_projects WHERE project_key=?', (project_key,)).fetchone()
    if row['deleted']:
        raise ControlError('Project was deleted', 404)
    return dict(row)


def register_project(project_key, actor=None):
    actor = actor or current_actor()
    with db(write=True) as connection:
        connection.execute('INSERT INTO actors VALUES(?,?,?,?) ON CONFLICT(id) DO UPDATE SET name=excluded.name,source=excluded.source,last_seen=excluded.last_seen', (actor.id,actor.name,actor.source,time.time()))
        row = _project(connection, project_key)
        if row['owner_id'] is None:
            connection.execute('UPDATE team_projects SET owner_id=?,updated_at=? WHERE project_key=?', (actor.id, time.time(), project_key))
    return project_state(project_key, actor)


def expected_revision(value=None):
    if value is None and has_request_context():
        value = request.headers.get('If-Match')
        if value is None:
            body = request.get_json(silent=True)
            value = body.get('project_revision', body.get('revision')) if isinstance(body, dict) else None
    if value is None:
        raise ControlError('A current revision is required (If-Match)', 428)
    try:
        text = str(value).strip().strip('"')
        if not text.isdigit():
            raise ValueError()
        return int(text)
    except (TypeError, ValueError):
        raise ControlError('Invalid revision', 400)


def _owner(row, actor):
    if row['owner_id'] is None:
        raise ControlError('This legacy project must be explicitly claimed before shared edits', 409, claim_required=True)
    if row['owner_id'] != actor.id and not actor.is_admin:
        raise ControlError('Only the project owner or a maintainer can change shared project state', 403)


def _lease(connection, project_key, actor, token=None):
    token = token or (request.headers.get('X-Project-Lease') if has_request_context() else None)
    row = connection.execute('SELECT * FROM project_leases WHERE project_key=?', (project_key,)).fetchone()
    if not row or row['expires_at'] <= time.time() or row['actor_id'] != actor.id or row['token'] != token:
        raise ControlError('An active project editing lease is required', 423)
    return dict(row)


def history_record(connection, project_key, resource, resource_id, revision, actor, payload):
    connection.execute('INSERT INTO resource_history(project_key,resource,resource_id,revision,actor_id,payload,created_at) VALUES(?,?,?,?,?,?,?)',
                       (project_key, resource, resource_id, revision, actor.id, json.dumps(payload, default=str), time.time()))


@dataclass
class WriteControl:
    connection: object
    actor: Actor
    revision: int


@contextmanager
def project_control_lock(project_key):
    from backend_api.services.tweet_storage import timed_flock
    project_dir = get_project_dir(project_key)
    if not (project_dir / 'manifest.json').is_file():
        raise ControlError('Project not found', 404)
    with timed_flock(project_dir / '.control.lock'):
        yield


@contextmanager
def require_project_write(project_key, *, lease=True, revision=None, actor=None, resource='project', payload=None):
    actor = actor or current_actor()
    with project_control_lock(project_key):
        with db(write=True) as connection:
            row = _project(connection, project_key)
            _owner(row, actor)
            wanted = expected_revision(revision)
            if wanted != row['revision']:
                raise ControlError('Project changed since it was loaded; reload before saving', 412, revision=row['revision'])
            if lease:
                _lease(connection, project_key, actor)
            if resource == 'delete' and connection.execute("SELECT 1 FROM artifact_pins WHERE project_key=? AND reason='export' AND expires_at>? LIMIT 1", (project_key,time.time())).fetchone():
                raise ControlError('Project evidence is pinned by an active export',409)
            control = WriteControl(None, actor, row['revision'])
        if resource == 'domain':
            from backend_api.services.automation_service import manual_takeover_allowed
            if not manual_takeover_allowed(project_key):
                raise ControlError('Pause Autopilot and wait for its work to finish before taking over this domain',409)
            from backend_api.services.job_service import JobService
            from backend_api.routes.streaming import _get_session
            stream=_get_session(project_key)
            if JobService.get_active_jobs(project_key) or (stream is not None and (stream.is_running or not stream._finalized_event.is_set())):
                raise ControlError('Wait for project jobs to finish before changing their domain',409)
        # File writes happen outside the SQLite transaction, serialized by the
        # dedicated control lock. Queue/budget writers never wait on file I/O.
        yield control
        with db(write=True) as connection:
            control.revision += 1
            connection.execute('UPDATE team_projects SET revision=?,updated_at=? WHERE project_key=?', (control.revision,time.time(),project_key))
            if resource == 'delete':
                connection.execute('UPDATE team_projects SET deleted=1 WHERE project_key=?',(project_key,))
            history_record(connection,project_key,resource,None,control.revision,actor,payload or {})
    if has_request_context():
        g.project_revision = control.revision


def project_state(project_key, actor=None):
    actor = actor or current_actor()
    if has_request_context() and project_key in getattr(g,'project_team_snapshots',{}):
        return dict(g.project_team_snapshots[project_key]['state'])
    with db(write=True) as connection:
        row = _project(connection, project_key)
        active = connection.execute('SELECT * FROM project_leases WHERE project_key=? AND expires_at>?', (project_key, time.time())).fetchone()
        lease = dict(active) if active else None
        if lease and lease['actor_id'] != actor.id:
            lease.pop('token', None)
        people = [dict(person) for person in connection.execute('SELECT p.*,a.name FROM presence p LEFT JOIN actors a ON a.id=p.actor_id WHERE project_key=? AND p.last_seen>?', (project_key, time.time() - 90))]
        row.update(lease=lease, can_edit_shared=row['owner_id'] == actor.id or actor.is_admin,
                   published_view=json.loads(row['published_view']), presence=people)
        return row


def claim_project(project_key, actor=None, revision=None, takeover=False):
    actor = actor or current_actor()
    wanted = expected_revision(revision)
    with project_control_lock(project_key):
        with db(write=True) as connection:
            row = _project(connection, project_key)
            if wanted != row['revision']:
                raise ControlError('Project changed before claim', 412, revision=row['revision'])
            if row['owner_id'] and row['owner_id'] != actor.id and not (takeover and actor.is_admin):
                raise ControlError('Project already has an owner', 403)
            next_revision = row['revision'] + 1
            connection.execute('UPDATE team_projects SET owner_id=?,revision=?,updated_at=? WHERE project_key=?', (actor.id, next_revision, time.time(), project_key))
            connection.execute('DELETE FROM project_leases WHERE project_key=?', (project_key,))
            history_record(connection, project_key, 'claim', None, next_revision, actor, {'previous_owner': row['owner_id']})
    return project_state(project_key, actor)


def acquire_lease(project_key, revision=None, actor=None, ttl=120, token=None):
    actor = actor or current_actor()
    wanted = expected_revision(revision)
    ttl = max(30, min(int(ttl), 300))
    with project_control_lock(project_key):
        with db(write=True) as connection:
            row = _project(connection, project_key)
            _owner(row, actor)
            if wanted != row['revision']:
                raise ControlError('Project changed before lease acquisition', 412, revision=row['revision'])
            previous = connection.execute('SELECT * FROM project_leases WHERE project_key=?', (project_key,)).fetchone()
            if previous and previous['expires_at'] > time.time():
                if previous['actor_id'] != actor.id or previous['token'] != token:
                    raise ControlError('The project is already being edited', 423, actor_id=previous['actor_id'])
                lease_token, fence = previous['token'], previous['fence']
            else:
                lease_token, fence = uuid.uuid4().hex, (previous['fence'] + 1 if previous else 1)
            connection.execute('INSERT INTO project_leases VALUES(?,?,?,?,?) ON CONFLICT(project_key) DO UPDATE SET actor_id=excluded.actor_id,token=excluded.token,expires_at=excluded.expires_at,fence=excluded.fence',
                               (project_key, actor.id, lease_token, time.time() + ttl, fence))
    return project_state(project_key, actor)


def release_lease(project_key, actor=None, token=None):
    actor = actor or current_actor()
    with project_control_lock(project_key):
        with db(write=True) as connection:
            _project(connection, project_key)
            _lease(connection, project_key, actor, token)
            connection.execute('UPDATE project_leases SET expires_at=0 WHERE project_key=?', (project_key,))


@retention_guard
def personal_view(project_key, view=None, actor=None, revision=None):
    actor = actor or current_actor()
    if view is None and has_request_context() and project_key in getattr(g,'project_team_snapshots',{}):
        return g.project_team_snapshots[project_key]['view']
    if view is not None:
        if not isinstance(view,dict) or len(json.dumps(view))>100000:
            raise ControlError('view must be an object under 100KB',400)
        validate_view_artifacts(project_key,view)
    with db(write=True) as connection:
        _project(connection, project_key)
        previous = connection.execute('SELECT * FROM personal_views WHERE project_key=? AND actor_id=?', (project_key, actor.id)).fetchone()
        current = previous['revision'] if previous else 0
        if view is not None:
            if not isinstance(view, dict) or len(json.dumps(view)) > 100000:
                raise ControlError('view must be an object under 100KB', 400)
            if revision is not None and expected_revision(revision) != current:
                raise ControlError('Personal view changed in another tab', 412, revision=current)
            current += 1
            connection.execute('INSERT INTO personal_views VALUES(?,?,?,?,?) ON CONFLICT(project_key,actor_id) DO UPDATE SET view=excluded.view,revision=excluded.revision,updated_at=excluded.updated_at',
                               (project_key, actor.id, json.dumps(view), current, time.time()))
            _view_pins(connection,project_key,actor.id,view,'view',time.time()+120)
        else:
            view = json.loads(previous['view']) if previous else {}
        return {'view': view, 'revision': current}


def layer_dict(row):
    result = dict(row)
    result['shared'] = bool(result['shared'])
    result['features'] = json.loads(result['features'])
    return result


def list_layers(project_key, actor=None):
    actor = actor or current_actor()
    if has_request_context() and project_key in getattr(g,'project_team_snapshots',{}):
        return g.project_team_snapshots[project_key]['layers']
    with db(write=True) as connection:
        _project(connection, project_key)
        mine = 'mine:' + hashlib.sha256((project_key + ':' + actor.id).encode()).hexdigest()[:24]
        shared = 'shared:' + project_key
        legacy = get_project_dir(project_key) / 'map_annotations.geojson'
        existing_shared = connection.execute('SELECT 1 FROM annotation_layers WHERE id=?',(shared,)).fetchone()
        shared_features = validate_annotations(json.loads(legacy.read_text())) if existing_shared is None and legacy.is_file() else EMPTY_FEATURES
        for layer_id, owner, name, shared_flag in ((mine, actor.id, actor.name, 0), (shared, None, 'Shared annotations', 1)):
            connection.execute('INSERT OR IGNORE INTO annotation_layers VALUES(?,?,?,?,?,?,?,?)',
                               (layer_id, project_key, owner, shared_flag, name, 1, json.dumps(shared_features if shared_flag else EMPTY_FEATURES), time.time()))
        return [layer_dict(row) for row in connection.execute('SELECT * FROM annotation_layers WHERE project_key=? ORDER BY shared DESC,name,id', (project_key,))]


def read_layer(project_key, layer_id):
    with db(write=True) as connection:
        _project(connection,project_key)
        row = connection.execute('SELECT * FROM annotation_layers WHERE project_key=? AND id=?', (project_key, layer_id)).fetchone()
        if not row:
            raise ControlError('Annotation layer not found', 404)
        return layer_dict(row)


def create_layer(project_key, name, actor=None, shared=False, revision=None):
    actor = actor or current_actor()
    if not isinstance(name, str) or not name.strip() or len(name) > 100:
        raise ControlError('Layer name must be 1..100 characters', 400)
    layer_id = 'layer:' + uuid.uuid4().hex
    with project_control_lock(project_key) if shared else nullcontext():
        with db(write=True) as connection:
            row = _project(connection, project_key)
            if shared:
                _owner(row, actor)
                _lease(connection, project_key, actor)
                if expected_revision(revision) != row['revision']:
                    raise ControlError('Project changed before shared layer creation', 412, revision=row['revision'])
            connection.execute('INSERT INTO annotation_layers VALUES(?,?,?,?,?,?,?,?)',
                               (layer_id, project_key, None if shared else actor.id, int(shared), name.strip(), 1, json.dumps(EMPTY_FEATURES), time.time()))
            if shared:
                connection.execute('UPDATE team_projects SET revision=revision+1,updated_at=? WHERE project_key=?', (time.time(),project_key))
                history_record(connection,project_key,'layer_created',layer_id,1,actor,{'name':name.strip(),'shared':True})
                if has_request_context():
                    g.project_revision=row['revision']+1
    return read_layer(project_key, layer_id)


def save_layer(project_key, layer_id, features, revision, actor=None, delete=False, restore_id=None):
    actor = actor or current_actor()
    wanted = expected_revision(revision)
    shared = read_layer(project_key,layer_id)['shared']
    with project_control_lock(project_key) if shared else nullcontext():
        with db(write=True) as connection:
            project = _project(connection, project_key)
            row = connection.execute('SELECT * FROM annotation_layers WHERE project_key=? AND id=?', (project_key, layer_id)).fetchone()
            if not row:
                raise ControlError('Annotation layer not found', 404)
            if row['shared']:
                _owner(project, actor)
                _lease(connection, project_key, actor)
            elif row['owner_id'] != actor.id and not actor.is_admin:
                raise ControlError('This annotation layer belongs to another analyst', 403)
            if row['revision'] != wanted:
                raise ControlError('Annotation layer changed; reload before saving', 412, revision=row['revision'])
            history_record(connection, project_key, 'layer', layer_id, row['revision'], actor, json.loads(row['features']))
            if restore_id is not None:
                history = connection.execute('SELECT payload FROM resource_history WHERE id=? AND project_key=? AND resource=? AND resource_id=?', (restore_id, project_key, 'layer', layer_id)).fetchone()
                if not history:
                    raise ControlError('Layer history not found', 404)
                features = json.loads(history['payload'])
            if delete and not layer_id.startswith(('mine:', 'shared:')):
                connection.execute('DELETE FROM annotation_layers WHERE id=?',(layer_id,))
                if row['shared']:
                    connection.execute('UPDATE team_projects SET revision=revision+1,updated_at=? WHERE project_key=?',(time.time(),project_key))
                    if has_request_context():
                        g.project_revision=project['revision']+1
                return {'deleted':True,'id':layer_id,'revision':wanted+1}
            if delete:
                features=EMPTY_FEATURES
            features = validate_annotations(features)
            connection.execute('UPDATE annotation_layers SET features=?,revision=revision+1,updated_at=? WHERE id=?', (json.dumps(features), time.time(), layer_id))
            if row['shared']:
                connection.execute('UPDATE team_projects SET revision=revision+1,updated_at=? WHERE project_key=?',(time.time(),project_key))
                if has_request_context():
                    g.project_revision=project['revision']+1
            result = layer_dict(connection.execute('SELECT * FROM annotation_layers WHERE id=?', (layer_id,)).fetchone())
            return result

def validate_annotations(features):
    from backend_api.services.map_service import MAX_VECTOR_ANNOTATIONS, MAX_VECTOR_ANNOTATION_BYTES, MAX_VECTOR_ANNOTATION_COORDINATES, _count_geojson_coordinates, _scrub_annotation_value
    if not isinstance(features, dict) or features.get('type') != 'FeatureCollection' or not isinstance(features.get('features'), list):
        raise ControlError('features must be a GeoJSON FeatureCollection', 400)
    if len(features['features']) > MAX_VECTOR_ANNOTATIONS:
        raise ControlError('Too many annotations', 400)
    result, identifiers = [], set()
    for feature in features['features']:
        if not isinstance(feature, dict) or not isinstance(feature.get('geometry'), dict):
            raise ControlError('Each annotation must have a geometry', 400)
        feature_id = str(feature.get('id') or uuid.uuid4().hex)
        if len(feature_id) > 100 or feature_id in identifiers:
            raise ControlError('Annotation IDs must be unique and bounded', 400)
        identifiers.add(feature_id)
        result.append({'type': 'Feature', 'id': feature_id, 'geometry': feature['geometry'], 'properties': _scrub_annotation_value(feature.get('properties') or {})})
    output = {'type': 'FeatureCollection', 'features': result}
    if len(json.dumps(output).encode()) > MAX_VECTOR_ANNOTATION_BYTES or sum(_count_geojson_coordinates(row['geometry'].get('coordinates')) for row in result) > MAX_VECTOR_ANNOTATION_COORDINATES:
        raise ControlError('Annotation payload is too large', 400)
    return output


def list_history(project_key, resource=None, resource_id=None):
    with db() as connection:
        query, args = 'SELECT * FROM resource_history WHERE project_key=?', [project_key]
        if resource:
            query += ' AND resource=?'; args.append(resource)
        if resource_id:
            query += ' AND resource_id=?'; args.append(resource_id)
        rows = [dict(row) for row in connection.execute(query + ' ORDER BY id DESC LIMIT 200', args)]
        for row in rows:
            row['payload'] = json.loads(row['payload'])
            analyst = connection.execute('SELECT name FROM actors WHERE id=?', (row['actor_id'],)).fetchone()
            row['actor_name'] = analyst['name'] if analyst else row['actor_id']
            row['feature_count'] = len(row['payload'].get('features', [])) if isinstance(row['payload'], dict) else 0
        return rows


def publish_view(project_key, view, revision=None, actor=None):
    actor = actor or current_actor()
    if not isinstance(view, dict) or len(json.dumps(view)) > 100000:
        raise ControlError('view must be an object', 400)
    with require_project_write(project_key, revision=revision, actor=actor, resource='published_view', payload=view) as control:
        with artifact_retention_lock(project_key):
            validate_view_artifacts(project_key,view)
            with db(write=True) as connection:
                connection.execute('UPDATE team_projects SET published_view=? WHERE project_key=?', (json.dumps(view),project_key))
                _view_pins(connection,project_key,actor.id,view,'published',253402300799)
    return {'view': view, 'revision': control.revision}


@retention_guard
def record_presence(project_key, tab_id, viewing=None, editing_layer_id=None, actor=None):
    actor = actor or current_actor()
    if not isinstance(tab_id, str) or not tab_id or len(tab_id) > 100:
        raise ControlError('tab_id is required', 400)
    with db(write=True) as connection:
        _project(connection, project_key)
        connection.execute('DELETE FROM presence WHERE last_seen<?', (time.time() - 90,))
        connection.execute('INSERT INTO presence VALUES(?,?,?,?,?,?) ON CONFLICT(project_key,actor_id,tab_id) DO UPDATE SET viewing=excluded.viewing,editing_layer_id=excluded.editing_layer_id,last_seen=excluded.last_seen',
                           (project_key, actor.id, tab_id, str(viewing or '')[:100], str(editing_layer_id or '')[:100], time.time()))
        connection.execute("UPDATE artifact_pins SET expires_at=? WHERE project_key=? AND actor_id=? AND reason='view'",(time.time()+120,project_key,actor.id))


@contextmanager
def pin_artifacts(project_key, artifacts, actor=None, reason='export'):
    actor = actor or current_actor()
    pins = []
    artifacts=list(artifacts)
    with artifact_retention_lock(project_key):
        from backend_api.utils.artifact_retention import artifact_exists
        for kind,artifact_id in artifacts:
            if kind in ('tweet_collection','dat_snapshot','radar_loop') and not artifact_exists(project_key,kind,artifact_id):
                raise ControlError('Selected evidence no longer exists',404)
        with db(write=True) as connection:
            _project(connection, project_key)
            for kind, artifact_id in artifacts:
                pin = uuid.uuid4().hex; pins.append(pin)
                connection.execute('INSERT INTO artifact_pins VALUES(?,?,?,?,?,?,?)', (pin, project_key, kind, artifact_id, actor.id, reason, time.time() + 3600))
    try:
        yield
    finally:
        with db(write=True) as connection:
            connection.executemany('DELETE FROM artifact_pins WHERE id=?', [(pin,) for pin in pins])


def artifact_is_pinned(project_key, kind=None, artifact_id=None, reason=None):
    with db() as connection:
        sql, args = 'SELECT 1 FROM artifact_pins WHERE project_key=? AND expires_at>?', [project_key, time.time()]
        if kind is not None:
            sql += ' AND kind=?'; args.append(kind)
        if artifact_id is not None:
            sql += ' AND artifact_id=?'; args.append(artifact_id)
        if reason is not None:
            sql += ' AND reason=?'; args.append(reason)
        return connection.execute(sql + ' LIMIT 1', args).fetchone() is not None


def authorize_job_cancel(job, actor=None):
    actor = actor or current_actor()
    creator = job.get('actor_id') or (job.get('config') or {}).get('actor_id')
    if creator == actor.id or actor.is_admin:
        return
    with db(write=True) as connection:
        row = _project(connection, job['project_key'])
        if creator in (None, 'service:system') and row['owner_id'] == actor.id:
            return
    raise ControlError('Only the job creator or a maintainer can cancel this job', 403)


def _view_pins(connection,project_key,actor_id,view,reason,expires):
    if reason == 'published':
        connection.execute('DELETE FROM artifact_pins WHERE project_key=? AND reason=?',(project_key,reason))
    else:
        connection.execute('DELETE FROM artifact_pins WHERE project_key=? AND actor_id=? AND reason=?',(project_key,actor_id,reason))
    for key,kind in (('collection_id','tweet_collection'),('dat_snapshot_id','dat_snapshot'),('damage_snapshot_id','dat_snapshot'),('radar_loop_id','radar_loop')):
        if isinstance(view.get(key),str) and view[key]:
            connection.execute('INSERT INTO artifact_pins VALUES(?,?,?,?,?,?,?)',(uuid.uuid4().hex,project_key,kind,view[key],actor_id,reason,expires))


def project_summaries(project_keys,actor=None):
    actor=actor or current_actor()
    with db() as connection:
        rows={row['project_key']:dict(row) for row in connection.execute('SELECT p.project_key,p.owner_id,p.revision,a.name AS owner_name FROM team_projects p LEFT JOIN actors a ON a.id=p.owner_id WHERE p.deleted=0')}
    return {key:{**rows.get(key,{'owner_id':None,'owner_name':None,'revision':1}),
                 'can_edit_shared':actor.is_admin or rows.get(key,{}).get('owner_id')==actor.id}
            for key in project_keys}


def review_notes(project_key, resource_id=None):
    with db(write=True) as connection:
        _project(connection, project_key)
        rows = [dict(row) for row in connection.execute('SELECT n.*,a.name AS actor_name FROM review_notes n LEFT JOIN actors a ON a.id=n.actor_id WHERE project_key=? ORDER BY updated_at DESC', (project_key,))]
        for row in rows:
            row['note'] = json.loads(row['note'])
            row['resource_id'] = ':'.join((row['snapshot_id'], row['layer'], row['object_id']))
        return [row for row in rows if resource_id is None or row['resource_id'] == resource_id]


def save_review_note(project_key, snapshot_id, layer, object_id, note, revision=None, actor=None):
    from backend_api.services.damage_service import DamageService
    actor = actor or current_actor()
    if layer not in ('points', 'lines', 'polygons') or not isinstance(note, dict) or len(json.dumps(note)) > 16000:
        raise ControlError('A bounded review note and valid DAT layer are required', 400)
    snapshot = DamageService.read_snapshot(project_key, snapshot_id)
    if not snapshot or not any(str((feature.get('properties') or {}).get('objectid')) == str(object_id)
                               for feature in snapshot['layers'].get(layer, {}).get('features', [])):
        raise ControlError('DAT feature not found in this immutable snapshot', 404)
    wanted = expected_revision(revision)
    with db(write=True) as connection:
        _project(connection, project_key)
        keys = (project_key, snapshot_id, layer, str(object_id), actor.id)
        previous = connection.execute('SELECT * FROM review_notes WHERE project_key=? AND snapshot_id=? AND layer=? AND object_id=? AND actor_id=?', keys).fetchone()
        current = previous['revision'] if previous else 0
        if wanted != current:
            raise ControlError('Your review note changed in another tab', 412, revision=current)
        if previous:
            history_record(connection, project_key, 'review_note', ':'.join((snapshot_id, layer, str(object_id), actor.id)), current, actor, json.loads(previous['note']))
        connection.execute('INSERT INTO review_notes VALUES(?,?,?,?,?,?,?,?) ON CONFLICT(project_key,snapshot_id,layer,object_id,actor_id) DO UPDATE SET revision=excluded.revision,note=excluded.note,updated_at=excluded.updated_at',
                           (*keys, current + 1, json.dumps(note), time.time()))
    return next(row for row in review_notes(project_key, ':'.join((snapshot_id, layer, str(object_id)))) if row['actor_id'] == actor.id)


def review_assignments(project_key,resource_id=None):
    with db(write=True) as connection:
        _project(connection,project_key)
        rows=[dict(row) for row in connection.execute('''SELECT r.*,a.name AS assignee_name,b.name AS assigned_by_name
          FROM review_assignments r LEFT JOIN actors a ON a.id=r.assignee_id LEFT JOIN actors b ON b.id=r.assigned_by
          WHERE project_key=? ORDER BY updated_at DESC''',(project_key,))]
    for row in rows:
        row['resource_id']=':'.join((row['snapshot_id'],row['layer'],row['object_id']))
    return [row for row in rows if resource_id is None or row['resource_id']==resource_id]


def save_review_assignment(project_key,snapshot_id,layer,object_id,assignee_id,status,revision=None,actor=None):
    from backend_api.services.damage_service import DamageService
    actor=actor or current_actor()
    if layer not in ('points','lines','polygons') or status not in ('open','in_progress','done'):
        raise ControlError('A valid DAT layer and review status are required',400)
    snapshot=DamageService.read_snapshot(project_key,snapshot_id)
    if not snapshot or not any(str((feature.get('properties') or {}).get('objectid'))==str(object_id)
                               for feature in snapshot['layers'].get(layer,{}).get('features',[])):
        raise ControlError('DAT feature not found in this immutable snapshot',404)
    wanted=expected_revision(revision)
    with db(write=True) as connection:
        project=_project(connection,project_key)
        keys=(project_key,snapshot_id,layer,str(object_id))
        previous=connection.execute('SELECT * FROM review_assignments WHERE project_key=? AND snapshot_id=? AND layer=? AND object_id=?',keys).fetchone()
        current=previous['revision'] if previous else 0
        if wanted!=current:
            raise ControlError('Review assignment changed; reload before saving',412,revision=current)
        if assignee_id is not None and not connection.execute('SELECT 1 FROM actors WHERE id=?',(assignee_id,)).fetchone():
            raise ControlError('The selected analyst is unknown',400)
        existing=previous['assignee_id'] if previous else None
        self_change=(assignee_id==actor.id and existing in (None,actor.id)) or (assignee_id is None and existing==actor.id)
        if not self_change:
            _owner(project,actor)
            _lease(connection,project_key,actor)
        if previous:
            history_record(connection,project_key,'review_assignment',':'.join(keys[1:]),current,actor,dict(previous))
        connection.execute('INSERT INTO review_assignments VALUES(?,?,?,?,?,?,?,?,?) ON CONFLICT(project_key,snapshot_id,layer,object_id) DO UPDATE SET assignee_id=excluded.assignee_id,assigned_by=excluded.assigned_by,status=excluded.status,revision=excluded.revision,updated_at=excluded.updated_at',
                           (*keys,assignee_id,actor.id,status,current+1,time.time()))
    return next(row for row in review_assignments(project_key,':'.join(keys[1:])))


def save_legacy_annotations(project_key, features):
    actor = current_actor()
    list_layers(project_key, actor)
    features = validate_annotations(features)
    layer_id = 'shared:' + project_key
    with require_project_write(project_key, resource='shared_annotations'):
        with db(write=True) as connection:
            previous = connection.execute('SELECT * FROM annotation_layers WHERE id=?', (layer_id,)).fetchone()
            history_record(connection, project_key, 'layer', layer_id, previous['revision'], actor, json.loads(previous['features']))
            connection.execute('UPDATE annotation_layers SET features=?,revision=revision+1,updated_at=? WHERE id=?', (json.dumps(features), time.time(), layer_id))
    return features


def interrupted_collections(project_key):
    base=get_project_dir(project_key)/'tweets'/'in_progress'
    result=[]
    if base.is_dir():
        for directory in base.iterdir():
            if directory.is_dir() and (directory/'raw.jsonl').is_file():
                try:
                    metadata=json.loads((directory/'metadata.json').read_text())
                except (OSError,ValueError):
                    metadata={}
                if metadata.get('status')=='interrupted':
                    result.append({'job_id':directory.name,'metadata':metadata,'raw_bytes':(directory/'raw.jsonl').stat().st_size})
    return result


def recover_collection(project_key,job_id):
    from backend_api.services.tweet_storage import TweetStorage
    from backend_api.utils.project_config import validate_job_id
    validate_job_id(job_id)
    candidate=next((row for row in interrupted_collections(project_key) if row['job_id']==job_id),None)
    if candidate is None:
        raise ControlError('Interrupted collection not found',404)
    with require_project_write(project_key,resource='recovery',payload={'job_id':job_id}):
        rows=TweetStorage.get_in_progress_tweets(project_key,job_id)
        config=dict(candidate['metadata'].get('config') or {})
        config.update(recovery='interrupted_raw_only',original_job_id=job_id,partial=True)
        collection=TweetStorage.save_collection(project_key,rows,[],config,set_active=False)
        TweetStorage.cleanup_in_progress(project_key,job_id)
    return {'collection_id':collection,'counts':{'raw':len(rows),'filtered':0},
            'message':'Raw evidence recovered. No tweets were plotted against a potentially changed domain.'}
