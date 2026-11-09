# Setup

Run the setup assistant from the repository root:

```bash
python3 setup.py
```

The assistant uses Python 3.9 or newer and the standard library. Choose local
Docker, a new EC2 host, an existing EC2 host over SSH, or configuration on the
EC2 host itself. Review the displayed plan and confirm before applying setup.

## Command options

| Option | Behavior |
| --- | --- |
| `--mode local` | Set up Docker on this computer |
| `--mode aws-new` | Provision and configure a new EC2 deployment |
| `--mode aws-existing` | Configure a running EC2 instance over SSH |
| `--mode aws-host` | Configure this EC2 host directly |
| `--config FILE` | Read JSON settings from a selected file |
| `--output-dir DIR` | Select the generated configuration directory |
| `--configure-only` | Write local/on-host configuration without installing or starting Docker; unavailable for remote AWS provisioning modes |
| `--dry-run` | Print the configuration plan without running commands, writing files or changing AWS resources |
| `--yes` | Apply a complete JSON configuration without interactive questions |
| `--action setup\|start\|stop\|status\|logs` | Set up the deployment, or operate the saved installation; `setup` is the default |
| `--banner` | Show the terminal logo and exit |
| `--no-banner` | Suppress the logo |

Review a local plan without changing the machine:

```bash
python3 setup.py --mode local --dry-run
```

Inspect a prepared configuration and then apply it without prompts:

```bash
python3 setup.py --config /private/path/setup.json --dry-run
python3 setup.py --config /private/path/setup.json --yes
```

Prepare the full JSON settings before using `--yes`. Saved `settings.json` files
provide deployment metadata for repeat runs; secret values are omitted. Keep any
input JSON containing a `secrets` object outside the checkout or inside
`.tweetmapper/` or `secrets/`; these private locations are excluded from source
transfers and Docker builds. A dry run is a
static plan, not a check of AWS credentials, SSH connectivity or provider access.

## Local Docker

Install Python 3.9 or newer. On Windows, run this command inside WSL2 with
Docker Desktop integration, keeping the checkout and private setup directory in
the Linux filesystem. Native Windows setup is not supported. Docker and Compose
2.20 or newer must be available, or you can
approve their installation when prompted. Automated installation supports
Ubuntu/Debian and Amazon Linux 2023; macOS uses Homebrew and Docker Desktop.
Docker Desktop's first launch still requires completing its GUI setup and
starting the engine. Other systems require an existing working Docker/Compose
installation. Native Node, application Python packages and geospatial libraries
are supplied by the Docker build.

Have your twitterapi.io key available for tweet collection. Leaving it blank
permits local review without paid collection. The assistant generates a Flask
signing key when needed and preserves an existing valid key and custom `.env`
settings on repeat runs. Keep configuration files containing
credentials private and outside version control. GeoServer credentials are
optional and are needed only for publishing to a configured GeoServer service.

Choose the local Docker path to prepare the runtime environment and start both
services. The default port is loopback-only `9000`, with no published backend
port. Open <http://localhost:9000> when they are healthy. A first build can
take several minutes. A configuration-only run prepares the settings without
starting the application:

```bash
python3 setup.py --mode local --configure-only
```

Generated Compose and settings files live in the private `.tweetmapper/`
directory. The runtime environment remains in the repository's `.env` file.

