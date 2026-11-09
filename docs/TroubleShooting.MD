# TweetMapper Troubleshooting

Run local commands below from the repository root. EC2 uses the standalone
`docker/docker-compose.ec2.yml` and external env file described in
[DEPLOYMENT.md](DEPLOYMENT.md). Preserve the existing internal-domain access
configuration when diagnosing deployment routing.

## Start with service health

```bash
docker compose --env-file .env -f docker/docker-compose.yml ps
curl -fsS http://localhost:5001/health
docker compose --env-file .env -f docker/docker-compose.yml logs --tail=100 tweetmapper-backend
docker compose --env-file .env -f docker/docker-compose.yml logs --tail=100 tweetmapper-frontend
```

The local UI is `http://localhost:9000`; the direct backend health port is
`5001`. `/health` through the frontend reports the same backend health.

`twitter_api_configured: false` or `status: degraded` means the key is missing or
still a recognized placeholder. A true configuration flag does not authenticate
against twitterapi.io or verify account credit. Check upstream errors for those
cases. GeoServer is optional and is not tested by this health endpoint.

If startup fails, confirm Docker is running, ports 9000/5001 are available, and
`.env` contains a generated `FLASK_SECRET_KEY`. Review errors before rebuilding:

```bash
docker compose --env-file .env -f docker/docker-compose.yml up -d --build --wait
```

Finish active jobs before a rebuild/restart. Applying changed env settings
requires recreating the affected container; `docker compose restart` alone does
not load new env values. Stop commands preserve the named data volume; avoid
`down -v`.

## Saved domain, execution, and collection dates

Saving selected layers creates a draft. **Execute Domain** validates and commits
the selected geometry and collection configuration, then records a server-side
execution timestamp. Tweet collection requires that executed state. A cached
browser draft or an uploaded file alone does not enable collection.

Changes to selected geometry invalidate execution and require another Execute.
Saving configuration for unchanged geometry preserves execution and persists the
configuration to the backend. Reopen the project to confirm the same selection,
time window, and execution state after a save. A failed save must be resolved
before starting collection; local editor changes are not proof of persistence.

Date/time inputs use the browser's local time and are sent as UTC timestamps.
Start time must be valid and not in the future. If an end time is supplied it
must follow the start; archive end times cannot be in the future, and realtime
end times must still be in the future. Archive requests respect their selected
window and the server's maximum window (31 days by default). A stale realtime
end time must be updated or cleared before another run.

Realtime starts collecting current delivery/search results; use archive mode
for historical backfill. Realtime stops at its configured result/end/lifetime
limits, or when explicitly stopped. REST polling fallback defaults to a
45-second interval, a 180-second overlapping search window, and a 30-minute
maximum lifetime; these have server-side bounds and may be configured by the
operator.

## Domain uploads fail or show the wrong selection

Supported inputs are `.kmz`, `.kml`, `.geojson`, `.json`, shapefile `.zip`, and
SPC KML ZIP bundles. Shapefiles need their `.shx`, `.dbf`, and declared coordinate
reference system (`.prj`); known source projections are converted to WGS84.
GeoJSON must use WGS84 longitude/latitude.

Malformed geometry, nonfinite/out-of-range coordinates, invalid polygon rings,
and partially unreadable multi-file archives are rejected. This prevents an
invalid polygon from silently becoming its bounding rectangle or a damaged
bundle from silently losing part of the domain. Fix/re-export the source file
and retry. A failed same-name upload preserves the previously accepted file.

KML polygons retain holes and multiple geometry members. KMZ parsing prefers
`doc.kml`, including case variants, over an auxiliary KML entry. SPC bundles
prefer `.nolyr` members and timestamped issuances over duplicate aliases.
`Unnamed Placemark` can be a valid source label; review geometry and checked
layers rather than treating that label alone as a parse failure.

Confirm the intended layers are checked before Execute. Collection uses the
stored selected domain, including polygon holes and disjoint areas, with
boundary points included. Changing only map visibility does not redefine an
already executed collection area.

## No tweets, too few tweets, or a blank map

1. Confirm the key is configured in `.env`, without posting its value in logs or
   screenshots. Upstream 401/403 responses require checking the key/permissions;
   429 responses require waiting or reducing request frequency.
2. Confirm the project has an executed domain and the expected date window.
3. Start with Guided mode, Min Likes 0, Verified Only off, and Severe Weather
   Only off. Guided presets require media; text-only results are excluded when
   a preset/media requirement is selected.
