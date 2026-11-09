# AWS deployment assets

Run `python3 setup.py` from the repository root for guided AWS setup. Choose
provisioning a new EC2 host or configuring an existing host. See
[Setup](../../docs/SETUP.md) for prerequisites and access options.

The CloudFormation template creates or configures infrastructure when explicitly
deployed. The example policy and environment files do nothing on their own.

| File | Purpose |
| --- | --- |
| `tweetmapper.cloudformation.json` | EC2 provisioning and least-privilege runtime role configuration |
| `instance-role-trust.example.json` | Trust policy for an EC2 instance-profile role |
| `read-runtime-secret.example.json` | Runtime permission to read one exact secret ARN |
| `decrypt-runtime-secret-cmk.example.json` | Optional permission when that secret uses a customer-managed KMS key |
| `secret-value.gateway.example.json` | Minimal secret JSON for explicit gateway-only identity |
| `secret-value.browser.example.json` | Secret JSON when browser session identity is retained |
| `runtime.env.example` | Non-secret Compose metadata for the AWS/gateway deployment |

## CloudFormation modes

`ProvisionInstance=false` is the template default. In that mode, no instance,
network or data volume is created. Set `ExistingRoleName` to add a secret-read
policy to a role already attached to the host. If no role name is supplied, the
template creates an EC2 role and instance profile that must be attached to the
intended host.

With `ProvisionInstance=true`, the template creates a dedicated VPC, subnet,
internet gateway and security group, an Amazon Linux 2023 instance and a separate
encrypted gp3 data volume. Only SSH is admitted from `AllowedSshCidr`; no public
HTTP, HTTPS or application port is opened. Require a restricted SSH source CIDR
and use an SSH tunnel unless integrating a separately configured authenticated
gateway. IMDSv2 is required, with hop limit two for the application container.

The data volume mounts at `/srv/tweetmapper/data`. Bootstrap checks its volume
identity, formats only a blank volume and mounts it by filesystem UUID. The
volume is retained on stack deletion or replacement. Keep a separate
[backup](../../docs/STORAGE_BACKUP.md); retained volumes still incur charges and
need an explicit recovery or removal plan.

The host waits for the exact NVMe volume identity and preserves recognized
ext4/XFS filesystems. It refuses unknown or partitioned disks. Docker is gated
on that data mount at boot, preventing the application from quietly writing to
the root disk if the EBS filesystem is missing. Successful bootstrap is recorded
in `/var/lib/tweetmapper/data-volume-ready`; inspect cloud-init logs and the
bootstrap failure marker if readiness is absent.

The assistant reuses outputs from a completed host stack on repeat runs.
Deliberately review infrastructure updates rather than blindly redeploying that
stack: a changed AMI can replace the instance while its retained volume still
requires a planned attachment and recovery process.

| Parameter | Purpose / default |
| --- | --- |
| `ProvisionInstance` | `false` for role configuration; `true` for a new host |
| `RuntimeSecretArn` | Required complete Secrets Manager ARN |
| `KmsKeyArn` | Optional customer-managed key ARN; blank for the AWS-managed key |
| `ExistingRoleName` | Optional existing role to receive the narrow policy |
| `KeyName` | Existing EC2 key pair; required for a new host |
| `AllowedSshCidr` | IPv4 `/8`–`/32`; restrictive default `127.0.0.1/32` must be changed for remote access |
| `InstanceType` | `t3.large` by default; `t3` or `m6i` large/xlarge/2xlarge x86 Nitro instances |
| `LatestAmiId` | Systems Manager parameter for Amazon Linux 2023 x86-64 |
| `DataVolumeSize` | `60` GiB |

Outputs include `RuntimeRoleName` and `InstanceProfileName`. New-host mode also
returns `InstanceId`, `PublicIp`, `SSHUser` (`ec2-user`) and `DataVolumeId`;
instance/data outputs are empty in role-only mode. Host software installation
and application configuration are handled by the setup assistant, separately
from the infrastructure template.

## Runtime permissions and secret examples

Replace the illustrative Region, account ID, complete secret ARN including its
six-character suffix, and KMS key ARN consistently. Keep the exact resources;
do not replace them with `*`. The KMS statement is unnecessary for the normal
AWS-managed `aws/secretsmanager` key. Its conditions bind decryption to the
same secret through the regional Secrets Manager service.

An AWS administrator attaches the relevant permission statements to the
instance-profile role. A role trust policy and an instance profile are separate
from the secret's permissions. When using an existing role, review its other
policies too; adding this statement does not remove broader existing access.

Read [the runtime secrets guide](../../docs/SECRETS_MANAGER.md) before configuring
credentials, container access to IMDS, ownership migration or rotation. These
examples target the ordinary AWS commercial partition and same-account use;
cross-account or other-partition deployments need their own reviewed policies.
