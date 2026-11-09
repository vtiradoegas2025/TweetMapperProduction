# Runtime secrets and gateway-only identity

TweetMapper can load credentials from AWS Secrets Manager at backend startup.
The repository includes IAM examples and a metadata-only EC2 environment
example under [deploy/aws/](../deploy/aws/). Use [the setup assistant](SETUP.md)
for new or existing EC2 hosts; this guide describes the secret schema, role
permissions and runtime identity configuration.

The existing authenticated gateway continues to control access. Explicit
gateway identity can operate without a Flask signing key because that mode
disables Flask sessions and browser identity cookies entirely. No new login
system is introduced.

## Choose the runtime profile

| Setting | Behavior |
| --- | --- |
| `TWEETMAPPER_SECRETS_PROVIDER=environment` | Default existing environment-based credentials |
| `TWEETMAPPER_SECRETS_PROVIDER=aws_secrets_manager` | Fetch and validate the selected JSON secret at startup |
| `TWEETMAPPER_AWS_SECRET_ID` | Selected secret; use its complete ARN |
| `AWS_REGION` | Explicit Secrets Manager Region; `AWS_DEFAULT_REGION` is accepted as fallback |
| `TWEETMAPPER_IDENTITY_MODE=auto` | Default existing identity behavior; Flask signing key remains required |
| `TWEETMAPPER_IDENTITY_MODE=browser` | Signed browser identity; Flask signing key required, trusted identity header must be unset |
| `TWEETMAPPER_IDENTITY_MODE=gateway` | Trusted per-analyst header required; no Flask session key or cookie identity |
| `TWEETMAPPER_IDENTITY_HEADER` | Header the authenticated gateway replaces with its stable principal |
| `TWEETMAPPER_ADMIN_ACTORS` | Exact trusted principals or actor IDs permitted to maintain shared state |

Setting an identity header alone does not waive the signing-key requirement.
Select `gateway` explicitly to run without a Flask secret. In that mode, missing
principals return 401; the server never creates a local browser identity as a
fallback. Sending an old browser cookie does not select that old analyst.

## Prepare the secret JSON

In Secrets Manager, store a JSON object as the secret string. Select the generic
secret type rather than assuming a database rotation schema. These are the only
accepted keys:

| Key | Requirement in AWS mode |
| --- | --- |
| `TWITTERAPIIO_KEY` | Required provider key |
| `GEOSERVER_USER`, `GEOSERVER_PASSWORD` | Optional pair; both required when non-secret `GEOSERVER_URL` is configured |
| `FLASK_SECRET_KEY` | Required for `auto`/`browser`; omit for gateway-only operation |
| `FLASK_SECRET_KEY_FALLBACKS` | Optional JSON array of at most ten previous signing keys |

Use [the gateway example](../deploy/aws/secret-value.gateway.example.json) for
the no-Flask-key profile, or [the browser example](../deploy/aws/secret-value.browser.example.json)
when retaining signed browser identity. Replace placeholders through an approved
secret-management workflow. Add the GeoServer credential pair only when that
optional connection is configured; keep its URL, workspace and datastore in
ordinary deployment metadata.

The JSON object is a complete replacement, not a patch. Unsupported keys,
incorrect types, missing required credentials or retrieval failures stop startup.
AWS mode clears the supported credential environment variables before applying
the validated secret. Old `.env` values do not rescue a failed or incomplete AWS
secret. Do not put behavior settings such as identity mode or administrator
allowlists inside this JSON object.

## Grant the EC2 role narrow read permission