4. Broaden hashtags/terms/location keywords or the domain as appropriate.
   Raw Query requires nonempty provider query syntax; group alternatives, for
   example `("tornado damage" OR #okwx) (Norman OR Moore)`.
5. Inspect raw/filtered counts and filter-drop counters. A successful query can
   legitimately produce zero filtered records when all results fail filters.
6. Check the active collection and map filters. Exact and Approximate locations
   display by default; records without usable coordinates cannot plot. An
   inferred location is not GPS evidence.

Raw Query controls the search expression, while time, domain, and local filters
still apply. The backend derives the project domain itself; client-supplied
bounds do not override it. Server ceilings bound result counts, query sizes,
rates, and archive windows.

Realtime preview can precede completion. REST job preview is
`GET /api/jobs/{project_key}/{job_id}/preview`; after completion, reload the
persisted collection as the source of truth. Dedupe, final filtering, and storage
limits can make final counts differ from a temporary preview.

Historical collection files remain unchanged when the domain changes, while
display reads are clipped to the current domain. Map/view filters can reduce
visible counts further. Collection exports retain stored evidence; a bundle's
`map/visible_tweets.geojson` represents the saved map view, and its collection
JSONL files preserve the retained raw/filtered records.

## Streaming unavailable, another session active, or viewer capacity reached

Realtime first attempts the twitterapi.io WebSocket. Filter-rule/handshake
permission failures can fall back to near-real-time REST polling. The provider
allows one socket per API key, so another project/deployment/client using that
key can prevent a second stream. A session conflict does not justify starting
more tabs or changing worker count.

The default server runs one Gunicorn worker with 16 threads. SSE viewers are
limited to ten, leaving six threads for API/health/stop requests. At least four
request threads are always reserved by the capacity calculation. The
effective cap is `min(STREAMING_MAX_SUBSCRIBERS_PER_SESSION,
max(0, GUNICORN_THREADS - 4))`. Additional viewers receive a capacity error;
close unused viewers or use the available polling workflow. Fewer than five
threads disables SSE readers. Keep one worker because streaming state is
process-local.

Normal stop removes the temporary `tweetmapper_*` provider rule. If the process
was force-killed, inspect the provider dashboard for an orphan rule/connection
before retrying. Allow the provider to release a disconnected socket. Streams
without viewers are reaped after 10 minutes by default; the default maximum
socket session lifetime is 24 hours. These are separate from polling lifetime
and the selected realtime end time.

## Cancelled, partial, failed, or apparently stuck collections

Cancellation is cooperative. A request already in flight can finish before the
worker drains; available raw records are filtered and finalized where possible.
Wait for that finalization before starting another collection, deleting the
project, or taking a backup. The app rejects conflicting collection starts and
project deletion while work remains active.

Pending work may be waiting in the durable queue while the eight global worker
slots (or the single radar-render slot) are busy. The queue holds up to 128
pending intents. A full queue returns a capacity error; waiting for a worker is
normal and does not require repeatedly resubmitting the request.
If Operations reports a storage-restore execution hold, review restored queue
entries and provider outcomes using [STORAGE_BACKUP.md](STORAGE_BACKUP.md)
before the explicit resume command. A restart does not clear that hold.

An archive run has a five-minute collection timeout. Upstream errors/timeouts
can return or save partial results with an explicit error. Inspect the job
result, persisted collection ID, counts, and Operational Logs before retrying.
A failed or cancelled label does not prove that no evidence was saved. Storage
or result limits can also truncate a run; check metadata warnings and use
smaller windows/queries for subsequent collections.

If progress appears stuck, inspect Jobs and backend logs, cancel once, and wait
for the worker to exit. An orphaned job after restart is marked interrupted;
already-dispatched work does not resume automatically when its provider outcome
is uncertain. Never-dispatched durable queue entries can resume after restart.
A backend restart is a recovery
step after reviewing available results, not a way to preserve an active run.

Completed collections are limited to 50 per project and 10,000 retained tweets
per collection; the oldest collection is pruned when a new committed collection
exceeds the collection cap. Export or back up evidence needed beyond that
retention. Filtered records always have matching retained raw evidence.

## HTTP 429 or slow/unresponsive requests

Close duplicate polling/viewer tabs and reduce rapid repeated actions. Rate
limits apply per analyst identity. Provider request budgets remain shared across
the account. With a reverse proxy, ensure
`TRUSTED_PROXY_COUNT` matches the actual trusted proxy path. The provided local
nginx and EC2 Traefik paths use one hop. Native direct access uses zero hops.
Changing the proxy setting requires applying the new container environment.

