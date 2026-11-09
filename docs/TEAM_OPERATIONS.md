# Team operation and shared-project safety

TweetMapper supports a small team using shared and separate projects. Everyone
behind the existing access gateway can review persisted evidence. Analyst
identity controls who can change shared project state, edit an annotation layer,
or stop a job; it does not introduce another login screen.

## Configure analyst identity

For the deployed team, configure `TWEETMAPPER_IDENTITY_HEADER` to the stable user
identity header supplied by the existing authenticated gateway. The gateway
must remove a caller-supplied copy of that header and populate its own value.
Keep the backend reachable only through that trusted path. Missing identities
are rejected when this option is configured.

Configure `TWEETMAPPER_ADMIN_ACTORS` with trusted administrator identities. The
API reports the full actor ID on `GET /api/team/me`; upstream IDs have the form
`upstream:<gateway-principal>`. Administrators may perform an explicit ownership
takeover and stop work created by another analyst. Names and IDs are audit
metadata, not passwords.

For local development, leaving the identity header unset creates a signed
browser analyst identity. Choose a recognizable analyst name in Team settings.
The cookie persists across browser restarts, with a lifetime of 90 days of
inactivity. Preserve
`FLASK_SECRET_KEY` across deployments. Clearing cookies, using another browser
profile, or rotating that key creates a different local analyst identity.
Changing the displayed name does not change the actor ID.

If a local browser identity is lost, an administrator can explicitly take over
the project using the current project revision. Existing annotation layers and
history remain readable; their original author IDs remain intact. Configure
trusted gateway identity and an administrator actor before relying on shared
production ownership. Do not implement recovery by accepting a caller-supplied
actor ID.

## What is personal, and what is shared

| Action | Scope and protection |
| --- | --- |
| Browse a tweet collection, DAT snapshot, radar loop, filters or map position | Personal view, stored per analyst and project |
| Draw or edit an analyst annotation layer | Only that analyst, or an administrator; layer revision required |
| Read teammates' layers, review notes and evidence | Available to the team |
| Edit shared annotations, domain/configuration, project metadata or shared defaults | Project owner/administrator, active editing lease and current revision |
| Publish a project view | Explicit owner action with lease and revision; does not replace teammates' personal views |
| Cancel a collection or stop a stream | Creator or administrator; legacy system work may be stopped by its project owner |
| Write a DAT review note | Analyst's own versioned note; NOAA records are never changed |
| Claim an unassigned DAT review | Any analyst can claim it for themselves |
| Reassign another analyst's DAT review | Project owner/administrator with editing lease; assignment revision required |

Use **Hide workspace status** to remove the workspace bar and **Show workspace
status** in the project navigation to restore it. The browser remembers this
preference separately for each analyst. Restore the bar to use its shared editing
controls; errors remain visible while hidden. Hiding the bar does not release an
editing lease or change permissions.

Saved tweet selections are remembered when chosen and continue loading across
tab navigation. Returning to saved evidence clears preview rows while its read
is pending. Late default, collection and preview responses are ignored after a
newer source choice. Following controls the analyst's displayed source;
creator/admin Stop and Cancel controls end collection work.

New projects belong to their creator. Older projects are unclaimed until someone
explicitly claims responsibility. Merely opening an old project never silently
claims it. A project key is not reused after deletion, so old control history
cannot become another project's history.

An editing lease lasts two minutes by default and is renewed while editing.
It is separate from the short filesystem locks used during writes. A stale
revision is rejected even when the same analyst holds the lease. If someone
else takes over or the lease expires, keep the unsaved local draft, reload the
current shared state, and resolve the difference before saving again.

Pause Autopilot and wait for its queued/running work to finish before taking
over an automatically managed domain. Domain changes are also blocked while
project jobs are using the executed domain.

## Annotation history and DAT review

Each annotation feature has a stable ID. Analysts have separate editable layers,
so one person's autosave cannot replace another person's drawings. Concurrent
tabs editing the same layer receive a revision conflict rather than silently
overwriting the newer version. A shared layer is reserved for owner-controlled
project annotations. Legacy `map_annotations.geojson` data is imported into that
shared layer when the team layer list is first opened.

The history API retains previous layer contents, author and revision metadata.
Restoring an earlier layer version is itself a new revision and requires the
current revision. Deleting a feature can therefore be undone by restoring an
earlier version of its retained layer.

DAT notes and assignments are stored separately from the immutable NOAA
snapshot. Their keys include the project, snapshot, source layer and object ID.
Two analysts may record separate notes on one feature. A review cannot be
silently stolen: reassignment and status changes use their own revision checks.
The original NOAA properties and geometry stay available unchanged.

