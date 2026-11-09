"""Offline provisioning contracts and simulated disk bootstrap safety.

No AWS API, real block device, mount or format operation is used. Run with
``python -m unittest tests.test_cloudformation_setup -v``.
"""
import json
import os
from pathlib import Path
import re
import shlex
import subprocess
import sys
import tempfile
import unittest


REPO = Path(__file__).resolve().parents[1]
TEMPLATE = json.loads((REPO/'deploy/aws/tweetmapper.cloudformation.json').read_text())
NO_VALUE = object()


def resolve(value, parameters, *, region='us-east-1', suffix='amazonaws.com'):
    if isinstance(value, list):
        return [item for item in (resolve(entry, parameters, region=region, suffix=suffix) for entry in value)
                if item is not NO_VALUE]
    if not isinstance(value, dict):
        return value
    def recurse(entry):
        return resolve(entry, parameters, region=region, suffix=suffix)
    if 'Ref' in value:
        name = value['Ref']
        return {'AWS::NoValue': NO_VALUE, 'AWS::Region': region, 'AWS::URLSuffix': suffix,
                'AWS::Partition': 'aws-cn' if suffix.endswith('.cn') else 'aws',
                'AWS::StackId': 'arn:aws:cloudformation:us-east-1:111122223333:stack/test/unique-stack-id',
                **parameters}.get(name, 'physical-' + name)
    if set(value) == {'Condition'} and isinstance(value['Condition'], str):
        return recurse(TEMPLATE['Conditions'][value['Condition']])
    if 'Fn::Equals' in value:
        left, right = value['Fn::Equals']
        return recurse(left) == recurse(right)
    if 'Fn::Not' in value:
        return not recurse(value['Fn::Not'][0])
    if 'Fn::Or' in value:
        return any(recurse(entry) for entry in value['Fn::Or'])
    if 'Fn::If' in value:
        condition, yes, no = value['Fn::If']
        return recurse(yes if recurse({'Condition': condition}) else no)
    if 'Fn::Sub' in value:
        return re.sub(r'\$\{([^}]+)\}', lambda match: str(recurse({'Ref': match[1]})), value['Fn::Sub'])
    if 'Fn::Join' in value:
        separator, entries = value['Fn::Join']
        return separator.join(str(recurse(entry)) for entry in entries)
    if 'Fn::Split' in value:
        separator, entry = value['Fn::Split']
        return recurse(entry).split(separator)
    if 'Fn::Select' in value:
        index, entries = value['Fn::Select']
        return recurse(entries)[int(index)]
    return {key: result for key, entry in value.items() if (result := recurse(entry)) is not NO_VALUE}


def parameters(**overrides):
    return {**{name: value.get('Default', '') for name, value in TEMPLATE['Parameters'].items()},
            'RuntimeSecretArn': 'arn:aws:secretsmanager:us-east-1:111122223333:secret:tweetmapper/runtime-AbCdEf',
            **overrides}


def resource_names(settings):
    return {name for name, resource in TEMPLATE['Resources'].items()
            if not resource.get('Condition') or resolve({'Condition': resource['Condition']}, settings)}


def bootstrap_source():
    encoded = TEMPLATE['Resources']['Host']['Properties']['UserData']['Fn::Base64']
    return resolve(encoded, {'DataVolume': 'vol-0123456789abcdef0'})


