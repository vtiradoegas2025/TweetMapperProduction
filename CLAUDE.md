# TweetMapper — Future Maintenance Context for Claude

This visible, versioned file describes the application for future maintenance.
The repository's canonical maintenance rules are in [AGENTS.md](AGENTS.md).
Read them before editing or running deployment actions.

## What the app does

TweetMapper searches and streams weather-related posts within an executed
geographic area. A small analyst team reviews saved tweet collections, NOAA DAT
damage surveys/photos, archived NEXRAD moments, warning polygons and annotations.
It exports source records, GIS files, imagery/provenance and project bundles.
Optional tornado-only Autopilot uses verified outlook/activity signals with
finite deadlines, quotas and durable usage accounting.

Projects may be shared, but map views and working annotation layers belong to
individual analysts. Owner-controlled settings use leases and revision checks.
An existing internal gateway supplies access control and can supply stable user
identity. The app also supports signed browser identities.

## Basic structure

- `setup.py`: the single interactive setup entry, local/AWS options and routine
  start/stop/status/log actions. It uses only the Python standard library.
- `backend_api/`: Flask routes, application services, validation, team control,
  durable queues, provider accounting and export orchestration.
- `backend_services/`: twitterapi.io, NOAA DAT, archived NEXRAD and optional
  GeoServer adapters.
- `frontend_ui/react-ui/`: React/TypeScript UI and Leaflet analysis workspace;
  components, contexts, hooks, API clients and tests live under `src/`.
- `docker/` and `deploy/`: image definitions, manual Compose configurations,
  CloudFormation, secret/IAM examples and backup timer examples.
- `scripts/`, `tests/` and `docs/`: operational tools, regression checks and
  normal setup/operation/recovery documentation.

## Maintenance essentials

The supported topology is one Gunicorn worker and up to ten analysts. Preserve
personal views, stable identities, immutable evidence, explicit shared defaults,
revision conflicts, partial-result recovery and provider request accounting.
Do not add autonomous hail/wind/other-hazard triggers. Do not silently present an
outage as empty data, replace newer UI state with an old response, or replay
uncertain paid requests.

Radar loops are persistent native-render snapshots. The map loads small cached
display tiles for tablet performance; these are derived from saved PNGs, not a
new radar render. Keep native render and display-cache versions separate,
coalesce identical requests, and preserve single-product/comparison intent.

Credentials belong in private runtime configuration or AWS Secrets Manager.
Preserve existing signing keys and exact data-volume names when adopting an
installation. Keep mount guards and restore/execution holds intact. Read the
storage runbook before data migration or recovery.

For source verification, use Python 3.11, Node 24, `make verify` and the isolated
`make test-docker` checks. Installer tests also run on Python 3.9. Use synthetic
fixtures for paid/provider failures and disposable projects for browser checks.
External AWS creation, live collection/publication, GitHub pushes and history
replacement require explicit authorization.

Start with [README.md](README.md), [Setup](docs/SETUP.md),
[Team operations](docs/TEAM_OPERATIONS.md), [Autopilot](docs/AUTOPILOT.md),
[Map/radar/DAT](docs/MAP_RADAR_DAT.md), [Secrets](docs/SECRETS_MANAGER.md),
[Backups](docs/STORAGE_BACKUP.md) and [Deployment](docs/DEPLOYMENT.md).
