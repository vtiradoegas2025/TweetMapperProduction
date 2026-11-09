# Deployment & CI/CD

CI runs on every PR and pushes to `main` (`.github/workflows/ci.yml`). CD builds + pushes images
and deploys to EC2 on a version tag (`.github/workflows/cd.yml`). Deployment
credentials live in **GitHub Actions / Environment secrets**; application
credentials use the host runtime environment or optional AWS Secrets Manager.
Never commit secret values to the repo.

## One-time setup

Use [the setup assistant](SETUP.md) to configure local Docker or an EC2 host.
The steps below describe repository CI/CD and the existing Traefik deployment.
The CD workflow uses `docker/docker-compose.ec2.yml`, not the setup script's
generated Compose file. A setup-managed installation uses its saved settings
and source-update path. Before adopting CD for it, align the Compose profile,
data volume and host paths deliberately; do not start a second profile against
the same deployment.

### 1. Branch protection
Settings → Branches → protect `main`: require these CI checks before merge:

| Job | Check | Validation |
|---|---|---|
| `backend` | Backend (tests, py3.11) | Runtime/dev dependency install, byte-compilation, full pytest suite on Python 3.11 |
| `frontend` | Frontend (typecheck, test, build) | Locked npm install, TypeScript, frontend tests, production build on Node 24 LTS |
| `setup-infrastructure` | Setup and CloudFormation | Standard-library setup checks on Python 3.9 and pinned CloudFormation linting across AWS partitions |
| `docker-build` | Docker images build (no push) | Compose validation, isolated storage/release regressions, both image builds, fresh image startup/native-import/backend-recreation checks |

Dependency audits are advisory and do not block merges. Review their output
alongside the required checks. Operation checks install pinned PyYAML tooling;
release-routing regressions fail rather than silently skipping without it.

### 2. Production environment (manual approval)
Settings → Environments → **New environment `production`** → add a required
reviewer. The `deploy` job is gated on this.

### 3. Secrets
Add under Settings → Secrets and variables → Actions (and the `production`
environment for the deploy-only ones):

| Secret | Used by | Example / notes |
|---|---|---|
| `EC2_HOST` | deploy | EC2 public DNS or IP |
| `EC2_USER` | deploy | SSH user, e.g. `ubuntu` |
| `EC2_SSH_KEY` | deploy | Private key (PEM) for that user |
| `EC2_APP_DIR` | deploy | Repo checkout on the box containing `docker/`, e.g. `/opt/tweetmapper` |
| `GHCR_PULL_TOKEN` | deploy | PAT with `read:packages` so the box can pull (omit the login step if packages are public) |

`GITHUB_TOKEN` (auto-provided) is used to push images to GHCR — no setup needed.