class CloudFormationContractTest(unittest.TestCase):
    def test_existing_role_mode_attaches_only_scoped_inline_policy(self):
        settings = parameters(ProvisionInstance='false', ExistingRoleName='existing-server-role')
        self.assertEqual(resource_names(settings), {'RuntimeSecretPolicy'})
        policy = resolve(TEMPLATE['Resources']['RuntimeSecretPolicy']['Properties'], settings)
        self.assertEqual(policy['Roles'], ['existing-server-role'])
        self.assertEqual(policy['PolicyDocument']['Statement'], [{
            'Sid': 'ReadOnlySelectedRuntimeSecret', 'Effect': 'Allow',
            'Action': 'secretsmanager:GetSecretValue', 'Resource': settings['RuntimeSecretArn']}])
        self.assertEqual(resolve(TEMPLATE['Outputs']['InstanceProfileName']['Value'], settings), '')

    def test_existing_host_without_role_creates_only_ec2_role_profile_and_policy(self):
        settings = parameters(ProvisionInstance='false')
        self.assertEqual(resource_names(settings), {'RuntimeRole', 'RuntimeInstanceProfile', 'RuntimeSecretPolicy'})
        self.assertEqual(resolve(TEMPLATE['Outputs']['RuntimeRoleName']['Value'], settings), 'physical-RuntimeRole')
        self.assertEqual(resolve(TEMPLATE['Outputs']['InstanceProfileName']['Value'], settings), 'physical-RuntimeInstanceProfile')
        for name in ('InstanceId', 'PublicIp', 'SSHUser', 'DataVolumeId'):
            self.assertEqual(resolve(TEMPLATE['Outputs'][name]['Value'], settings), '')

    def test_new_host_uses_dedicated_network_and_only_ssh_ingress(self):
        settings = parameters(ProvisionInstance='true', KeyName='selected-key')
        self.assertEqual(resource_names(settings), set(TEMPLATE['Resources']))
        resources = TEMPLATE['Resources']
        self.assertEqual(resources['HostSecurityGroup']['Properties']['SecurityGroupIngress'], [
            {'IpProtocol': 'tcp', 'FromPort': 22, 'ToPort': 22, 'CidrIp': {'Ref': 'AllowedSshCidr'}}])
        self.assertEqual(resources['Host']['Properties']['MetadataOptions'], {
            'HttpTokens': 'required', 'HttpPutResponseHopLimit': 2, 'HttpEndpoint': 'enabled'})
        self.assertEqual(resolve(TEMPLATE['Outputs']['SSHUser']['Value'], settings), 'ec2-user')
        self.assertIn('GatewayAttachment', resources['Host']['DependsOn'])
        self.assertEqual(resources['DataVolumeAttachment']['Properties']['Device'], '/dev/sdf')
        volume = resources['DataVolume']
        self.assertEqual(volume['DeletionPolicy'], 'Retain')
        self.assertEqual(volume['UpdateReplacePolicy'], 'Retain')
        self.assertTrue(volume['Properties']['Encrypted'])
        self.assertEqual(volume['Properties']['VolumeType'], 'gp3')
        self.assertEqual(volume['Properties']['AvailabilityZone'], {'Fn::GetAtt': ['PublicSubnet', 'AvailabilityZone']})

    def test_optional_kms_is_exact_secret_scoped_and_partition_portable(self):
        secret = 'arn:aws-cn:secretsmanager:cn-north-1:111122223333:secret:tweetmapper/runtime-AbCdEf'
        key = 'arn:aws-cn:kms:cn-north-1:111122223333:key/00000000-0000-0000-0000-000000000000'
        settings = parameters(RuntimeSecretArn=secret, KmsKeyArn=key)
        statements = resolve(TEMPLATE['Resources']['RuntimeSecretPolicy']['Properties'], settings,
                             region='cn-north-1', suffix='amazonaws.com.cn')['PolicyDocument']['Statement']
        self.assertEqual({statement['Action'] for statement in statements}, {'secretsmanager:GetSecretValue', 'kms:Decrypt'})
        self.assertEqual(statements[1]['Resource'], key)
        self.assertEqual(statements[1]['Condition']['StringEquals'], {
            'kms:ViaService': 'secretsmanager.cn-north-1.amazonaws.com.cn',
            'kms:EncryptionContext:SecretARN': secret})
        principal = resolve(TEMPLATE['Resources']['RuntimeRole']['Properties'], settings,
                            region='cn-north-1', suffix='amazonaws.com.cn')['AssumeRolePolicyDocument']['Statement'][0]['Principal']
        self.assertEqual(principal, {'Service': 'ec2.amazonaws.com.cn'})
        self.assertNotIn('*', json.dumps(statements))

    def test_new_host_requires_key_and_disallows_reusing_an_existing_role(self):
        assertions = TEMPLATE['Rules']['NewHostRequiresKeyPair']['Assertions']
        for settings, expected in ((parameters(ProvisionInstance='true'), [False, True]),
                                   (parameters(ProvisionInstance='true', KeyName='key', ExistingRoleName='shared'), [True, False]),
                                   (parameters(ProvisionInstance='true', KeyName='key'), [True, True])):
            self.assertEqual([resolve(assertion['Assert'], settings) for assertion in assertions], expected)

    def test_ssh_cidr_rejects_world_open_and_userdata_fits_ec2_limit(self):
        pattern = TEMPLATE['Parameters']['AllowedSshCidr']['AllowedPattern']
        for cidr in ('203.0.113.7/32', '198.51.100.0/24', '10.0.0.0/8'):
            self.assertIsNotNone(re.fullmatch(pattern, cidr))
        for cidr in ('0.0.0.0/0', '256.0.0.1/32', '127.0.0.1/99', '::/0'):
            self.assertIsNone(re.fullmatch(pattern, cidr))
        source = bootstrap_source()
        self.assertLess(len(source.encode()), 16 * 1024)
        result = subprocess.run(['bash', '-n'], input=source, text=True, capture_output=True)
        self.assertEqual(result.returncode, 0, result.stderr)


