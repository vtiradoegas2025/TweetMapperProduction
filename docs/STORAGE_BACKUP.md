# Storage backups and recovery

TweetMapper stores its projects, uploads, and tweet archive in the named Docker
volume mounted at `/data`. Git and container images do not contain that data.
The default team/automation control database is
`/data/projects/.control.sqlite3`, with SQLite WAL/SHM sidecars when present.
It belongs to the same recovery point as project evidence: policies, queues,
ownership, revisions, notes, presence/pins, and shared/personal state must travel
with the project files. The full-volume archive includes these hidden files.
Keep the default database inside the backed-up volume; an external
`TWEETMAPPER_CONTROL_DB` override requires its own coordinated backup.
Use `scripts/tweetmapper-storage.sh` to back up the complete volume, verify its
checksum and contents, and restore through an isolated staging volume.

Backups briefly stop the backend. Finish or stop active collection, damage, and
radar jobs before a planned backup, deployment, or restore. Jobs that were
already dispatched do not resume automatically after process restarts;
never-dispatched durable queue entries can resume. Interrupted raw collections
are preserved for explicit recovery. A cancelled label can appear before its worker has finished saving;
wait until the collection is persisted and the worker has drained. Schedule
backups outside collection hours and keep the browser closed during a restore.
The timer does not check app job state before stopping the backend; pause it
during incident operations when no safe backup window is available.
Quiesce every process writing the control database, including an independently
hosted coordinator if one is introduced. The script refuses other running
container consumers of the volume rather than producing a mixed recovery point.

## Requirements and deployment selection

Run on the Docker host with Bash, Python 3, Docker CLI/Compose, and permission to
manage the deployment. The backend image supplies `sh`, `tar`, and the fixed data
owner UID/GID `10001:10001`, plus Bash for checked restore pipelines. Use the
current image for maintenance; normal startup repairs existing volume ownership.
The maintenance helpers override the app entrypoint and validate SQLite using
only Python's standard library. They do not fetch AWS secrets or need a local
Flask signing key. A normal backend restart still loads its selected secret
profile at application startup; see [runtime secrets](SECRETS_MANAGER.md) for
the metadata-only AWS profile.
Reserve enough free disk for the compressed
backup and, for restores, a pre-restore backup plus an extracted staging volume.

Select the same Compose profile that runs the application. For a local
installation created by `setup.py`, export these paths from the repository root:

```bash
export TWEETMAPPER_COMPOSE_FILE="$PWD/.tweetmapper/compose.json"
export TWEETMAPPER_ENV_FILE="$PWD/.env"
```

For a setup-managed EC2 host, run from `/opt/tweetmapper/current` and export:

```bash
export TWEETMAPPER_COMPOSE_FILE=/etc/tweetmapper/setup/compose.json
export TWEETMAPPER_ENV_FILE=/etc/tweetmapper/.env
export TWEETMAPPER_BACKUP_DIR=/var/backups/tweetmapper
export TWEETMAPPER_BACKUP_KEEP=14
```

New EC2 data disks remain named Docker volumes backed by the retained filesystem
at `/srv/tweetmapper/data`, so the same helpers apply. For manually managed
deployments, the script defaults to `docker/docker-compose.yml` and `.env`;
select `docker/docker-compose.ec2.yml` for the manual Traefik profile instead.

These are host-side settings. The storage script does not source `.env`:
`--env-file` configures Compose and containers only. Export backup settings in
the invoking shell or use the systemd environment file below.

## Create and verify a backup

```bash
scripts/tweetmapper-storage.sh backup
scripts/tweetmapper-storage.sh verify --archive /absolute/path/to/tweetmapper-data_TIMESTAMP.tar.gz
```

For local operation, `make storage-backup` and
`make storage-verify BACKUP=/absolute/path/to/file.tar.gz` are equivalent.
The script resolves the volume and maintenance image from the actual service
container, stops a running backend, refuses any remaining running volume
consumers, creates and validates the archive, and restarts the same container.
Before archiving, it validates the default control database read-only, checkpoints
its committed WAL after all writers stop, and verifies integrity/schema again.
Archive verification separately opens a private extracted DB/WAL copy and checks
SQLite integrity, required control-table schemas, and readable row counts. An
incoming corrupt control store is rejected before the target or execution hold
is changed. Legacy archives without a control database are identified explicitly.
The final archive path is printed on stdout; operational messages use stderr.
The derived `projects/.exports` packaging workspace is excluded. Its temporary
hardlinked copies are regenerated from the retained originals and must not make
an otherwise valid data-volume backup fail.

