"""Tornado-only Autopilot configuration and non-spending outlook previews."""
from flask import Blueprint, jsonify, request
from backend_api.services import automation_service as service
from backend_api.services.control_store import ControlError

bp = Blueprint('automation', __name__)


def _body():
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        raise ControlError('A JSON object is required', 400)
    return data


def _revision():
    value = request.headers.get('If-Match')
    return value.strip('"') if value else None


@bp.get('/policies')
def policies():
    return jsonify(success=True, policies=service.policies())


@bp.post('/policies')
def create():
    return jsonify(success=True, policy=service.save_policy(_body())), 201


@bp.patch('/policies/<identifier>')
def update(identifier):
    current = service.get_policy(identifier)
    return jsonify(success=True, policy=service.save_policy({**current, **_body()}, identifier=identifier, revision=_revision()))


@bp.post('/preview')
def preview():
    return jsonify(success=True, preview=service.preview_policy(_body()))


@bp.post('/policies/<identifier>/preview')
def preview_saved(identifier):
    return jsonify(success=True, preview=service.preview_policy(service.get_policy(identifier)))


@bp.post('/policies/<identifier>/evaluate')
def evaluate(identifier):
    result = service.evaluate(identifier)
    return jsonify(success=True, **result)


@bp.post('/policies/<identifier>/pause')
def pause(identifier):
    return jsonify(success=True, policy=service.pause(identifier, revision=_revision()))


@bp.get('/status')
def status():
    return jsonify(success=True, status=service.status())


@bp.get('/runs')
def runs():
    return jsonify(success=True, runs=service.runs())


@bp.post('/runs/<identifier>/cancel')
def cancel(identifier):
    return jsonify(success=True, run=service.cancel_run(identifier))


@bp.post('/runs/<identifier>/retry')
def retry(identifier):
    return jsonify(success=True, run=service.retry_run(identifier))
