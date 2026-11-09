"""Focused DATPlan contract tests: immutable snapshots, explicit apply and scope."""
from __future__ import annotations

import json
from datetime import datetime, timezone

import pytest


PROJECT_KEY = "test-project-123"


def _fc(features=None):
    return {"type": "FeatureCollection", "features": features or []}


def _feature(oid: int, *, label: str = "roof", lon: float = -97.5, ingested: str = "old"):
    return {
        "type": "Feature",
        "geometry": {"type": "Point", "coordinates": [lon, 35.5]},
        "properties": {
            "objectid": oid,
            "damage_txt": label,
            "efscale": "EF1",
            "dat_ingested_at": ingested,
        },
    }


def _seed_snapshot(service, key, snapshot_id, features):
    layers = {0: _fc(features), 1: _fc(), 2: _fc()}
    metadata = {
        "snapshot_id": snapshot_id,
        "created_at": "2026-06-30T12:00:00Z",
        "counts": {"points": len(features), "lines": 0, "polygons": 0},
        "total": len(features),
        "truncated": {"points": False, "lines": False, "polygons": False},
        "watermark": {"points": max([f["properties"]["objectid"] for f in features], default=None)},
        "window": {},
        "source": {},
    }
    ids = {"points": [f["properties"]["objectid"] for f in features], "lines": [], "polygons": []}
    service._write_snapshot(key, snapshot_id, layers, {}, metadata, ids)
    service._register_snapshot(key, snapshot_id, metadata, set_active=service.get_active_snapshot_id(key) is None)


@pytest.mark.api
def test_snapshot_write_refuses_overwrite_and_exports_frozen_sync_state(temp_project_dir):
    from backend_api.services.damage_service import DamageService, DamageSyncError
    from backend_api.services.damage_export import damage_export_files

    snapshot_id = "dat_20260630T120000_aaaaaa"
    _seed_snapshot(DamageService, PROJECT_KEY, snapshot_id, [_feature(1)])
    original = (temp_project_dir / "damage" / "snapshots" / snapshot_id / "points.geojson").read_text()

    with pytest.raises(DamageSyncError, match="refusing to overwrite"):
        _seed_snapshot(DamageService, PROJECT_KEY, snapshot_id, [_feature(2, label="replacement")])

    assert (temp_project_dir / "damage" / "snapshots" / snapshot_id / "points.geojson").read_text() == original
    snapshot = DamageService.read_snapshot(PROJECT_KEY, snapshot_id)
    assert snapshot["sync_state"]["snapshot_id"] == snapshot_id
    assert "sync_state.json" in damage_export_files(snapshot)


@pytest.mark.api
def test_diff_detects_added_updated_removed_but_ignores_ingest_timestamp(temp_project_dir):
    from backend_api.services.damage_service import DamageService

    old_id = "dat_20260630T120000_aaaaaa"
    new_id = "dat_20260630T120100_bbbbbb"
    _seed_snapshot(DamageService, PROJECT_KEY, old_id, [
        _feature(1, label="unchanged", ingested="old"),
        _feature(2, label="old rating"),
        _feature(3, label="removed"),
    ])
    _seed_snapshot(DamageService, PROJECT_KEY, new_id, [
        _feature(1, label="unchanged", ingested="new"),
        _feature(2, label="new rating"),
        _feature(4, label="added"),
    ])

    diff = DamageService.diff_snapshots(PROJECT_KEY, old_id, new_id)
    assert diff["layers"]["points"] == {"added": [4], "updated": [2], "removed": [3]}


@pytest.mark.api
def test_apply_endpoint_is_explicit_and_returns_snapshot_and_diff(client, temp_project_dir):
    from backend_api.services.damage_service import DamageService

    old_id = "dat_20260630T120000_aaaaaa"
    new_id = "dat_20260630T120100_bbbbbb"
    _seed_snapshot(DamageService, PROJECT_KEY, old_id, [_feature(1)])
    _seed_snapshot(DamageService, PROJECT_KEY, new_id, [_feature(1), _feature(2)])
    assert DamageService.get_active_snapshot_id(PROJECT_KEY) == old_id

    state = client.get(f'/api/team/projects/{PROJECT_KEY}/state').get_json()
    claimed = client.post(f'/api/team/projects/{PROJECT_KEY}/claim', headers={'If-Match': str(state['revision'])}).get_json()
    leased = client.post(f'/api/team/projects/{PROJECT_KEY}/lease', headers={'If-Match': str(claimed['revision'])}).get_json()

    response = client.post(f"/api/damage/{PROJECT_KEY}/apply", headers={
        'If-Match': str(leased['revision']), 'X-Project-Lease': leased['lease']['token'],
    }, json={
        "snapshot_id": new_id,
        "from_snapshot_id": old_id,
    })
    payload = response.get_json()

    assert response.status_code == 200
    assert payload["success"] is True
    assert payload["snapshot"]["snapshot_id"] == new_id
    assert payload["diff"]["layers"]["points"]["added"] == [2]
    assert DamageService.get_active_snapshot_id(PROJECT_KEY) == new_id


