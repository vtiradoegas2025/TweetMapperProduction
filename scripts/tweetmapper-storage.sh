#!/usr/bin/env bash
set -Eeuo pipefail
export LC_ALL=C

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd -P)"
REPO_DIR="$(cd "$SCRIPT_DIR/.." && pwd -P)"
VALIDATOR="$SCRIPT_DIR/validate_storage_archive.py"
DATABASE_VALIDATOR="$SCRIPT_DIR/storage_integrity.py"

COMMAND="${1:-}"
if [[ -n "$COMMAND" ]]; then
  shift
fi

COMPOSE_FILE="${TWEETMAPPER_COMPOSE_FILE:-docker/docker-compose.yml}"
ENV_FILE_PATH="${TWEETMAPPER_ENV_FILE:-.env}"
SERVICE="${TWEETMAPPER_STORAGE_SERVICE:-tweetmapper-backend}"
VOLUME_TARGET="${TWEETMAPPER_VOLUME_TARGET:-/data}"
BACKUP_DIR="${TWEETMAPPER_BACKUP_DIR:-backups/tweetmapper}"
KEEP="${TWEETMAPPER_BACKUP_KEEP:-14}"
S3_URI="${TWEETMAPPER_BACKUP_S3_URI:-}"
EXPLICIT_VOLUME=""
EXPLICIT_IMAGE=""
ARCHIVE=""
CONFIRM_VOLUME=""
ACKNOWLEDGE_RECONCILED=false

MANAGED_CONTEXT=false
BACKEND_WAS_RUNNING=false
BACKEND_STOPPED=false
VOLUME_NAME=""
IMAGE_ID=""
CONTAINER_ID=""
STAGE_VOLUME=""
CURRENT_PARTIAL=""
CURRENT_ARCHIVE=""
RESTORE_IN_PROGRESS=false
RECOVERY_ARCHIVE=""
COMPOSE=()
# Match the fixed appuser identity in docker/Dockerfile.backend. Restore copies
# must run as the volume owner: UID 0 with all capabilities dropped cannot
# replace appuser-owned directories or read its private collection files.
DATA_OWNER=10001:10001
OPERATION_LOCK_ID=""
OPERATION_LOCK_OWNED=false
ACTIVE_HELPER_NAME=""
HELPER_SEQUENCE=0
FORENSIC_BACKUP=false

usage() {
  cat <<'EOF'
TweetMapper storage backup, verification, and restore.

Usage:
  scripts/tweetmapper-storage.sh backup [options]
  scripts/tweetmapper-storage.sh verify --archive FILE
  scripts/tweetmapper-storage.sh restore --archive FILE --confirm-volume NAME [options]
  scripts/tweetmapper-storage.sh resume-execution --confirm-volume NAME --acknowledge-reconciled [options]

Managed deployment options:
  --compose-file FILE   Compose file (default: docker/docker-compose.yml)
  --env-file FILE       Compose/runtime env file (default: .env)
  --service NAME        Backend service (default: tweetmapper-backend)

Explicit volume options (both required; backup/restore require no running consumers):
  --volume NAME         Exact Docker volume name
  --image IMAGE         Existing TweetMapper maintenance image (sh, bash, tar)

Backup options:
  --backup-dir DIR      Host backup directory (default: backups/tweetmapper)
  --keep COUNT          Keep newest COUNT backups; 0 disables pruning (default: 14)

Restore options:
  --archive FILE        Backup .tar.gz; FILE.sha256 must exist
  --confirm-volume NAME Exact target volume name; required destructive confirmation
  --acknowledge-reconciled  Resume only after reviewing restored queue/provider outcomes

Environment equivalents:
  TWEETMAPPER_COMPOSE_FILE, TWEETMAPPER_ENV_FILE,
  TWEETMAPPER_BACKUP_DIR, TWEETMAPPER_BACKUP_KEEP,
  TWEETMAPPER_BACKUP_S3_URI
EOF
}

log() {
  printf '[tweetmapper-storage] %s\n' "$*" >&2
}

die() {
  log "ERROR: $*"
  exit 1
}

require_command() {
  command -v "$1" >/dev/null 2>&1 || die "Required command not found: $1"
}

absolute_existing_file() {
  local value="$1"
  local parent base
  parent="$(dirname "$value")"
  base="$(basename "$value")"
  [[ -d "$parent" ]] || die "Parent directory does not exist: $parent"
  parent="$(cd "$parent" && pwd -P)"
  printf '%s/%s\n' "$parent" "$base"
}

