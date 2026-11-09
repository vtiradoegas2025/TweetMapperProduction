"""
Radar export file builders.

Turns one or more persisted radar loop snapshots into the set of files that go
into the project bundle and the standalone ``/export/project/<key>/radar``
download. Radar is exported as frozen PNG frames + legends with the original
manifest provenance, including the source S3 keys needed to re-derive the loop.
"""
from __future__ import annotations

import json
from typing import Any, Dict, List, Optional

from backend_api.services.radar_service import RadarService


def _json_pretty(payload: Any) -> str:
    return json.dumps(payload, indent=2)


def _referenced_assets(manifest: Dict[str, Any]) -> List[str]:
    assets: List[str] = []
    seen = set()

    def add(rel: Any) -> None:
        if isinstance(rel, str) and rel not in seen:
            seen.add(rel)
            assets.append(rel)

    for frame in manifest.get("frames") or []:
        if not isinstance(frame, dict):
            continue
        pngs = frame.get("pngs")
        if isinstance(pngs, dict):
            for rel in pngs.values():
                add(rel)

    field_meta = manifest.get("field_meta")
    if isinstance(field_meta, dict):
        for meta in field_meta.values():
            if isinstance(meta, dict):
                add(meta.get("legend"))

    return assets


def _loop_ids_for_export(project_key: str, loop_id: Optional[str], include_all: bool) -> List[str]:
    if loop_id and include_all:
        raise ValueError('Choose loop_id or include_all, not both')
    if loop_id:
        return [RadarService._validate_loop_id(loop_id)]
    if include_all:
        return [
            str(entry.get("loop_id"))
            for entry in RadarService.list_loops(project_key)
            if entry.get("loop_id")
        ]
    active = RadarService.get_active_loop_id(project_key)
    return [active] if active else []


def radar_export_files(
    project_key: str,
    loop_id: Optional[str] = None,
    *,
    include_all: bool = False,
    asset_paths: bool = False,
) -> Dict[str, Any]:
    """Build the radar export file set for one loop or all persisted loops.

    Returns ``{relative_name: content}`` where content is ``str`` (json/readme)
    or ``bytes`` (png). With ``asset_paths=True``, PNG values are ``Path``
    objects: the caller must retain its snapshot/pins until packaging finishes.
    Empty dict means there is no loop to export.
    """
    loop_ids = _loop_ids_for_export(project_key, loop_id, include_all)
    if not loop_ids:
        return {}

    files: Dict[str, Any] = {}
    index = RadarService._load_index(project_key)

    exported_ids: List[str] = []
    for lid in loop_ids:
        manifest = RadarService.read_loop(project_key, lid)
        if not manifest:
            if loop_id:
                return {}
            continue

        exported_ids.append(lid)
        files[f"loops/{lid}/manifest.json"] = _json_pretty(manifest)

        for rel in _referenced_assets(manifest):
            asset = RadarService.asset_path(project_key, lid, rel)
            if asset is None:
                raise FileNotFoundError(f"Radar asset referenced by {lid} is missing: {rel}")
            # HTTP exporters capture/pin a project snapshot before requesting
            # paths, then stream each immutable PNG into the ZIP individually.
            files[f"loops/{lid}/{rel}"] = asset if asset_paths else asset.read_bytes()

    if not exported_ids:
        return {}

    export_index = dict(index)
    if not include_all:
        export_index["loops"] = [
            entry for entry in index.get("loops", []) if entry.get("loop_id") in exported_ids
        ]
        export_index["active_loop_id"] = exported_ids[0]
    files["index.json"] = _json_pretty(export_index)

    files["README.txt"] = (
        "Radar Export\n"
        "============\n\n"
        "This export contains frozen rendered NEXRAD PNG frames, legends, and "
        "manifest provenance for the exported loop(s). Source S3 bucket keys "
        "are listed in each loop's manifest.json under source.keys.\n"
    )
    return files
