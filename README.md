# TweetMapper

TweetMapper collects weather-related tweets inside an executed geographic
domain, displays them alongside archived weather evidence, and exports the
project for analysis. Normal operation uses the web app; Docker supplies Python,
Node, and the geospatial/radar dependencies.

## Start here

Install Python 3.9 or newer, then run the setup assistant from the repository root:

```bash
python3 setup.py
```

Choose local Docker, provision a new EC2 host, or configure an existing EC2 host.
The assistant guides configuration and shows the deployment plan before applying
changes. See [Setup](docs/SETUP.md) for prerequisites, access options and configuration.

For local Docker, start the Docker engine (Docker Desktop on macOS). The app opens at
**<http://localhost:9000>**. The first build downloads dependencies and can take
several minutes; subsequent builds reuse cached layers. The provider key is needed
for tweet collection. Keep credentials private and out of Git.

Verify startup when needed:

```bash
python3 setup.py --action status
curl http://localhost:9000/health
```

Both containers should be `healthy`. The health JSON should report `status: "ok"`
and `twitter_api_configured: true` for collection use. A placeholder key permits
the rest of the app to open with `status: "degraded"`; it cannot collect tweets.
Health reports configuration, while a collection also verifies provider access.
The setup profile exposes the frontend on loopback and leaves the backend
unpublished.

Future maintenance guidance is visible at the repository root:
[AGENTS.md](AGENTS.md) describes architecture, constraints and checks;
[CLAUDE.md](CLAUDE.md) provides the application context for Claude-based tools.

For manual configuration, copy `.env.example` to `.env`, set a strong random
`FLASK_SECRET_KEY` and your `TWITTERAPIIO_KEY`, then start both services:

```bash
docker compose --env-file .env -f docker/docker-compose.yml up -d --build --wait --wait-timeout 180
```

That Compose profile also exposes backend health at <http://localhost:5001/health>.
Use the same Compose file for its stop/status/log commands. Keep the setup
script's generated profile and a manually managed profile separate.

For routine maintenance, `make up`, `make down` (or `make clean`), and `make logs`
operate the installation saved in `.tweetmapper/settings.json`. Select another
saved installation with `SETUP_CONFIG=/path/to/settings.json`. Start and stop
actions check active work; start also acquires the maintenance hold before
recreating services. Run `make setup` first to adopt an existing manually
managed installation. `make build` only builds images, and `make test-docker`
tests disposable containers without recreating the running application.

GeoServer is optional. Configure `GEOSERVER_URL`,
`GEOSERVER_USER`, and `GEOSERVER_PASSWORD` when publishing is needed. Workspace
and datastore settings are in `.env.example`. The **Publish** buttons are already
implemented; the GeoServer account needs workspace write permission and GeoPackage
support. File downloads work independently.

For EC2, [AWS Secrets Manager and gateway-only identity](docs/SECRETS_MANAGER.md)
provides a metadata-only runtime profile and least-privilege IAM examples under
`deploy/aws/`. Credentials load at backend startup through the instance role;
explicit gateway identity mode can run without a Flask signing key. The local
environment workflow above remains supported. Configure the secret, instance
role and trusted gateway before selecting that profile.

## Normal workflow

### Team workspace and unattended collection

The workspace supports up to ten analysts working in shared or separate
projects. **Team** shows identity and project ownership; the owner acquires an
editing lease before changing shared settings. Saved revisions reject stale
writes. Annotation layers and saved map views belong to individual analysts;
publishing project defaults is an explicit owner action. Existing projects
without an owner must be claimed before shared changes.
See [Team operation and shared-project safety](docs/TEAM_OPERATIONS.md) for
identity setup, leases, annotation history, review assignments and recovery.

**Operations** shows shared jobs, creators, disk capacity, provider usage, and
work that needs recovery. API rate allowances are per analyst, so teammates
behind the same network do not consume one another's allowance. Provider
requests still share the account-wide budget.

**Autopilot** follows verified tornado activity inside polygon areas of interest:
tornado watches, warnings, tornado-watch discussions and fresh tornado reports.
Activity can extend a configurable quiet period, while a hard runtime and budgets
remain fixed. New policies default to a one-hour quiet period and 12-hour hard
maximum, both editable. Optional Day 1/Day 2 outlook triggers retain independent
probability thresholds. Policies start disabled; previews never collect tweets.
See [Tornado Autopilot](docs/AUTOPILOT.md) for trigger,
queue, accounting, pause, and recovery behavior. Internal-domain deployments
should configure the trusted identity header and administrator actors documented
in `.env.example` before analysts claim projects.

### 1. Create a project and execute its domain

1. Create or open a project, then open **Domain Selection**.
2. Upload a domain file. Supported inputs are `.kmz`, `.kml`, `.geojson`, `.json`,
   and shapefile/SPC KML `.zip` bundles. A shapefile ZIP must contain its `.shp`,
   `.shx`, `.dbf`, and a declared CRS (`.prj`). GeoJSON uses WGS84 longitude/latitude.
