"""Installer safety tests runnable with Python 3.9 and the standard library.

No test provisions AWS resources or restarts the application.
"""
import importlib.util
from contextlib import redirect_stdout, nullcontext
import io
import json
import os
from pathlib import Path
import shutil
import sqlite3
import stat
import subprocess
import sys
import tarfile
import tempfile
import unittest
from unittest import mock


REPO = Path(__file__).resolve().parents[1]


def load_installer():
    name = 'tweetmapper_setup_under_test'
    spec = importlib.util.spec_from_file_location(name, REPO / 'setup.py')
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    # Importing the installer must not prompt, install or contact a service.
    with mock.patch('builtins.input', side_effect=AssertionError('Import must not prompt')), \
            mock.patch('subprocess.run', side_effect=AssertionError('Import must not run commands')):
        spec.loader.exec_module(module)
    return module


class InstallerTestCase(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.setup = load_installer()

    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory(prefix='tweetmapper-setup-test-')
        self.root = Path(self.temporary.name)
        self.addCleanup(self.temporary.cleanup)

    def settings(self, **updates):
        settings = {'mode': 'local', 'project_name': 'setup-test', 'volume_name': 'adopted-project-data',
                    'bind_data_dir': '', 'require_data_mount': False, 'port': 19000,
                    'access': 'tunnel', 'domain': 'maps.example.test', 'base_path': '/',
                    'identity_mode': 'browser', 'identity_header': '', 'admin_actors': '',
                    'secrets_provider': 'environment', 'secret_arn': '', 'region': 'us-east-1',
                    'secrets': {'TWITTERAPIIO_KEY': 'synthetic-setup-provider-key',
                                'FLASK_SECRET_KEY': 'existing-signer-must-retain-browser-ownership-' + 'x' * 32},
                    'env_file': str(self.root / 'runtime.env'), 'output_dir': str(self.root / 'output'),
                    'install_docker': False}
        settings.update(updates)
        return settings


class TestEnvironmentPreservation(InstallerTestCase):
    def test_legacy_single_quotes_preserve_paired_backslashes_like_compose(self):
        literal = 'two\\\\slashes'
        text = "CUSTOM_VALUE='" + literal + "'\n"
        self.assertEqual(self.setup.parse_env(text)['CUSTOM_VALUE'], literal)

    def test_render_and_parse_keep_literal_dollars_quotes_and_backslashes(self):
        marker = self.root / 'must-not-execute'
        values = {
            'TWITTERAPIIO_KEY': 'provider-$literal-quote\\\'"-back\\slash\\',
            'FLASK_SECRET_KEY': 'existing-signer-$literal-keep-ownership-' + 'x' * 32,
            'GEOSERVER_PASSWORD': '  #literal "double" \'single\' \\path $(touch ' + str(marker) + ') `command`  ',
            'FLASK_SECRET_KEY_FALLBACKS': json.dumps(['old-$signer-\'"-\\literal']),
        }
        rendered = self.setup.render_env('', values)
        self.assertEqual(self.setup.parse_env(rendered), values)
        self.assertFalse(marker.exists())

    def test_unrelated_existing_values_and_signer_survive_updates(self):
        original = ("# operator setting\nFLASK_SECRET_KEY='existing-$signer-must-remain'\n"
                    "CUSTOM_SETTING='retain # and $ literally'\nGEOSERVER_PASSWORD='old-password'\n")
        rendered = self.setup.render_env(original, {'TWITTERAPIIO_KEY': 'new-provider-value'}, remove=('GEOSERVER_PASSWORD',))
        values = self.setup.parse_env(rendered)
        self.assertEqual(values['FLASK_SECRET_KEY'], 'existing-$signer-must-remain')
        self.assertEqual(values['CUSTOM_SETTING'], 'retain # and $ literally')
        self.assertEqual(values['TWITTERAPIIO_KEY'], 'new-provider-value')
        self.assertNotIn('GEOSERVER_PASSWORD', values)
        self.assertIn('# operator setting', rendered)

    def test_rendering_the_same_update_is_idempotent(self):
        first = self.setup.render_env("CUSTOM_SETTING='keep'\n", {'AWS_REGION': 'us-east-1', 'TWEETMAPPER_IDENTITY_MODE': 'gateway'})
        second = self.setup.render_env(first, {'AWS_REGION': 'us-east-1', 'TWEETMAPPER_IDENTITY_MODE': 'gateway'})
        self.assertEqual(second, first)

    def test_private_config_is_mode_600(self):
        path = self.root / 'private' / 'runtime.env'
        self.setup.write_private(path, 'FLASK_SECRET_KEY=synthetic-private-test\n')
        self.assertEqual(path.read_text(), 'FLASK_SECRET_KEY=synthetic-private-test\n')
        if os.name == 'posix':
            self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)

    def test_failed_atomic_publish_preserves_existing_config_and_removes_temporary_secret(self):
        path = self.root / 'runtime.env'
        original = 'FLASK_SECRET_KEY=original-signer\nCUSTOM_SETTING=keep\n'
        path.write_text(original)
        with mock.patch.object(self.setup.os, 'replace', side_effect=OSError('synthetic publication failure')):
            with self.assertRaises((self.setup.SetupError, OSError)):
                self.setup.write_private(path, 'FLASK_SECRET_KEY=replacement-private-value\n')
        self.assertEqual(path.read_text(), original)
        self.assertEqual([file for file in self.root.rglob('*') if file.is_file()], [path])