Use the EC2 instance profile and temporary role credentials rather than AWS
access keys in `.env`, images or source. AWS describes the role/profile setup in
its [EC2 application role guide](https://docs.aws.amazon.com/IAM/latest/UserGuide/id_roles_use_switch-role-ec2.html).
Do not mount a maintainer's `~/.aws` directory into the application container.
Remove stale static AWS credential variables, which can take precedence over
the instance role in the [SDK credential chain](https://docs.aws.amazon.com/boto3/latest/guide/credentials.html).

The IAM examples separate three policies:

1. [EC2 trust policy](../deploy/aws/instance-role-trust.example.json): permits
   EC2 to assume the role. Attach the role through an instance profile.
2. [Runtime secret read](../deploy/aws/read-runtime-secret.example.json): only
   `secretsmanager:GetSecretValue`, scoped to the exact complete secret ARN.
3. [Optional customer-managed-key decrypt](../deploy/aws/decrypt-runtime-secret-cmk.example.json):
   only `kms:Decrypt` on that exact KMS key, restricted to the regional Secrets
   Manager service and the selected secret's encryption context.

Replace the illustrative account, Region, key ID and complete secret ARN
consistently. The secret ARN includes its generated six-character suffix. Do
not broaden these examples to `Resource: "*"`, add secret write/delete/rotation
permissions to the runtime role, or grant `ListSecrets` for this loader.
`DescribeSecret` is not needed by the application's direct `GetSecretValue`
startup fetch. See AWS's [individual-secret policy example](https://docs.aws.amazon.com/secretsmanager/latest/userguide/auth-and-access_iam-policies.html).

For the usual AWS-managed `aws/secretsmanager` key, omit the optional custom-key
policy. With a customer-managed key, its key policy must also permit this role's
use directly or through valid IAM delegation. The app's IAM statement alone
does not override a restrictive key policy. `kms:ViaService` and
`kms:EncryptionContext:SecretARN` narrow the decrypt permission as described in
[Secrets Manager encryption](https://docs.aws.amazon.com/secretsmanager/latest/userguide/security-encryption.html).
The examples assume same-account use in the ordinary AWS commercial partition.

Review the role's effective permissions, including its existing policies. Adding
a narrow statement does not remove broader permissions already granted to a
shared host role.

## Make role credentials reachable from the container

Require IMDSv2 (`HttpTokens=required`). For a Docker bridge container that obtains
the EC2 role directly, the token response may need a hop limit of two. AWS
documents why a hop limit of one can prevent container access in its
[metadata access guidance](https://docs.aws.amazon.com/AWSEC2/latest/UserGuide/instancedata-data-retrieval.html).
Configure the Region explicitly; allow HTTPS access to the regional Secrets
Manager endpoint through the host's approved egress or VPC endpoint.

Choose the boundary deliberately on this shared GeoServer/WordPress host.
An EC2 instance role is shared by applications on the instance; hop limit two
does not give TweetMapper a separate role. Other containers able to reach IMDS
may obtain the same role credentials. Do not expose IMDS to untrusted workloads.

If that shared boundary is unsuitable, keep IMDS limited to host access and use
a separately reviewed host-fetch process. It can use the host instance role to
fetch the JSON and supply a root-owned, mode-600 runtime environment file outside
the checkout, preferably on `/run` tmpfs. In that alternative the app uses
`TWEETMAPPER_SECRETS_PROVIDER=environment`; disable the in-app AWS selector and
include the necessary non-secret configuration in the runtime file too. The
host process must handle escaping and validation, avoid stdout/shell tracing,
and replace files atomically. A host-fetch helper is not supplied by this
repository. Container access to IMDS can remain blocked in that arrangement.

Both approaches leave Docker administrators and privileged host processes in
the trust boundary. A Secrets Manager fetch is not container isolation.

## Start the metadata-only AWS/gateway profile

The setup assistant prepares its own generated Compose profile. Use its saved
settings for routine actions; see [Setup](SETUP.md#routine-commands). The direct
Compose commands below describe the manually managed Traefik profile. For an
assistant-managed host, select `/etc/tweetmapper/setup/compose.json` instead of
`docker/docker-compose.ec2.yml`; do not start an additional profile.

Copy [runtime.env.example](../deploy/aws/runtime.env.example) outside the
checkout, for example to `/etc/tweetmapper/.env`, with mode 600. Replace the ARN,
Region, trusted header name and administrator principal. Keep optional GeoServer
URL blank until its credential pair is present in the secret. Retain the other
hosting, quota and backup metadata needed by this deployment.

The gateway must supply a distinct, stable principal for each analyst, preferably
an immutable user ID. A shared account or constant `authenticated` header would
make everyone the same analyst. The gateway must strip caller-supplied values
and write its own header; prevent direct requests from bypassing that boundary.
Use a principal header such as `X-Auth-Request-User`, not `Authorization`,
`Cookie`, an API-key header or a signed access-token header. Credential-bearing
header names are rejected at startup; tokens must not become persisted actor IDs.
If no per-person principal is available, retain browser mode and a signing key
instead of pretending that a shared header identifies ten people.

Once IAM, networking and the secret are ready, validate and start the existing
EC2 Compose profile:

```bash
ENV_FILE=/etc/tweetmapper/.env docker compose --env-file /etc/tweetmapper/.env -f docker/docker-compose.ec2.yml config --quiet
ENV_FILE=/etc/tweetmapper/.env docker compose --env-file /etc/tweetmapper/.env -f docker/docker-compose.ec2.yml up -d --build --wait
```

Use `config --quiet`; the expanded configuration can contain plaintext values
when testing an environment/host-fetch profile. Do not retrieve a secret to the
terminal just to check connectivity. Check worker-owned `/health` through the
normal deployment path and `/api/team/me` through the authenticated gateway.
Health establishes configuration, not paid provider access or live GeoServer
publishing.

For an explicit preflight before starting the backend, the configuration checker
loads and validates the selected secret without creating a Flask app, running
jobs or contacting the tweet/GeoServer providers:

```bash
ENV_FILE=/etc/tweetmapper/.env docker compose --env-file /etc/tweetmapper/.env -f docker/docker-compose.ec2.yml run --rm --no-deps tweetmapper-backend python -m backend_api.services.runtime_secrets --check
```

This makes an AWS read in AWS mode and prints configuration status only. It is
a separate short-lived process; the backend fetches again when it starts.
Ordinary backup/restore and local state inspection do not need this preflight.

## Startup cache, maintenance and rotation

The backend requests `AWSCURRENT` once and caches the validated result in its
process. It loads before application configuration and provider validation.
Selecting environment mode performs no AWS fetch. This follows AWS's
[client-side caching recommendation](https://docs.aws.amazon.com/secretsmanager/latest/userguide/retrieving-secrets-python.html),
but the app intentionally uses a startup snapshot rather than a background
refreshing cache. IAM credentials may refresh normally through the SDK; the
application secret value remains unchanged until a new backend process starts.

Fetched values exist in that worker's memory/environment. They are not added
to Docker's original configured environment or automatically inherited by a
new `docker exec` process. Read health/state from the running worker; do not
diagnose secret loading by printing `env`, `docker inspect`, SDK responses or
debug logs. Backup/restore helpers and local database inspection do not need
to fetch secret values.

Changing the JSON in Secrets Manager does not change a provider API key or
GeoServer password at its source, and does not refresh the running worker.
Coordinate each rotation:

1. Pause autonomous policies, finish/cancel active work and stop streams using
   the current credentials. Confirm owned-rule cleanup and reconcile uncertain
   provider attempts before revoking the old provider key.
2. Arrange a maintenance window or overlapping credentials supported by the
   external service. Update the provider/GeoServer account and the complete
   Secrets Manager JSON together. Preserve unrelated required fields.
3. Recreate the backend so a new process reads `AWSCURRENT`; a frontend rebuild
   is unnecessary for a credential-only change:

   ```bash
   ENV_FILE=/etc/tweetmapper/.env docker compose --env-file /etc/tweetmapper/.env -f docker/docker-compose.ec2.yml up -d --no-deps --force-recreate --wait tweetmapper-backend
   ```

4. Verify health and gateway identity without displaying credentials. The
   administrator separately verifies bounded provider access and optional live
   GeoServer publication before resuming policies.

Do not enable an AWS rotation schedule and assume it also rotates these
third-party credentials; no provider-specific rotation function is supplied.
For a coordinated rollback, the actual external credential must still work.
AWS version labels such as `AWSCURRENT` and `AWSPREVIOUS` identify stored versions,
as documented in [secret versions](https://docs.aws.amazon.com/secretsmanager/latest/userguide/whats-in-a-secret.html);
switching labels cannot reactivate a revoked external credential.

GeoServer password rotation must include its server-side account and any other
applications sharing that account. Prefer a dedicated publication account with
the needed workspace permissions. Configure the GeoServer service separately;
changing a stored secret does not change its server-side account.

## Cookie-key rotation and ownership migration

Gateway-only deployments omit Flask key material and skip cookie-key rotation.
For browser/auto mode, put the new signing key in `FLASK_SECRET_KEY` and retain
needed old keys in the JSON array `FLASK_SECRET_KEY_FALLBACKS` before restarting.
New cookies use the new key; valid old cookies can retain their analyst ID while
being reissued. Remove old keys only after the migration/expiry window. Removing
a needed fallback early creates a new browser analyst identity.

Moving from browser identity to gateway identity is a different migration.
`analyst:<browser-id>` and `upstream:<principal>` are distinct actor IDs. Configure
a trusted gateway administrator in `TWEETMAPPER_ADMIN_ACTORS` before switching modes,
back up the full data/control state, and drain active edits/jobs. After switching,
the administrator can use the explicit project claim/takeover flow with its current
revision. Old author IDs and history remain intact.

Project takeover does not silently reassign old personal annotation layers or
private views. Readable old layers can be copied into a new analyst-owned layer;
personal settings can be recreated deliberately. Do not edit actor IDs in the
database ad hoc or reuse another person's browser cookie as a migration method.
See [Team operations](TEAM_OPERATIONS.md) and [storage recovery](STORAGE_BACKUP.md).

## Runtime profile validation

- IAM is limited to the selected ARN and, when applicable, the selected KMS key;
  the complete role/key/resource policy and network path have been reviewed.
- AWS startup succeeds with metadata-only container configuration. No static
  SDK access keys or secret values are in the image, checkout or metadata file.
- Denied IAM, missing secret, wrong Region, invalid JSON/type/key and missing
  required fields fail startup with redacted errors, even if old environment
  credentials are still present.
- Repeated application creation in one process uses the cached value; a new
  process reads the newly selected version. Health and ordinary requests do not
  fetch the secret again.
- Gateway mode works without `FLASK_SECRET_KEY`, sends no analyst session cookie,
  rejects a missing identity header and gives two real principals distinct stable
  IDs. Spoofed client headers are replaced by the gateway. Explicit browser mode
  plus a configured identity header is rejected.
- In cookie mode, the rotation/fallback check preserves an existing actor ID.
  Ownership migration and administrator recovery have been rehearsed separately.
- Provider and GeoServer credential rotations are coordinated with the actual
  external accounts and backend recreation; uncertain paid work is not replayed.

Repository tests validate code and example syntax. They do not establish that a
real IAM role, KMS policy, metadata hop limit, gateway or external credential has
been configured correctly. The setup assistant provisions AWS resources only
through its explicit provisioning path; the example JSON and environment files
do nothing until used.