FAKE_TOOLS = r'''
import json,os,pathlib,sys
root=pathlib.Path(os.environ['CFN_FAKE_ROOT'])
name=pathlib.Path(sys.argv[0]).name
args=sys.argv[1:]
with (root/'calls.jsonl').open('a') as handle: handle.write(json.dumps([name,*args])+'\n')
if name=='lsblk':
    if args[-1]=='PATH,SERIAL':
        print('/dev/nvme0n1 volfffffffffffffffff')
        if os.environ.get('CFN_NO_DATA')!='1': print('/dev/nvme1n1 vol0123456789abcdef0')
    else: print('disk\npart' if os.environ.get('CFN_PARTITIONED')=='1' else 'disk')
elif name=='blkid':
    field=args[args.index('-s')+1]
    path=root/('filesystem' if field=='TYPE' else 'uuid')
    if path.exists(): print(path.read_text().strip())
    else: sys.exit(2)
elif name=='wipefs': print(os.environ.get('CFN_SIGNATURE',''))
elif name=='mkfs.ext4':
    assert args[-1]=='/dev/nvme1n1','Never format the root volume'
    (root/'filesystem').write_text('ext4')
    (root/'uuid').write_text('11111111-2222-3333-4444-555555555555')
elif name=='mount':
    if os.environ.get('CFN_MOUNT_FAIL')=='1': sys.exit(32)
    (root/'mounted').write_text((root/'uuid').read_text())
elif name=='mountpoint': sys.exit(0 if (root/'mounted').exists() else 1)
elif name=='findmnt':
    if not (root/'mounted').exists(): sys.exit(1)
    if '--output' in args: print((root/'mounted').read_text().strip())
elif name not in ('sleep','chown','chmod'): raise AssertionError(name)
'''


class DataVolumeBootstrapTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix='tweetmapper-cfn-bootstrap-')
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        binaries = self.root/'bin'
        binaries.mkdir()
        for name in ('lsblk', 'blkid', 'wipefs', 'mkfs.ext4', 'mount', 'mountpoint', 'findmnt', 'sleep', 'chown', 'chmod'):
            path = binaries/name
            path.write_text(f'#!{sys.executable}\n' + FAKE_TOOLS)
            path.chmod(0o755)
        (self.root/'fstab').touch()
        self.env = dict(os.environ, CFN_FAKE_ROOT=str(self.root), PATH=str(binaries)+':'+os.environ['PATH'])
        source = bootstrap_source()
        self.assertTrue(source.rstrip().endswith('\nmain'))
        # Source the actual template's functions, then supply simulated devices
        # and private temporary paths. No real mount/format command can run.
        self.script = source.rstrip().removesuffix('\nmain') + '\n' + '\n'.join([
            'is_block_device() { return 0; }',
            'MOUNT_POINT=' + shlex.quote(str(self.root/'data')),
            'FSTAB_PATH=' + shlex.quote(str(self.root/'fstab')),
            'DOCKER_DROPIN_DIR=' + shlex.quote(str(self.root/'docker.service.d')),
            'STATE_DIR=' + shlex.quote(str(self.root/'state')),
            'WAIT_ATTEMPTS=2', 'WAIT_SECONDS=0', 'main',
        ])

    def run_bootstrap(self):
        return subprocess.run(['bash', '-c', self.script], env=self.env, text=True, capture_output=True)

    def calls(self, command):
        path = self.root/'calls.jsonl'
        return [call for line in path.read_text().splitlines() if (call := json.loads(line))[0] == command] if path.exists() else []

    def existing_filesystem(self, kind='ext4'):
        (self.root/'filesystem').write_text(kind)
        (self.root/'uuid').write_text('11111111-2222-3333-4444-555555555555')

    def test_blank_matching_volume_formats_once_mounts_by_uuid_and_blocks_docker_fallback(self):
        result = self.run_bootstrap()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(len(self.calls('mkfs.ext4')), 1)
        self.assertEqual(self.calls('mount')[0][3], 'UUID=11111111-2222-3333-4444-555555555555')
        self.assertTrue((self.root/'state/data-volume-ready').exists())
        dropin = (self.root/'docker.service.d/tweetmapper-data.conf').read_text()
        self.assertIn('RequiresMountsFor='+str(self.root/'data'), dropin)
        self.assertIn('ConditionPathIsMountPoint='+str(self.root/'data'), dropin)
        result = self.run_bootstrap()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(len(self.calls('mkfs.ext4')), 1)
        self.assertEqual(len((self.root/'fstab').read_text().splitlines()), 1)

    def test_existing_ext4_is_preserved_without_format(self):
        self.existing_filesystem()
        result = self.run_bootstrap()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.calls('mkfs.ext4'), [])

    def test_existing_xfs_is_preserved_and_mounted_as_xfs(self):
        self.existing_filesystem('xfs')
        result = self.run_bootstrap()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.calls('mkfs.ext4'), [])
        self.assertEqual(self.calls('mount')[0][2], 'xfs')
        self.assertIn(' xfs defaults,nofail,', (self.root/'fstab').read_text())

    def test_unrecognized_already_mounted_device_cannot_be_formatted(self):
        (self.root/'mounted').write_text('existing-mounted-device')
        result = self.run_bootstrap()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('already mounted', result.stderr)
        self.assertEqual(self.calls('mkfs.ext4'), [])

    def test_partition_or_unrecognized_signature_refuses_format(self):
        for setting in ('CFN_PARTITIONED', 'CFN_SIGNATURE'):
            with self.subTest(setting=setting):
                self.env[setting] = '1' if setting == 'CFN_PARTITIONED' else 'dos'
                result = self.run_bootstrap()
                self.assertNotEqual(result.returncode, 0)
                self.assertEqual(self.calls('mkfs.ext4'), [])
                self.assertFalse((self.root/'state/data-volume-ready').exists())
                self.env.pop(setting)

    def test_missing_matching_volume_times_out_without_formatting_other_disk(self):
        self.env['CFN_NO_DATA'] = '1'
        result = self.run_bootstrap()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('exact EBS data volume', result.stderr)
        self.assertEqual(self.calls('mkfs.ext4'), [])

    def test_mount_failure_records_failure_and_never_reports_ready(self):
        self.existing_filesystem()
        (self.root/'state').mkdir()
        (self.root/'state/data-volume-ready').write_text('stale earlier success')
        self.env['CFN_MOUNT_FAIL'] = '1'
        result = self.run_bootstrap()
        self.assertNotEqual(result.returncode, 0)
        self.assertFalse((self.root/'state/data-volume-ready').exists())
        self.assertTrue((self.root/'state/bootstrap-failed').exists())
        self.assertEqual(self.calls('mkfs.ext4'), [])

    def test_wrong_existing_mount_or_fstab_fails_without_format(self):
        self.existing_filesystem()
        for wrong in ('mount', 'fstab'):
            with self.subTest(wrong=wrong):
                if wrong == 'mount': (self.root/'mounted').write_text('different-volume-uuid')
                else: (self.root/'fstab').write_text('UUID=other '+str(self.root/'data')+' ext4 defaults 0 2\n')
                result = self.run_bootstrap()
                self.assertNotEqual(result.returncode, 0)
                self.assertEqual(self.calls('mkfs.ext4'), [])
                self.assertFalse((self.root/'state/data-volume-ready').exists())
                (self.root/'mounted').unlink(missing_ok=True)


if __name__ == '__main__':
    unittest.main()