DAT freshness compares the selected frozen snapshot with bounded NOAA record
and photo-metadata checks. Points inside polygon holes are excluded from the
photo baseline. Source errors or truncated comparisons remain explicitly
unverified. Snapshot diffs report comparison warnings for incomplete evidence
or changed domain/date scopes; a failed photo fetch is not reported as a
confirmed deletion.

## Capacity, queue and maintenance

The default deployment uses one Gunicorn process with 16 request threads and up
to ten SSE viewers. Do not increase the process count while the provider stream
registry remains process-local. One provider WebSocket is supported per account;
following an existing stream does not create another provider connection.

Collection/render jobs use a durable bounded queue. Manual work has priority,
with aging for queued automatic work and global/type limits. Each analyst may
run two jobs at once by default (`MAX_CONCURRENT_JOBS_PER_ACTOR`); additional
work remains queued. The queue has 128 pending slots; a full queue returns an
explicit busy response. A radar render remains globally limited to one job.
Request rate limits use analyst identity, so teammates behind one network
address do not share one allowance. Provider request budgets are a separate
control and are not a guarantee about the provider's invoice.

Personal selections are protected by short-lived artifact pins renewed by
presence heartbeats. Explicitly published selections have durable pins. Active
exports also pin their evidence. Retention can temporarily exceed a nominal
count when necessary to keep held evidence; inspect disk use and choose a
retention policy deliberately.

Pin admission and pruning share a short project retention lock. A selection
validates its artifact before committing the personal view. If pruning wins
first, the stale selection is rejected and the existing view remains intact;
if pin admission wins, pruning keeps the artifact. Evidence reads also create a
bounded read pin, covering the gap between fetching an artifact and saving its
selection. This lock is acquired before project locks or database transactions.

A process interruption preserves in-progress raw tweet evidence and marks it
for review. The Team recovery API can finalize it as a partial, raw-only
collection. It deliberately does not plot those records against a domain that
may have changed. Already-dispatched provider requests with an uncertain outcome
are not automatically repeated after restart. Reconcile the queue and usage
ledger before authorizing another paid attempt.

Startup also reconciles complete DAT snapshots and radar loops that reached
disk before an interrupted index update. It preserves the existing shared
selection and admits no incomplete/corrupt artifact. Temporary partial writes
are reaped after the stale-write interval. Cancelling before publication
discards the unfinished DAT/radar result rather than publishing it afterward.

### Streaming shutdown and rule recovery

Use the supplied Docker stop/restart commands. The backend receives 45 seconds
to stop; Gunicorn allows 35 seconds of graceful shutdown. Its signal hook starts
stream cleanup before waiting for long-lived SSE responses. New execution is
refused during shutdown, sockets are closed, owned provider rules are deleted,
and collected evidence is finalized within a bounded wait. Avoid multiple
Gunicorn workers and overlapping hot reloads for this process-local broker.

