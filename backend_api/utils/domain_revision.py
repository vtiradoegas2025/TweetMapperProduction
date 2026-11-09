"""Freeze the domain/event revision accepted by a queued evidence request."""
import hashlib
import json


def domain_signature(project_key):
    from backend_api.services.domain_service import DomainService
    domain = DomainService.get_domain(project_key) or {}
    payload = {key: domain.get(key) for key in ('geojson', 'collection_config', 'executed_at')}
    return hashlib.sha256(json.dumps(payload, sort_keys=True, separators=(',', ':')).encode()).hexdigest()
