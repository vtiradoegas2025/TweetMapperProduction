"""Safe operation regressions; Docker calls are simulated unless config-only.

Run with: python -m unittest scripts.test_operations -v
Requires PyYAML==6.0.3 (installed explicitly by CI).
No Docker daemon, containers, or real volumes are used.
"""

from __future__ import annotations

import hashlib
import io
import json
import os
from pathlib import Path
import re
import shutil
import sqlite3
import subprocess
import sys
import tarfile
import tempfile
import time
import unittest


REPO = Path(__file__).resolve().parents[1]
STORAGE = REPO / "scripts/tweetmapper-storage.sh"

FAKE_DOCKER = r'''
import json, os, pathlib, shutil, signal, subprocess, sys, time
args = sys.argv[1:]
root = pathlib.Path(os.environ['FAKE_DOCKER_ROOT'])
with (root / 'calls.jsonl').open('a') as log:
    log.write(json.dumps(args) + '\n')
if args[:2] in (['volume', 'inspect'], ['image', 'inspect']):
    if args[:2] == ['image','inspect'] and args[-1] == 'config-id-not-runnable':
        sys.exit(1)
    print('[]')
elif args[:2] == ['volume', 'create']:
    (root / 'volumes' / args[-1]).mkdir()
    print(args[-1])
elif args[:2] == ['volume', 'rm']:
    shutil.rmtree(root / 'volumes' / args[-1])
elif args[0] == 'create':
    try:
        descriptor = os.open(root/'operation-lock.json', os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    except FileExistsError:
        sys.exit(1)
    labels = [args[index+1] for index,value in enumerate(args) if value == '--label']
    volume = next(value.split('=',1)[1] for value in labels if value.startswith('tweetmapper.storage-volume='))
    operation = next(value.split('=',1)[1] for value in labels if value.startswith('tweetmapper.storage-operation='))
    with os.fdopen(descriptor,'w') as handle:
        json.dump({'volume': volume, 'operation': operation},handle)
    print('c'*64)
elif args[0] == 'rm':
    assert args[-1] == 'c'*64
    (root/'operation-lock.json').unlink()
elif args[0] == 'ps':
    pass
elif args[0] == 'compose':
    if 'ps' in args:
        print('backend-container')
    elif 'stop' in args:
        (root/'backend-state').write_text('false')
    elif 'start' in args:
        if (root/'require-hold').exists():
            assert (root/'volumes/production/projects/.execution-paused.json').exists()
        (root/'backend-state').write_text('true')
    else:
        raise AssertionError(('unexpected Compose call', args))
elif args[0] == 'inspect':
    template = args[args.index('--format')+1]
    if '.Config.Labels' in template:
        record=json.loads((root/'operation-lock.json').read_text())
        print(record['operation' if 'storage-operation' in template else 'volume'])
    elif '.Mounts' in template: print('production')
    elif '.ImageManifestDescriptor' in template:
        path=root/'manifest-descriptor.json'
        print(path.read_text() if path.exists() else 'null')
    elif '.Image' in template: print('config-id-not-runnable' if (root/'config-id-unrunnable').exists() else 'maintenance:test')
    elif '.State.Running' in template: print((root/'backend-state').read_text())
    elif '.State.Health' in template: print('healthy')
    else: raise AssertionError(('unexpected inspection', template))
elif args[0] == 'run':
    mounts = {}
    for i, arg in enumerate(args):
        if arg == '--mount':
            opts = dict(part.split('=', 1) for part in args[i+1].split(',') if '=' in part)
            mounts[opts['dst']] = root / 'volumes' / opts['src']
    if '-c' not in args:
        assert args[args.index('--user')+1] == '10001:10001'
        tail = args[args.index('-'):]
        for destination, source in mounts.items():
            tail = [part.replace(destination, str(source)) for part in tail]
        # The real helper receives the stdlib verifier on stdin, so older
        # backend images do not need a newly installed Python module.
        sys.exit(subprocess.call([sys.executable, *tail]))
    command = args[args.index('-c')+1]
    uid = args[args.index('--user')+1] if '--user' in args else None
    if command.startswith('chown '):
        assert uid == '0:0'
        assert args[args.index('--cap-add')+1] == 'CHOWN'
        assert command == 'chown 10001:10001 /stage'
    else:
        # Enforce the owner contract at the CLI boundary. In a real container,
        # capability-less root cannot replace appuser-owned private data.
        assert uid == '10001:10001', ('wrong maintenance identity', uid)
        assert '--cap-add' not in args
        if command.startswith('exec tar -C /source -czf') and (root/'interrupt-backup').exists():
            os.kill(os.getppid(), signal.SIGTERM)
            sys.exit(143)
        if command.startswith('exec tar -C /source -czf') and (root/'block-backup').exists():
            (root/'backup-entered').touch()
            deadline = time.monotonic() + 5
            while (root/'block-backup').exists() and time.monotonic() < deadline:
                time.sleep(.01)
        if '/restore-target' in mounts and '/source' in mounts and (root/'interrupt-copy').exists():
            command = command.split('tar -C /source -cf - .', 1)[0] + 'kill -TERM ' + str(os.getppid()) + '\nexit 143\n'
        if '/restore-target' in mounts and '/source' in mounts and (root/'fail-copy').exists():
            (root/'fail-copy').unlink()
            command = command.split('tar -C /source -cf - .', 1)[0] + 'exit 23\n'
        if '/restore-target' in mounts and '/source' in mounts and (root/'fail-producer').exists():
            (root/'fail-producer').unlink()
            command = command.replace('tar -C /source -cf - .', '(tar -C /source -cf - .; exit 23)')
        for destination, source in mounts.items():
            command = command.replace(destination, str(source))
        entrypoint = args[args.index('--entrypoint')+1]
        sys.exit(subprocess.call([entrypoint, '-c', command]))
else:
    raise AssertionError(('unexpected Docker call', args))
'''


