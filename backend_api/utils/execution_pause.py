"""A volume-level restore hold prevents replay of restored execution intents."""
import json
from backend_api.utils.project_config import get_projects_base_dir

EXECUTION_HOLD_FILENAME = '.execution-paused.json'


def execution_paused():
    return (get_projects_base_dir() / EXECUTION_HOLD_FILENAME).exists()


def execution_pause_status():
    path = get_projects_base_dir() / EXECUTION_HOLD_FILENAME
    if not path.exists():
        return {'paused': False}
    details = {}
    try:
        if path.stat().st_size <= 16384:
            value = json.loads(path.read_text())
            if isinstance(value, dict):
                details = value
    except (OSError, ValueError):
        pass
    return {'paused': True, 'reason': str(details.get('reason') or 'Storage restore requires execution review')[:240],
            'created_at': details.get('created_at'), 'requires_review': True}