3. Check the intended layers. The checkboxes determine the collection area.
4. Choose **Archive** or **Realtime** and set the event window. Date/time fields
   use your browser's local timezone; requests and saved collection times use UTC.
5. **Save Layers** saves a draft. **Save Config** saves the mode/window. Neither
   action executes a draft.
6. Click **Execute Domain** and confirm. The server records execution, and the
   banner changes to **Domain Active**. Collection and new DAT/radar/warning
   requests require this executed domain.

The UI locks executed geometry. Create another project to use a different domain.
**Save Config** can update the window/mode without changing executed geometry.
If a selection is changed through another client/API, execution is invalidated
and the changed selection must be executed before collecting again.

KML imports preserve polygon holes and multiple geometries. Invalid coordinates,
self-intersecting polygons, incomplete archives, or shapefiles without a declared
CRS are rejected instead of silently changing the area. SPC outlook ZIPs prefer
`.nolyr` variants over `.lyr` siblings and timestamped files over alias duplicates.
Some SPC products legitimately use `Unnamed Placemark` labels.

### 2. Collect tweets

Open **Tweet Controls** after execution and allow the initial project/job checks
to finish before starting.

| Control | Behavior |
| --- | --- |
| Guided | Builds a query from preset categories; photos or videos are required. |
| Advanced | Builds a query from manually entered hashtags, search terms, and location keywords; media filtering is optional. |
| Raw Query | Uses your advanced query, with the selected search window applied by the backend; the query must be nonempty. Media filtering is optional. |
| Min Likes / verified / blocked users | Collection filters; rejected records remain in the normalized raw evidence when fetched. |
| Severe weather relevance only | Applies the extra relevance filter only when enabled. |
| Max Fetched Tweets | Caps unique raw records accepted for the entire collection/session (`max_results`), before location and content filters. It is not a target count of plotted markers. |

**Archive** searches the selected historical window once. Start/end must be in
the past and end must follow start. With no explicit end, the archive-window
setting supplies it, capped at now. The default server permits at most 31 days
and 5,000 results per collection. Archive projects can run multiple collections;
the collection list selects which saved result is active.

**Realtime** monitors new posts. It stops on **Stop**, the result limit, an optional
future end time, or a server lifetime/idle limit. It does not backfill the entire
historical start-to-now interval; use Archive for that. If WebSocket access is
unavailable, the UI confirms that streaming stopped and falls back to near-real-time
polling using the same query, domain, result cap, and explicit deadline. Validation
errors and an already-active session do not trigger a second collection.
The selected start is a lower time boundary for both delivery paths; polling's
recent lookback is limited by that boundary.

The default polling interval is 45 seconds with a 180-second lookback and a
30-minute lifetime. WebSocket sessions have a 24-hour lifetime and a 10-minute
idle limit by default. Settings and server ceilings are listed in `.env.example`.
The provider permits one active WebSocket per API key. After a realtime collection
has been saved, its form becomes read-only; use a new project for another realtime
session. Saved collection switching remains available.

Click **Stop** and wait for saving/finalization before closing the browser,
deleting the project, restarting the app, or backing it up. Temporary previews
are replaced by the persisted collection once finalization finishes. Cancellation
retains partial results when they can be saved. Failed polling windows are retried;
partial/error messages distinguish interrupted work from a successful empty search.

### 3. Review the map and saved evidence

- **Raw** records are normalized fetched tweets; **filtered** records passed the
  collection filters. The server enforces the executed polygon, including holes
  and boundaries, rather than trusting client-supplied bounds.
- Tweets without usable coordinates are retained in raw evidence but cannot plot.
  **Exact** includes explicit tweet coordinates and coordinate pairs extracted
  from text. **Approximate** includes place bounding-box centers and supported
  city/state names; these describe the coordinate source, not the author's GPS.
- A successful search can produce zero mapped tweets. Inspect raw/filtered counts
  and drop reasons before tightening filters. Start with Min Likes `0` and the
  extra severe-weather filter off when investigating low counts.
- Map filters affect display and saved view exports. Click **Save my view** to persist
  the viewport, basemap, visibility, and filters. This preserves the stored raw and
  filtered collection records.
- **Annotate** draws, edits, drags, and removes user annotations; click **Done** to
  finish. Domain and observation layers stay protected from annotation tools.
- Location uses browser permission. Fullscreen, measurement, zoom, basemap, layer,
  and opacity controls are available on the map.

Example raw query:

```text
("tornado damage" OR "hail damage" OR #okwx) (Norman OR Moore OR "Oklahoma City")
```

### 4. Add weather context

