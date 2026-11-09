"""Render manual gateway routing with real Compose, without starting services.

Only the public .env.example supplies runtime values. No daemon, gateway,
credentials, application data or network requests are needed.
"""
import json
import os
from pathlib import Path
import shutil
import subprocess
import unittest


REPO = Path(__file__).resolve().parents[1]
API_KEY = 'traefik.http.routers.tweetmapper-api.middlewares'
UI_KEY = 'traefik.http.routers.tweetmapper-ui.middlewares'


@unittest.skipUnless(shutil.which('docker'), 'Docker Compose CLI is required to render routing')
class TestGatewayRouting(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        result = subprocess.run(['docker', 'compose', 'version'], text=True,
                                capture_output=True, timeout=30)
        if result.returncode:
            raise unittest.SkipTest('Docker Compose CLI is not installed')

    def render(self, overrides=None):
        # Do not inherit a developer's middleware overrides, credentials or .env.
        environment = {key: value for key, value in os.environ.items()
                       if key in ('PATH', 'HOME', 'SystemRoot')}
        environment.update(COMPOSE_DISABLE_ENV_FILE='1',
                           ENV_FILE=str(REPO / '.env.example'))
        environment.update(overrides or {})
        result = subprocess.run([
            'docker', 'compose', '--env-file', str(REPO / '.env.example'),
            '-p', 'gateway-routing-test', '-f',
            str(REPO / 'docker/docker-compose.ec2.yml'),
            'config', '--format', 'json',
        ], cwd=REPO, env=environment, text=True, capture_output=True, timeout=30)
        self.assertEqual(result.returncode, 0, result.stderr)
        return json.loads(result.stdout)['services']

    def test_default_chains_keep_both_path_strippers(self):
        services = self.render()
        self.assertEqual(services['tweetmapper-backend']['labels'][API_KEY],
                         'tweetmapper-api-strip')
        self.assertEqual(services['tweetmapper-frontend']['labels'][UI_KEY],
                         'tweetmapper-ui-strip')

    def test_complete_custom_chains_are_preserved_independently_and_in_order(self):
        api = 'existing-api-auth@file,tweetmapper-api-strip,api-headers@file'
        ui = 'existing-browser-auth@file,tweetmapper-ui-strip,browser-headers@file'
        for overrides, expected_api, expected_ui in (
            ({'TWEETMAPPER_API_MIDDLEWARES': api}, api, 'tweetmapper-ui-strip'),
            ({'TWEETMAPPER_UI_MIDDLEWARES': ui}, 'tweetmapper-api-strip', ui),
            ({'TWEETMAPPER_API_MIDDLEWARES': api, 'TWEETMAPPER_UI_MIDDLEWARES': ui},
             api, ui),
        ):
            with self.subTest(overrides=overrides):
                services = self.render(overrides)
                self.assertEqual(services['tweetmapper-backend']['labels'][API_KEY], expected_api)
                self.assertEqual(services['tweetmapper-frontend']['labels'][UI_KEY], expected_ui)

    def test_empty_overrides_keep_default_chains(self):
        services = self.render({'TWEETMAPPER_API_MIDDLEWARES': '',
                                'TWEETMAPPER_UI_MIDDLEWARES': ''})
        self.assertEqual(services['tweetmapper-backend']['labels'][API_KEY],
                         'tweetmapper-api-strip')
        self.assertEqual(services['tweetmapper-frontend']['labels'][UI_KEY],
                         'tweetmapper-ui-strip')


if __name__ == '__main__':
    unittest.main()