Backup, restore, and reconciled resume operations serialize per Docker volume
using a uniquely named stopped `tweetmapper-storage-lock-*` container. The lock
has no data mounts and never starts an application process. A second operation
fails before modifying the volume or stopping the backend. Normal exit and
handled signals remove the lock; an uncatchable kill can leave it behind. If a
lock is reported, inspect its labels/creation time and confirm its operator is
gone before removing that specific stopped lock container. Do not prune it
while its storage operation is still running.

Keep these three files together:

- `tweetmapper-data_TIMESTAMP.tar.gz`: complete `/data` snapshot.
- `tweetmapper-data_TIMESTAMP.tar.gz.sha256`: integrity checksum.
- `tweetmapper-data_TIMESTAMP.tar.gz.json`: source volume and creation metadata.

Verification checks SHA-256 and safe archive entries, rejecting traversal, links,
special files, duplicate paths, and missing data roots. It establishes file
integrity, not application correctness; perform the restore drill below.
Archives contain project evidence and raw tweets: restrict access to the backup
directory. Published files are created with private permissions. The script
keeps the newest 14 archives by default; `--keep 0` disables pruning.

## Schedule backups on EC2

The included unit defaults assume the checkout is `/opt/tweetmapper` and use the
manual Traefik Compose file. For setup-managed EC2, run the install commands from
`/opt/tweetmapper/current`, then apply the override below before enabling the
timer. Adjust paths for any other installation directory. Create a private
backup directory and install both unit files:

```bash
sudo install -d -m 700 /var/backups/tweetmapper /etc/tweetmapper
sudo install -m 644 deploy/systemd/tweetmapper-backup.service /etc/systemd/system/
sudo install -m 644 deploy/systemd/tweetmapper-backup.timer /etc/systemd/system/
```

For setup-managed EC2, run `sudo systemctl edit tweetmapper-backup.service` and
save this override:

```ini
[Service]
WorkingDirectory=/opt/tweetmapper/current
Environment=TWEETMAPPER_COMPOSE_FILE=/etc/tweetmapper/setup/compose.json
ExecStart=
ExecStart=/opt/tweetmapper/current/scripts/tweetmapper-storage.sh backup
```

Then enable and inspect the schedule:

```bash
sudo systemctl daemon-reload
sudo systemctl enable --now tweetmapper-backup.timer
sudo systemctl start tweetmapper-backup.service
sudo systemctl status tweetmapper-backup.service
sudo systemctl list-timers tweetmapper-backup.timer
sudo journalctl -u tweetmapper-backup.service --since today
```

The timer runs daily at 02:15 in the host timezone, with up to 15 minutes of
random delay, and catches missed runs when the host returns. Change the timer
with a systemd override if that overlaps active use. A failed run appears as a
failed service; include it in host monitoring and periodically inspect recent
archive timestamps and free disk space.

## Keep an off-host copy

Install and configure AWS CLI using the EC2 IAM role when using S3. Set this in
the invoking shell for manual runs, or in a mode-600
`/etc/tweetmapper/backup.env` for the scheduled service:

```env
TWEETMAPPER_BACKUP_S3_URI=s3://YOUR-BACKUP-BUCKET/tweetmapper
TWEETMAPPER_BACKUP_KEEP=14
```

The systemd unit loads that file. After verification and backend restart, the
script uploads the archive and both sidecars. An upload failure fails the run
and leaves the verified local backup in place. Configure bucket access,
encryption, lifecycle retention, and monitoring for your organization. Local
pruning does not prune S3 objects. Download all three files and verify locally
before relying on an off-host restore.

## Restore drill in an isolated volume

Use a disposable volume first. Do not mount the production volume into the
drill container. Replace the maintenance image below with an already available
current TweetMapper backend image ID or digest:

```bash
BACKEND_CONTAINER="$(docker compose --env-file "$TWEETMAPPER_ENV_FILE" -f "$TWEETMAPPER_COMPOSE_FILE" ps -q tweetmapper-backend)"
MAINTENANCE_IMAGE="$(docker inspect --format '{{.Image}}' "$BACKEND_CONTAINER")"
DRILL_VOLUME="tweetmapper-restore-drill-$(date -u +%Y%m%dT%H%M%SZ)"
docker volume create "$DRILL_VOLUME"
docker run --rm --network none --read-only --cap-drop ALL --cap-add CHOWN --user 0:0 --entrypoint /bin/sh --mount "type=volume,src=$DRILL_VOLUME,dst=/data" "$MAINTENANCE_IMAGE" -c 'mkdir -p /data/projects /data/uploads /data/archive && chown -R 10001:10001 /data'
scripts/tweetmapper-storage.sh restore --volume "$DRILL_VOLUME" --image "$MAINTENANCE_IMAGE" --archive /absolute/path/to/tweetmapper-data_TIMESTAMP.tar.gz --confirm-volume "$DRILL_VOLUME"
```