prepare_backup_dir() {
  local parent base
  parent="$(dirname "$BACKUP_DIR")"
  base="$(basename "$BACKUP_DIR")"
  mkdir -p "$parent"
  parent="$(cd "$parent" && pwd -P)"
  BACKUP_DIR="$parent/$base"
  [[ "$BACKUP_DIR" != "/" ]] || die "Refusing to use filesystem root as backup directory"
  mkdir -p "$BACKUP_DIR"
  [[ -d "$BACKUP_DIR" && ! -L "$BACKUP_DIR" ]] || die "Backup path must be a real directory: $BACKUP_DIR"
}

parse_options() {
  while [[ $# -gt 0 ]]; do
    case "$1" in
      --compose-file) [[ $# -ge 2 ]] || die "$1 requires a value"; COMPOSE_FILE="$2"; shift 2 ;;
      --env-file) [[ $# -ge 2 ]] || die "$1 requires a value"; ENV_FILE_PATH="$2"; shift 2 ;;
      --service) [[ $# -ge 2 ]] || die "$1 requires a value"; SERVICE="$2"; shift 2 ;;
      --volume) [[ $# -ge 2 ]] || die "$1 requires a value"; EXPLICIT_VOLUME="$2"; shift 2 ;;
      --image) [[ $# -ge 2 ]] || die "$1 requires a value"; EXPLICIT_IMAGE="$2"; shift 2 ;;
      --backup-dir) [[ $# -ge 2 ]] || die "$1 requires a value"; BACKUP_DIR="$2"; shift 2 ;;
      --keep) [[ $# -ge 2 ]] || die "$1 requires a value"; KEEP="$2"; shift 2 ;;
      --archive) [[ $# -ge 2 ]] || die "$1 requires a value"; ARCHIVE="$2"; shift 2 ;;
      --confirm-volume) [[ $# -ge 2 ]] || die "$1 requires a value"; CONFIRM_VOLUME="$2"; shift 2 ;;
      --acknowledge-reconciled) ACKNOWLEDGE_RECONCILED=true; shift ;;
      -h|--help) usage; exit 0 ;;
      *) die "Unknown option: $1" ;;
    esac
  done
}

compose_init() {
  COMPOSE_FILE="$(absolute_existing_file "$COMPOSE_FILE")"
  ENV_FILE_PATH="$(absolute_existing_file "$ENV_FILE_PATH")"
  [[ -f "$COMPOSE_FILE" && ! -L "$COMPOSE_FILE" ]] || die "Unsafe or missing Compose file: $COMPOSE_FILE"
  [[ -f "$ENV_FILE_PATH" && ! -L "$ENV_FILE_PATH" ]] || die "Unsafe or missing env file: $ENV_FILE_PATH"
  export ENV_FILE="$ENV_FILE_PATH"
  COMPOSE=(docker compose --env-file "$ENV_FILE_PATH" -f "$COMPOSE_FILE")
}

resolve_context() {
  require_command docker
  require_command python3

  if [[ -n "$EXPLICIT_VOLUME" || -n "$EXPLICIT_IMAGE" ]]; then
    [[ -n "$EXPLICIT_VOLUME" && -n "$EXPLICIT_IMAGE" ]] || die "--volume and --image must be supplied together"
    [[ "$EXPLICIT_VOLUME" =~ ^[A-Za-z0-9][A-Za-z0-9_.-]*$ ]] || die "Invalid Docker volume name: $EXPLICIT_VOLUME"
    docker volume inspect "$EXPLICIT_VOLUME" >/dev/null 2>&1 || die "Docker volume not found: $EXPLICIT_VOLUME"
    docker image inspect "$EXPLICIT_IMAGE" >/dev/null 2>&1 || die "Docker image not found: $EXPLICIT_IMAGE"
    VOLUME_NAME="$EXPLICIT_VOLUME"
    IMAGE_ID="$EXPLICIT_IMAGE"
    MANAGED_CONTEXT=false
  else
    compose_init
    CONTAINER_ID="$("${COMPOSE[@]}" ps -a -q "$SERVICE")"
    [[ -n "$CONTAINER_ID" ]] || die "Compose service container does not exist: $SERVICE"
    VOLUME_NAME="$(docker inspect --format "{{range .Mounts}}{{if eq .Destination \"$VOLUME_TARGET\"}}{{.Name}}{{end}}{{end}}" "$CONTAINER_ID")"
    # Containerd-backed Docker Desktop can expose a config digest in .Image
    # that cannot be run. The platform manifest digest is the immutable,
    # runnable reference; older Linux engines omit that descriptor entirely.
    local manifest_descriptor
    manifest_descriptor="$(docker inspect --format '{{json .ImageManifestDescriptor}}' "$CONTAINER_ID" 2>/dev/null || true)"
    IMAGE_ID="$(python3 -c 'import json,re,sys
try:
 value=json.loads(sys.argv[1]);digest=value.get("digest", "") if isinstance(value,dict) else ""
 print(digest if re.fullmatch(r"sha256:[a-f0-9]{64}",digest) else "")
except (ValueError,TypeError):
 print("")' "$manifest_descriptor")"
    if [[ -z "$IMAGE_ID" ]]; then
      IMAGE_ID="$(docker inspect --format '{{.Image}}' "$CONTAINER_ID")"
    fi
    docker image inspect "$IMAGE_ID" >/dev/null 2>&1 || die "The running backend's immutable maintenance image is not available locally: $IMAGE_ID"
    [[ -n "$VOLUME_NAME" ]] || die "Service $SERVICE has no named volume mounted at $VOLUME_TARGET"
    [[ "$VOLUME_NAME" =~ ^[A-Za-z0-9][A-Za-z0-9_.-]*$ ]] || die "Resolved unsafe Docker volume name: $VOLUME_NAME"
    docker volume inspect "$VOLUME_NAME" >/dev/null 2>&1 || die "Resolved Docker volume does not exist: $VOLUME_NAME"
    if [[ "$(docker inspect --format '{{.State.Running}}' "$CONTAINER_ID")" == "true" ]]; then
      BACKEND_WAS_RUNNING=true
    fi
    MANAGED_CONTEXT=true
  fi

  log "Resolved authoritative volume: $VOLUME_NAME"
  acquire_operation_lock
}

acquire_operation_lock() {
  # A named, stopped Docker container is an atomic lock shared by every host
  # user talking to this daemon. It mounts no data and never starts the app.
  if [[ -n "${TWEETMAPPER_STORAGE_PARENT_LOCK_ID:-}" ]]; then
    [[ "${TWEETMAPPER_STORAGE_PARENT_LOCK_VOLUME:-}" == "$VOLUME_NAME" ]] || die "Inherited storage lock targets another volume"
    [[ "$TWEETMAPPER_STORAGE_PARENT_LOCK_ID" =~ ^[a-f0-9]{64}$ ]] || die "Invalid inherited storage lock"
    local locked_volume
    locked_volume="$(docker inspect --format '{{index .Config.Labels "tweetmapper.storage-volume"}}' "$TWEETMAPPER_STORAGE_PARENT_LOCK_ID")"
    [[ "$locked_volume" == "$VOLUME_NAME" ]] || die "Inherited storage lock is missing or invalid"
    OPERATION_LOCK_ID="$TWEETMAPPER_STORAGE_PARENT_LOCK_ID"
    return
  fi
  local digest lock_name
  digest="$(python3 -c 'import hashlib,sys; print(hashlib.sha256(sys.argv[1].encode()).hexdigest()[:24])' "$VOLUME_NAME")"
  lock_name="tweetmapper-storage-lock-$digest"
  if ! OPERATION_LOCK_ID="$(docker create --pull=never --name "$lock_name" \
      --label "tweetmapper.storage-volume=$VOLUME_NAME" \
      --label "tweetmapper.storage-operation=$COMMAND" \
      --network none --read-only --cap-drop ALL --user "$DATA_OWNER" \
      --entrypoint /bin/sh "$IMAGE_ID" -c 'exit 0' 2>/dev/null)"; then
    OPERATION_LOCK_ID=""
    die "Another storage operation holds $lock_name for $VOLUME_NAME. If its operator was killed, verify no operation is still running before removing that stopped lock container."
  fi
  OPERATION_LOCK_OWNED=true
}

release_operation_lock() {
  if [[ "$OPERATION_LOCK_OWNED" == true && -n "$OPERATION_LOCK_ID" ]]; then
    docker rm "$OPERATION_LOCK_ID" >/dev/null 2>&1 || log "Could not release storage lock $OPERATION_LOCK_ID; inspect it before another operation"
    OPERATION_LOCK_ID=""
    OPERATION_LOCK_OWNED=false
  fi
}

run_helper() {
  HELPER_SEQUENCE=$((HELPER_SEQUENCE + 1))
  ACTIVE_HELPER_NAME="tweetmapper-storage-helper-${OPERATION_LOCK_ID:0:12}-$$-$HELPER_SEQUENCE"
  local status=0
  docker run --name "$ACTIVE_HELPER_NAME" --label "tweetmapper.storage-volume=$VOLUME_NAME" "$@" || status=$?
  ACTIVE_HELPER_NAME=""
  return "$status"
}

stop_interrupted_helper() {
  if [[ -n "$ACTIVE_HELPER_NAME" ]]; then
    log "Stopping interrupted maintenance helper $ACTIVE_HELPER_NAME"
    docker rm -f "$ACTIVE_HELPER_NAME" >/dev/null 2>&1 || true
    ACTIVE_HELPER_NAME=""
  fi
}

running_volume_consumers() {
  docker ps -q --filter "volume=$VOLUME_NAME"
}

quiesce_volume() {
  if [[ "$MANAGED_CONTEXT" == true && "$BACKEND_WAS_RUNNING" == true ]]; then
    log "Stopping $SERVICE for a consistent storage snapshot"
    "${COMPOSE[@]}" stop -t 45 "$SERVICE" >/dev/null
    BACKEND_STOPPED=true
  fi

  local consumers
  consumers="$(running_volume_consumers)"
  [[ -z "$consumers" ]] || die "Volume $VOLUME_NAME still has running container consumers: $consumers"
}

resume_backend() {
  if [[ "$BACKEND_STOPPED" == true && "$BACKEND_WAS_RUNNING" == true ]]; then
    log "Restarting $SERVICE and waiting for health"
    # `start`, unlike `up`, cannot recreate the container or accidentally apply
    # a pending image/config change during an unrelated backup operation.
    "${COMPOSE[@]}" start "$SERVICE" >/dev/null
    BACKEND_STOPPED=false
    local attempt running health
    for ((attempt = 1; attempt <= 90; attempt++)); do
      running="$(docker inspect --format '{{.State.Running}}' "$CONTAINER_ID")"
      health="$(docker inspect --format '{{if .State.Health}}{{.State.Health.Status}}{{else}}none{{end}}' "$CONTAINER_ID")"
      if [[ "$running" == "true" && ( "$health" == "healthy" || "$health" == "none" ) ]]; then
        return 0
      fi
      [[ "$health" != "unhealthy" ]] || die "$SERVICE became unhealthy after restart"
      sleep 2
    done
    die "$SERVICE did not become healthy within 180 seconds"
  fi
}

remove_stage_volume() {
  if [[ -n "$STAGE_VOLUME" ]]; then
    case "$STAGE_VOLUME" in
      tweetmapper-restore-stage-*) docker volume rm "$STAGE_VOLUME" >/dev/null 2>&1 || true ;;
      *) log "Refusing to remove unexpected staging volume name: $STAGE_VOLUME" ;;
    esac
    STAGE_VOLUME=""
  fi
}

cleanup() {
  local status=$?
  # An attached Docker CLI can disappear before its container. Stop our own
  # writer before releasing serialization or considering a backend restart.
  stop_interrupted_helper
  if [[ "$RESTORE_IN_PROGRESS" == true ]]; then
    log "Storage replacement was interrupted; keep the backend stopped and recover from $RECOVERY_ARCHIVE"
    BACKEND_WAS_RUNNING=false
    [[ "$status" != 0 ]] || status=1
  fi
  if [[ -n "$CURRENT_PARTIAL" ]]; then
    case "$CURRENT_PARTIAL" in
      "$BACKUP_DIR"/tweetmapper-data_*.tar.gz.partial|"$BACKUP_DIR"/tweetmapper-recovery_*.tar.gz.partial)
        rm -f -- "$CURRENT_PARTIAL" "$CURRENT_PARTIAL.sha256"
        ;;
      *) log "Refusing to remove unexpected partial-backup path: $CURRENT_PARTIAL" ;;
    esac
    CURRENT_PARTIAL=""
  fi
  if [[ -n "$CURRENT_ARCHIVE" && ! -e "$CURRENT_ARCHIVE" ]]; then
    case "$CURRENT_ARCHIVE" in
      "$BACKUP_DIR"/tweetmapper-data_*.tar.gz|"$BACKUP_DIR"/tweetmapper-recovery_*.tar.gz)
        rm -f -- \
          "$CURRENT_ARCHIVE.sha256" "$CURRENT_ARCHIVE.json" \
          "$CURRENT_ARCHIVE.sha256.partial" "$CURRENT_ARCHIVE.json.partial"
        ;;
      *) log "Refusing to clean unexpected backup-publication path: $CURRENT_ARCHIVE" ;;
    esac
  fi
  CURRENT_ARCHIVE=""
  remove_stage_volume
  if [[ "$BACKEND_STOPPED" == true && "$BACKEND_WAS_RUNNING" == true ]]; then
    log "Recovering backend service after interrupted storage operation"
    "${COMPOSE[@]}" start "$SERVICE" >/dev/null || true
    BACKEND_STOPPED=false
  fi
  release_operation_lock
  exit "$status"
}
trap cleanup EXIT
trap 'exit 130' INT
trap 'exit 143' TERM

validate_keep() {
  [[ "$KEEP" =~ ^[0-9]+$ ]] || die "--keep must be a non-negative integer"
}

verify_archive() {
  [[ -n "$ARCHIVE" ]] || die "--archive is required"
  ARCHIVE="$(absolute_existing_file "$ARCHIVE")"
  [[ -f "$ARCHIVE" && ! -L "$ARCHIVE" ]] || die "Archive must be a regular, non-symlink file: $ARCHIVE"
  python3 "$VALIDATOR" "$ARCHIVE" --checksum "$ARCHIVE.sha256"
}

verify_backup_copy() {
  if [[ "$FORENSIC_BACKUP" == true ]]; then
    python3 "$VALIDATOR" "$@" --forensic-structure-only
  else
    python3 "$VALIDATOR" "$@"
  fi
}

write_metadata() {
  local metadata_path="$1"
  local archive_name="$2"
  local created_at="$3"
  local digest="$4"
  local bytes="$5"
  python3 - "$metadata_path" "$archive_name" "$created_at" "$digest" "$bytes" "$VOLUME_NAME" "$FORENSIC_BACKUP" <<'PY'
import json
import sys
from pathlib import Path

path, archive, created_at, digest, size, volume, forensic = sys.argv[1:]
payload = {
    "schema_version": 1,
    "archive": archive,
    "created_at": created_at,
    "sha256": digest,
    "compressed_bytes": int(size),
    "source_volume": volume,
    "source_root": "/data",
    "quiesced": True,
    "includes": ["projects", "uploads", "archive"],
    "excludes": ["projects/.exports"],
    "forensic": forensic == "true",
    "restorable": forensic != "true",
}
Path(path).write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
PY
}

sync_backup_paths() {
  python3 - "$@" <<'PY'
# Durable backup publication: errors must prevent retention/offsite success.
import os
import sys
for path in sys.argv[1:]:
    descriptor = os.open(path, os.O_RDONLY)
    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)
PY
}

prune_backups() {
  (( KEEP > 0 )) || return 0
  local archives=()
  local candidate count remove_count index
  shopt -s nullglob
  archives=("$BACKUP_DIR"/tweetmapper-data_*.tar.gz)
  shopt -u nullglob
  count=${#archives[@]}
  (( count > KEEP )) || return 0

  # Bash pathname expansion is lexically sorted under LC_ALL=C. The UTC
  # timestamp in every controlled filename therefore puts oldest first.
  remove_count=$((count - KEEP))
  for ((index = 0; index < remove_count; index++)); do
    candidate="${archives[$index]}"
    [[ -f "$candidate" && ! -L "$candidate" ]] || die "Refusing to prune unsafe backup entry: $candidate"
    case "$candidate" in
      "$BACKUP_DIR"/tweetmapper-data_*.tar.gz)
        log "Pruning expired backup: $(basename "$candidate")"
        rm -f -- "$candidate" "$candidate.sha256" "$candidate.json"
        ;;
      *) die "Refusing to prune path outside backup directory: $candidate" ;;
    esac
  done
}

publish_offsite() {
  local archive="$1"
  [[ -n "$S3_URI" ]] || return 0
  [[ "$S3_URI" =~ ^s3://[A-Za-z0-9][A-Za-z0-9._-]*(/[^[:space:]]*)?$ ]] || die "Invalid TWEETMAPPER_BACKUP_S3_URI"
  require_command aws

  local destination="${S3_URI%/}"
  local item
  log "Copying verified backup and sidecars to $destination"
  for item in "$archive" "$archive.sha256" "$archive.json"; do
    aws s3 cp "$item" "$destination/$(basename "$item")" --only-show-errors
  done
}

create_backup() {
  validate_keep
  prepare_backup_dir
  resolve_context
  quiesce_volume
  # With every app writer stopped, fold committed WAL pages into the main DB
  # and verify the new critical ledger before declaring a backup recoverable.
  local database_status=0
  run_helper --rm -i --network none --read-only --cap-drop ALL \
    --security-opt no-new-privileges --user "$DATA_OWNER" \
    --entrypoint python --mount "type=volume,src=$VOLUME_NAME,dst=/source" \
    "$IMAGE_ID" - --checkpoint /source/projects/.control.sqlite3 <"$DATABASE_VALIDATOR" >&2 || database_status=$?
  local backup_prefix="tweetmapper-data"
  if [[ "$database_status" != 0 ]]; then
    if [[ "$database_status" == 2 && "${TWEETMAPPER_STORAGE_RECOVERY_BACKUP:-}" == true && -n "${TWEETMAPPER_STORAGE_PARENT_LOCK_ID:-}" ]]; then
      local parent_operation
      parent_operation="$(docker inspect --format '{{index .Config.Labels "tweetmapper.storage-operation"}}' "$OPERATION_LOCK_ID")"
      [[ "$parent_operation" == restore ]] || die "Forensic recovery backup requires a held restore operation"
      FORENSIC_BACKUP=true
      backup_prefix="tweetmapper-recovery"
      log "Current control database is corrupt/incompatible; preserving a quarantine copy before the verified restore"
    else
      die "Control database validation/quiescence failed; no backup was published"
    fi
  fi

  local timestamp created_at archive partial digest bytes collision
  timestamp="$(date -u '+%Y%m%dT%H%M%SZ')"
  created_at="$(date -u '+%Y-%m-%dT%H:%M:%SZ')"
  archive="$BACKUP_DIR/${backup_prefix}_${timestamp}.tar.gz"
  collision=0
  while [[ -e "$archive" || -e "$archive.partial" ]]; do
    collision=$((collision + 1))
    archive="$BACKUP_DIR/${backup_prefix}_${timestamp}_$(printf '%02d' "$collision").tar.gz"
  done
  partial="$archive.partial"
  CURRENT_PARTIAL="$partial"
  CURRENT_ARCHIVE="$archive"

  log "Archiving $VOLUME_NAME to $archive"
  umask 077
  run_helper --rm \
    --network none \
    --read-only \
    --cap-drop ALL \
    --security-opt no-new-privileges \
    --user "$DATA_OWNER" \
    --entrypoint /bin/sh \
    --mount "type=volume,src=$VOLUME_NAME,dst=/source,readonly" \
    "$IMAGE_ID" -c 'exec tar -C /source -czf - --exclude=./projects/.exports .' >"$partial"

  digest="$(python3 - "$partial" <<'PY'
import hashlib
import sys
from pathlib import Path

digest = hashlib.sha256()
with Path(sys.argv[1]).open("rb") as handle:
    for chunk in iter(lambda: handle.read(1024 * 1024), b""):
        digest.update(chunk)
print(digest.hexdigest())
PY
)"
  bytes="$(wc -c <"$partial" | tr -d ' ')"
  printf '%s  %s\n' "$digest" "$(basename "$partial")" >"$partial.sha256"
  verify_backup_copy "$partial" --checksum "$partial.sha256" >/dev/null
  rm -f -- "$partial.sha256"

  # Publish sidecars first and the archive last. A reader can therefore never
  # observe a final archive name without its checksum and metadata already in
  # place. All renames remain on the same filesystem and are atomic.
  printf '%s  %s\n' "$digest" "$(basename "$archive")" >"$archive.sha256.partial"
  write_metadata "$archive.json.partial" "$(basename "$archive")" "$created_at" "$digest" "$bytes"
  sync_backup_paths "$partial" "$archive.sha256.partial" "$archive.json.partial"
  mv "$archive.sha256.partial" "$archive.sha256"
  mv "$archive.json.partial" "$archive.json"
  sync_backup_paths "$BACKUP_DIR"
  mv "$partial" "$archive"
  sync_backup_paths "$BACKUP_DIR"
  CURRENT_PARTIAL=""
  CURRENT_ARCHIVE=""

  ARCHIVE="$archive"
  verify_backup_copy "$archive" --checksum "$archive.sha256" >/dev/null
  if [[ "$FORENSIC_BACKUP" == true ]]; then
    # Do not restart a known-corrupt source while the parent restore stages its
    # healthy replacement. Quarantine copies never enter normal FIFO pruning.
    BACKEND_WAS_RUNNING=false
    log "Quarantine copy preserved (not a validated control-db restore point): $archive"
    printf '%s\n' "$archive"
    return
  fi
  resume_backend
  publish_offsite "$archive"
  prune_backups
  log "Backup verified successfully: $archive"
  printf '%s\n' "$archive"
}

extract_archive_to_stage() {
  local stage="$1"
  log "Extracting and validating backup in isolated staging volume $stage"
  run_helper --rm -i \
    --network none \
    --read-only \
    --cap-drop ALL \
    --security-opt no-new-privileges \
    --user "$DATA_OWNER" \
    --entrypoint /bin/sh \
    --mount "type=volume,src=$stage,dst=/stage" \
    "$IMAGE_ID" -c '
      set -eu
      tar --no-same-owner -xzf - -C /stage
      test -d /stage/projects
      test -d /stage/uploads
      test -d /stage/archive
    ' <"$ARCHIVE"
}

replace_target_from_stage() {
  local stage="$1"
  run_helper --rm \
    --network none \
    --read-only \
    --cap-drop ALL \
    --security-opt no-new-privileges \
    --user "$DATA_OWNER" \
    --entrypoint /bin/bash \
    --mount "type=volume,src=$stage,dst=/source,readonly" \
    --mount "type=volume,src=$VOLUME_NAME,dst=/restore-target" \
    "$IMAGE_ID" -c '
      # A failed producer must fail the whole copy, even when the extraction
      # side sees a valid, shorter archive and exits successfully.
      set -euo pipefail
      test -d /restore-target
      # Keep the hold present even if interrupted after deleting prior data.
      find /restore-target -xdev -mindepth 1 -maxdepth 1 ! -name projects -exec rm -rf -- {} +
      find /restore-target/projects -xdev -mindepth 1 -maxdepth 1 ! -name .execution-paused.json -exec rm -rf -- {} +
      tar -C /source -cf - . | tar --no-same-owner --exclude=./projects/.execution-paused.json --exclude=projects/.execution-paused.json -C /restore-target -xpf -
      test -d /restore-target/projects
      test -d /restore-target/uploads
      test -d /restore-target/archive
    '
}

rollback_target() {
  local rollback_archive="$1"
  log "Restore copy failed; rolling target volume back from $rollback_archive"
  run_helper --rm -i \
    --network none \
    --read-only \
    --cap-drop ALL \
    --security-opt no-new-privileges \
    --user "$DATA_OWNER" \
    --entrypoint /bin/sh \
    --mount "type=volume,src=$VOLUME_NAME,dst=/restore-target" \
    "$IMAGE_ID" -c '
      set -eu
      test -d /restore-target
      find /restore-target -xdev -mindepth 1 -maxdepth 1 ! -name projects -exec rm -rf -- {} +
      find /restore-target/projects -xdev -mindepth 1 -maxdepth 1 ! -name .execution-paused.json -exec rm -rf -- {} +
      tar --no-same-owner --exclude=./projects/.execution-paused.json --exclude=projects/.execution-paused.json -xzf - -C /restore-target
      test -d /restore-target/projects
      test -d /restore-target/uploads
      test -d /restore-target/archive
    ' <"$rollback_archive"
}

set_execution_hold() {
  log "Pausing execution until restored queued work and provider outcomes are reviewed"
  run_helper --rm --network none --read-only --cap-drop ALL \
    --security-opt no-new-privileges --user "$DATA_OWNER" \
    --entrypoint python --mount "type=volume,src=$VOLUME_NAME,dst=/source" \
    "$IMAGE_ID" -c '
import json, os, tempfile
from datetime import datetime, timezone
from pathlib import Path
root = Path("/source/projects")
root.mkdir(exist_ok=True)
fd, pending = tempfile.mkstemp(prefix=".execution-hold-", suffix=".tmp", dir=root)
try:
    with os.fdopen(fd, "w") as handle:
        json.dump({"reason": "Execution paused for storage restore; reconcile pending work and provider outcomes before resuming", "created_at": datetime.now(timezone.utc).isoformat(), "requires_review": True}, handle)
        handle.flush()
        os.fsync(handle.fileno())
    os.replace(pending, root / ".execution-paused.json")
    directory = os.open(root, os.O_RDONLY)
    try:
        os.fsync(directory)
    finally:
        os.close(directory)
finally:
    if os.path.exists(pending):
        os.unlink(pending)
'
}

resume_execution() {
  resolve_context
  [[ "$CONFIRM_VOLUME" == "$VOLUME_NAME" ]] || die "Resume requires --confirm-volume $VOLUME_NAME"
  [[ "$ACKNOWLEDGE_RECONCILED" == true ]] || die "Resume requires --acknowledge-reconciled after reviewing restored queue/provider outcomes"
  local consumer
  while IFS= read -r consumer; do
    [[ -z "$consumer" ]] && continue
    if [[ "$MANAGED_CONTEXT" == true && "$CONTAINER_ID" == "$consumer"* ]]; then
      continue
    fi
    die "Execution cannot resume while another volume consumer is running: $consumer"
  done < <(running_volume_consumers)
  run_helper --rm --network none --read-only --cap-drop ALL \
    --security-opt no-new-privileges --user "$DATA_OWNER" \
    --entrypoint python --mount "type=volume,src=$VOLUME_NAME,dst=/source" \
    "$IMAGE_ID" -c 'from pathlib import Path; Path("/source/projects/.execution-paused.json").unlink(missing_ok=True)'
  log "Execution hold cleared for $VOLUME_NAME; enabled queues/policies may now resume"
}

restore_backup() {
  prepare_backup_dir
  verify_archive >/dev/null
  resolve_context
  [[ -n "$CONFIRM_VOLUME" ]] || die "Restore requires --confirm-volume $VOLUME_NAME"
  [[ "$CONFIRM_VOLUME" == "$VOLUME_NAME" ]] || die "Confirmation did not exactly match target volume $VOLUME_NAME"
  # Hold is independent of the restored SQLite state and is written before the
  # pre-restore backup can restart the backend. Reapply after replacement too.
  set_execution_hold

  local backup_args=(backup --backup-dir "$BACKUP_DIR" --keep 0)
  if [[ "$MANAGED_CONTEXT" == true ]]; then
    backup_args+=(--compose-file "$COMPOSE_FILE" --env-file "$ENV_FILE_PATH" --service "$SERVICE")
  else
    backup_args+=(--volume "$VOLUME_NAME" --image "$IMAGE_ID")
  fi

  local pre_restore_archive
  log "Creating mandatory pre-restore backup"
  pre_restore_archive="$(TWEETMAPPER_STORAGE_PARENT_LOCK_ID="$OPERATION_LOCK_ID" TWEETMAPPER_STORAGE_PARENT_LOCK_VOLUME="$VOLUME_NAME" TWEETMAPPER_STORAGE_RECOVERY_BACKUP=true "$0" "${backup_args[@]}")"
  [[ -f "$pre_restore_archive" ]] || die "Pre-restore backup was not created"
  RECOVERY_ARCHIVE="$pre_restore_archive"
  local forensic_baseline
  forensic_baseline="$(python3 -c 'import json,sys; print("true" if json.load(open(sys.argv[1])).get("forensic") else "false")' "$pre_restore_archive.json")"

  STAGE_VOLUME="tweetmapper-restore-stage-$(date -u '+%Y%m%dT%H%M%SZ')-$$"
  [[ "$STAGE_VOLUME" =~ ^tweetmapper-restore-stage-[0-9TZ-]+$ ]] || die "Unsafe staging volume name"
  docker volume create --label tweetmapper.storage-role=restore-stage "$STAGE_VOLUME" >/dev/null
  # New Docker volumes start root-owned. This isolated initialization needs
  # CHOWN only; extraction, target replacement, and rollback run without caps.
  run_helper --rm \
    --network none \
    --read-only \
    --cap-drop ALL \
    --cap-add CHOWN \
    --security-opt no-new-privileges \
    --user 0:0 \
    --entrypoint /bin/sh \
    --mount "type=volume,src=$STAGE_VOLUME,dst=/stage" \
    "$IMAGE_ID" -c "chown $DATA_OWNER /stage"
  extract_archive_to_stage "$STAGE_VOLUME"

  quiesce_volume
  log "Replacing confirmed target volume $VOLUME_NAME"
  RESTORE_IN_PROGRESS=true
  if ! replace_target_from_stage "$STAGE_VOLUME"; then
    if rollback_target "$pre_restore_archive"; then
      set_execution_hold
      RESTORE_IN_PROGRESS=false
      if [[ "$forensic_baseline" == true ]]; then
        BACKEND_WAS_RUNNING=false
        die "Restore failed; the prior corrupt state was recovered from quarantine. Backend remains stopped; recover from a healthy archive."
      fi
      resume_backend
      die "Restore failed; the pre-restore volume state was recovered"
    fi
    BACKEND_WAS_RUNNING=false
    die "Restore and automatic rollback both failed; backend remains stopped. Recover from $pre_restore_archive"
  fi

  set_execution_hold
  RESTORE_IN_PROGRESS=false
  resume_backend
  remove_stage_volume
  log "Restore completed successfully; rollback point: $pre_restore_archive"
  printf '%s\n' "$pre_restore_archive"
}

parse_options "$@"
cd "$REPO_DIR"

case "$COMMAND" in
  backup) create_backup ;;
  verify) verify_archive ;;
  restore) restore_backup ;;
  resume-execution) resume_execution ;;
  -h|--help|help|"") usage; [[ -n "$COMMAND" ]] || exit 1 ;;
  *) usage >&2; die "Unknown command: $COMMAND" ;;
esac
