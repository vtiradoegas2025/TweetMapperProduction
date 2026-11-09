"""Analyst identity comes from the trusted proxy or a signed browser cookie."""
from backend_api.services.control_store import Actor, current_actor as control_actor, db, _owner, _project


def current_actor():
    return control_actor().to_dict()


def is_admin(actor=None):
    return bool((actor or current_actor()).get('is_admin'))


def require_owner(project_key, actor=None):
    principal = actor or current_actor()
    analyst = principal if isinstance(principal, Actor) else Actor(**principal)
    with db(write=True) as connection:
        state = _project(connection, project_key)
        _owner(state, analyst)
        return state