Before creating a filter rule, the app durably records a deployment-specific tag
and a fingerprint of the configured API key. Rule IDs are persisted before
activation. After a crash, the worker checks only rules matching this deployment's
recorded tag, rule ID when known, and key fingerprint. It never deletes rules
merely because their names begin with `tweetmapper_`. The provider's rule APIs
are described in its [streaming overview](https://twitterapi.io/blog/twitter-streaming-api).

Cleanup failures remain recorded for retry and block a new stream until
resolved. The stream-start API returns locked status 423 with
`provider_cleanup_pending`, rather than triggering automatic REST fallback.
New paid REST and Autopilot attempts are also held; rule listing/deletion
cleanup remains allowed. A forced kill or provider outage cannot guarantee immediate remote
deletion. Raw evidence remains recoverable. Rules created by older versions
without ownership records, or under a different key, need dashboard review;
finish cleanup before rotating or transferring that key. Recovery is held during
a storage restore until the maintainer reconciles the restored state.

An ambiguous creation without a returned rule ID stays quarantined when its
tag is absent from a listing: the original request could still finish remotely.
Inspect local ownership records without printing or fetching any API key. This
also works when Secrets Manager populated only the running worker's environment:

```bash
docker compose --env-file .env -f docker/docker-compose.yml exec -T tweetmapper-backend python - <<'PY'
from backend_api.services.control_store import db
with db() as connection:
    exists = connection.execute("SELECT 1 FROM sqlite_master WHERE name='stream_owned_rules'").fetchone()
    rows = [dict(row) for row in connection.execute("SELECT tag,rule_id,state,last_error FROM stream_owned_rules WHERE state<>'deleted'")] if exists else []
print(rows)
PY
```

Only after confirming the rule is absent in the provider dashboard and that no
creation is still in flight, acknowledge its exact quarantined tag:

```bash
docker compose --env-file .env -f docker/docker-compose.yml exec -e OWNED_RULE_TAG=replace-with-verified-tag tweetmapper-backend python -c 'import os; from backend_api.services.stream_rule_service import acknowledge_absent; print(acknowledge_absent(os.environ["OWNED_RULE_TAG"], confirmed=True))'
```

This acknowledgement changes only local recovery metadata. It does not delete a
remote rule and must not substitute for verifying the provider-side outcome.

Restore operations leave an execution hold until a maintainer explicitly
reconciles restored work and acknowledges resume. Reads and evidence review
remain available; paid execution is blocked. See [storage backup and restore
operations](STORAGE_BACKUP.md).

## Export consistency

Project bundles and combined DAT exports capture a project revision before
packaging. Mutable metadata is copied and immutable evidence is linked into an
isolated snapshot while short locks are held. Packaging and optional attachment
downloads then operate on that capture. At most two exports are prepared at
once; additional requests receive a retryable busy response.

Bundles include `team/project_control.json`, analyst layers, layer/action
history, review notes, review assignments, the exporting analyst's own view and
`team/snapshot.json`. They do not include other analysts' private views or lease
tokens. The GIS-friendly merged annotations remain under `map/` as well. An
export does not change another analyst's view or apply a new shared DAT/radar
selection.

A project with personal DAT snapshots can be bundled before its owner publishes
a shared default. Those snapshots remain under `damage/snapshots/` with a null
shared active ID; exporting them does not promote a default.

Radar uses the historical event window. An Archive start without an explicit
end derives its end from `archive_window_days`, capped at the current time.
Realtime events need an explicit historical end for post-event radar. Requested
windows longer than six hours are limited to the initial six hours by default;
shorter than thirty minutes are expanded to find available scans. Candidate
responses and frozen loop manifests retain both requested and actual bounds,
with `truncated`/`expanded` flags. These loops do not represent an entire
multi-day archive event.

GeoServer publication is an owner-controlled shared mutation too. It requires
the editing lease and revision before a remote client is created. Remote layer
names include a project namespace so one project's custom publication name
cannot overwrite another project's backing store. Live GeoServer setup and
publication requires its own configured service account and workspace permissions.

## API contract for maintainers

- `GET/PATCH /api/team/me`: current actor and local display name.
- `GET /api/team/projects/<key>/state`: owner, shared revision, lease, published
  view and recent presence. Responses include an ETag.
- `POST .../claim`: explicit claim; administrator takeover requires
  `takeover: true` and the current revision.
- `POST/DELETE .../lease`: acquire/renew/release. Send the token in
  `X-Project-Lease`; the holder receives `token`, `expires_at` and `fence`.
- `GET/PUT .../view`: personal view; optional `If-Match` protects another tab's
  personal view changes.
- `GET/POST .../layers`, `GET/PUT/DELETE .../layers/<id>`: readable analyst layers,
  owner-controlled writes. `If-Match` is mandatory for existing-layer writes.
- `POST .../layers/<id>/restore`: restore `history_id`, using the current layer
  revision and any required shared editing lease.
- `GET .../history`, `POST .../presence`: revision history and a bounded presence
  heartbeat containing `tab_id`.
- `POST .../publish`: explicit shared view publication.
- `GET .../notes`, `PUT .../notes/<snapshot>/<layer>/<objectid>`: personal review
  notes with `If-Match: "0"` for first creation.
- `GET .../assignments`, `PUT .../assignments/<snapshot>/<layer>/<objectid>`:
  shared review assignments with independent revision checks.
- `GET .../recovery`, `POST .../recovery/<job_id>/finalize`: preserved interrupted
  evidence and explicit raw-only recovery.

Shared mutations require `If-Match: "<project revision>"` and an active lease.
Successful shared writes return `X-Project-Revision`; consume it before the next
write. Layer, personal-view, note and assignment ETags refer to their respective
resource revisions, not the shared project revision. Missing preconditions return
428, stale revisions 412, missing/expired leases 423, and unauthorized writes 403.

Control metadata lives in SQLite WAL at
`TWEETMAPPER_PROJECTS_DIR/.control.sqlite3`, or `TWEETMAPPER_CONTROL_DB` when set.
The database is part of the operational backup, not a replacement for project
evidence files. Keep it together with those files and the deployment's signing
key when moving the deployment or recovering its storage.