@pytest.mark.api
def test_event_window_clamps_client_dates_to_project_event(temp_project_dir):
    from backend_api.services.damage_service import DamageService, DamageSyncError

    domain = {
        "collection_config": {
            "start_time": "2026-05-01T00:00:00Z",
            "end_time": "2026-05-03T00:00:00Z",
        }
    }
    (temp_project_dir / "domain_selection.json").write_text(json.dumps(domain), encoding="utf-8")

    start, end, source = DamageService._resolve_event_window(
        PROJECT_KEY,
        "2026-04-01T00:00:00Z",
        "2026-06-01T00:00:00Z",
    )
    assert start == datetime(2026, 5, 1, tzinfo=timezone.utc)
    assert end == datetime(2026, 5, 3, tzinfo=timezone.utc)
    assert source == "client_clamped_to_collection_config"

    with pytest.raises(DamageSyncError, match="do not overlap"):
        DamageService._resolve_event_window(
            PROJECT_KEY,
            "2026-06-01T00:00:00Z",
            "2026-06-02T00:00:00Z",
        )


@pytest.mark.api
def test_status_rejects_invalid_snapshot_id_without_querying_noaa(temp_project_dir):
    from backend_api.services.damage_service import DamageService

    with pytest.raises(ValueError, match="Invalid snapshot_id"):
        DamageService.status(PROJECT_KEY, snapshot_id="../../escape", use_cache=False)


def test_damage_user_error_mapper_does_not_expose_raw_noaa_error():
    from backend_api.utils.error_handler import user_facing_damage_error

    raw = "ConnectionError /Users/private/project?token=secret"
    mapped = user_facing_damage_error(raw)
    assert "temporarily unavailable" in mapped
    assert "/Users/" not in mapped
    assert "token" not in mapped


def test_dat_client_rejects_non_allowlisted_host():
    from backend_services.dat_noaa.client import DATClient

    with pytest.raises(ValueError, match="not in the allow-list"):
        DATClient(base_url="https://example.com/arcgis")


def test_domain_clip_is_fail_closed_for_points_and_malformed_features():
    from shapely.geometry import Polygon
    from backend_api.services.damage_service import _feature_in_domain

    bounds = {"west": -98.0, "east": -97.0, "south": 35.0, "north": 36.0}
    geometry = Polygon([(-98, 35), (-97, 35), (-97, 36), (-98, 36), (-98, 35)])
    assert _feature_in_domain(_feature(1, lon=-97.5), bounds, geometry) is True
    assert _feature_in_domain(_feature(2, lon=-96.5), bounds, geometry) is False
    assert _feature_in_domain({"type": "Feature", "geometry": None, "properties": {}}, bounds, geometry) is False


@pytest.mark.api
def test_corrupt_index_self_heals_from_immutable_snapshot(temp_project_dir):
    from backend_api.services.damage_service import DamageService

    snapshot_id = "dat_20260630T120000_aaaaaa"
    _seed_snapshot(DamageService, PROJECT_KEY, snapshot_id, [_feature(1)])
    (temp_project_dir / "damage" / "index.json").write_text("{broken", encoding="utf-8")

    snapshots = DamageService.list_snapshots(PROJECT_KEY)
    assert [entry["snapshot_id"] for entry in snapshots] == [snapshot_id]
    assert DamageService.get_active_snapshot_id(PROJECT_KEY) == snapshot_id


def test_dat_query_enforces_feature_cap_and_marks_truncation():
    from backend_services.dat_noaa.client import DATClient

    class Response:
        status_code = 200
        content = b"json"
        text = ""

        def raise_for_status(self):
            return None

        def json(self):
            return {"features": [_feature(i) for i in range(1, 6)], "exceededTransferLimit": True}

    class Session:
        headers = {}

        def get(self, *args, **kwargs):
            return Response()

    dat = DATClient(max_retries=1)
    dat.session = Session()
    result = dat.query_features(0, bbox=(-98, 35, -97, 36), max_features=3)
    assert len(result["features"]) == 3
    assert result["truncated"] is True