class TestSourceArchive(InstallerTestCase):
    def test_visible_maintenance_guides_ship_but_nested_private_configs_do_not(self):
        repo = self.make_repo()
        for name in ('AGENTS.md','CLAUDE.md'):
            (repo/name).write_text('# Future Maintenance\n')
        for name in ('backend_api/secrets/operator.json','frontend_ui/react-ui/keys/identity'):
            path=repo/name;path.parent.mkdir(parents=True,exist_ok=True);path.write_text('PRIVATE_CONFIG_SENTINEL')
        config=repo/'deploy'/'operator-options.json'
        config.parent.mkdir(parents=True,exist_ok=True);config.write_text('PRIVATE_CONFIG_SENTINEL')
        archive=self.root/'source.tar.gz'
        names=self.setup.build_source_archive(repo,archive,exclude_paths=[config])
        self.assertIn('AGENTS.md',names)
        self.assertIn('CLAUDE.md',names)
        self.assertNotIn('deploy/operator-options.json',names)
        with tarfile.open(archive,'r:gz') as stream:
            for member in stream.getmembers():
                if member.isfile():self.assertNotIn(b'PRIVATE_CONFIG_SENTINEL',stream.extractfile(member).read())

    def test_explicit_ssh_identity_is_excluded_even_without_a_private_key_extension(self):
        repo = self.make_repo()
        key = repo/'backend_api'/'operator_identity'
        key.write_text('SSH_PRIVATE_SENTINEL')
        archive = self.root/'source.tar.gz'
        names = self.setup.build_source_archive(repo,archive,exclude_paths=[key])
        self.assertNotIn('backend_api/operator_identity',names)

    def make_repo(self):
        repo = self.root / 'checkout'
        files = {
            'setup.py': 'print("stdlib installer")\n',
            '.dockerignore': '.env\n.aws\ndata\n',
            'docker/Dockerfile.backend': 'FROM scratch\n',
            'docker/Dockerfile.frontend': 'FROM scratch\n',
            'backend_api/app.py': 'print("public application source")\n',
            'frontend_ui/react-ui/src/App.tsx': 'export const App = true;\n',
            '.env.example': 'TWITTERAPIIO_KEY=replace-with-provider-key\n',
            '.env': 'SECRET_SENTINEL_DO_NOT_SHIP',
            '.aws/credentials': 'SECRET_SENTINEL_DO_NOT_SHIP',
            '.git/config': 'SECRET_SENTINEL_DO_NOT_SHIP',
            'data/projects/case/manifest.json': 'SECRET_SENTINEL_DO_NOT_SHIP',
            'projects/case/manifest.json': 'SECRET_SENTINEL_DO_NOT_SHIP',
            'backups/archive.tar.gz': 'SECRET_SENTINEL_DO_NOT_SHIP',
            'keys/id_rsa': 'SECRET_SENTINEL_DO_NOT_SHIP',
            'client.pem': 'SECRET_SENTINEL_DO_NOT_SHIP',
            'client.key': 'SECRET_SENTINEL_DO_NOT_SHIP',
            'node_modules/package/index.js': 'SECRET_SENTINEL_DO_NOT_SHIP',
            'frontend_ui/react-ui/node_modules/package/index.js': 'SECRET_SENTINEL_DO_NOT_SHIP',
            '.venv/bin/python': 'SECRET_SENTINEL_DO_NOT_SHIP',
        }
        for name, content in files.items():
            path = repo / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(content)
        return repo

    def test_source_bundle_excludes_credentials_local_data_and_dependencies(self):
        repo = self.make_repo()
        archive = self.root / 'source.tar.gz'
        included = self.setup.build_source_archive(repo, archive)
        self.assertIsInstance(included, list)
        with tarfile.open(archive, 'r:gz') as source:
            names = {member.name.removeprefix('./') for member in source.getmembers()}
            self.assertIn('backend_api/app.py', names)
            self.assertIn('frontend_ui/react-ui/src/App.tsx', names)
            self.assertTrue({'setup.py','.dockerignore','docker/Dockerfile.backend','docker/Dockerfile.frontend'} <= names)
            for member in source.getmembers():
                self.assertFalse(member.issym() or member.islnk())
                if member.isfile():
                    self.assertNotIn(b'SECRET_SENTINEL_DO_NOT_SHIP', source.extractfile(member).read(), member.name)

    def test_source_bundle_never_follows_links_outside_checkout(self):
        if not hasattr(os, 'symlink'):
            self.skipTest('Symlinks are unavailable')
        repo = self.make_repo()
        outside = self.root / 'outside-secret'
        outside.write_text('EXTERNAL_SECRET_SENTINEL')
        (repo / 'unsafe-link').symlink_to(outside)
        archive = self.root / 'source.tar.gz'
        try:
            self.setup.build_source_archive(repo, archive)
        except self.setup.SetupError:
            return  # Explicit rejection is safe too.
        with tarfile.open(archive, 'r:gz') as source:
            for member in source.getmembers():
                self.assertFalse(member.issym() or member.islnk())
                if member.isfile():
                    self.assertNotIn(b'EXTERNAL_SECRET_SENTINEL', source.extractfile(member).read())

    def test_safe_extract_restores_regular_source(self):
        archive = self.root / 'source.tar.gz'
        with tarfile.open(archive, 'w:gz') as source:
            data = b'print("source")\n'
            member = tarfile.TarInfo('backend_api/app.py'); member.size = len(data)
            source.addfile(member, io.BytesIO(data))
        destination = self.root / 'install'
        self.setup.safe_extract(archive, destination)
        self.assertEqual((destination / 'backend_api/app.py').read_bytes(), data)

    def test_unsafe_archive_is_rejected_before_clobbering_existing_files(self):
        for kind in ('traversal', 'absolute', 'symlink', 'hardlink', 'fifo'):
            with self.subTest(kind=kind):
                destination = self.root / ('install-' + kind)
                destination.mkdir(); (destination / 'keep.txt').write_text('existing installation')
                archive = self.root / (kind + '.tar.gz')
                with tarfile.open(archive, 'w:gz') as source:
                    safe = tarfile.TarInfo('keep.txt'); safe.size = 3
                    source.addfile(safe, io.BytesIO(b'new'))
                    bad = tarfile.TarInfo('../escape.txt' if kind == 'traversal' else str(self.root / 'absolute-escape.txt') if kind == 'absolute' else 'unsafe-link')
                    if kind == 'symlink':
                        bad.type = tarfile.SYMTYPE; bad.linkname = '../outside'
                    elif kind == 'hardlink':
                        bad.type = tarfile.LNKTYPE; bad.linkname = '../outside'
                    elif kind == 'fifo':
                        bad.type = tarfile.FIFOTYPE
                    source.addfile(bad)
                with self.assertRaises(self.setup.SetupError):
                    self.setup.safe_extract(archive, destination)
                self.assertEqual((destination / 'keep.txt').read_text(), 'existing installation')
                self.assertFalse((self.root / 'escape.txt').exists())
                self.assertFalse((self.root / 'absolute-escape.txt').exists())


