# TweetMapper — Future Maintenance Guide

This is visible repository guidance for future maintainers and coding agents.
Read this file before changing application behavior or deployment tooling.

## Application overview

TweetMapper collects weather-related posts from twitterapi.io within an executed
geographic domain. Analysts review saved collections alongside NOAA Damage
Assessment Toolkit (DAT) surveys, archived NEXRAD radar, archived warnings, and
their annotations. Projects export lossless source records and GIS-friendly
analysis files. Tornado Autopilot can start bounded collection from verified SPC
and NWS tornado signals inside configured areas of interest.

The deployment is designed for at most ten analysts, sharing projects or working
separately, on one application instance. The surrounding internal gateway
provides access control; stable analyst identity supports ownership and editing.

## Repository map

| Path | Responsibility |
| --- | --- |
| `setup.py` | Standard-library interactive local/EC2 setup, terminal branding, private configuration, routine deployment actions |
| `backend_api/app.py` | Flask application factory and service registration |
| `backend_api/routes/` | HTTP API, team operations, collections, jobs, exports, DAT, radar, warnings and automation |
| `backend_api/services/` | Durable jobs, collection orchestration, identity, SQLite control store, evidence and export snapshots |
| `backend_api/utils/` | Geometry/time validation, file locks, retention, bounded caches and execution holds |
| `backend_services/twitter_api_io_v2/` | Provider queries, streaming, polling and text geolocation |
| `backend_services/dat_noaa/` | Official DAT feature/photo client and bounded paging |
| `backend_services/nexrad/` | Archived Level II discovery, moment decoding, rendering and provenance |
| `backend_services/geoserver/` | Optional GeoPackage publication |
| `frontend_ui/react-ui/src/` | React/TypeScript application, Leaflet map, project workflows and analyst workspace |
| `docker/` | Production images and manually managed Compose profiles |
| `deploy/aws/` | CloudFormation, IAM and Secrets Manager examples |
| `scripts/` | Storage recovery, validation and isolated Docker checks |
| `tests/` | Backend, provider, installer and infrastructure regressions |
| `docs/` | Setup, operations, recovery and data interpretation references |

## Behavioral constraints

- Keep one Gunicorn worker. Streaming registries and dispatch coordination have
  process-local components; additional workers require an architecture change.
- Keep analyst views, evidence pins and annotation layers personal. Shared
  settings/default publication require ownership, an editing lease and a current
  revision. Preserve stale-write rejection and recoverable local drafts.
- Preserve saved source records. DAT review notes/assignments are separate from
  NOAA attributes. DAT snapshots and rendered radar loops carry immutable source
  context and acquisition/processing metadata.
- Distinguish source failures, incomplete results and unknown metadata from a
  verified empty result. Preserve polygon holes and finite coordinate validation.
- Radar volume start and individual sweep acquisition times differ. Warning
  polygons are whole-window context, not frame-synchronized evidence.
- Preserve native render reuse and its versioned request identity. Display tile
  changes use a separate version and must not force another meteorological
  render. Tile caches are rebuildable derivatives; keep them out of immutable
  export captures. Normal product selection exits comparison without rendering.
- Autopilot is **tornado only**. Other weather terms remain available for manual
  collection, but must not become autonomous hazard triggers.
- Provider reservations, usage receipts, stream-rule ownership and uncertain-run
  handling prevent duplicate spending. Never automatically replay uncertain paid
  work or resume a restore hold without reconciliation.
- Scope delayed UI responses to the current project, collection and user intent.
  Historical reads must not overwrite a newer selection or live preview.

## Setup and storage rules

- Preserve existing Docker project/volume names and the effective browser signing
  key during setup or identity migration. Never substitute a fresh empty volume
  for an existing installation.
- The named `/data` volume stores projects, uploads, raw evidence and the team/
  automation SQLite WAL database. A project bundle is not a complete-volume backup.
- Installer recreation must reject active work and use an execution admission
  hold. Preserve unrelated restore holds. Do not use the stopping backup command
  as an unannounced readiness check.
- AWS runtime secrets use Secrets Manager through the EC2 role. Keep credential
  payloads out of argv, logs, public settings and source archives. Gateway-only
  identity requires a trusted stable principal header and no Flask signing key.
- Retain the dedicated AWS data disk and its mount checks. Do not reformat a disk
  with existing filesystem signatures or let Docker use an unmounted fallback.
- Preserve an existing gateway's authentication middleware when changing routes.

## Development and verification

Python 3.11 is the backend development target; the standalone installer supports
Python 3.9+. Frontend development uses Node 24. Docker supplies native geospatial
and radar libraries.

```bash
python3.11 -m venv .venv
. .venv/bin/activate
python -m pip install -r backend_api/requirements-dev.txt
(cd frontend_ui/react-ui && npm ci --legacy-peer-deps)
make verify
make test-docker
```

For focused setup changes:

```bash
python3 -m unittest tests.test_setup tests.test_cloudformation_setup tests.test_buildx_setup
TWEETMAPPER_SETUP_REAL_COMPOSE=1 TWEETMAPPER_SETUP_REAL_DOCKER=1 python3 -m unittest tests.test_setup
```

Run checks appropriate to the change, then the required release gates. Use
disposable projects/volumes and controlled provider responses. Close fixture
pages before deleting projects. Parse downloaded export contents, not just their
HTTP status. Keep the original deployment and user data intact during testing.

Do not start paid collections, enable Autopilot, publish to a live GeoServer,
create AWS resources, overwrite remote history, or push without explicit task
authorization. Setup dry runs and infrastructure tests must remain read-only.

## Documentation and publication

Keep ordinary documentation accurate for the final implementation. Avoid session
transcripts or dated audit-result tables in user guides.
Never commit `.env`, `.aws`, `.ssh`, private keys, setup state, user projects,
backups, generated dependencies or credentials. Root `AGENTS.md` and `CLAUDE.md`
are intentionally visible and versioned maintenance context.

Use [Setup](docs/SETUP.md), [Team operations](docs/TEAM_OPERATIONS.md),
[Autopilot](docs/AUTOPILOT.md), [Map/radar/DAT](docs/MAP_RADAR_DAT.md),
[Secrets Manager](docs/SECRETS_MANAGER.md) and
[Storage recovery](docs/STORAGE_BACKUP.md) for detailed contracts.
