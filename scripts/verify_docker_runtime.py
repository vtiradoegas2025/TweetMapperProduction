#!/usr/bin/env python3
"""Exercise built images without app data, published ports, or provider access.

Creates only uniquely named disposable containers, tmpfs data, and one internal
network. Requires local images built by ``make build`` (or the explicit flags).
"""
import argparse
import signal
import subprocess
import time
import uuid


def docker(*arguments, check=True):
    result = subprocess.run(['docker', *arguments], text=True, capture_output=True)
    if check and result.returncode:
        raise RuntimeError(f'Docker command failed: {arguments!r}\n{result.stderr.strip()}')
    return result


def interrupted(_number, _frame):
    raise SystemExit(143)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--backend-image', default='docker-tweetmapper-backend:latest')
    parser.add_argument('--frontend-image', default='docker-tweetmapper-frontend:latest')
    arguments = parser.parse_args()
    for image in (arguments.backend_image, arguments.frontend_image):
        docker('image', 'inspect', image)
    prefix = 'tweetmapper-runtime-check-' + uuid.uuid4().hex[:12]
    containers = []
    network = None

    def start(name, *options):
        # Track the reserved name before launch so a partially failed Docker run
        # cannot leave an untracked test container behind.
        containers.append(name)
        docker('run', '--pull=never', '-d', '--name', name, *options)

    def wait_for(name, command, expected, seconds=40):
        deadline = time.monotonic() + seconds
        last = None
        while time.monotonic() < deadline:
            last = docker('exec', '--user', '10001:10001', name, *command, check=False)
            if last.returncode == 0 and expected in last.stdout:
                return last.stdout
            state = docker('inspect', '--format', '{{.State.Running}}', name, check=False)
            if state.stdout.strip() != 'true':
                raise RuntimeError(f'Test container {name} exited: {docker("logs", name, check=False).stderr}')
            time.sleep(.25)
        raise RuntimeError(f'Test container {name} did not become ready: {last.stderr if last else "no result"}')

    def stop_cleanly(name):
        docker('stop', '--time', '45', name)
        if docker('inspect', '--format', '{{.State.ExitCode}}', name).stdout.strip() != '0':
            raise RuntimeError(f'Test backend {name} did not stop gracefully')

    try:
        fresh = prefix + '-fresh'
        start(fresh, '--network', 'none', '--tmpfs', '/data:rw,size=64m',
              '-e', 'TWEETMAPPER_SECRETS_PROVIDER=environment',
              '-e', 'TWEETMAPPER_IDENTITY_MODE=browser',
              '-e', 'FLASK_SECRET_KEY=isolated-runtime-test-secret',
              '-e', 'TWITTERAPIIO_KEY=replace-with-twitterapiio-key',
              '-e', 'TWEETMAPPER_IDENTITY_HEADER=', '-e', 'TWEETMAPPER_ADMIN_ACTORS=',
              '-e', 'AUTOMATION_SCHEDULER_ENABLED=false', '-e', 'QUEUE_DISPATCH_ENABLED=false',
              arguments.backend_image)
        health = wait_for(fresh, ['python', '-c',
            'import json,urllib.request; data=json.load(urllib.request.urlopen("http://127.0.0.1:5000/health",timeout=2)); assert data["status"]=="degraded" and not data["twitter_api_configured"]; print("ready")'], 'ready')
        identity = '''import http.cookiejar,json,os,urllib.request
assert os.stat('/proc/1').st_uid==10001
client=urllib.request.build_opener(urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar()))
first=json.load(client.open('http://127.0.0.1:5000/api/team/me',timeout=5))['actor']['id']
second=json.load(client.open('http://127.0.0.1:5000/api/team/me',timeout=5))['actor']['id']
assert first==second
import pyart,matplotlib,cmweather,geopandas,shutil
assert shutil.which('setpriv')
from backend_services.nexrad.fields import ALL_FIELDS
from backend_services.nexrad.render import color_scale
for field in ALL_FIELDS:
 color_scale(field)
print('identity, nonroot runtime, and native imports verified')
'''
        docker('exec', '--user', '10001:10001', fresh, 'python', '-c', identity)
        stop_cleanly(fresh)
        print('PASS: fresh tmpfs backend health, stable analyst cookie, UID10001, native imports, graceful stop', flush=True)

        gateway = prefix + '-gateway'
        start(gateway, '--network', 'none', '--tmpfs', '/data:rw,size=64m',
              '-e', 'TWEETMAPPER_SECRETS_PROVIDER=environment',
              '-e', 'TWEETMAPPER_IDENTITY_MODE=gateway',
              '-e', 'TWEETMAPPER_IDENTITY_HEADER=X-Isolated-Analyst',
              '-e', 'TWEETMAPPER_ADMIN_ACTORS=', '-e', 'FLASK_SECRET_KEY=',
              '-e', 'TWITTERAPIIO_KEY=replace-with-twitterapiio-key',
              '-e', 'AUTOMATION_SCHEDULER_ENABLED=false', '-e', 'QUEUE_DISPATCH_ENABLED=false',
              arguments.backend_image)
        wait_for(gateway, ['python', '-c',
            'import json,urllib.request; data=json.load(urllib.request.urlopen("http://127.0.0.1:5000/health",timeout=2)); assert data["identity_mode"]=="gateway" and data["secrets_provider"]=="environment"; print("ready")'], 'ready')
        gateway_identity = '''import json,urllib.error,urllib.request
url='http://127.0.0.1:5000/api/team/me'
try:
 urllib.request.urlopen(url,timeout=5)
except urllib.error.HTTPError as error:
 assert error.code==401
 assert not error.headers.get('Set-Cookie')
else:
 raise AssertionError('Strict gateway accepted a missing analyst principal')
for _ in range(2):
 response=urllib.request.urlopen(urllib.request.Request(url,headers={'X-Isolated-Analyst':'runtime-check'}),timeout=5)
 assert json.load(response)['actor']['id']=='upstream:runtime-check'
 assert not response.headers.get('Set-Cookie')
print('keyless gateway identity verified')
'''
        docker('exec', '--user', '10001:10001', gateway, 'python', '-c', gateway_identity)
        stop_cleanly(gateway)
        print('PASS: strict gateway starts without a Flask key, rejects missing identity, and emits no session cookie', flush=True)

        # A malformed AWS profile must fail before credential discovery or any
        # Secrets Manager lookup. No network or SDK credentials are available.
        invalid_aws = prefix + '-invalid-aws'
        start(invalid_aws, '--network', 'none', '--tmpfs', '/data:rw,size=64m',
              '-e', 'TWEETMAPPER_SECRETS_PROVIDER=aws_secrets_manager',
              '-e', 'TWEETMAPPER_AWS_SECRET_ID=', '-e', 'AWS_REGION=us-east-1',
              '-e', 'AWS_EC2_METADATA_DISABLED=true', '-e', 'FLASK_SECRET_KEY=',
              '-e', 'TWEETMAPPER_IDENTITY_MODE=gateway',
              '-e', 'TWEETMAPPER_IDENTITY_HEADER=X-Isolated-Analyst',
              '-e', 'AUTOMATION_SCHEDULER_ENABLED=false', '-e', 'QUEUE_DISPATCH_ENABLED=false',
              arguments.backend_image)
        deadline = time.monotonic() + 30
        while docker('inspect', '--format', '{{.State.Running}}', invalid_aws).stdout.strip() == 'true':
            if time.monotonic() >= deadline:
                raise RuntimeError('AWS profile with no secret ID did not fail startup promptly')
            time.sleep(.25)
        if docker('inspect', '--format', '{{.State.ExitCode}}', invalid_aws).stdout.strip() == '0':
            raise RuntimeError('AWS profile with no secret ID unexpectedly succeeded')
        logs = docker('logs', invalid_aws, check=False)
        if 'AWS secrets mode requires TWEETMAPPER_AWS_SECRET_ID' not in logs.stdout + logs.stderr:
            raise RuntimeError('AWS profile startup failure did not identify the missing secret ID')
        print('PASS: incomplete AWS metadata fails closed before startup without network access', flush=True)

        network = prefix + '-network'
        docker('network', 'create', '--internal', network)
        server = '''from http.server import BaseHTTPRequestHandler,HTTPServer
import os
class Handler(BaseHTTPRequestHandler):
 def do_GET(self):
  body=(os.environ['LABEL']+' '+self.path).encode()
  self.send_response(200);self.send_header('Content-Length',str(len(body)));self.end_headers();self.wfile.write(body)
HTTPServer(('0.0.0.0',5000),Handler).serve_forever()
'''

        def backend(name, label):
            start(name, '--network', network, '--network-alias', 'tweetmapper-backend',
                  '--read-only', '--cap-drop', 'ALL', '--user', '10001:10001',
                  '-e', 'LABEL=' + label, '--entrypoint', 'python', arguments.backend_image, '-u', '-c', server)

        old = prefix + '-old'
        backend(old, 'original')
        proxy = prefix + '-frontend'
        start(proxy, '--network', network, arguments.frontend_image)
        request = ['wget', '-qO-', '-T', '2', 'http://127.0.0.1/api/probe?x=1']
        wait_for(proxy, request, 'original /api/probe?x=1')
        backend(prefix + '-new', 'replacement')
        # Both endpoints exist before disconnecting the first, so the second
        # must have another address. The existing frontend must discover it.
        docker('network', 'disconnect', network, old)
        wait_for(proxy, request, 'replacement /api/probe?x=1', seconds=20)
        print('PASS: unchanged frontend follows replacement backend address and preserves API path/query', flush=True)
        return 0
    finally:
        for name in reversed(containers):
            docker('rm', '-f', name, check=False)
        if network:
            docker('network', 'rm', network, check=False)
        print('Disposable runtime-test resources cleaned', flush=True)


if __name__ == '__main__':
    signal.signal(signal.SIGTERM, interrupted)
    raise SystemExit(main())
