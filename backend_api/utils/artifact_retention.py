"""Resolve retention holds before acquiring evidence-file locks."""
import logging
from contextlib import contextmanager
from functools import wraps
import threading
import time

logger = logging.getLogger(__name__)
_held=threading.local()


@contextmanager
def artifact_retention_lock(project_key):
    """Serialize pin admission and pruning before any project/data lock.

    Reentrant within a thread because immutable reads can occur while another
    guarded service is publishing or capturing the same project.
    """
    from backend_api.utils.project_config import get_project_dir
    from backend_api.services.tweet_storage import timed_flock
    project=get_project_dir(project_key)
    if not (project/'manifest.json').is_file():
        raise FileNotFoundError('Project not found')
    key=str(project.resolve())
    held=getattr(_held,'paths',None)
    if held is None:
        held=_held.paths={}
    if key in held:
        held[key]+=1
        try:yield
        finally:held[key]-=1
    else:
        with timed_flock(project/'.retention.lock'):
            held[key]=1
            try:yield
            finally:held.pop(key,None)


def artifact_exists(project_key,kind,identifier):
    from backend_api.utils.project_config import get_project_dir
    project=get_project_dir(project_key)
    if kind=='tweet_collection':
        from backend_api.services.tweet_storage import TweetStorage
        TweetStorage._validate_collection_id(identifier)
        path=project/'tweets'/'collections'/identifier/'metadata.json'
    elif kind=='dat_snapshot':
        from backend_api.services.damage_service import DamageService
        DamageService._validate_snapshot_id(identifier)
        path=project/'damage'/'snapshots'/identifier/'metadata.json'
    elif kind=='radar_loop':
        from backend_api.services.radar_service import RadarService
        RadarService._validate_loop_id(identifier)
        path=project/'radar'/'loops'/identifier/'manifest.json'
    else:
        raise ValueError('Unknown artifact kind')
    return path.is_file()


def validate_view_artifacts(project_key,view):
    from backend_api.services.control_store import ControlError
    for key,kind in (('collection_id','tweet_collection'),('dat_snapshot_id','dat_snapshot'),('damage_snapshot_id','dat_snapshot'),('radar_loop_id','radar_loop')):
        identifier=view.get(key)
        if identifier not in (None,''):
            if not isinstance(identifier,str):
                raise ControlError(f'{key} must be an artifact ID',400)
            if not artifact_exists(project_key,kind,identifier):
                raise ControlError('Selected evidence no longer exists; refresh the project history',404)


def _read_pin(project_key,kind,identifier):
    from flask import g,has_request_context
    if not has_request_context() or project_key in getattr(g,'project_snapshot_paths',{}):
        return
    from backend_api.services.control_store import current_actor,db
    import uuid
    actor=current_actor();now=time.time()
    with db() as connection:
        if connection.execute('SELECT 1 FROM artifact_pins WHERE project_key=? AND kind=? AND artifact_id=? AND actor_id=? AND expires_at>? LIMIT 1',
                              (project_key,kind,identifier,actor.id,now+30)).fetchone():
            return
    with db(write=True) as connection:
        connection.execute('DELETE FROM artifact_pins WHERE expires_at<?',(now,))
        connection.execute("DELETE FROM artifact_pins WHERE project_key=? AND kind=? AND artifact_id=? AND actor_id=? AND reason='read'",(project_key,kind,identifier,actor.id))
        connection.execute('INSERT INTO artifact_pins VALUES(?,?,?,?,?,?,?)',(uuid.uuid4().hex,project_key,kind,identifier,actor.id,'read',now+120))


def retention_guard(function=None,*,read_kind=None,artifact_arg=None,result_key=None):
    def decorate(target):
        @wraps(target)
        def wrapped(project_key,*args,**kwargs):
            if read_kind:
                from backend_api.utils.project_config import get_project_dir
                if not (get_project_dir(project_key)/'manifest.json').is_file():
                    # Preserve existing noncreating not-found read contracts.
                    return target(project_key,*args,**kwargs)
            with artifact_retention_lock(project_key):
                result=target(project_key,*args,**kwargs)
                if read_kind and result is not None:
                    identifier=(args[0] if args else kwargs.get(artifact_arg)) if artifact_arg else None
                    if not identifier and isinstance(result,dict) and result_key:
                        identifier=result.get(result_key)
                    if identifier and artifact_exists(project_key,read_kind,identifier):
                        _read_pin(project_key,read_kind,identifier)
                return result
        return wrapped
    return decorate(function) if function is not None else decorate


def protected_artifact_ids(project_key, kind, artifact_ids):
    ids = set(artifact_ids)
    try:
        from backend_api.services.control_store import artifact_is_pinned
        if artifact_is_pinned(project_key, kind='export'):
            return ids
        return {artifact_id for artifact_id in ids
                if artifact_is_pinned(project_key, kind=kind, artifact_id=artifact_id)}
    except Exception as exc:
        # A metadata outage must not turn into deletion of held evidence.
        logger.warning('Retention pin lookup failed for %s: %s; retaining artifacts', project_key, exc)
        return ids