class TestSettingsAndCompose(InstallerTestCase):
    def test_remote_linux_mount_paths_are_not_resolved_on_the_controller(self):
        settings = self.settings(mode='aws-existing',secrets_provider='aws_secrets_manager',
                                 instance_id='i-0123456789abcdef0',stack_name='setup-test',
                                 bind_data_dir='/var/lib/tweetmapper/data')
        actual = self.setup.validate_settings(settings)
        self.assertEqual(actual['bind_data_dir'],'/var/lib/tweetmapper/data')

    def test_gateway_requires_an_explicit_principal_header(self):
        for header in ('', 'Authorization', 'Cookie', 'X-API-Key', 'X-Bad\nHeader'):
            with self.subTest(header=header):
                with self.assertRaises(self.setup.SetupError):
                    self.setup.validate_settings(self.settings(access='traefik', identity_mode='gateway', identity_header=header))

    def test_strict_gateway_does_not_need_a_browser_signer(self):
        settings = self.settings(access='traefik', identity_mode='gateway', identity_header='X-Auth-Request-User',
                                 secrets={'TWITTERAPIIO_KEY': 'synthetic-provider-key'})
        normalized = self.setup.validate_settings(settings)
        self.assertEqual(normalized['identity_mode'], 'gateway')
        self.assertEqual(normalized['identity_header'], 'X-Auth-Request-User')

    def test_unsafe_project_names_and_mount_roots_are_rejected(self):
        for change in ({'project_name': '-option'}, {'project_name': 'name;command'},
                       {'volume_name': '../somewhere'}, {'volume_name': '-option'},
                       {'bind_data_dir': '/'}, {'bind_data_dir': '/etc'}):
            with self.subTest(change=change):
                with self.assertRaises(self.setup.SetupError):
                    self.setup.validate_settings(self.settings(**change))

    def test_generated_compose_binds_only_the_frontend_to_loopback(self):
        settings = self.setup.validate_settings(self.settings())
        document = self.setup.compose_document(settings, REPO, self.root / 'runtime.env')
        backend = document['services']['tweetmapper-backend']
        frontend = document['services']['tweetmapper-frontend']
        self.assertFalse(backend.get('ports'))
        self.assertTrue(frontend.get('ports'))
        for port in frontend['ports']:
            if isinstance(port, str):
                self.assertTrue(port.startswith('127.0.0.1:'), port)
            else:
                self.assertEqual(port.get('host_ip'), '127.0.0.1')
        rendered = json.dumps(document)
        self.assertNotIn('${', rendered)
        for value in settings['secrets'].values():
            self.assertNotIn(value, rendered)

    def test_generated_compose_uses_the_explicit_existing_volume_name(self):
        settings = self.setup.validate_settings(self.settings(volume_name='existing-user-volume'))
        document = self.setup.compose_document(settings, REPO, self.root / 'runtime.env')
        self.assertTrue(any(value.get('name') == 'existing-user-volume'
                            for value in document.get('volumes', {}).values()))

    def test_aws_payload_preserves_existing_browser_identity_and_credential_fields(self):
        settings = self.settings(secrets_provider='aws_secrets_manager',
                                 secret_arn='arn:aws:secretsmanager:us-east-1:111122223333:secret:runtime-AbCdEf', secrets={})
        old = {'TWITTERAPIIO_KEY': 'old-provider-key', 'FLASK_SECRET_KEY': 'preserve-this-browser-signing-key-' + 'x' * 32,
               'GEOSERVER_USER': 'publish-user', 'GEOSERVER_PASSWORD': 'preserve-password', 'CUSTOM_OPTION': 'not-a-secret'}
        payload = self.setup.secret_payload(settings, old)
        self.assertEqual(payload['FLASK_SECRET_KEY'], old['FLASK_SECRET_KEY'])
        self.assertEqual(payload['TWITTERAPIIO_KEY'], old['TWITTERAPIIO_KEY'])
        self.assertEqual(payload['GEOSERVER_PASSWORD'], old['GEOSERVER_PASSWORD'])
        self.assertNotIn('CUSTOM_OPTION', payload)

    def test_aws_existing_payload_wins_over_stale_environment_unless_explicitly_replaced(self):
        current = {'TWITTERAPIIO_KEY':'current-aws-provider','FLASK_SECRET_KEY':'current-aws-signer-'+'x'*40}
        settings = self.settings(secrets_provider='aws_secrets_manager',secrets={})
        payload = self.setup.secret_payload(settings,{'TWITTERAPIIO_KEY':'stale-environment-key'},current)
        self.assertEqual(payload,current)
        settings['secrets']['TWITTERAPIIO_KEY']='explicit-new-provider'
        updated = self.setup.secret_payload(settings,{},current)
        self.assertEqual(updated['TWITTERAPIIO_KEY'],'explicit-new-provider')
        self.assertEqual(updated['FLASK_SECRET_KEY'],current['FLASK_SECRET_KEY'])

    def test_gateway_secret_payload_contains_no_flask_signer_or_fallbacks(self):
        settings = self.settings(access='traefik',identity_mode='gateway',identity_header='X-Trusted-User',
                                 secrets_provider='aws_secrets_manager',secrets={})
        payload = self.setup.secret_payload(settings,{'TWITTERAPIIO_KEY':'preserved-provider-key',
                        'FLASK_SECRET_KEY':'old-signer-'+'x'*40,'FLASK_SECRET_KEY_FALLBACKS':'["old-key"]'})
        self.assertEqual(payload,{'TWITTERAPIIO_KEY':'preserved-provider-key'})

    def test_aws_payload_rejects_missing_geoserver_credentials_and_invalid_fallback_schema(self):
        for change in ({'geoserver_url':'https://geo.example.test/geoserver'},
                       {'secrets':{'FLASK_SECRET_KEY_FALLBACKS':'"not-an-array"'}},
                       {'secrets':{'FLASK_SECRET_KEY_FALLBACKS':json.dumps(['old-key']*11)}}):
            with self.subTest(change=change):
                settings = self.settings(secrets_provider='aws_secrets_manager',secrets={})
                settings.update(change)
                existing = {'TWITTERAPIIO_KEY':'synthetic-provider','FLASK_SECRET_KEY':'signer-'+'x'*40}
                with self.assertRaises(self.setup.SetupError):
                    self.setup.secret_payload(settings,existing)

    @unittest.skipUnless(os.getenv('TWEETMAPPER_SETUP_REAL_COMPOSE') == '1' and shutil.which('docker'),
                         'Enable isolated real Compose rendering with TWEETMAPPER_SETUP_REAL_COMPOSE=1')
    def test_real_compose_rendering_keeps_literal_secrets_without_shell_execution(self):
        marker = self.root / 'must-not-execute'
        values = {'TWITTERAPIIO_KEY': 'provider-$literal-\\\'"-\\backslash\\',
                  'FLASK_SECRET_KEY': 'signer-$literal-\\\'"-' + 'x' * 32 + '\\',
                  'GEOSERVER_PASSWORD': '#literal $(touch ' + str(marker) + ') \'" \\path',
                  'FLASK_SECRET_KEY_FALLBACKS': json.dumps(['old-key-$literal-\'"-\\keep'])}
        profile = self.root / 'runtime.env'
        self.setup.write_private(profile, self.setup.render_env('', values))
        settings = self.setup.validate_settings(self.settings(secrets=values))
        document = self.setup.compose_document(settings, REPO, profile)
        compose = self.root / 'compose.json'; compose.write_text(json.dumps(document))
        environment = {key: value for key, value in os.environ.items()
                       if key in ('PATH', 'HOME', 'DOCKER_HOST', 'DOCKER_CONTEXT', 'DOCKER_CONFIG', 'LANG', 'TMPDIR')}
        result = subprocess.run(['docker', 'compose', '--env-file', str(profile), '-p', 'setup-test',
                                 '-f', str(compose), 'config', '--format', 'json'],
                                env=environment, text=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        self.assertEqual(result.returncode, 0, result.stderr)
        actual = json.loads(result.stdout)['services']['tweetmapper-backend']['environment']
        for name, value in values.items():
            # Compose's canonical JSON escapes every literal $ as $$ so it can
            # be reused as input. The running-container test is authoritative.
            self.assertEqual(actual.get(name).replace('$$','$'), value, name)
        self.assertFalse(marker.exists())

    @unittest.skipUnless(os.getenv('TWEETMAPPER_SETUP_REAL_DOCKER') == '1' and shutil.which('docker'),
                         'Enable isolated Docker environment proof with TWEETMAPPER_SETUP_REAL_DOCKER=1')
    def test_actual_container_environment_preserves_literal_secret_bytes(self):
        marker=self.root/'must-not-execute'
        values={'TWITTERAPIIO_KEY':'provider-$HOME${PATH}$$-\\\'"-\\backslash\\',
                'FLASK_SECRET_KEY':'signer-\\\'"-$literal-'+'x'*40+'\\',
                'FLASK_SECRET_KEY_FALLBACKS':json.dumps(['old-\\\'"-$literal-雪']),
                'GEOSERVER_PASSWORD':'  #literal $(touch '+str(marker)+') \'" \\path  '}
        profile=self.root/'runtime.env';self.setup.write_private(profile,self.setup.render_env('',values))
        settings=self.setup.validate_settings(self.settings(secrets=values))
        document=self.setup.compose_document(settings,REPO,profile)
        service=document['services']['tweetmapper-backend']
        service.pop('build',None);service.pop('volumes',None)
        service.update(image='docker-tweetmapper-backend:latest',network_mode='none',user='10001:10001')
        compose=self.root/'probe.json';compose.write_text(json.dumps({'services':{'env-probe':service}}))
        code='import json,os;print(json.dumps({key:os.getenv(key) for key in '+repr(list(values))+'}))'
        result=subprocess.run(['docker','compose','-p','setup-test-env','-f',str(compose),'run','--rm','--no-deps',
                               '--pull','never','--entrypoint','python','env-probe','-c',code],
                              text=True,stdout=subprocess.PIPE,stderr=subprocess.PIPE)
        self.assertEqual(result.returncode,0,result.stderr)
        self.assertEqual(json.loads(result.stdout.strip().splitlines()[-1]),values)
        self.assertFalse(marker.exists())


class TestCommandLine(InstallerTestCase):
    def test_saved_setup_metadata_round_trips_through_the_cli(self):
        profiles = (
            {'mode': 'local', 'geoserver_url': 'https://gis.example.test/geoserver'},
            {'mode': 'aws-new', 'secrets_provider': 'aws_secrets_manager',
             'stack_name': 'setup-runtime', 'ssh_cidr': '203.0.113.10/32',
             'geoserver_url': ''},
            {'mode': 'aws-existing', 'secrets_provider': 'aws_secrets_manager',
             'stack_name': 'setup-runtime', 'instance_id': 'i-0123456789abcdef0',
             'geoserver_url': 'https://gis.example.test/geoserver'},
        )
        for profile in profiles:
            with self.subTest(mode=profile['mode']):
                settings = self.setup.validate_settings(self.settings(**profile))
                self.setup.save_settings(settings)
                config = Path(settings['output_dir'])/'settings.json'
                saved = json.loads(config.read_text())
                self.assertNotIn('secrets', saved)
                for key in ('ssh_cidr', 'geoserver_url'):
                    if key in profile:
                        self.assertEqual(saved[key], profile[key])
                before = config.read_bytes()
                with mock.patch.object(self.setup.Runner, 'run', side_effect=AssertionError('Dry run cannot execute commands')), \
                        mock.patch('builtins.input', side_effect=AssertionError('Dry run cannot prompt')), \
                        redirect_stdout(io.StringIO()):
                    self.assertEqual(self.setup.main(['--config', str(config), '--yes', '--dry-run', '--no-banner']), 0)
                self.assertEqual(config.read_bytes(), before)

    def test_unknown_private_fields_cannot_be_copied_to_metadata_or_remote_config(self):
        config = self.root / 'input.json'
        config.write_text(json.dumps({'mode':'local','provider_key_typo':'private-do-not-copy'}))
        with self.assertRaises(self.setup.SetupError):
            self.setup.main(['--config',str(config),'--yes','--no-banner'])
        self.assertEqual(list(self.root.iterdir()),[config])

    def test_secret_prompt_preserves_password_whitespace_and_metadata_prompt_trims(self):
        with mock.patch.object(self.setup.sys.stdin,'isatty',return_value=True), \
                mock.patch.object(self.setup.getpass,'getpass',return_value='  password-$literal  '):
            self.assertEqual(self.setup.ask('Password',secret=True),'  password-$literal  ')
        with mock.patch.object(self.setup.sys.stdin,'isatty',return_value=True),mock.patch('builtins.input',return_value='  value  '):
            self.assertEqual(self.setup.ask('Metadata'),'value')

    def test_help_runs_without_writing_configuration_or_starting_services(self):
        result = subprocess.run([sys.executable, str(REPO / 'setup.py'), '--help'], cwd=self.root,
                                text=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn('--mode', result.stdout)
        self.assertIn('--dry-run', result.stdout)
        self.assertEqual(list(self.root.iterdir()), [])

    def test_dry_run_is_read_only_and_prints_no_secrets(self):
        settings = self.settings()
        config = self.root/'input.json';config.write_text(json.dumps(settings))
        before = {str(p.relative_to(self.root)):p.read_bytes() for p in self.root.rglob('*') if p.is_file()}
        output = io.StringIO()
        with mock.patch.object(self.setup.Runner,'run',side_effect=AssertionError('Dry run cannot execute commands')), \
                mock.patch('builtins.input',side_effect=AssertionError('Dry run cannot prompt')),redirect_stdout(output):
            self.assertEqual(self.setup.main(['--config',str(config),'--yes','--dry-run','--no-banner']),0)
        after = {str(p.relative_to(self.root)):p.read_bytes() for p in self.root.rglob('*') if p.is_file()}
        self.assertEqual(before,after)
        for value in settings['secrets'].values():
            self.assertNotIn(value,output.getvalue())
        self.assertIn('Dry run',output.getvalue())


class TestRunnerAndPreflight(InstallerTestCase):
    def test_fresh_checkout_reuses_effective_signer_custom_settings_and_identity(self):
        settings=self.setup.validate_settings(self.settings(secrets={}))
        settings['_provided_fields']=('mode','project_name','volume_name','env_file','output_dir','port','install_docker')
        signer='adopted-current-signer-'+'x'*48
        found={'project_name':settings['project_name'],'volume_name':settings['volume_name'],
               'identity_mode':'auto','admin_actors':'existing-administrator',
               '_runtime_env':{'FLASK_SECRET_KEY':signer,'TWITTERAPIIO_KEY':'preserved-runtime-provider',
                               'MAX_TWEET_RESULTS':'123','TWEETMAPPER_IDENTITY_MODE':'auto',
                               'TWEETMAPPER_ADMIN_ACTORS':'existing-administrator'}}
        runner=mock.Mock();runner.run.return_value=subprocess.CompletedProcess([],0,stdout='',stderr='')
        with mock.patch.object(self.setup,'ensure_docker'),mock.patch.object(self.setup,'ensure_idle'), \
                mock.patch.object(self.setup,'existing_installation',return_value=found), \
                mock.patch.object(self.setup,'maintenance_hold',return_value=nullcontext()), \
                mock.patch.object(self.setup,'show_health'),redirect_stdout(io.StringIO()):
            self.setup.configure_host(settings,runner)
        values=self.setup.parse_env(Path(settings['env_file']).read_text())
        self.assertEqual(values['FLASK_SECRET_KEY'],signer)
        self.assertEqual(values['MAX_TWEET_RESULTS'],'123')
        self.assertEqual(values['TWEETMAPPER_IDENTITY_MODE'],'auto')
        self.assertEqual(values['TWEETMAPPER_ADMIN_ACTORS'],'existing-administrator')

    def test_start_cannot_replace_the_current_signer_without_a_fallback(self):
        settings=self.setup.validate_settings(self.settings())
        settings['_proposed_env']={'FLASK_SECRET_KEY':'replacement-signer-'+'x'*40}
        calls=[]
        class Runner:
            def run(inner,argv,**kwargs):
                calls.append(argv)
                if argv[:2] == ['docker', 'create']:
                    return subprocess.CompletedProcess(argv, 0, stdout='a'*64, stderr='')
                if argv[:2] == ['docker', 'rm']:
                    return subprocess.CompletedProcess(argv, 0, stdout='', stderr='')
                if argv[:3]==['docker','ps','-a']:
                    return subprocess.CompletedProcess(argv,0,stdout='existing-backend\n',stderr='')
                if argv[:2]==['docker','inspect']:
                    body=[{'Mounts':[{'Destination':'/data','Name':settings['volume_name']}],
                           'Config':{'Env':['FLASK_SECRET_KEY=current-signer-'+'x'*40]}}]
                    return subprocess.CompletedProcess(argv,0,stdout=json.dumps(body),stderr='')
                raise AssertionError('Identity mismatch must fail before mutation')
        with mock.patch.object(self.setup,'ensure_idle'):
            with self.assertRaises(self.setup.SetupError):
                with self.setup.maintenance_hold(Runner(),settings):pass
        self.assertFalse(any('up' in argv or 'run' in argv or argv[:3] == ['docker', 'volume', 'create']
                             for argv in calls))
        self.assertEqual(calls[-1], ['docker', 'rm', 'a'*64])

    def test_configure_only_keeps_existing_signer_custom_values_and_geoserver_url(self):
        profile=self.root/'runtime.env'
        old={'TWITTERAPIIO_KEY':'existing-provider-key','FLASK_SECRET_KEY':'existing-signer-'+'x'*40,
             'GEOSERVER_URL':'https://old.example.test/geoserver','GEOSERVER_USER':'existing-publisher',
             'GEOSERVER_PASSWORD':'existing-password','CUSTOM_SETTING':'retain-$literal-\\path'}
        profile.write_text(self.setup.render_env('',old))
        settings=self.setup.validate_settings(self.settings(secrets={}))
        runner=mock.Mock()
        with redirect_stdout(io.StringIO()):
            self.setup.configure_host(settings,runner,configure_only=True)
        actual=self.setup.parse_env(profile.read_text())
        for key,value in old.items():self.assertEqual(actual[key],value,key)
        runner.run.assert_not_called()

    def test_aws_host_profile_removes_credentials_and_static_sdk_keys(self):
        profile=self.root/'runtime.env'
        old={'TWITTERAPIIO_KEY':'old-provider-secret','FLASK_SECRET_KEY':'old-signer-'+'x'*40,
             'GEOSERVER_USER':'old-user','GEOSERVER_PASSWORD':'old-password','AWS_ACCESS_KEY_ID':'old-access',
             'AWS_SECRET_ACCESS_KEY':'old-sdk-secret','AWS_SESSION_TOKEN':'old-sdk-session',
             'CUSTOM_SETTING':'keep-this-custom-setting'}
        profile.write_text(self.setup.render_env('',old))
        settings=self.setup.validate_settings(self.settings(mode='aws-host',access='traefik',identity_mode='gateway',
                       identity_header='X-Trusted-User',secrets_provider='aws_secrets_manager',secrets={},
                       secret_arn='arn:aws:secretsmanager:us-east-1:111122223333:secret:runtime-AbCdEf'))
        runner=mock.Mock()
        with redirect_stdout(io.StringIO()):self.setup.configure_host(settings,runner,configure_only=True)
        actual=self.setup.parse_env(profile.read_text())
        for key in self.setup.SECRET_KEYS | self.setup.STATIC_AWS_KEYS:self.assertNotIn(key,actual)
        self.assertEqual(actual['CUSTOM_SETTING'],old['CUSTOM_SETTING'])
        self.assertEqual(actual['TWEETMAPPER_SECRETS_PROVIDER'],'aws_secrets_manager')
        self.assertEqual(actual['TWEETMAPPER_IDENTITY_MODE'],'gateway')
        saved=(Path(settings['output_dir'])/'settings.json').read_text()
        for key,value in old.items():
            if key!='CUSTOM_SETTING':self.assertNotIn(value,saved)
        runner.run.assert_not_called()

    def test_runner_passes_literal_arguments_without_shell_execution(self):
        marker = self.root/'must-not-run'
        literal = 'value$HOME\'"; $(touch '+str(marker)+') `other`'
        response = self.setup.Runner().run([sys.executable,'-c','import json,sys; print(json.dumps(sys.argv[1]))',literal],capture=True)
        self.assertEqual(json.loads(response.stdout),literal)
        self.assertFalse(marker.exists())

    def test_missing_docker_fails_without_launch_or_files(self):
        runner = mock.Mock()
        with mock.patch.object(self.setup.shutil,'which',return_value=None):
            with self.assertRaises(self.setup.SetupError):
                self.setup.ensure_docker(runner,install=False)
        runner.run.assert_not_called()
        self.assertEqual(list(self.root.iterdir()),[])

    def test_runner_failure_redacts_known_secret_from_error(self):
        secret = 'synthetic-private-error-sentinel'
        self.setup.REDACTIONS.append(secret)
        result = subprocess.CompletedProcess(['fake-tool'],1,stdout='',stderr='failure '+secret)
        with mock.patch.object(self.setup.subprocess,'run',return_value=result):
            with self.assertRaises(self.setup.SetupError) as caught:
                self.setup.Runner().run(['fake-tool'])
        self.assertNotIn(secret,str(caught.exception))
        self.assertIn('[redacted]',str(caught.exception))

    def test_compose_preflight_failure_preserves_existing_environment_and_never_launches(self):
        profile = self.root/'runtime.env'
        original = "FLASK_SECRET_KEY='existing-signer-xxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxx'\nCUSTOM_VALUE='keep'\n"
        profile.write_text(original)
        settings = self.setup.validate_settings(self.settings())
        calls = []
        class Runner:
            def run(inner,argv,**kwargs):
                calls.append([str(value) for value in argv])
                if 'config' in argv:
                    raise self.setup.SetupError('Synthetic Compose validation failure')
                return subprocess.CompletedProcess(argv,0,stdout='',stderr='')
        with mock.patch.object(self.setup,'ensure_docker'),mock.patch.object(self.setup,'ensure_idle'):
            with self.assertRaises(self.setup.SetupError):
                self.setup.configure_host(settings,Runner())
        self.assertEqual(profile.read_text(),original)
        self.assertFalse(any('up' in argv or 'stop' in argv for argv in calls))

    def test_new_aws_secret_uses_private_file_and_failure_never_deploys(self):
        profile = self.root/'source.env'
        original = 'TWITTERAPIIO_KEY=synthetic-provider-secret\nFLASK_SECRET_KEY='+'p'*64+'\n'
        profile.write_text(original)
        settings = self.setup.validate_settings(self.settings(mode='aws-new',secrets_provider='aws_secrets_manager',
                       stack_name='setup-test',ssh_cidr='203.0.113.20/32',source_env_file=str(profile),secrets={}))
        calls,private_files = [],[]
        class Runner:
            def run(inner,argv,**kwargs):
                argv=[str(value) for value in argv];calls.append(argv)
                self.assertNotIn('synthetic-provider-secret',' '.join(argv))
                self.assertNotIn('p'*64,' '.join(argv))
                if 'get-caller-identity' in argv:
                    return subprocess.CompletedProcess(argv,0,stdout='{}',stderr='')
                if 'describe-stacks' in argv:
                    return subprocess.CompletedProcess(argv,1,stdout='',stderr='ValidationError: Stack with id setup-test does not exist')
                if 'create-secret' in argv:
                    path=Path(argv[argv.index('--secret-string')+1].removeprefix('file://'))
                    self.assertEqual(stat.S_IMODE(path.stat().st_mode),0o600)
                    payload=json.loads(path.read_text())
                    self.assertEqual(payload['TWITTERAPIIO_KEY'],'synthetic-provider-secret')
                    self.assertEqual(payload['FLASK_SECRET_KEY'],'p'*64)
                    private_files.append(path)
                    raise self.setup.SetupError('Synthetic secret creation failed')
                raise AssertionError('Unexpected provisioning command: '+repr(argv))
        with mock.patch.object(self.setup.shutil,'which',return_value='/fake/tool'):
            with self.assertRaises(self.setup.SetupError):
                self.setup.aws_setup(settings,Runner())
        self.assertEqual(profile.read_text(),original)
        self.assertTrue(private_files)
        self.assertTrue(all(not path.exists() for path in private_files))
        self.assertFalse(any('deploy' in argv or argv[0]=='ssh' for argv in calls))

    def test_aws_access_denied_is_not_mistaken_for_missing_stack(self):
        settings=self.setup.validate_settings(self.settings(mode='aws-new',secrets_provider='aws_secrets_manager',
                      stack_name='setup-test',ssh_cidr='203.0.113.20/32',secrets={}))
        calls=[]
        class Runner:
            def run(inner,argv,**kwargs):
                calls.append(list(argv))
                if 'get-caller-identity' in argv:return subprocess.CompletedProcess(argv,0,stdout='{}',stderr='')
                if 'describe-stacks' in argv:return subprocess.CompletedProcess(argv,254,stdout='',stderr='AccessDenied: cannot DescribeStacks')
                raise AssertionError('Access denial must stop before mutation: '+repr(argv))
        with mock.patch.object(self.setup.shutil,'which',return_value='/fake/tool'):
            with self.assertRaises(self.setup.SetupError):self.setup.aws_setup(settings,Runner())
        self.assertFalse(any('create-secret' in argv or 'create-key-pair' in argv or 'deploy' in argv for argv in calls))

    def test_completed_new_aws_stack_rerun_reuses_resources_without_reprovisioning(self):
        arn='arn:aws:secretsmanager:us-east-1:111122223333:secret:runtime-AbCdEf'
        parameters={'ProvisionInstance':'true','RuntimeSecretArn':arn,'KmsKeyArn':'','ExistingRoleName':'',
                    'KeyName':'existing-ec2-key','AllowedSshCidr':'203.0.113.20/32','InstanceType':'t3.large','DataVolumeSize':'60'}
        stack={'StackStatus':'CREATE_COMPLETE','Parameters':[{'ParameterKey':k,'ParameterValue':v} for k,v in parameters.items()],
               'Outputs':[{'OutputKey':'InstanceId','OutputValue':'i-0123456789abcdef0'},
                          {'OutputKey':'PublicIp','OutputValue':'203.0.113.40'},
                          {'OutputKey':'SSHUser','OutputValue':'ec2-user'}]}
        settings=self.setup.validate_settings(self.settings(mode='aws-new',secrets_provider='aws_secrets_manager',
                      stack_name='setup-test',ssh_cidr='203.0.113.20/32',app_dir='/opt/tweetmapper',
                      ssh_host='203.0.113.40',secrets={}))
        calls=[];addresses=[];described_instances=0
        class Runner:
            def run(inner,argv,**kwargs):
                nonlocal described_instances
                calls.append([str(value) for value in argv])
                if 'get-caller-identity' in argv:value={}
                elif 'describe-stacks' in argv:value={'Stacks':[stack]}
                elif 'describe-secret' in argv:value={'ARN':arn}
                elif 'describe-instances' in argv:
                    described_instances+=1
                    value={'Reservations':[{'Instances':[{'State':{'Name':'running'},
                           'PublicDnsName':'current-address-'+str(described_instances)+'.example.test',
                           'PublicIpAddress':'203.0.113.90'}]}]}
                elif 'modify-instance-metadata-options' in argv:value={}
                else:raise AssertionError('Rerun must reuse resources: '+repr(argv))
                return subprocess.CompletedProcess(argv,0,stdout=json.dumps(value),stderr='')
        with mock.patch.object(self.setup.shutil,'which',return_value='/fake/tool'), \
                mock.patch.object(self.setup,'remote_deploy',side_effect=lambda current, runner: addresses.append(current['ssh_host'])) as deploy,redirect_stdout(io.StringIO()):
            self.setup.aws_setup(settings,Runner())
            self.setup.aws_setup(settings,Runner())
        self.assertEqual(deploy.call_count,2)
        self.assertEqual(settings['secret_arn'],arn)
        self.assertEqual(settings['key_name'],'existing-ec2-key')
        self.assertEqual(addresses,['current-address-1.example.test','current-address-2.example.test'])
        self.assertFalse(any('create-secret' in argv or 'create-key-pair' in argv or 'deploy' in argv for argv in calls))

    def test_existing_secret_cmk_is_inferred_from_metadata_before_policy_deploy(self):
        arn='arn:aws:secretsmanager:us-east-1:111122223333:secret:runtime-AbCdEf'
        key_arn='arn:aws:kms:us-east-1:111122223333:key/11111111-2222-3333-4444-555555555555'
        settings=self.setup.validate_settings(self.settings(mode='aws-new',secrets_provider='aws_secrets_manager',
                      stack_name='setup-test',ssh_cidr='203.0.113.20/32',secret_arn=arn,key_name='provided-key',secrets={}))
        calls=[];described=0
        class Runner:
            def run(inner,argv,**kwargs):
                nonlocal described
                calls.append(list(argv))
                if 'get-caller-identity' in argv:value={}
                elif 'describe-stacks' in argv:
                    described+=1
                    if described==1:return subprocess.CompletedProcess(argv,1,stdout='',stderr='ValidationError: Stack with id setup-test does not exist')
                    value={'Stacks':[{'Outputs':[{'OutputKey':'InstanceId','OutputValue':'i-0123456789abcdef0'},
                                                {'OutputKey':'PublicIp','OutputValue':'203.0.113.40'},
                                                {'OutputKey':'SSHUser','OutputValue':'ec2-user'}]}]}
                elif 'describe-secret' in argv:value={'ARN':arn,'KmsKeyId':'alias/tweetmapper-runtime'}
                elif 'describe-key' in argv:value={'KeyMetadata':{'Arn':key_arn}}
                elif 'describe-instances' in argv:value={'Reservations':[{'Instances':[{
                    'State':{'Name':'running'},'PublicDnsName':'current-host.example.test'}]}]}
                elif 'deploy' in argv or 'modify-instance-metadata-options' in argv:value={}
                else:raise AssertionError('Unexpected mutation or secret-value read: '+repr(argv))
                return subprocess.CompletedProcess(argv,0,stdout=json.dumps(value),stderr='')
        with mock.patch.object(self.setup.shutil,'which',return_value='/fake/tool'), \
                mock.patch.object(self.setup,'remote_deploy'),redirect_stdout(io.StringIO()):
            self.setup.aws_setup(settings,Runner())
        self.assertEqual(settings['kms_key_arn'],key_arn)
        deployment=next(argv for argv in calls if 'deploy' in argv)
        self.assertIn('KmsKeyArn='+key_arn,deployment)
        self.assertFalse(any('get-secret-value' in argv or 'create-key-pair' in argv or 'create-secret' in argv for argv in calls))

    def test_existing_host_rerun_keeps_the_role_created_by_its_own_stack(self):
        arn='arn:aws:secretsmanager:us-east-1:111122223333:secret:runtime-AbCdEf'
        instance='i-0123456789abcdef0'
        role='setup-generated-runtime-role'
        stack={'StackStatus':'CREATE_COMPLETE',
               'Parameters':[{'ParameterKey':'ExistingRoleName','ParameterValue':''},
                             {'ParameterKey':'RuntimeSecretArn','ParameterValue':arn}],
               'Tags':[{'Key':'TweetMapperInstance','Value':instance}],
               'Outputs':[{'OutputKey':'RuntimeRoleName','OutputValue':role},
                          {'OutputKey':'InstanceProfileName','OutputValue':'setup-generated-profile'}]}
        settings=self.setup.validate_settings(self.settings(mode='aws-existing',secrets_provider='aws_secrets_manager',
                       stack_name='setup-test',instance_id=instance,secret_arn=arn,secrets={}))
        calls=[]
        class Runner:
            def run(inner,argv,**kwargs):
                calls.append(list(argv))
                if 'get-caller-identity' in argv:value={}
                elif 'describe-stacks' in argv:value={'Stacks':[stack]}
                elif 'describe-secret' in argv:value={'ARN':arn}
                elif 'describe-instances' in argv:value={'Reservations':[{'Instances':[{
                    'State':{'Name':'running'},'PublicDnsName':'host.example.test',
                    'IamInstanceProfile':{'Arn':'arn:aws:iam::111122223333:instance-profile/setup-generated-profile'}}]}]}
                elif 'get-instance-profile' in argv:value={'InstanceProfile':{'Roles':[{'RoleName':role}]}}
                elif 'deploy' in argv or 'modify-instance-metadata-options' in argv:value={}
                else:raise AssertionError('Rerun must preserve the attached profile: '+repr(argv))
                return subprocess.CompletedProcess(argv,0,stdout=json.dumps(value),stderr='')
        with mock.patch.object(self.setup.shutil,'which',return_value='/fake/tool'), \
                mock.patch.object(self.setup,'remote_deploy'),redirect_stdout(io.StringIO()):
            self.setup.aws_setup(settings,Runner())
        deployment=next(argv for argv in calls if 'deploy' in argv)
        self.assertIn('ExistingRoleName=',deployment)
        self.assertNotIn('ExistingRoleName='+role,deployment)
        self.assertFalse(any('associate-iam-instance-profile' in argv for argv in calls))
        metadata=next(argv for argv in calls if 'modify-instance-metadata-options' in argv)
        self.assertEqual(metadata[metadata.index('--http-tokens')+1],'required')
        self.assertEqual(metadata[metadata.index('--http-put-response-hop-limit')+1],'2')

    def test_explicit_cmk_mismatch_fails_before_keypair_or_cloudformation(self):
        arn='arn:aws:secretsmanager:us-east-1:111122223333:secret:runtime-AbCdEf'
        selected='arn:aws:kms:us-east-1:111122223333:key/11111111-2222-3333-4444-555555555555'
        actual='arn:aws:kms:us-east-1:111122223333:key/aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee'
        for key_id in (actual,'alias/aws/secretsmanager',None):
            with self.subTest(actual_key=key_id):
                settings=self.setup.validate_settings(self.settings(mode='aws-new',secrets_provider='aws_secrets_manager',
                           stack_name='setup-test',ssh_cidr='203.0.113.20/32',secret_arn=arn,kms_key_arn=selected,secrets={}))
                calls=[]
                class Runner:
                    def run(inner,argv,**kwargs):
                        calls.append(list(argv))
                        if 'get-caller-identity' in argv:value={}
                        elif 'describe-stacks' in argv:return subprocess.CompletedProcess(argv,1,stdout='',stderr='ValidationError: Stack with id setup-test does not exist')
                        elif 'describe-secret' in argv:value={'ARN':arn,'KmsKeyId':key_id}
                        else:raise AssertionError('Mismatched CMK must fail before provisioning: '+repr(argv))
                        return subprocess.CompletedProcess(argv,0,stdout=json.dumps(value),stderr='')
                with mock.patch.object(self.setup.shutil,'which',return_value='/fake/tool'):
                    with self.assertRaises(self.setup.SetupError):self.setup.aws_setup(settings,Runner())
                self.assertFalse(any('create-key-pair' in argv or 'deploy' in argv for argv in calls))


class TestSharedVolumeOperationLock(InstallerTestCase):
    def runner(self, existing=False):
        calls = []
        state = {'locked': existing}
        class Runner:
            def run(inner, argv, **kwargs):
                calls.append(list(argv))
                if argv[:2] == ['docker', 'create']:
                    if state['locked']:
                        return subprocess.CompletedProcess(argv, 1, stdout='', stderr='name is already in use')
                    state['locked'] = True
                    return subprocess.CompletedProcess(argv, 0, stdout='a'*64+'\n', stderr='')
                if argv[:2] == ['docker', 'rm']:
                    self.assertEqual(argv[2:], ['a'*64])
                    self.assertTrue(state['locked'])
                    state['locked'] = False
                elif argv[:3] == ['docker', 'ps', '-q']:
                    self.assertTrue(state['locked'])
                else:
                    self.assertIn('compose', argv)
                    self.assertIn('stop', argv)
                    self.assertTrue(state['locked'], 'Stopping the backend must hold the storage lock')
                return subprocess.CompletedProcess(argv, 0, stdout='', stderr='')
        return Runner(), calls, state

    def test_lock_matches_storage_namespace_is_stopped_and_releases_only_its_id(self):
        import hashlib
        settings = self.setup.validate_settings(self.settings())
        settings['_maintenance_image'] = 'recorded-maintenance@sha256:'+'b'*64
        runner, calls, state = self.runner()
        with self.assertRaisesRegex(RuntimeError, 'simulated replacement failure'):
            with self.setup.volume_operation_lock(runner, settings) as identifier:
                self.assertTrue(state['locked'])
                self.assertEqual(identifier, 'a'*64)
                raise RuntimeError('simulated replacement failure')
        self.assertFalse(state['locked'])
        create = calls[0]
        self.assertEqual(create[create.index('--name')+1],
                         'tweetmapper-storage-lock-'+hashlib.sha256(settings['volume_name'].encode()).hexdigest()[:24])
        for value in ('--pull=never', '--read-only', 'tweetmapper.storage-volume='+settings['volume_name'],
                      'tweetmapper.storage-operation=setup', settings['_maintenance_image']):
            self.assertIn(value, create)
        for option, value in (('--network', 'none'), ('--cap-drop', 'ALL'),
                              ('--user', '10001:10001'), ('--entrypoint', '/bin/sh')):
            self.assertEqual(create[create.index(option)+1], value)
        self.assertNotIn('-v', create)
        self.assertNotIn('--mount', create)
        self.assertEqual(calls[-1], ['docker', 'rm', 'a'*64])
        self.assertFalse(any('start' in call or 'run' in call for call in calls))

    def test_existing_backup_lock_blocks_setup_before_execution_hold_or_replacement(self):
        runner, calls, state = self.runner(existing=True)
        with mock.patch.object(self.setup, '_execution_maintenance_hold',
                               side_effect=AssertionError('A busy volume cannot enter maintenance')):
            with self.assertRaisesRegex(self.setup.SetupError, 'volume operation lock'):
                with self.setup.maintenance_hold(runner, self.settings()):
                    self.fail('A storage lock must block replacement')
        self.assertTrue(state['locked'])
        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0][:2], ['docker', 'create'])

    def test_maintenance_holds_storage_lock_until_execution_hold_exits(self):
        from contextlib import contextmanager
        runner, calls, state = self.runner()
        @contextmanager
        def execution_hold(*arguments):
            self.assertTrue(state['locked'])
            yield
            self.assertTrue(state['locked'])
        with mock.patch.object(self.setup, '_execution_maintenance_hold', execution_hold):
            with self.setup.maintenance_hold(runner, self.settings()) as identifier:
                self.assertTrue(state['locked'])
                self.assertEqual(identifier, 'a'*64)
                with self.assertRaises(self.setup.SetupError):
                    with self.setup.volume_operation_lock(runner, self.settings(), operation='backup'):
                        self.fail('A second maintenance operation cannot enter')
        self.assertFalse(state['locked'])
        self.assertEqual(sum(call[:2] == ['docker', 'rm'] for call in calls), 1)

    def test_stop_serializes_idle_check_and_stop_and_releases_on_idle_rejection(self):
        for blocked in (False, True):
            with self.subTest(active_work=blocked):
                settings = self.settings(compose_file=str(self.root/'compose.json'))
                config = self.root/'saved.json'
                config.write_text(json.dumps(settings))
                runner, calls, state = self.runner()
                def idle(*arguments):
                    self.assertTrue(state['locked'], 'The final idle check must hold the storage lock')
                    if blocked:
                        raise self.setup.SetupError('active work')
                with mock.patch.object(self.setup, 'Runner', return_value=runner), \
                        mock.patch.object(self.setup, 'ensure_idle', side_effect=idle), \
                        redirect_stdout(io.StringIO()):
                    if blocked:
                        with self.assertRaisesRegex(self.setup.SetupError, 'active work'):
                            self.setup.main(['--config', str(config), '--action', 'stop', '--yes', '--no-banner'])
                    else:
                        self.assertEqual(self.setup.main(['--config', str(config), '--action', 'stop', '--yes', '--no-banner']), 0)
                self.assertFalse(state['locked'])
                self.assertEqual(any('compose' in call and 'stop' in call for call in calls), not blocked)
                self.assertFalse(any(call[:2] == ['docker', 'volume'] or call[:2] == ['docker', 'run']
                                     for call in calls), 'An already stopped installation needs no data/hold helper')

    def test_running_stop_fences_new_execution_and_preserves_unrelated_restore_hold(self):
        for restore_hold in (False, True):
            with self.subTest(existing_restore_hold=restore_hold):
                settings = self.setup.validate_settings(self.settings(compose_file=str(self.root/'compose.json')))
                config = self.root/'saved.json'
                config.write_text(json.dumps(settings))
                data = self.root/'data'/'projects'
                data.mkdir(parents=True, exist_ok=True)
                marker = data/'.execution-paused.json'
                original = '{"reason":"Restore review","requires_review":true}\n'
                if restore_hold:
                    marker.write_text(original)
                calls = []
                gates = []
                owned = {'operation_lock': False}
                stopped = {'value': False}
                class Runner:
                    def run(inner, argv, **kwargs):
                        calls.append(list(argv))
                        body = ''
                        if argv[:2] == ['docker', 'create']:
                            self.assertFalse(owned['operation_lock'])
                            owned['operation_lock'] = True
                            body = 'a'*64
                        elif argv[:2] == ['docker', 'rm']:
                            self.assertEqual(argv[2:], ['a'*64])
                            owned['operation_lock'] = False
                        elif argv[:2] == ['docker', 'ps']:
                            self.assertTrue(owned['operation_lock'])
                            body = '' if stopped['value'] else 'running-backend'
                        elif argv[:2] == ['docker', 'inspect']:
                            body = json.dumps([{'Mounts': [{'Destination': '/data', 'Name': settings['volume_name']}],
                                                'Config': {'Env': []}}])
                        elif argv[:3] == ['docker', 'image', 'inspect']:
                            body = '[]'
                        elif argv[:3] == ['docker', 'volume', 'inspect']:
                            body = json.dumps([{'Labels': {'com.docker.compose.project': settings['project_name']}}])
                        else:
                            self.assertIn('compose', argv)
                            self.assertIn('stop', argv)
                            self.assertTrue(owned['operation_lock'])
                            self.assertTrue(marker.exists(), 'New provider/job admission must be fenced before stop')
                            stopped['value'] = True
                        return subprocess.CompletedProcess(argv, 0, stdout=body, stderr='')
                def gate(runner, selected, action, token):
                    self.assertTrue(owned['operation_lock'])
                    gates.append((action, stopped['value']))
                    code = self.setup.VOLUME_GATE.replace("Path('/data/projects')", 'Path('+repr(str(data))+')')
                    result = subprocess.run([sys.executable, '-c', code, action, token],
                                            text=True, capture_output=True)
                    self.assertEqual(result.returncode, 0, result.stderr)
                    return result
                with mock.patch.object(self.setup, 'Runner', return_value=Runner()), \
                        mock.patch.object(self.setup, 'ensure_idle'), \
                        mock.patch.object(self.setup, 'volume_command', side_effect=gate), \
                        redirect_stdout(io.StringIO()):
                    self.assertEqual(self.setup.main(['--config', str(config), '--action', 'stop', '--yes', '--no-banner']), 0)
                self.assertTrue(stopped['value'])
                self.assertFalse(owned['operation_lock'])
                self.assertEqual(sum(call[:2] == ['docker', 'create'] for call in calls), 1,
                                 'Stop must not reacquire its already-held storage lock')
                if restore_hold:
                    self.assertEqual(marker.read_text(), original)
                    self.assertEqual(gates, [('acquire', False)])
                    marker.unlink()
                else:
                    self.assertFalse(marker.exists())
                    self.assertEqual(gates, [('acquire', False), ('release', True)])


