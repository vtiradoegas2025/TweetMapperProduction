"""Buildx preflight/download checks; no binary download, host install or AWS."""
import hashlib
import importlib.util
from pathlib import Path
import subprocess
import unittest
from unittest import mock


REPO = Path(__file__).resolve().parents[1]


class Runner:
    def __init__(self, versions):
        self.versions = iter(versions)
        self.calls = []

    def run(self, argv, **kwargs):
        self.calls.append(list(argv))
        code, output = next(self.versions) if argv[:3] == ['docker', 'buildx', 'version'] else (0, '5.6.0')
        return subprocess.CompletedProcess(argv, code, stdout=output, stderr='')


class BuildxSetupTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        spec = importlib.util.spec_from_file_location('tweetmapper_buildx_setup_test', REPO/'setup.py')
        cls.setup = importlib.util.module_from_spec(spec)
        with mock.patch('subprocess.run', side_effect=AssertionError('Import must not run commands')):
            spec.loader.exec_module(cls.setup)

    def environment(self):
        return mock.patch.multiple(self.setup.platform, system=mock.Mock(return_value='Linux'),
                                   machine=mock.Mock(return_value='x86_64'))

    def test_sufficient_existing_buildx_is_kept_without_download_or_install(self):
        for version in ('github.com/docker/buildx v0.17.0 abc',
                        'github.com/docker/buildx 0.38.1 abc',
                        'github.com/docker/buildx v1.0.0 abc'):
            with self.subTest(version=version), self.environment(), \
                    mock.patch.object(self.setup.shutil, 'which', return_value='/usr/bin/docker'), \
                    mock.patch.object(self.setup, 'install_buildx') as installer:
                self.setup.ensure_docker(Runner([(0, version)]), install=True)
                installer.assert_not_called()

    def test_old_missing_unknown_or_prerelease_version_requires_explicit_installation(self):
        for result in ((0, 'github.com/docker/buildx v0.12.1 abc'), (1, ''),
                       (0, 'github.com/docker/buildx v0.0.0+unknown abc'),
                       (0, 'github.com/docker/buildx v0.17.0-rc1 abc'), (0, 'version unavailable')):
            with self.subTest(result=result), self.environment(), \
                    mock.patch.object(self.setup.shutil, 'which', return_value='/usr/bin/docker'), \
                    mock.patch.object(self.setup, 'install_buildx') as installer:
                with self.assertRaisesRegex(self.setup.SetupError, 'Buildx 0.17'):
                    self.setup.ensure_docker(Runner([result]), install=False)
                installer.assert_not_called()

    def test_authorized_linux_install_upgrades_old_buildx_and_rechecks_selected_plugin(self):
        runner = Runner([(0, 'github.com/docker/buildx v0.12.1 old'),
                         (0, 'github.com/docker/buildx v0.38.1 new')])
        with self.environment(), mock.patch.object(self.setup.shutil, 'which', return_value='/usr/bin/docker'), \
                mock.patch.object(self.setup, 'install_buildx') as installer:
            self.setup.ensure_docker(runner, install=True)
        installer.assert_called_once_with(runner)
        self.assertEqual(runner.calls.count(['docker', 'buildx', 'version']), 2)

    def test_shadowing_user_plugin_cannot_let_an_old_version_pass_after_install(self):
        runner = Runner([(0, 'github.com/docker/buildx v0.12.1 old')] * 2)
        with self.environment(), mock.patch.object(self.setup.shutil, 'which', return_value='/usr/bin/docker'), \
                mock.patch.object(self.setup, 'install_buildx') as installer:
            with self.assertRaisesRegex(self.setup.SetupError, 'shadows'):
                self.setup.ensure_docker(runner, install=True)
        installer.assert_called_once()

    def test_desktop_failure_requests_update_without_installing_linux_binary(self):
        with mock.patch.object(self.setup.platform, 'system', return_value='Darwin'), \
                mock.patch.object(self.setup.shutil, 'which', return_value='/usr/bin/docker'), \
                mock.patch.object(self.setup, 'install_buildx') as installer:
            with self.assertRaisesRegex(self.setup.SetupError, 'update Docker Desktop'):
                self.setup.ensure_docker(Runner([(1, '')]), install=True)
        installer.assert_not_called()

    def download_fixture(self, *, bad_digest=False, absent=False, duplicate=False):
        data = b'bounded test fixture, not an executable'
        digest = '0' * 64 if bad_digest else hashlib.sha256(data).hexdigest()
        urls = []
        def download(url, path):
            urls.append(url)
            if url.endswith('/checksums.txt'):
                name = urls[0].rsplit('/', 1)[1]
                lines = ['f' * 64 + ' *unrelated-release-asset']
                if not absent:
                    lines.append(digest + ' *' + name)
                    if duplicate: lines.append(digest + ' *' + name)
                Path(path).write_text('\n'.join(lines) + '\n')
            else:
                Path(path).write_bytes(data)
        return urls, download

    def test_architecture_correct_verified_asset_installs_only_local_override(self):
        for machine, release_arch in (('x86_64', 'amd64'), ('aarch64', 'arm64'), ('arm64', 'arm64')):
            urls, download = self.download_fixture()
            with self.subTest(machine=machine), mock.patch.object(self.setup.platform, 'machine', return_value=machine), \
                    mock.patch.object(self.setup, 'download', side_effect=download), \
                    mock.patch.object(self.setup, 'privileged') as install:
                self.setup.install_buildx(object())
            base = 'https://github.com/docker/buildx/releases/download/v0.38.1/'
            self.assertEqual(urls, [base + 'buildx-v0.38.1.linux-' + release_arch, base + 'checksums.txt'])
            calls = [call.args[1] for call in install.call_args_list]
            self.assertEqual(calls[0], ['install', '-d', '-m', '0755', '/usr/local/lib/docker/cli-plugins'])
            self.assertEqual(calls[1][-1], '/usr/local/lib/docker/cli-plugins/docker-buildx')
            self.assertNotIn('/usr/libexec', str(calls))
            self.assertFalse(Path(calls[1][-2]).exists(), 'Temporary executable fixture must be removed')

    def test_mismatched_missing_or_ambiguous_checksums_never_install(self):
        for options in ({'bad_digest': True}, {'absent': True}, {'duplicate': True}):
            urls, download = self.download_fixture(**options)
            with self.subTest(options=options), self.environment(), \
                    mock.patch.object(self.setup, 'download', side_effect=download), \
                    mock.patch.object(self.setup, 'privileged') as install:
                with self.assertRaisesRegex(self.setup.SetupError, 'checksum'):
                    self.setup.install_buildx(object())
            install.assert_not_called()
            self.assertEqual(len(urls), 2)

    def test_unknown_architecture_fails_before_download_or_install(self):
        with mock.patch.object(self.setup.platform, 'machine', return_value='unsupported'), \
                mock.patch.object(self.setup, 'download') as download, \
                mock.patch.object(self.setup, 'privileged') as install:
            with self.assertRaisesRegex(self.setup.SetupError, 'architecture'):
                self.setup.install_buildx(object())
        download.assert_not_called()
        install.assert_not_called()


if __name__ == '__main__':
    unittest.main()
