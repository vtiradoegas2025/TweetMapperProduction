"""Collaboration controls, personal views and versioned analyst layers."""
from flask import Blueprint, g, jsonify, request, session
from backend_api.services import control_store as store
from backend_api.extensions import limiter
from backend_api.utils.project_config import SecurityError

bp = Blueprint('team', __name__)


@bp.errorhandler(FileNotFoundError)
def missing_team_resource(error):
    # A project can be deleted while another analyst's autosave is in flight.
    # Retention admission raises before opening a lock or recreating its path.
    return jsonify(success=False, error='Project or evidence not found'), 404


@bp.errorhandler(SecurityError)
def invalid_project(error):
    return jsonify(success=False,error='Invalid project key'),400


@bp.errorhandler(ValueError)
@bp.errorhandler(TypeError)
def invalid_team_payload(error):
    return jsonify(success=False,error='Invalid team request'),400


def payload():
    body = request.get_json(silent=True) or {}
    if not isinstance(body, dict):
        raise store.ControlError('JSON payload must be an object', 400)
    return body


@bp.get('/me')
@bp.patch('/me')
def me():
    actor = store.current_actor()
    if request.method == 'PATCH':
        name = payload().get('name')
        if not isinstance(name, str) or not name.strip() or len(name) > 80 or any(ord(char) < 32 for char in name):
            raise store.ControlError('Analyst name must be 1..80 printable characters', 400)
        if actor.source != 'browser':
            raise store.ControlError('Your identity is managed by the upstream identity provider', 403)
        session['analyst_name'] = name.strip()
        g.team_actor = None
        actor = store.current_actor()
    return jsonify(success=True, actor=actor.to_dict())


@bp.get('/projects/<project_key>/state')
def state(project_key):
    result = store.project_state(project_key)
    response = jsonify(success=True, **result)
    response.set_etag(str(result['revision']))
    return response


@bp.post('/projects/<project_key>/claim')
def claim(project_key):
    body = payload()
    result = store.claim_project(project_key, revision=request.headers.get('If-Match') or body.get('revision'), takeover=body.get('takeover') is True)
    g.project_revision = result['revision']
    return jsonify(success=True, **result)


@bp.route('/projects/<project_key>/lease', methods=['POST', 'DELETE'])
def lease(project_key):
    body = payload()
    token = request.headers.get('X-Project-Lease') or body.get('lease_token')
    if request.method == 'DELETE':
        store.release_lease(project_key, token=token)
        return jsonify(success=True)
    result = store.acquire_lease(project_key, revision=request.headers.get('If-Match') or body.get('revision'), ttl=body.get('ttl_seconds', 120), token=token)
    return jsonify(success=True, lease=result['lease'], revision=result['revision'])


@bp.route('/projects/<project_key>/layers', methods=['GET', 'POST'])
def layers(project_key):
    if request.method == 'POST':
        body = payload()
        result = store.create_layer(project_key, body.get('name'), shared=body.get('shared') is True)
        return jsonify(success=True, layer=result), 201
    result = store.list_layers(project_key)
    return jsonify(success=True, layers=result)


@bp.route('/projects/<project_key>/layers/<layer_id>', methods=['GET', 'PUT', 'DELETE'])
@bp.post('/projects/<project_key>/layers/<layer_id>/restore')
def layer(project_key, layer_id):
    if request.method == 'GET':
        result = store.read_layer(project_key, layer_id)
    else:
        body = payload()
        result = store.save_layer(project_key, layer_id, body.get('features'),
                                  request.headers.get('If-Match') or body.get('revision'),
                                  delete=request.method == 'DELETE', restore_id=body.get('history_id') if request.method == 'POST' else None)
    response = jsonify(success=True, layer=result)
    response.set_etag(str(result['revision']))
    return response


@bp.route('/projects/<project_key>/view', methods=['GET', 'PUT'])
def view(project_key):
    body = payload() if request.method == 'PUT' else {}
    if request.method=='PUT' and not isinstance(body.get('view'),dict):
        raise store.ControlError('view must be an object',400)
    result = store.personal_view(project_key, view=body.get('view') if request.method == 'PUT' else None,
                                 revision=request.headers.get('If-Match') if request.method == 'PUT' else None)
    response = jsonify(success=True, **result)
    response.set_etag(str(result['revision']))
    return response


@bp.post('/projects/<project_key>/publish')
def publish(project_key):
    body = payload()
    result = store.publish_view(project_key, body.get('view'), revision=request.headers.get('If-Match') or body.get('revision'))
    return jsonify(success=True, **result)


@bp.get('/projects/<project_key>/history')
def history(project_key):
    store.project_state(project_key)
    return jsonify(success=True, history=store.list_history(project_key, request.args.get('resource'), request.args.get('resource_id')))


@bp.post('/projects/<project_key>/presence')
@limiter.limit('120 per minute')
def presence(project_key):
    body = payload()
    store.record_presence(project_key, body.get('tab_id'), body.get('viewing'), body.get('editing_layer_id'))
    return jsonify(success=True)


@bp.get('/projects/<project_key>/notes')
def notes(project_key):
    return jsonify(success=True, notes=store.review_notes(project_key, request.args.get('resource_id')))


@bp.put('/projects/<project_key>/notes/<snapshot_id>/<layer>/<object_id>')
def save_note(project_key, snapshot_id, layer, object_id):
    result = store.save_review_note(project_key, snapshot_id, layer, object_id, payload().get('note'), request.headers.get('If-Match'))
    response = jsonify(success=True, note=result)
    response.set_etag(str(result['revision']))
    return response


@bp.get('/projects/<project_key>/assignments')
def assignments(project_key):
    return jsonify(success=True,assignments=store.review_assignments(project_key,request.args.get('resource_id')))


@bp.put('/projects/<project_key>/assignments/<snapshot_id>/<layer>/<object_id>')
def save_assignment(project_key,snapshot_id,layer,object_id):
    body=payload()
    if 'assignee_id' not in body or (body['assignee_id'] is not None and not isinstance(body['assignee_id'],str)):
        raise store.ControlError('assignee_id must be an analyst ID or null',400)
    result=store.save_review_assignment(project_key,snapshot_id,layer,object_id,body.get('assignee_id'),body.get('status','open'),request.headers.get('If-Match'))
    response=jsonify(success=True,assignment=result)
    response.set_etag(str(result['revision']))
    return response


@bp.get('/projects/<project_key>/recovery')
def recovery(project_key):
    store.project_state(project_key)
    return jsonify(success=True, collections=store.interrupted_collections(project_key))


@bp.post('/projects/<project_key>/recovery/<job_id>/finalize')
def recover(project_key,job_id):
    return jsonify(success=True,**store.recover_collection(project_key,job_id))