See [the README](../README.md#start-here) for direct Compose commands,
[troubleshooting](TroubleShooting.MD) for startup failures, and
[frontend development](../frontend_ui/react-ui/README.md) for native UI work.

## Provision a new EC2 host

Prepare these inputs before selecting the new-host path:

- AWS CLI credentials authorized for CloudFormation, EC2, IAM and any secret/key
  creation selected in the plan. OpenSSH must be available and the network must
  permit SSH to the chosen host. Runtime application credentials use an EC2
  instance role instead of static AWS keys.
- An AWS Region and allowed IPv4 SSH source CIDR, usually your public address
  followed by `/32`. Use an existing EC2 key pair and private key, or let the
  assistant create a key pair and save its private key in the private output
  directory. The template creates a dedicated VPC and subnet for the host.
- An existing Secrets Manager runtime secret ARN, or the provider credentials
  needed to create a new secret. The secret must match the selected identity
  and optional GeoServer publication profiles.
- A host size and storage capacity suitable for the expected radar, DAT and
  collection retention. Rendering and full-volume backups need free space.

The assistant provisions a host through the repository's CloudFormation
template, then configures TweetMapper on it. The application stays private by
default; this path does not open public HTTP access. Use an SSH tunnel, or
integrate an existing authenticated gateway deliberately.

```bash
python3 setup.py --mode aws-new
```

Reruns reuse a completed stack's instance and outputs. They do not force a stack
update that could replace a host because the latest AMI changed. Keep the saved
settings and SSH private key; AWS cannot recover a lost private key. Plan
infrastructure replacement separately, with a backup and an explicit data-volume
recovery plan.

The new host uses Amazon Linux 2023 and an EC2 instance role. Its encrypted data
volume is separate from the instance and retained if the stack is deleted or
replaced. Retention protects the volume from routine stack removal; it is not
a backup. Review retained resources and charges when removing a deployment.
Secrets and SSH key pairs created separately by the setup script also need their
own retention/removal decisions; deleting a CloudFormation stack does not
automatically remove those resources.

See [AWS deployment assets](../deploy/aws/README.md) for the template and IAM
resources and [runtime secrets](SECRETS_MANAGER.md) for the secret schema,
instance-role permissions and IMDSv2 requirements.

## Configure an existing EC2 host

Prepare the host address, SSH user and authentication method. Confirm that the
user can install or run Docker and manage the application directories. Keep
unrelated services and their data separate from TweetMapper's deployment.

Remote setup adds a policy for the exact runtime secret to the existing instance
role, or creates and attaches a dedicated role/profile when none exists. It also
configures IMDSv2 and a hop limit of two for container access. The on-host path
requires the secret and instance role to be provisioned already. Customer-managed
KMS keys receive a scoped decrypt policy. Review the role's
existing permissions as well: adding a narrow policy does not remove broader
access. Containers need an approved route to role credentials and the regional
Secrets Manager endpoint.

Choose remote SSH configuration when running the setup script from your own
machine. Choose the on-host path when the checkout and setup script are already
on EC2. Both paths configure the application without provisioning another
instance.

```bash
python3 setup.py --mode aws-existing
```

For on-host configuration, run with permission to write the runtime files:

```bash
sudo python3 setup.py --mode aws-host --output-dir /etc/tweetmapper/setup
```

AWS runtime files use `/etc/tweetmapper/.env` and the private
`/etc/tweetmapper/setup/` directory. The environment file contains AWS/identity
metadata rather than the runtime secret values. Remote setup installs source
under `/opt/tweetmapper/releases/` and points `/opt/tweetmapper/current` to the
successful release. An existing deployment's volume and signing identity must
be preserved when adopting it; changing either creates a different data or
identity context.

## Access and analyst identity

For a private deployment, forward the application through SSH and open the
local forwarded address. For an existing Traefik deployment, use the documented
[gateway routing configuration](DEPLOY_EC2_GEOSERVER.md). A shared host or domain
does not automatically configure GeoServer publication.

The assistant prints the SSH tunnel command for the chosen host and key. Its
default shape is:

```bash
ssh -N -L 9000:127.0.0.1:9000 ec2-user@YOUR_EC2_HOST
```

Add your key option or SSH configuration as needed, keep the tunnel open and
visit <http://localhost:9000>. Traefik mode instead needs an existing Docker
network, TLS entrypoint, certificate resolver and authenticated gateway. It does
not create that gateway or its login configuration.

Browser identity uses a persistent signed cookie. A gateway deployment can
instead supply a stable authenticated identity for each analyst. The gateway
must overwrite caller-supplied identity headers and prevent direct access that
could bypass it. Gateway-only mode does not require a Flask signing key;
browser mode does. See [identity and runtime secrets](SECRETS_MANAGER.md) and
[team administration](TEAM_OPERATIONS.md) before assigning project ownership.

## Routine commands

From the original setup checkout, use the saved settings:

```bash
python3 setup.py --action status
python3 setup.py --action logs
python3 setup.py --action stop
python3 setup.py --action start
```

For a different setup output directory, pass its settings file explicitly:

```bash
python3 setup.py --config /private/path/settings.json --action status
```

Remote AWS modes forward these actions over SSH. On the EC2 host itself, use:

```bash
sudo python3 /opt/tweetmapper/current/setup.py --config /etc/tweetmapper/setup/settings.json --action status
```

Stop active collections and jobs and wait for finalization before stopping or
reconfiguring services. `start` starts the saved Compose profile; rerun setup
when changing configuration or rebuilding source. These operations retain the
data volume. `stop` stops containers; it does not stop or delete the EC2 instance
or its billable storage. Do not delete it as part of a restart.

## Operating the deployment

After startup, inspect Compose health and open the application through the
intended access path. Health reports configuration; it does not make a paid
provider request or verify GeoServer permissions. Do not enable Autopilot until
its area, activity sources and finite limits are configured and previewed.

The data volume contains projects, evidence and the team/automation control
database. Retain it across updates. Configure [backups and restore
drills](STORAGE_BACKUP.md), including an off-host copy, before relying on the
deployment for ongoing work. [Deployment and CI/CD](DEPLOYMENT.md) describes
tagged image updates and rollback separately from setup.

That CD workflow targets the manual Traefik Compose profile. It does not
automatically manage the setup script's generated profile or versioned source
releases. Keep their configuration and data-volume choices aligned before
switching deployment methods.

New-host AWS deployments mount the retained EBS filesystem at
`/srv/tweetmapper/data` through a named Docker local-driver volume. The normal
backup helpers still operate on that named volume. Select the generated Compose
profile when using them, as described in the backup guide.

## AWS resource lifecycle

New deployments create billable EC2 and EBS resources. The setup plan lists the
instance type, disk size, SSH CIDR and runtime secret before you apply it. A
completed new-host stack is reused on subsequent runs; changing infrastructure
requires a reviewed CloudFormation change set.

Stop collection work and back up the data before removing a deployment. Deleting
the stack retains the encrypted data volume. Runtime secrets and generated EC2
key pairs are created separately and remain until you explicitly remove them.
Their public identifiers and the private-key path are recorded in the protected
local setup settings. Keep the private key; AWS cannot recover it.

When migrating browser identity from an environment file to an existing runtime
secret, setup checks that the secret preserves the previous signing key or a
fallback key. That migration requires the operator to read the selected secret.
Its payload is kept in memory and never printed, passed as a command argument, or
included in the source archive. Using the target's existing managed secret does
not require this migration read.

If a setup operation leaves an execution hold, inspect Operations, disable
Autopilot and reconcile pending work before using the documented
[resume procedure](STORAGE_BACKUP.md). Setup never removes an unrelated restore
hold.

## Setup development checks

Run the standard-library installer and infrastructure checks without creating
cloud resources:

```bash
python3 -m unittest tests.test_setup tests.test_cloudformation_setup tests.test_buildx_setup
```

For isolated Docker credential-format checks, enable the optional integration
cases. They use disposable containers with no application data volume or network:

```bash
TWEETMAPPER_SETUP_REAL_COMPOSE=1 TWEETMAPPER_SETUP_REAL_DOCKER=1 python3 -m unittest tests.test_setup
```

Buildx 0.17 or newer is required for image builds. On supported Linux hosts, setup
can install checksum-verified Compose and Buildx plugins when missing or outdated.
The existing Docker package files remain intact.

For an existing gateway, keep its authentication middleware chain configured.
Setup preserves detected remote middleware names and accepts an explicit
`gateway_middlewares` list for custom routing. Generated Traefik traffic passes
through nginx before reaching Flask; the default trusted proxy count is two and
can be overridden with `trusted_proxy_count` when the gateway has more hops.