- **Damage (DAT)** → **Sync DAT** creates a frozen NOAA damage snapshot. Review
  points, paths, areas, EF and attribute filters, selection, table, and export
  controls. Auto-refresh is an explicit per-browser opt-in; snapshot history stays
  available for review. Truncation and failed freshness checks are shown.
  For box selection, click the square control at the map's bottom right, then
  Shift-drag. Use **Export selected** or **Clear** in the DAT panel; individual
  point popups also offer selection for export.
- **Radar (Post-event)** uses the project's bounded event window. Select a site
  and fields, then **Render radar loop**. Once rendered, use playback, scrub,
  speed, field, opacity, history, and **Export radar loop** controls. Defaults cap
  a request at six hours and 120 frames; inspect the displayed effective window.
- **Warnings** shows archived tornado, severe-thunderstorm, and flash-flood warning
  polygons for the project window. It is historical context, not an active-alert
  subscription.

New provider requests require execution. Previously saved DAT snapshots and radar
loops remain readable/exportable when a provider check fails or a domain is a draft.

### 5. Export and inspect logs

Use **Manifest** for domain GeoJSON/JSON/KML/KMZ downloads, tweet exports, saved
collection publication, operational logs, and **Download Bundle**. Shapefile ZIP
is an input format; the legacy Shapefile export API returns an explicit unsupported
response. There is no Shapefile export button.

The project bundle includes the current domain and original uploads, every retained
tweet collection's normalized raw/filtered JSONL and metadata, GIS-friendly exports,
saved map state and annotations, retained DAT snapshots and rendered radar loops,
and audit logs. The saved view is also exported as `map/visible_tweets.geojson`.
Tweet media remains referenced by URL; external media and raw NEXRAD objects are
not bundled. Optional size-capped DAT survey photo downloads can be included.

Use **Operational Logs** for action/error counts, **Errors only**, and ZIP/JSONL
downloads. Default audit retention is 30 days or 50 MB per project.

## Storage and retention

The named volume mounted at `/data` holds projects, uploads, and the archive mirror.
Keep it when stopping/rebuilding. The defaults retain up to 50 tweet collections
per project (oldest collections are pruned when adding another), with
a 10,000-record storage cap per collection. Normal collection requests have a lower
5,000-result server ceiling. DAT snapshots are unlimited by default; rendered radar
history retains up to 12 loops per project.

Download bundles for analysis/sharing. Use the complete-volume backup workflow for
deployment recovery: [Storage backups and recovery](docs/STORAGE_BACKUP.md).
The runbook covers scheduled/off-host copies and verified restore/rollback drills.
Backups and restarts interrupt unfinished jobs, so stop and wait for saved results first.

## Stop, restart, and logs

```bash
python3 setup.py --action stop
python3 setup.py --action start
python3 setup.py --action logs
```

These commands use the saved setup configuration. Stop active work and wait for
finalization before stopping the application. See [Setup](docs/SETUP.md#routine-commands)
for alternate settings files and AWS host commands.

## Development checks

Docker supplies the application's Python/Node environment. For native source checks,
prepare Python 3.11 and frontend dependencies, then run the checks. These examples
use a Bash-compatible shell from the repository root:

```bash
python3.11 -m venv .venv
. .venv/bin/activate
python -m pip install -r backend_api/requirements-dev.txt
(cd frontend_ui/react-ui && npm ci --legacy-peer-deps)
make verify
```

This runs backend/frontend tests, TypeScript checking, and safe operations regressions.
CI also checks the installer on Python 3.9, lints CloudFormation across supported
partitions, and verifies credential formatting in disposable Docker containers.
`make test-docker` also builds both images and verifies fresh backend startup,
native dependencies, stable analyst identity, graceful stop, and frontend recovery
after a backend address change. It uses only disposable containers/tmpfs data and
an internal test network, with no published ports, real app volume, or provider access.
`PYTHON=/path/to/python` selects a development interpreter. Operations checks use fake
Docker volumes; Compose parsing uses the Docker CLI. Real restore drills use isolated
volumes as described in the storage runbook. CI also builds both Docker images.

After changing application behavior, check project creation/direct URLs, draft/execute/config reloads,
archive/realtime stop and partial-result handling, collection switching, map saving,
annotations, weather controls, downloads/logs, and project deletion in the running app.
Use temporary projects and remove them afterward. Live collection can consume provider
credits. Test GeoServer publication only against an explicitly configured workspace.

- [Setup](docs/SETUP.md)
- [Troubleshooting](docs/TroubleShooting.MD)
- [Deployment and CI/CD](docs/DEPLOYMENT.md)
- [EC2 and Traefik configuration](docs/DEPLOY_EC2_GEOSERVER.md)
- [AWS secrets and gateway identity](docs/SECRETS_MANAGER.md)
- [Deployment map, radar and DAT](docs/MAP_RADAR_DAT.md)
- [Frontend development](frontend_ui/react-ui/README.md)