class TestMaintenanceAndRemoteAdoption(InstallerTestCase):
    def gate(self, action, token='test-maintenance-owner'):
        data=self.root/'data'/'projects'
        code=self.setup.VOLUME_GATE
        self.assertIn("Path('/data/projects')",code)
        code=code.replace("Path('/data/projects')",'Path('+repr(str(data))+')')
        return subprocess.run([sys.executable,'-c',code,action,token],text=True,stdout=subprocess.PIPE,stderr=subprocess.PIPE)

    def test_maintenance_hold_is_owned_private_and_released(self):
        response=self.gate('acquire')
        self.assertEqual(response.returncode,0,response.stderr)
        self.assertTrue(json.loads(response.stdout)['owned'])
        path=self.root/'data/projects/.execution-paused.json'
        self.assertEqual(stat.S_IMODE(path.stat().st_mode),0o600)
        self.assertEqual(json.loads(path.read_text())['setup_token'],'test-maintenance-owner')
        self.assertEqual(self.gate('release').returncode,0)
        self.assertFalse(path.exists())

    def test_existing_restore_hold_is_preserved_byte_for_byte(self):
        path=self.root/'data/projects/.execution-paused.json';path.parent.mkdir(parents=True)
        before=json.dumps({'reason':'Restore requires reconciliation','requires_review':True},indent=2)
        path.write_text(before)
        response=self.gate('acquire')
        self.assertEqual(response.returncode,0,response.stderr)
        self.assertFalse(json.loads(response.stdout)['owned'])
        self.assertEqual(self.gate('release').returncode,0)
        self.assertEqual(path.read_text(),before)

    def test_stopped_volume_with_enabled_automation_is_rejected_before_hold(self):
        root=self.root/'data/projects';root.mkdir(parents=True)
        with sqlite3.connect(root/'.control.sqlite3') as connection:
            connection.execute('CREATE TABLE automation_policies(enabled INTEGER)')
            connection.execute('INSERT INTO automation_policies VALUES(1)')
        response=self.gate('acquire')
        self.assertNotEqual(response.returncode,0)
        self.assertIn('Autopilot',response.stderr)
        self.assertFalse((root/'.execution-paused.json').exists())

    def test_pending_offline_jobs_and_owned_stream_rules_block_restart(self):
        root=self.root/'data/projects';root.mkdir(parents=True)
        with sqlite3.connect(root/'.control.sqlite3') as connection:
            connection.execute('CREATE TABLE stream_owned_rules(state TEXT)')
            connection.execute("INSERT INTO stream_owned_rules VALUES('cleanup_pending')")
        self.assertNotEqual(self.gate('acquire').returncode,0)
        with sqlite3.connect(root/'.control.sqlite3') as connection:connection.execute('DELETE FROM stream_owned_rules')
        job=root/'one-project/jobs/unfinished.json';job.parent.mkdir(parents=True)
        job.write_text(json.dumps({'status':'pending'}))
        self.assertNotEqual(self.gate('acquire').returncode,0)
        self.assertFalse((root/'.execution-paused.json').exists())

    def test_release_keeps_hold_if_new_pending_work_appears(self):
        self.assertEqual(self.gate('acquire').returncode,0)
        root=self.root/'data/projects'
        with sqlite3.connect(root/'.control.sqlite3') as connection:
            connection.execute('CREATE TABLE durable_tasks(state TEXT)')
            connection.execute("INSERT INTO durable_tasks VALUES('queued')")
        self.assertNotEqual(self.gate('release').returncode,0)
        self.assertTrue((root/'.execution-paused.json').exists())

    def test_remote_preflight_adopts_target_volume_signer_and_gateway_without_persisting_secrets(self):
        signer='remote-browser-signer-must-survive-'+'x'*40
        provider='remote-provider-secret-sentinel'
        old={'FLASK_SECRET_KEY':signer,'TWITTERAPIIO_KEY':provider,'GEOSERVER_URL':'https://old.example.test/geoserver',
             'GEOSERVER_USER':'old-publisher','GEOSERVER_PASSWORD':'remote-geoserver-password',
             'CUSTOM_REMOTE_SETTING':'preserve-this','TWEETMAPPER_IDENTITY_MODE':'browser'}
        probe={'env_text':self.setup.render_env('',old),'runtime_env':{'TWITTERAPIIO_KEY':provider},
               'project_name':'original-project','volume_name':'original-data-volume',
               'access':'traefik','domain':'old.example.test','base_path':'/TweetMapper',
               'traefik_network':'existing-proxy','entrypoint':'websecure','certresolver':'existing-resolver'}
        settings=self.setup.validate_settings(self.settings(mode='aws-existing',secrets_provider='aws_secrets_manager',
                      stack_name='setup-test',instance_id='i-0123456789abcdef0',ssh_user='ubuntu',secrets={}))
        calls=[]
        class Runner:
            def run(inner,argv,**kwargs):
                calls.append([str(value) for value in argv])
                if argv[0]=='aws':
                    self.assertIn('describe-instances',argv)
                    value={'Reservations':[{'Instances':[{'State':{'Name':'running'},'PublicDnsName':'host.example.test'}]}]}
                elif argv[0]=='ssh':value=probe
                else:raise AssertionError(argv)
                return subprocess.CompletedProcess(argv,0,stdout=json.dumps(value),stderr='')
        output=io.StringIO()
        with mock.patch.object(self.setup.shutil,'which',return_value='/fake/tool'),redirect_stdout(output):
            adopted=self.setup.prepare_existing_aws(settings,Runner())
        self.assertEqual(adopted['project_name'],'original-project')
        self.assertEqual(adopted['volume_name'],'original-data-volume')
        self.assertEqual(adopted['access'],'traefik')
        self.assertEqual(adopted['base_path'],'/TweetMapper')
        self.assertEqual(adopted['_remote_env']['FLASK_SECRET_KEY'],signer)
        self.assertEqual(adopted['_remote_env']['CUSTOM_REMOTE_SETTING'],'preserve-this')
        payload=self.setup.secret_payload(adopted,adopted['_remote_env'])
        self.assertEqual(payload['FLASK_SECRET_KEY'],signer)
        self.assertEqual(payload['TWITTERAPIIO_KEY'],provider)
        self.setup.save_settings(adopted)
        public=(Path(adopted['output_dir'])/'settings.json').read_text()
        for secret in (signer,provider):
            self.assertNotIn(secret,public)
            self.assertNotIn(secret,output.getvalue())
            self.assertNotIn(secret,' '.join(value for argv in calls for value in argv))
        self.assertNotIn('_remote_env',public)

    def test_ssh_hosts_users_and_remote_paths_cannot_inject_commands(self):
        base=self.settings(mode='aws-existing',secrets_provider='aws_secrets_manager',stack_name='setup-test',
                           instance_id='i-0123456789abcdef0',ssh_host='host.example.test',ssh_user='ubuntu')
        for update in ({'ssh_host':'-oProxyCommand=bad'}, {'ssh_host':'host;touch marker'},
                       {'ssh_user':'user@another-host'}, {'app_dir':'/opt/../etc'}, {'app_dir':'/'}):
            with self.subTest(update=update):
                settings={**base,**update}
                with self.assertRaises(self.setup.SetupError):
                    normalized=self.setup.validate_settings(settings)
                    self.setup.ssh_argv(normalized)


if __name__ == '__main__':
    unittest.main()