def archive_with_project(path: Path, text: bytes) -> None:
    with tarfile.open(path, 'w:gz') as archive:
        for name in ('projects', 'uploads', 'archive', 'projects/example'):
            member = tarfile.TarInfo(name)
            member.type = tarfile.DIRTYPE
            member.mode = 0o755
            archive.addfile(member)
        member = tarfile.TarInfo('projects/example/collection.json')
        member.mode = 0o600
        member.size = len(text)
        archive.addfile(member, io.BytesIO(text))
    Path(f'{path}.sha256').write_text(
        f'{hashlib.sha256(path.read_bytes()).hexdigest()}  {path.name}\n'
    )


class StorageOperationsTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix='tweetmapper-operations-')
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        (self.root/'bin').mkdir()
        docker = self.root/'bin/docker'
        docker.write_text(f'#!{sys.executable}\n' + FAKE_DOCKER)
        docker.chmod(0o755)
        self.volume = self.root/'volumes/production'
        for name in ('projects/example', 'uploads', 'archive'):
            (self.volume/name).mkdir(parents=True, exist_ok=True)
        self.project_file = self.volume/'projects/example/collection.json'
        self.project_file.write_bytes(b'current evidence')
        self.project_file.chmod(0o600)
        self.archive = self.root/'requested.tar.gz'
        archive_with_project(self.archive, b'restored evidence')
        self.env = dict(os.environ, FAKE_DOCKER_ROOT=str(self.root))
        self.env['PATH'] = f'{self.root}/bin:{os.environ["PATH"]}'
        # Never upload/prune real backups even if the invoking shell has settings.
        self.env['TWEETMAPPER_BACKUP_S3_URI'] = ''
        self.env['TWEETMAPPER_BACKUP_KEEP'] = '0'
        self.env.pop('TWEETMAPPER_STORAGE_PARENT_LOCK_ID', None)
        self.env.pop('TWEETMAPPER_STORAGE_PARENT_LOCK_VOLUME', None)

    def restore(self, confirmation='production', managed=False):
        context = ['--volume', 'production', '--image', 'maintenance:test']
        if managed:
            (self.root/'backend-state').write_text('true')
            env_file = self.root/'runtime.env'
            env_file.touch()
            context = ['--compose-file', str(REPO/'docker/docker-compose.yml'),
                       '--env-file', str(env_file)]
        return subprocess.run(
            ['bash', str(STORAGE), 'restore', *context, '--archive', str(self.archive),
             '--confirm-volume', confirmation, '--backup-dir', str(self.root/'backups')],
            env=self.env, text=True, capture_output=True,
        )

    def test_restore_replaces_data_and_preserves_private_files(self):
        result = self.restore()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.project_file.read_bytes(), b'restored evidence')
        self.assertEqual(self.project_file.stat().st_mode & 0o777, 0o600)
        self.assertTrue((self.volume/'projects/.execution-paused.json').exists())
        recovery = Path(result.stdout.strip())
        self.assertTrue(recovery.is_file())
        with tarfile.open(recovery) as archive:
            self.assertEqual(
                archive.extractfile('./projects/example/collection.json').read(),
                b'current evidence',
            )
        calls = [json.loads(line) for line in (self.root/'calls.jsonl').read_text().splitlines()]
        self.assertTrue(any(call[:2] == ['volume', 'rm'] for call in calls))

    def test_failed_copy_recovers_the_pre_restore_data(self):
        (self.root/'fail-copy').touch()
        result = self.restore()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('pre-restore volume state was recovered', result.stderr)
        self.assertEqual(self.project_file.read_bytes(), b'current evidence')
        self.assertFalse((self.volume/'partial-copy').exists())

    def test_wrong_confirmation_does_not_change_existing_data(self):
        result = self.restore('another-volume')
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('did not exactly match', result.stderr)
        self.assertEqual(self.project_file.read_bytes(), b'current evidence')
        calls = [json.loads(line) for line in (self.root/'calls.jsonl').read_text().splitlines()]
        self.assertFalse(any(call[0] == 'run' for call in calls))

    def test_source_archive_failure_recovers_even_if_extraction_succeeds(self):
        (self.root/'fail-producer').touch()
        result = self.restore()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('pre-restore volume state was recovered', result.stderr)
        self.assertEqual(self.project_file.read_bytes(), b'current evidence')

    def test_hidden_control_database_restores_with_project_evidence(self):
        path = self.volume/'projects/.control.sqlite3'
        with sqlite3.connect(path) as database:
            database.executescript('''
                CREATE TABLE actors(id TEXT PRIMARY KEY,name TEXT,source TEXT,last_seen REAL);
                CREATE TABLE team_projects(project_key TEXT PRIMARY KEY,owner_id TEXT,revision INTEGER,published_view TEXT,deleted INTEGER,updated_at REAL);
            ''')
            database.execute('CREATE TABLE policies(name TEXT)')
            database.execute("INSERT INTO policies VALUES('disabled-policy')")
        result = subprocess.run(['bash', str(STORAGE), 'backup', '--volume', 'production',
                                 '--image', 'maintenance:test', '--backup-dir', str(self.root/'backups')],
                                env=self.env, text=True, capture_output=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.archive = Path(result.stdout.strip())
        with sqlite3.connect(path) as database:
            database.execute("UPDATE policies SET name='changed'")
        restored = self.restore()
        self.assertEqual(restored.returncode, 0, restored.stderr)
        with sqlite3.connect(path) as database:
            self.assertEqual(database.execute('SELECT name FROM policies').fetchone()[0], 'disabled-policy')

    def test_backup_excludes_orphaned_hardlinked_export_staging_only(self):
        exported = self.volume/'projects/.exports/snapshot-stale/example'
        exported.mkdir(parents=True)
        os.link(self.project_file, exported/'collection.json')
        result = subprocess.run(['bash', str(STORAGE), 'backup', '--volume', 'production',
                                 '--image', 'maintenance:test', '--backup-dir', str(self.root/'backups')],
                                env=self.env, text=True, capture_output=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        with tarfile.open(result.stdout.strip()) as bundle:
            self.assertFalse(any('/.exports' in member.name for member in bundle))
            self.assertEqual(bundle.extractfile('./projects/example/collection.json').read(), b'current evidence')
        self.assertEqual((exported/'collection.json').read_bytes(), b'current evidence')

    def install_sync_probe(self):
        wrapper=self.root/'bin/python3'
        wrapper.write_text(f'#!{sys.executable}\n'+r'''
import json,os,pathlib,subprocess,sys
root=pathlib.Path(os.environ['FAKE_DOCKER_ROOT'])
if sys.argv[1:2]==['-']:
    code=sys.stdin.read()
    if '# Durable backup publication' in code:
        paths=sys.argv[2:]
        with (root/'sync-calls.jsonl').open('a') as log:
            log.write(json.dumps({'paths':paths,'published':[p.name for p in (root/'backups').glob('*.tar.gz')],
                                 'sidecars':[p.name for p in (root/'backups').glob('*.sha256')]})+'\n')
        failure=root/'fail-sync'
        if failure.exists() and len((root/'sync-calls.jsonl').read_text().splitlines())==int(failure.read_text() or '1'):
            def fail(_descriptor):raise OSError('synthetic fsync failure')
            os.fsync=fail
        sys.argv=sys.argv[1:]
        exec(compile(code,'<backup-sync>','exec'),{'__name__':'__main__'})
    else:
        sys.exit(subprocess.run([sys.executable,*sys.argv[1:]],input=code,text=True).returncode)
else:
    sys.exit(subprocess.call([sys.executable,*sys.argv[1:]]))
''')
        wrapper.chmod(0o755)

    def test_backup_syncs_data_and_sidecars_before_publication_then_directory_before_pruning(self):
        self.install_sync_probe()
        result=subprocess.run(['bash',str(STORAGE),'backup','--volume','production','--image','maintenance:test',
                               '--backup-dir',str(self.root/'backups')],env=self.env,text=True,capture_output=True)
        self.assertEqual(result.returncode,0,result.stderr)
        archive=Path(result.stdout.strip())
        probes=[json.loads(line) for line in (self.root/'sync-calls.jsonl').read_text().splitlines()]
        self.assertEqual(len(probes),3)
        self.assertEqual([Path(path).name for path in probes[0]['paths']],
                         [archive.name+'.partial',archive.name+'.sha256.partial',archive.name+'.json.partial'])
        self.assertEqual(probes[0]['published'],[])
        self.assertEqual([Path(path).resolve() for path in probes[1]['paths']],[(self.root/'backups').resolve()])
        self.assertEqual(probes[1]['published'],[])
        self.assertIn(archive.name+'.sha256',probes[1]['sidecars'])
        self.assertEqual([Path(path).resolve() for path in probes[2]['paths']],[(self.root/'backups').resolve()])
        self.assertEqual(probes[2]['published'],[archive.name])

    def test_sync_failure_never_publishes_or_prunes_the_previous_recoverable_backup(self):
        self.install_sync_probe();(self.root/'fail-sync').touch()
        backups=self.root/'backups';backups.mkdir()
        old=backups/'tweetmapper-data_20000101T000000Z.tar.gz'
        archive_with_project(old,b'last durable restore point')
        (backups/(old.name+'.json')).write_text('{}')
        before={path.name:path.read_bytes() for path in backups.iterdir()}
        result=subprocess.run(['bash',str(STORAGE),'backup','--volume','production','--image','maintenance:test',
                               '--backup-dir',str(backups),'--keep','1'],env=self.env,text=True,capture_output=True)
        self.assertNotEqual(result.returncode,0)
        self.assertIn('synthetic fsync failure',result.stderr)
        self.assertEqual({path.name:path.read_bytes() for path in backups.iterdir()},before)
        self.assertFalse((self.root/'operation-lock.json').exists())

    def test_managed_backup_prefers_runnable_platform_manifest_to_container_config_hash(self):
        digest='sha256:'+'a'*64
        (self.root/'manifest-descriptor.json').write_text(json.dumps({'digest':digest,'mediaType':'application/vnd.oci.image.manifest.v1+json'}))
        (self.root/'config-id-unrunnable').touch();(self.root/'backend-state').write_text('true')
        environment=self.root/'runtime.env';environment.touch()
        result=subprocess.run(['bash',str(STORAGE),'backup','--compose-file',str(REPO/'docker/docker-compose.yml'),
                               '--env-file',str(environment),'--backup-dir',str(self.root/'backups')],
                              env=self.env,text=True,capture_output=True)
        self.assertEqual(result.returncode,0,result.stderr)
        calls=[json.loads(line) for line in (self.root/'calls.jsonl').read_text().splitlines()]
        self.assertIn(['image','inspect',digest],calls)
        self.assertFalse(any('config-id-not-runnable' in call for call in calls))
        for call in calls:
            if call[0] in ('create','run'):self.assertIn(digest,call)
        self.assertEqual((self.root/'backend-state').read_text(),'true')

    def test_directory_sync_failure_also_retains_the_previous_restore_point(self):
        self.install_sync_probe()
        backups=self.root/'backups';backups.mkdir()
        old=backups/'tweetmapper-data_20000101T000000Z.tar.gz'
        archive_with_project(old,b'last durable restore point')
        (backups/(old.name+'.json')).write_text('{}')
        before={path.name:path.read_bytes() for path in backups.iterdir()}
        for call_number in (2,3):
            with self.subTest(sync_call=call_number):
                (self.root/'sync-calls.jsonl').unlink(missing_ok=True)
                (self.root/'fail-sync').write_text(str(call_number))
                result=subprocess.run(['bash',str(STORAGE),'backup','--volume','production','--image','maintenance:test',
                                       '--backup-dir',str(backups),'--keep','1'],env=self.env,text=True,capture_output=True)
                self.assertNotEqual(result.returncode,0)
                self.assertIn('synthetic fsync failure',result.stderr)
                for name,data in before.items():self.assertEqual((backups/name).read_bytes(),data)
                self.assertNotIn('Pruning expired backup',result.stderr)
                self.assertNotIn('Backup verified successfully',result.stderr)
                self.assertFalse((self.root/'operation-lock.json').exists())

    def test_interrupted_restore_does_not_restart_managed_backend(self):
        (self.root/'interrupt-copy').touch()
        (self.root/'require-hold').touch()
        result = self.restore(managed=True)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('Storage replacement was interrupted', result.stderr)
        self.assertEqual((self.root/'backend-state').read_text(), 'false')
        self.assertTrue((self.volume/'projects/.execution-paused.json').exists())
        calls = [json.loads(line) for line in (self.root/'calls.jsonl').read_text().splitlines()]
        # The pre-restore backup restarts once. Interrupted replacement must not.
        starts = [call for call in calls if call[0] == 'compose' and 'start' in call]
        self.assertEqual(len(starts), 1)

    def test_interrupted_backup_returns_failure_and_does_not_publish_archive(self):
        (self.root/'interrupt-backup').touch()
        result = subprocess.run(['bash', str(STORAGE), 'backup', '--volume', 'production',
                                 '--image', 'maintenance:test', '--backup-dir', str(self.root/'backups')],
                                env=self.env, text=True, capture_output=True)
        self.assertNotEqual(result.returncode, 0)
        self.assertFalse(list((self.root/'backups').glob('*.tar.gz')))
        self.assertFalse((self.root/'operation-lock.json').exists())
        self.assertEqual(self.project_file.read_bytes(), b'current evidence')

    def test_corrupt_control_database_is_rejected_before_target_mutation(self):
        with tarfile.open(self.archive, 'r:gz') as source:
            members = [(member, source.extractfile(member).read() if member.isfile() else None) for member in source]
        with tarfile.open(self.archive, 'w:gz') as target:
            for member, content in members:
                target.addfile(member, io.BytesIO(content) if content is not None else None)
            member = tarfile.TarInfo('projects/.control.sqlite3')
            member.mode = 0o600
            member.size = len(b'not a database')
            target.addfile(member, io.BytesIO(b'not a database'))
        Path(f'{self.archive}.sha256').write_text(f'{hashlib.sha256(self.archive.read_bytes()).hexdigest()}  {self.archive.name}\n')
        result = self.restore()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('Control database', result.stderr)
        self.assertEqual(self.project_file.read_bytes(), b'current evidence')
        self.assertFalse((self.volume/'projects/.execution-paused.json').exists())
        self.assertFalse((self.root/'calls.jsonl').exists())

    def test_healthy_restore_can_repair_corrupt_current_store_with_quarantine(self):
        database = self.volume/'projects/.control.sqlite3'
        database.write_bytes(b'corrupt prior store')
        result = self.restore()
        self.assertEqual(result.returncode, 0, result.stderr)
        quarantine = Path(result.stdout.strip())
        self.assertTrue(quarantine.name.startswith('tweetmapper-recovery_'))
        metadata = json.loads(Path(str(quarantine)+'.json').read_text())
        self.assertTrue(metadata['forensic'])
        self.assertFalse(metadata['restorable'])
        with tarfile.open(quarantine) as bundle:
            self.assertEqual(bundle.extractfile('./projects/.control.sqlite3').read(), b'corrupt prior store')
        strict = subprocess.run(['bash',str(STORAGE),'verify','--archive',str(quarantine)],env=self.env,text=True,capture_output=True)
        self.assertNotEqual(strict.returncode, 0)
        self.assertEqual(self.project_file.read_bytes(), b'restored evidence')
        self.assertTrue((self.volume/'projects/.execution-paused.json').exists())

    def test_failed_repair_restores_forensic_bytes_and_keeps_managed_backend_stopped(self):
        database = self.volume/'projects/.control.sqlite3'
        database.write_bytes(b'corrupt prior store')
        (self.root/'fail-copy').touch()
        result = self.restore(managed=True)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('prior corrupt state was recovered', result.stderr)
        self.assertEqual(database.read_bytes(), b'corrupt prior store')
        self.assertEqual(self.project_file.read_bytes(), b'current evidence')
        self.assertEqual((self.root/'backend-state').read_text(), 'false')
        self.assertTrue((self.volume/'projects/.execution-paused.json').exists())

    def test_concurrent_restore_is_refused_before_mutating_the_volume(self):
        blocked = self.root/'block-backup'
        blocked.touch()
        process = subprocess.Popen(['bash', str(STORAGE), 'backup', '--volume', 'production',
                                    '--image', 'maintenance:test', '--backup-dir', str(self.root/'backups')],
                                   env=self.env, text=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        try:
            deadline = time.monotonic() + 3
            while not (self.root/'backup-entered').exists() and time.monotonic() < deadline:
                time.sleep(.01)
            self.assertTrue((self.root/'backup-entered').exists())
            other = self.restore()
            self.assertNotEqual(other.returncode, 0)
            self.assertIn('Another storage operation', other.stderr)
            self.assertFalse((self.volume/'projects/.execution-paused.json').exists())
            self.assertEqual(self.project_file.read_bytes(), b'current evidence')
        finally:
            blocked.unlink(missing_ok=True)
            stdout, stderr = process.communicate(timeout=5)
        self.assertEqual(process.returncode, 0, stderr)
        self.assertTrue(Path(stdout.strip()).is_file())
        self.assertFalse((self.root/'operation-lock.json').exists())

    def test_restored_execution_requires_explicit_reconciled_resume(self):
        self.assertEqual(self.restore().returncode, 0)
        marker = self.volume/'projects/.execution-paused.json'
        self.assertTrue(marker.exists())
        command = ['bash', str(STORAGE), 'resume-execution', '--volume', 'production',
                   '--image', 'maintenance:test', '--confirm-volume', 'production']
        rejected = subprocess.run(command, env=self.env, text=True, capture_output=True)
        self.assertNotEqual(rejected.returncode, 0)
        self.assertTrue(marker.exists())
        allowed = subprocess.run(command + ['--acknowledge-reconciled'], env=self.env, text=True, capture_output=True)
        self.assertEqual(allowed.returncode, 0, allowed.stderr)
        self.assertFalse(marker.exists())


@unittest.skipUnless(shutil.which('docker'), 'Docker CLI required for Compose config parsing')
class ComposeConfigurationTest(unittest.TestCase):
    def test_managed_secret_profile_parses_with_metadata_only_and_no_local_keys(self):
        metadata = {
            'TWEETMAPPER_SECRETS_PROVIDER': 'aws_secrets_manager',
            'TWEETMAPPER_AWS_SECRET_ID': 'arn:aws:secretsmanager:us-east-1:111122223333:secret:TweetMapper/runtime-example',
            'AWS_REGION': 'us-east-1',
            'TWEETMAPPER_IDENTITY_MODE': 'gateway',
            'TWEETMAPPER_IDENTITY_HEADER': 'X-Authenticated-User',
        }
        with tempfile.TemporaryDirectory(prefix='tweetmapper-managed-profile-') as td:
            profile = Path(td)/'runtime.env'
            profile.write_text(''.join(f'{key}={value}\n' for key, value in metadata.items()))
            excluded = set(metadata) | {'FLASK_SECRET_KEY', 'FLASK_SECRET_KEY_FALLBACKS', 'TWITTERAPIIO_KEY', 'GEOSERVER_USER', 'GEOSERVER_PASSWORD', 'AWS_DEFAULT_REGION'}
            env = {key:value for key,value in os.environ.items() if key not in excluded}
            env.update(ENV_FILE=str(profile), AWS_ACCESS_KEY_ID='synthetic-not-forwarded',
                       AWS_SECRET_ACCESS_KEY='synthetic-not-forwarded', AWS_SESSION_TOKEN='synthetic-not-forwarded')
            for name in ('docker-compose.yml','docker-compose.ec2.yml'):
                with self.subTest(profile=name):
                    result = subprocess.run(['docker','compose','--env-file',str(profile),'-f',str(REPO/'docker'/name),'config','--format','json'],env=env,text=True,capture_output=True)
                    self.assertEqual(result.returncode,0,result.stderr)
                    actual = json.loads(result.stdout)['services']['tweetmapper-backend']['environment']
                    for key,value in metadata.items():
                        self.assertEqual(actual.get(key),value,key)
                    for key in ('FLASK_SECRET_KEY','TWITTERAPIIO_KEY','GEOSERVER_USER','GEOSERVER_PASSWORD'):
                        self.assertFalse(actual.get(key),key)
                    for key in ('AWS_ACCESS_KEY_ID','AWS_SECRET_ACCESS_KEY','AWS_SESSION_TOKEN'):
                        self.assertNotIn(key,actual)

    def test_environment_profile_preserves_signing_fallback_json(self):
        with tempfile.TemporaryDirectory(prefix='tweetmapper-environment-profile-') as td:
            profile = Path(td)/'runtime.env'
            values = {'TWEETMAPPER_SECRETS_PROVIDER':'environment','TWEETMAPPER_IDENTITY_MODE':'browser',
                      'FLASK_SECRET_KEY':'synthetic-local-key','TWITTERAPIIO_KEY':'synthetic-local-provider',
                      'FLASK_SECRET_KEY_FALLBACKS':'["synthetic-prior-one","synthetic-prior-two"]'}
            profile.write_text(''.join(f'{key}={value}\n' for key,value in values.items()))
            env = {key:value for key,value in os.environ.items() if key not in values}
            env['ENV_FILE']=str(profile)
            for name in ('docker-compose.yml','docker-compose.ec2.yml'):
                result=subprocess.run(['docker','compose','--env-file',str(profile),'-f',str(REPO/'docker'/name),'config','--format','json'],env=env,text=True,capture_output=True)
                self.assertEqual(result.returncode,0,result.stderr)
                actual=json.loads(result.stdout)['services']['tweetmapper-backend']['environment']
                for key,value in values.items():
                    self.assertEqual(actual.get(key),value,key)

    def test_existing_environment_profile_does_not_require_rotation_keys(self):
        with tempfile.TemporaryDirectory(prefix='tweetmapper-existing-profile-') as td:
            profile = Path(td)/'runtime.env'
            profile.write_text('FLASK_SECRET_KEY=synthetic-existing-key\nTWITTERAPIIO_KEY=synthetic-existing-provider\n')
            cleared = ('FLASK_SECRET_KEY_FALLBACKS', 'TWEETMAPPER_SECRETS_PROVIDER', 'TWEETMAPPER_IDENTITY_MODE')
            env = {key:value for key,value in os.environ.items() if key not in cleared}
            env['ENV_FILE'] = str(profile)
            for name in ('docker-compose.yml', 'docker-compose.ec2.yml'):
                result = subprocess.run(['docker', 'compose', '--env-file', str(profile), '-f', str(REPO/'docker'/name), 'config', '--format', 'json'], env=env, text=True, capture_output=True)
                self.assertEqual(result.returncode, 0, result.stderr)
                actual = json.loads(result.stdout)['services']['tweetmapper-backend']['environment']
                # Unspecified rotation configuration must reach Flask as [];
                # an explicitly forwarded empty string is invalid JSON.
                self.assertEqual(json.loads(actual.get('FLASK_SECRET_KEY_FALLBACKS', '[]')), [])

    def test_defaults_leave_api_capacity_for_ten_stream_viewers(self):
        env = {key: value for key, value in os.environ.items() if key not in ('GUNICORN_THREADS', 'STREAMING_MAX_SUBSCRIBERS_PER_SESSION')}
        env['ENV_FILE'] = str(REPO/'.env.example')
        for name in ('docker-compose.yml', 'docker-compose.ec2.yml'):
            result = subprocess.run(['docker', 'compose', '--env-file', str(REPO/'.env.example'), '-f', str(REPO/'docker'/name), 'config', '--format', 'json'], env=env, text=True, capture_output=True)
            self.assertEqual(result.returncode, 0, result.stderr)
            config = json.loads(result.stdout)['services']['tweetmapper-backend']['environment']
            threads = int(config['GUNICORN_THREADS'])
            viewers = int(config['STREAMING_MAX_SUBSCRIBERS_PER_SESSION'])
            self.assertGreaterEqual(viewers, 10)
            self.assertGreaterEqual(threads - viewers, 4)

    def test_operator_controls_reach_both_backend_configurations(self):
        settings = {
            'TRUSTED_PROXY_COUNT': '0',
            'RATELIMIT_DEFAULT_PER_HOUR': '7 per hour',
            'RATELIMIT_DEFAULT_PER_DAY': '80 per day',
            'RADAR_ENABLED': 'false',
            'MAX_TWEET_RESULTS': '123',
            'GUNICORN_THREADS': '12',
            'STREAMING_MAX_SUBSCRIBERS_PER_SESSION': '5',
        }
        with tempfile.TemporaryDirectory(prefix='tweetmapper-compose-') as td:
            env_file = Path(td)/'.env'
            env_file.write_text((REPO/'.env.example').read_text() + '\n' + ''.join(
                f'{key}={value}\n' for key, value in settings.items()
            ))
            # Avoid operator shell overrides while testing the file workflow.
            env = {k:v for k,v in os.environ.items() if k not in settings}
            env['ENV_FILE'] = str(env_file)
            for compose in ('docker-compose.yml', 'docker-compose.ec2.yml'):
                with self.subTest(compose=compose):
                    result = subprocess.run(
                        ['docker', 'compose', '--env-file', str(env_file), '-f',
                         str(REPO/'docker'/compose), 'config', '--format', 'json'],
                        env=env, text=True, capture_output=True,
                    )
                    self.assertEqual(result.returncode, 0, result.stderr)
                    parsed = json.loads(result.stdout)
                    backend = parsed['services']['tweetmapper-backend']
                    for key, value in settings.items():
                        self.assertEqual(backend['environment'].get(key), value, key)
                    self.assertEqual(backend['build']['context'], str(REPO))


class ReleaseWorkflowTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        import yaml
        cls.jobs = yaml.safe_load((REPO/'.github/workflows/cd.yml').read_text())['jobs']

    @staticmethod
    def enabled(condition, event, build='skipped', release='success'):
        # Evaluate only the boolean subset used by these job-routing guards.
        values = {
            'github.event_name': event,
            'needs.release.result': release,
            'needs.build-and-push.result': build,
        }
        expression = condition.strip().removeprefix('${{').removesuffix('}}').strip()
        for name, value in values.items():
            expression = expression.replace(name, repr(value))
        expression = expression.replace('always()', 'True').replace('&&', ' and ').replace('||', ' or ')
        expression = ' '.join(expression.split())
        if re.search(r'[^\sA-Za-z_\x27=()]+', expression):
            raise AssertionError(f'Unexpected workflow condition: {expression}')
        return eval(expression, {'__builtins__': {}}, {})

    def test_manual_rollback_cannot_run_build_or_push_jobs(self):
        builders = [job for job in self.jobs.values() if any(
            'build-push-action' in step.get('uses', '') for step in job.get('steps', [])
        )]
        self.assertTrue(builders)
        for job in builders:
            self.assertFalse(self.enabled(job.get('if', 'True'), 'workflow_dispatch'))
            self.assertTrue(self.enabled(job.get('if', 'True'), 'push'))
        guard = self.jobs['deploy']['if']
        self.assertTrue(self.enabled(guard, 'workflow_dispatch', build='skipped'))
        self.assertTrue(self.enabled(guard, 'push', build='success'))
        self.assertFalse(self.enabled(guard, 'push', build='failure'))
        self.assertFalse(self.enabled(guard, 'push', build='skipped'))
        self.assertFalse(self.enabled(guard, 'workflow_dispatch', release='failure'))

    def test_release_validator_uses_requested_tag_and_rejects_shell_text(self):
        step = self.jobs['release']['steps'][0]
        with tempfile.TemporaryDirectory(prefix='tweetmapper-release-') as td:
            output = Path(td)/'output'
            env = dict(os.environ, REQUESTED_TAG='v1.2.3', REF_NAME='main', REPOSITORY_OWNER='DisasterImaging', GITHUB_OUTPUT=str(output))
            result = subprocess.run(['bash', '-c', step['run']], env=env, capture_output=True, text=True)
            self.assertEqual(result.returncode, 0, result.stderr)
            values = dict(line.split('=', 1) for line in output.read_text().splitlines())
            self.assertEqual(values['tag'], 'v1.2.3')
            self.assertEqual(values['image_base'], 'ghcr.io/disasterimaging/tweetmapper')
            output.unlink()
            env['REQUESTED_TAG'] = 'v1.2.3; touch injected'
            result = subprocess.run(['bash', '-c', step['run']], env=env, capture_output=True, text=True)
            self.assertNotEqual(result.returncode, 0)
            self.assertFalse(output.exists())

    def deploy_without_network(self, internal_status):
        with tempfile.TemporaryDirectory(prefix='tweetmapper-release-health-') as td:
            root = Path(td)
            binaries = root/'bin'
            binaries.mkdir()
            fake_docker = binaries/'docker'
            fake_docker.write_text(f'#!{sys.executable}\n' + r'''
import json,os,pathlib,sys
args=sys.argv[1:]
with pathlib.Path(os.environ['DEPLOY_CALLS']).open('a') as handle:
    handle.write(json.dumps(args)+'\n')
if args[0]=='login':
    sys.stdin.read()
elif args[:2]==['image','inspect']:
    print('ghcr.io/disasterimaging/tweetmapper@sha256:'+'a'*64)
elif args[0]=='compose':
    if 'exec' in args:
        print(os.environ['INTERNAL_STATUS'])
else:
    raise AssertionError(args)
''')
            fake_docker.chmod(0o755)
            helper = binaries/'python3'
            helper.write_text(f'#!{sys.executable}\n' + r'''
import json,os,pathlib,sys
assert sys.argv[1]=='scripts/deploy_release.py'
with pathlib.Path(os.environ['DEPLOY_CALLS']).open('a') as handle:
    handle.write(json.dumps(['release-helper',*sys.argv[1:]])+'\n')
if os.environ['INTERNAL_STATUS']!='ok':
    print('Guarded release entrypoint refused deployment')
    sys.exit(1)
''')
            helper.chmod(0o755)
            curl = binaries/'curl'
            curl.write_text('#!/bin/sh\ntouch "$PUBLIC_HEALTH_CALLED"\nexit 22\n')
            curl.chmod(0o755)
            sleep = binaries/'sleep'
            sleep.write_text('#!/bin/sh\nexit 0\n')
            sleep.chmod(0o755)
            env = dict(os.environ, PATH=f'{binaries}:{os.environ["PATH"]}',
                       DEPLOY_CALLS=str(root/'calls'), INTERNAL_STATUS=internal_status,
                       PUBLIC_HEALTH_CALLED=str(root/'public-called'))
            replacements = {
                '${{ secrets.EC2_APP_DIR }}': str(root),
                '${{ needs.release.outputs.image_base }}': 'ghcr.io/disasterimaging/tweetmapper',
                '${{ needs.release.outputs.tag }}': 'v1.2.3',
                '${{ secrets.GHCR_PULL_TOKEN }}': 'synthetic-token',
                '${{ github.actor }}': 'test-operator',
                '${{ secrets.HEALTHCHECK_URL }}': 'https://protected.example.invalid/health',
            }
            result = None
            for step in self.jobs['deploy']['steps']:
                script = step.get('with', {}).get('script') or step.get('run')
                if not script:
                    continue
                for key, value in replacements.items():
                    script = script.replace(key, value)
                result = subprocess.run(['bash', '-c', script], env=env, text=True, capture_output=True)
                if result.returncode:
                    break
            calls = [json.loads(line) for line in (root/'calls').read_text().splitlines()]
            return result, calls, (root/'public-called').exists()

    def test_workflow_delegates_to_guarded_host_entrypoint_without_direct_recreation(self):
        result, calls, public_called = self.deploy_without_network('ok')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse(public_called, 'Protected external health must not require unauthenticated public curl')
        self.assertTrue(any(call[0] == 'release-helper' and '--backend-image' in call and '--frontend-image' in call for call in calls))
        self.assertFalse(any(call[0] == 'compose' and 'up' in call for call in calls))

    def test_workflow_propagates_guarded_deployment_refusal(self):
        result, calls, public_called = self.deploy_without_network('degraded')
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('Guarded release entrypoint refused', result.stdout)


if __name__ == '__main__':
    unittest.main()
