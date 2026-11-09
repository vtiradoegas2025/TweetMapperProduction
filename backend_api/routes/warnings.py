"""
Archived NWS warning API routes.

Endpoint prefix: /api/warnings
    GET /<project_key>     archived warning polygons for the project domain/window
"""
from __future__ import annotations

import logging

from flask import Blueprint, jsonify, request

from backend_api.extensions import limiter
from backend_api.services.warning_service import WarningArchiveError, WarningService
from backend_api.utils.error_handler import handle_api_error

logger = logging.getLogger(__name__)

bp = Blueprint("warnings", __name__)


@bp.route("/<project_key>", methods=["GET"])
@limiter.limit("60 per minute")
def get_warnings(project_key: str):
    """Return archived NWS warning polygons intersecting the project domain.

    Optional query params:
        - start, end: ISO-8601 event window bounds. If omitted, the project's
          saved collection_config.start_time/end_time are used.
    """
    try:
        result = WarningService.get_warnings(
            project_key,
            start=request.args.get("start") or None,
            end=request.args.get("end") or None,
        )
        return jsonify({"success": True, **result})
    except WarningArchiveError as exc:
        return jsonify({"success": False, "error": str(exc)}), 400
    except Exception as exc:
        response, status = handle_api_error(exc, "get archived warnings")
        return jsonify(response), status
