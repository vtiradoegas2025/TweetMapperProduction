"""Short locked capture, then lock-free packaging of a pinned project revision."""
from contextlib import contextmanager
from datetime import datetime, timezone
from functools import wraps
import json
import logging
import os
from pathlib import Path
import shutil
import tempfile
import threading
import time
import uuid

from flask import g
from backend_api.utils.artifact_retention import artifact_retention_lock
from backend_api.services.control_store import ControlError, current_actor, db, layer_dict, list_layers, project_control_lock
from backend_api.services.project_service import project_lock
from backend_api.services.map_service import map_state_lock
from backend_api.services.tweet_storage import timed_flock
from backend_api.utils.project_config import get_project_dir, get_projects_base_dir

_capacity=threading.BoundedSemaphore(2)
logger=logging.getLogger(__name__)


def _copy_project(source,target):
    immutable_roots={'domain_files','map_images'}
    for root,directories,files in os.walk(source):
        if any((Path(root)/name).is_symlink() for name in directories):
            raise ControlError('Project contains an unsafe symbolic link',409)
        relative=Path(root).relative_to(source)
        directories[:]=[name for name in directories if not name.endswith('.tmp') and name not in ('in_progress','jobs')]
        if len(relative.parts)==3 and relative.parts[:2]==('radar','loops'):
            # Display-only SQLite caches are mutable/rebuildable and their
            # journals may disappear during packaging. Frozen source PNGs and
            # manifests are the evidence exported for each radar loop.
            directories[:]=[name for name in directories if name!='derived']
        destination=target/relative
        destination.mkdir(parents=True,exist_ok=True)
        for name in files:
            if name in ('.lock','.map_lock','.audit_lock','.control.lock','.retention.lock') or name.endswith('.tmp'):
                continue
            original=Path(root)/name
            if original.is_symlink():
                raise ControlError('Project contains an unsafe symbolic link',409)
            rel=original.relative_to(source)
            immutable=(rel.parts[0] in immutable_roots or rel.parts[:2] in
                       (('tweets','collections'),('damage','snapshots'),('radar','loops')))
            if immutable:
                try:
                    os.link(original,destination/name)
                    continue
                except OSError:
                    pass
            shutil.copy2(original,destination/name)


@contextmanager
def capture_project(project_key):
    if not _capacity.acquire(blocking=False):
        raise ControlError('Two exports are already being prepared; retry shortly',503)
    temporary=None
    pin=uuid.uuid4().hex
    old_paths=getattr(g,'project_snapshot_paths',{})
    old_team=getattr(g,'project_team_snapshots',{})
    try:
        actor=current_actor()
        source=get_project_dir(project_key)
        root=get_projects_base_dir()/'.exports'
        root.mkdir(parents=True,exist_ok=True)
        temporary=tempfile.TemporaryDirectory(prefix='snapshot-',dir=root)
        target=Path(temporary.name)/project_key
        with project_control_lock(project_key),artifact_retention_lock(project_key):
            list_layers(project_key,actor)
            with project_lock(source),map_state_lock(source),timed_flock(source/'logs'/'.audit_lock'):
                with db(write=True) as connection:
                    project=dict(connection.execute('SELECT * FROM team_projects WHERE project_key=?',(project_key,)).fetchone())
                    project['published_view']=json.loads(project['published_view'])
                    layers=[layer_dict(row) for row in connection.execute('SELECT * FROM annotation_layers WHERE project_key=?',(project_key,))]
                    view=connection.execute('SELECT * FROM personal_views WHERE project_key=? AND actor_id=?',(project_key,actor.id)).fetchone()
                    own={'view':json.loads(view['view']) if view else {},'revision':view['revision'] if view else 0}
                    notes=[dict(row) for row in connection.execute('SELECT * FROM review_notes WHERE project_key=?',(project_key,))]
                    assignments=[dict(row) for row in connection.execute('SELECT * FROM review_assignments WHERE project_key=?',(project_key,))]
                    history=[dict(row) for row in connection.execute('SELECT * FROM resource_history WHERE project_key=? ORDER BY id',(project_key,))]
                    for row in notes:
                        row['note']=json.loads(row['note'])
                    for row in history:
                        row['payload']=json.loads(row['payload'])
                    connection.execute('INSERT INTO artifact_pins VALUES(?,?,?,?,?,?,?)',(pin,project_key,'export',project_key,actor.id,'export',time.time()+3600))
                _copy_project(source,target)
                team={'state':project,'layers':layers,'view':own,'notes':notes,'assignments':assignments,'history':history}
                # Materialize the requester's captured view for legacy bundle
                # readers. Other analysts' private views are never included.
                chosen_view=own['view'] or project['published_view']
                if chosen_view:
                    (target/'deployment_map_state.json').write_text(json.dumps(chosen_view))
                all_features=[feature for layer in layers for feature in layer['features']['features']]
                (target/'map_annotations.geojson').write_text(json.dumps({'type':'FeatureCollection','features':all_features}))
                directory=target/'team'
                directory.mkdir(exist_ok=True)
                for name,value in (('project_control',project),('annotation_layers',layers),('my_view',own),('review_notes',notes),('review_assignments',assignments),('history',history)):
                    (directory/(name+'.json')).write_text(json.dumps(value))
                (directory/'snapshot.json').write_text(json.dumps({'project_key':project_key,'project_revision':project['revision'],
                    'captured_at':datetime.now(timezone.utc).isoformat(),'exported_by':actor.id}))
        g.project_snapshot_paths={**old_paths,project_key:target}
        g.project_team_snapshots={**old_team,project_key:team}
        yield target
    finally:
        g.project_snapshot_paths=old_paths
        g.project_team_snapshots=old_team
        try:
            with db(write=True) as connection:
                connection.execute('DELETE FROM artifact_pins WHERE id=?',(pin,))
        except Exception as error:
            logger.warning('Export pin will expire after cleanup failure: %s',error)
        try:
            if temporary is not None:
                temporary.cleanup()
        finally:
            _capacity.release()


def consistent_export(function):
    @wraps(function)
    def wrapped(project_key,*args,**kwargs):
        with capture_project(project_key):
            return function(project_key,*args,**kwargs)
    return wrapped