The empty drill volume needs the required data roots so its mandatory pre-restore
backup can be validated. Inspect restored project manifests and known collection
files, compare expected counts, and run a separate test deployment against that
volume if application-level verification is needed. Record the archive,
verification date, expected projects, and outcome in your backup records.
After inspecting the result, remove only that disposable volume with
`docker volume rm "$DRILL_VOLUME"`.

## Restore the deployment

Pause scheduled backups and stop active app work first. Resolve the authoritative
volume name rather than guessing Compose's prefix:

```bash
BACKEND_CONTAINER="$(docker compose --env-file "$TWEETMAPPER_ENV_FILE" -f "$TWEETMAPPER_COMPOSE_FILE" ps -q tweetmapper-backend)"
docker inspect --format '{{range .Mounts}}{{if eq .Destination "/data"}}{{.Name}}{{end}}{{end}}' "$BACKEND_CONTAINER"
```

With the deployment settings exported above, restore using that exact name:

```bash
scripts/tweetmapper-storage.sh restore --archive /absolute/path/to/tweetmapper-data_TIMESTAMP.tar.gz --confirm-volume EXACT_VOLUME_NAME
```

The script validates the archive, requires an exact volume confirmation, creates
a mandatory verified backup of the existing state, extracts the requested data
in staging, stops the backend, replaces the target, and restarts the same
container. The mandatory pre-restore backup and replacement can each briefly
stop/restart a running backend; keep app work paused throughout. It prints the
pre-restore backup path as a rollback point. It never
recreates the backend or applies a pending image/configuration change.

If the current control store is already corrupt, a healthy incoming restore is
still possible: its mandatory pre-restore capture is named
`tweetmapper-recovery_*.tar.gz`, marked `forensic: true` / `restorable: false`, and
kept outside ordinary backup pruning. Its paths and checksum are verified, but
its corrupt SQL is not presented as healthy. The current backend stays stopped
while this verified replacement is staged. Do not feed a quarantine archive to
normal restore; preserve it for investigation. If replacement fails and automatic
rollback recovers that corrupt baseline, the backend stays stopped until a
healthy recovery succeeds. Busy/unquiesced databases abort rather than falling
back to this corruption-only path.

Before its first possible backend restart, restore writes a durable
`/data/projects/.execution-paused.json` hold. It reapplies that hold after copying
the requested snapshot or rolling back a failed copy, and preserves it throughout
the destructive copy itself so interruption cannot briefly erase the hold. The current application
honors the hold for queue/provider execution while keeping review available.
Use a matching current application release; an older runtime cannot honor this
new execution hold. Ordinary scheduled backups do not introduce a hold.

An older control database can contain intents that were executed after the
backup was taken, and its usage counters can be older than the provider's
billing state. Review queued/uncertain work, cancel stale or already-executed
intents, and reconcile provider activity before resuming. The hold deliberately
survives a backend restart and a failed restore. After that review, clear it with
an explicit volume confirmation and acknowledgement:

```bash
scripts/tweetmapper-storage.sh resume-execution --confirm-volume EXACT_VOLUME_NAME --acknowledge-reconciled
```

The resume command clears only the execution hold; it does not start a stopped
container or override `QUEUE_DISPATCH_ENABLED=false` /
`AUTOMATION_SCHEDULER_ENABLED=false`. Those switches can keep a maintenance
deployment paused independently. Enabled pending work may run after the hold
is cleared, so the acknowledgement must follow review.

Afterward check Compose health, open expected projects, inspect saved collections
and map state, and download a representative export. If the selected restore
point was wrong, run the same restore command using the printed pre-restore
archive. Resume the timer after verification.

If replacement fails, the script attempts to recover from the pre-restore
archive. If that recovery also fails, it leaves the backend stopped and prints
the recovery archive path. Keep the service stopped, inspect disk space and
permissions, and recover using the verified backup; do not delete either backup.
An operator interruption during destructive replacement also leaves the backend
stopped and requires manual recovery before allowing app use.

Offline operations are supported with both `--volume EXACT_NAME` and
`--image MAINTENANCE_IMAGE`; they refuse volumes with running consumers and do
not start an application container. Container/volume deletion is never needed
for a production restore. Never use `docker compose down -v` on the deployment.

Include private files, ownership and permissions in restore drills. Compare
file hashes and confirm the data owner remains UID/GID `10001:10001`. Use only
disposable volumes to exercise failed-copy recovery and manual rollback.