Frontend API requests have a 30-second timeout by default, and downloads use a
five-minute timeout. Check browser Network/Console output and backend health
before retrying an operation. Reload the project after saving work. Avoid
clearing all browser storage as a first step: it can discard unsaved drafts and
preferences.

## GeoServer publishing is unavailable

GeoServer publishing is optional. Project creation, collection, maps, and local
downloads work without it. To enable publishing, set
all three of `GEOSERVER_URL`, `GEOSERVER_USER`, and `GEOSERVER_PASSWORD` in the
runtime env file and recreate the backend. The URL is the GeoServer service
root, for example `https://geoserver.disasterimaging.com/geoserver`, rather than
the TweetMapper app path.

Publishing uses the `file.gpkg` REST endpoint with one datastore per layer.
Confirm GeoPackage support and workspace write permission, then publish a small
collection and inspect the live layer. A local download or healthy TweetMapper
status does not verify GeoServer connectivity. See [DEPLOYMENT.md](DEPLOYMENT.md).

## DAT revisions and radar interpretation

DAT object IDs can remain unchanged while survey attributes or photo metadata
change. Status checks share a cache across viewers and periodically compare
content (five minutes by default), including attachment metadata. Bounded or
failed comparisons are shown as incomplete; they do not establish that the
source is unchanged. A photo replaced with identical exposed metadata cannot
be detected without fetching/hashing its binary, which freshness checks avoid.
Sync creates a personal candidate; reviewing or syncing does not promote the
shared default. Shared promotion requires the project owner/maintainer's current
revision and editing lease. Original NOAA source fields and preliminary/revision
information stay frozen in the snapshot/export; analyst notes remain separate.

Radar Preview renders have a maximum image side of 1000 pixels; Analysis uses
2000. Both retain the loop's frame/time limits. Choose a tilt from 0 to 20 degrees
and remember that image quality changes raster pixels, not the source radar's
measurement resolution. Inspect the actual per-field sweep angle: split cuts or
missing moments may require a nearby/fallback sweep. The selected sweep's actual
acquisition interval is separate from the archive volume's start time: SAILS
low-level rescans can occur minutes into a volume, and different moments can use
different sweeps. Images use explicit radar-gate boundaries projected to the
map's Web Mercator coordinates; masked/invalid measurements stay transparent.
Velocity badges distinguish raw, dealiased, and
raw fallback after failed processing. Colors use a fixed physical scale across
the loop and the same stepped legend even when the scan Nyquist velocity changes;
values beyond the displayed scale use its endpoint colors.

## Missing collections, stale manifest, or disk growth

Check available space and inspect the collection directories:

```bash
docker exec tweetmapper-backend df -h /data
docker exec tweetmapper-backend ls /data/projects/PROJECT_KEY/tweets/collections/
```

A missing/corrupt collection index is rebuilt from on-disk collection metadata;
reload the project first. Do not delete the index, collection directories, or
manifest as a troubleshooting shortcut, and do not re-collect merely to rebuild
the registry. If the display remains inconsistent, take a verified backup and
inspect the saved metadata/logs before a repair. Failed replacement saves at
the collection cap preserve prior evidence.

Use the maintenance workflow for storage changes. Docker `exec` defaults to root,
and root-created private JSON files can become unreadable to the app. For an
authorized manual write, use the application identity, for example
`docker exec --user 10001:10001 tweetmapper-backend ...`, and avoid root-owned
artifacts in `/data`. Container startup repairs data ownership, but finish or
stop jobs and wait for finalization before restarting to apply that repair.

In-progress raw files may belong to a worker still draining after cancellation.
Do not remove them based only on the UI status. Startup marks interrupted raw
collections for explicit recovery; it does not discard that evidence. Review the
recovery panel and finalize available rows deliberately instead of repeating a
paid search. Preserve a backup first when investigating an interrupted collection. See
[STORAGE_BACKUP.md](STORAGE_BACKUP.md) for volume recovery and off-host copies.

## Information to capture for the maintainer

Capture the time, project key, job/collection ID, exact action, health JSON, and
relevant backend/frontend logs. The Manifest tab's Operational Logs can export
a project-scoped ZIP or JSONL; include that with browser Console/Network errors
when relevant. Remove credentials before sharing anything. Preserve the data
volume and a verified backup while investigating a reproducible failure.