### 4. On the EC2 host (once)
- Install Docker + the Compose plugin, and a Traefik stack (Let's Encrypt resolver `myresolver`).
- Create the runtime env file **outside** the repo: `/etc/tweetmapper/.env` (mode 600) with
  a generated `FLASK_SECRET_KEY` and the real `TWITTERAPIIO_KEY`. GeoServer values
  remain blank when optional publishing is unused. The CD
  workflow exports `ENV_FILE=/etc/tweetmapper/.env`, so no repo-local symlink is needed.
- Ensure the Traefik network name matches `TRAEFIK_NETWORK` (defaults to `traefik`) in
  `docker-compose.ec2.yml`; set it in the env file if different.
- The SSH deploy account needs Docker access, permission to read that private
  runtime file, and permission to write `.tweetmapper/release.json` in the host
  checkout. Keep the checkout current enough to include `scripts/deploy_release.py`.
- If authentication is configured on individual Traefik routers, set both
  `TWEETMAPPER_API_MIDDLEWARES` and `TWEETMAPPER_UI_MIDDLEWARES` to the existing
  authentication chain followed by the respective TweetMapper strip middleware.
  See [gateway routing](DEPLOY_EC2_GEOSERVER.md). Entry-point authentication
  continues to apply without these overrides.

The environment-based workflow remains the default. An optional instance-role
AWS Secrets Manager profile can keep this host file metadata-only; use
[Secrets Manager and strict gateway setup](SECRETS_MANAGER.md). In strict
`gateway` identity mode the existing trusted gateway supplies analyst identity,
Flask sessions are disabled, and no Flask signing key is required. Do not enable
that mode until direct/untrusted access cannot spoof the configured header.
The application validates the selected profile at startup; Compose intentionally
permits omitted local secret values so managed-secret profiles can parse.

## Deploying
- Finish active collections and jobs before replacement; running work does not
  resume across a backend restart. Back up the data volume first when changing
  deployment state; see [STORAGE_BACKUP.md](STORAGE_BACKUP.md).
- Tag a release: `git tag v1.2.3 && git push origin v1.2.3` → CD builds, pushes, and
  (after approval) deploys that tag. Roll back using a manual CD run with the
  current workflow on `main` and the earlier existing release tag in the required
  `tag` input. Manual runs only pull
  and deploy existing images; they never rebuild or overwrite the release.
- Both images are pinned to their pulled content digests before replacement.
  The repository owner is normalized to lowercase for valid GHCR image names.
  Retain release images in GHCR for the rollback window and never reuse release tags.
- CD invokes `scripts/deploy_release.py`. It requires an existing installation,
  verifies its data volume, signing/provider/identity settings and gateway labels,
  then acquires the same per-volume operation lock used by setup, backup and
  restore. Active jobs, streams, enabled automation or provider rules stop the
  update. An owned execution hold closes new-work admission during replacement;
  the backend is checked before the frontend is replaced. Existing holds are
  preserved. Pulling images happens before this short maintenance interval.
  The manual gateway profile must not publish host ports. Managed maintenance
  expects the standard `/data/projects`, `/data/archive`, `/data/uploads` and
  `/data/projects/.control.sqlite3` layout so admission and backup checks inspect
  the actual stores. A custom layout needs an explicit migration first.
- The EC2 checkout contains the Compose configuration and maintenance scripts.
  Update that checkout deliberately when configuration changes; image-only CD
  does not update host files. Keep the matching checkout available for rollbacks
  that also require reverting Compose configuration.
- `docker-compose.ec2.yml` pulls `${BACKEND_IMAGE}` / `${FRONTEND_IMAGE}`, which CD exports
  to the tagged images; `up --build` locally still builds from source.
- The host health checks require an HTTP-successful backend and running
  frontend. CD additionally checks `/health` JSON `status: ok` from inside the
  backend through the existing SSH session; it does not require unauthenticated
  access through the protected public domain. A placeholder Twitter key produces
  `degraded`. This verifies key configuration, not upstream
  authorization, account credit, or optional GeoServer connectivity.
- A failed CD health gate does not automatically roll back the running images.
  Its execution hold remains in place. Inspect the private
  `.tweetmapper/release.json` receipt and container logs, reconcile work, and use
  the explicit [execution-resume procedure](STORAGE_BACKUP.md) before retrying a
  retained release tag. Restoring volume data is a separate, explicit operation.
- Confirm UI routing through the usual authenticated browser after deployment.
  Internal service health does not establish that external routing is correct.

## Optional GeoServer publishing

The application and file downloads work without GeoServer. To enable publishing:

- Set `GEOSERVER_URL`, `GEOSERVER_USER`, and `GEOSERVER_PASSWORD` in the runtime env
  file, then recreate the backend so it receives the new settings. Use the
  GeoServer service root, not the TweetMapper UI path. Review workspace and
  timeout settings as needed.
- Confirm workspace write permission and GeoPackage support. Publishing uses
  the GeoPackage `file.gpkg` REST upload with one datastore per layer, preserving
  long field names, tweet text, and mixed geometries. Publish a small test
  collection and verify the resulting live layer before enabling that workflow.

## Team capacity, identity, and automation controls

The default backend uses one Gunicorn worker, 16 request threads, and at most ten
SSE viewers, retaining six request threads at that setting. Eight background jobs
can run globally; additional work waits in the durable queue (128 pending jobs).
Only a full queue rejects admission with a capacity response. Heavy radar
rendering retains its separate one-at-a-time limit.

The existing internal-domain access setup remains in place. With
`TWEETMAPPER_IDENTITY_HEADER` blank, each signed browser profile gets a stable
analyst ID; changing its display name does not change ownership. If the existing
gateway supplies a stable authenticated principal, set the header name only
where the trusted gateway overwrites it and untrusted/direct requests cannot
spoof it. `TWEETMAPPER_ADMIN_ACTORS` is an explicit comma-separated actor/principal
allowlist. Existing projects require an explicit ownership claim; shared changes
use the current revision and an editing lease. Personal views and artifact
selection do not promote shared defaults.

`AUTOMATION_SCHEDULER_ENABLED=true` allows the server coordinator to run, while
new SPC policies remain disabled until explicitly configured and enabled.
`QUEUE_DISPATCH_ENABLED=true` permits queued intents to dispatch; set it false
for a deliberately paused maintenance profile. Volume restore additionally
creates a durable execution hold requiring explicit reconciled resume.
`TWITTER_ACCOUNT_MAX_REQUESTS_PER_DAY=2000` caps shared daily request reservations;
`TWITTER_MANUAL_REQUEST_RESERVE=100` keeps request capacity for manual work. These
are request limits, not verified provider dollar pricing. Monitor usage before
changing them. The control database defaults to
`/data/projects/.control.sqlite3` inside the data volume; see the backup runbook.

## Persistent storage backups

The `tweetmapper-data` volume is deployment state and is not contained in the
container image or Git checkout. Configure the nightly systemd timer and an
off-host copy for the production host, then repeat the isolated restore drill
using [STORAGE_BACKUP.md](STORAGE_BACKUP.md) for that environment. Check restored
projects, permissions and a representative export before relying on a backup.
