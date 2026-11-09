"""Startup secret loading, fail-closed behavior and keyless gateway identity."""
from concurrent.futures import ThreadPoolExecutor
import json
import traceback
from unittest.mock import Mock

import boto3
import pytest
from botocore.exceptions import ClientError

from backend_api.services import runtime_secrets as secrets

KEY = 'test-only-current-signing-key-' + 'a' * 40
OLD_KEY = 'test-only-previous-signing-key-' + 'b' * 40
ARN = 'arn:aws:secretsmanager:us-east-1:123456789012:secret:tweetmapper/production-AbCdEf'


@pytest.fixture(autouse=True)
def isolated(tmp_path, monkeypatch):
    monkeypatch.setenv('TWEETMAPPER_PROJECTS_DIR', str(tmp_path / 'projects'))
    monkeypatch.setenv('TWEETMAPPER_CONTROL_DB', str(tmp_path / 'control.sqlite3'))
    monkeypatch.setenv('TWEETMAPPER_ARCHIVE_DIR', str(tmp_path / 'archive'))
    monkeypatch.setenv('FLASK_DEBUG', 'false')
    monkeypatch.setenv('TWEETMAPPER_SECRETS_PROVIDER', 'environment')
    monkeypatch.setenv('TWEETMAPPER_IDENTITY_MODE', 'auto')
    monkeypatch.delenv('TWEETMAPPER_IDENTITY_HEADER', raising=False)
    monkeypatch.delenv('TWEETMAPPER_AWS_SECRET_ID', raising=False)
    monkeypatch.delenv('AWS_REGION', raising=False)
    monkeypatch.delenv('AWS_DEFAULT_REGION', raising=False)
    monkeypatch.setenv('AUTOMATION_SCHEDULER_ENABLED', 'false')
    monkeypatch.setenv('QUEUE_DISPATCH_ENABLED', 'false')
    monkeypatch.setenv('GEOSERVER_URL', '')
    # Track the complete secret allowlist so direct loader writes cannot leak
    # between tests or affect another test's interpreter environment.
    for key in secrets.SECRET_KEYS:
        monkeypatch.setenv(key, '' if key != 'FLASK_SECRET_KEY_FALLBACKS' else '[]')
    monkeypatch.setenv('FLASK_SECRET_KEY', KEY)
    monkeypatch.setenv('TWITTERAPIIO_KEY', 'environment-test-provider-key')
    monkeypatch.setattr(secrets, '_cache', {})


def aws(monkeypatch, payload=None, response=None):
    monkeypatch.setenv('TWEETMAPPER_SECRETS_PROVIDER', 'aws_secrets_manager')
    monkeypatch.setenv('TWEETMAPPER_AWS_SECRET_ID', ARN)
    monkeypatch.setenv('AWS_REGION', 'us-east-1')
    client = Mock()
    client.get_secret_value.return_value = response if response is not None else {'SecretString': json.dumps(
        payload if payload is not None else {'TWITTERAPIIO_KEY': 'aws-test-provider-key', 'FLASK_SECRET_KEY': KEY})}
    factory = Mock(return_value=client)
    monkeypatch.setattr(boto3, 'client', factory)
    return factory, client


def app():
    from backend_api.app import create_app
    result = create_app()
    result.config['TESTING'] = True
    return result


def test_environment_mode_has_no_aws_calls_and_preserves_local_signed_identity(monkeypatch):
    factory = Mock(side_effect=AssertionError('AWS must not be called'))
    monkeypatch.setattr(boto3, 'client', factory)
    application = app()
    client = application.test_client()
    first = client.get('/api/team/me')
    assert first.status_code == 200 and 'Set-Cookie' in first.headers
    assert first.get_json()['actor']['id'] == client.get('/api/team/me').get_json()['actor']['id']
    assert application.config['SECRET_KEY'] == KEY
    factory.assert_not_called()


def test_aws_startup_loads_credentials_before_clients_and_health_validation(monkeypatch):
    factory, client = aws(monkeypatch, {'TWITTERAPIIO_KEY': 'aws-test-provider-key', 'FLASK_SECRET_KEY': KEY,
        'GEOSERVER_USER': 'publish-user', 'GEOSERVER_PASSWORD': 'publish-password'})
    application = app()
    health = application.test_client().get('/health').get_json()
    assert health['status'] == 'ok' and health['secrets_provider'] == 'aws_secrets_manager'
    from backend_services.geoserver.config import GeoServerConfig
    configuration = GeoServerConfig()
    assert configuration.username == 'publish-user' and configuration.password == 'publish-password'
    from backend_services.twitter_api_io_v2.client import TwitterApiIOClient
    provider = TwitterApiIOClient()
    assert provider.session.headers['X-API-Key'] == 'aws-test-provider-key'
    provider.session.close()
    client.get_secret_value.assert_called_once_with(SecretId=ARN, VersionStage='AWSCURRENT')
    kwargs = factory.call_args.kwargs
    assert kwargs['region_name'] == 'us-east-1'
    assert kwargs['config'].connect_timeout == 3 and kwargs['config'].read_timeout == 10
    assert kwargs['config'].retries['total_max_attempts'] == 2
    assert not any('access_key' in key or 'token' in key for key in kwargs)
    client.close.assert_called_once()
    assert 'publish-password' not in json.dumps(health)


def test_concurrent_startup_uses_one_cached_secret_version(monkeypatch):
    factory, client = aws(monkeypatch)
    with ThreadPoolExecutor(max_workers=10) as pool:
        values = list(pool.map(lambda _: secrets.load_runtime_secrets(), range(10)))
    assert values == [{'provider': 'aws_secrets_manager'}] * 10
    client.get_secret_value.assert_called_once()
    factory.assert_called_once()


def test_aws_does_not_keep_omitted_environment_credentials(monkeypatch):
    aws(monkeypatch)
    monkeypatch.setenv('GEOSERVER_USER', 'stale-user')
    monkeypatch.setenv('GEOSERVER_PASSWORD', 'stale-password')
    secrets.load_runtime_secrets()
    import os
    assert 'GEOSERVER_USER' not in os.environ and 'GEOSERVER_PASSWORD' not in os.environ
    assert os.environ['TWITTERAPIIO_KEY'] == 'aws-test-provider-key'


def test_default_region_fallback(monkeypatch):
    factory, _ = aws(monkeypatch)
    monkeypatch.delenv('AWS_REGION')
    monkeypatch.setenv('AWS_DEFAULT_REGION', 'us-west-2')
    secrets.load_runtime_secrets()
    assert factory.call_args.kwargs['region_name'] == 'us-west-2'


@pytest.mark.parametrize('name,value', [
    ('TWEETMAPPER_AWS_SECRET_ID', ''), ('AWS_REGION', ''),
    ('AWS_REGION', 'bad region'), ('TWEETMAPPER_SECRETS_PROVIDER', 'aws-typo'),
])
def test_bad_lookup_configuration_never_calls_aws(monkeypatch, name, value):
    factory, _ = aws(monkeypatch)
    monkeypatch.setenv(name, value)
    with pytest.raises(secrets.SecretsConfigurationError):
        app()
    factory.assert_not_called()


def test_aws_failure_never_uses_good_environment_fallback_or_leaks_response(monkeypatch, caplog):
    _, client = aws(monkeypatch)
    client.get_secret_value.side_effect = ClientError({'Error': {'Code': 'AccessDeniedException',
                                                               'Message': 'secret-sentinel-must-not-leak'}}, 'GetSecretValue')
    with pytest.raises(secrets.SecretsConfigurationError) as caught:
        app()
    output = ''.join(traceback.format_exception(caught.type, caught.value, caught.tb)) + caplog.text
    assert 'AccessDeniedException' in output
    assert 'secret-sentinel-must-not-leak' not in output
    assert 'environment-test-provider-key' not in output
    assert secrets._cache == {}


@pytest.mark.parametrize('response', [
    {'SecretBinary': b'unsupported'}, {'SecretString': '[1,2]'}, {'SecretString': 'not-json-secret-sentinel'},
    {'SecretString': '{"TWITTERAPIIO_KEY":"one","TWITTERAPIIO_KEY":"two"}'},
    {'SecretString': json.dumps({'TWITTERAPIIO_KEY': 'key', 'FLASK_SECRET_KEY': KEY, 'UNEXPECTED': 'secret-sentinel'})},
    {'SecretString': json.dumps({'FLASK_SECRET_KEY': KEY})},
    {'SecretString': json.dumps({'TWITTERAPIIO_KEY': 'aws-test-provider-key'})},
    {'SecretString': json.dumps({'TWITTERAPIIO_KEY': 'replace-with-twitterapiio-key', 'FLASK_SECRET_KEY': KEY})},
    {'SecretString': json.dumps({'TWITTERAPIIO_KEY': 'key', 'FLASK_SECRET_KEY': 'too-short'})},
    {'SecretString': json.dumps({'TWITTERAPIIO_KEY': 'key', 'FLASK_SECRET_KEY': KEY, 'GEOSERVER_USER': 'one-sided'})},
    {'SecretString': json.dumps({'TWITTERAPIIO_KEY': 'key', 'FLASK_SECRET_KEY': KEY, 'FLASK_SECRET_KEY_FALLBACKS': 'bad'})},
])
def test_bad_secret_payload_fails_closed_without_leaking_values(monkeypatch, response):
    aws(monkeypatch, response=response)
    with pytest.raises(secrets.SecretsConfigurationError) as caught:
        app()
    assert 'secret-sentinel' not in str(caught.value)


def test_configured_geoserver_requires_complete_aws_credentials(monkeypatch):
    aws(monkeypatch)
    monkeypatch.setenv('GEOSERVER_URL', 'https://geoserver.example.test/geoserver')
    with pytest.raises(secrets.SecretsConfigurationError, match='GeoServer'):
        app()


def test_gateway_mode_requires_header_before_any_aws_call(monkeypatch):
    factory, _ = aws(monkeypatch)
    monkeypatch.setenv('TWEETMAPPER_IDENTITY_MODE', 'gateway')
    with pytest.raises(RuntimeError, match='requires TWEETMAPPER_IDENTITY_HEADER'):
        app()
    factory.assert_not_called()


@pytest.mark.parametrize('provider', ['environment', 'aws_secrets_manager'])
def test_gateway_only_has_no_signing_key_cookie_or_browser_fallback(monkeypatch, provider):
    if provider == 'aws_secrets_manager':
        aws(monkeypatch, {'TWITTERAPIIO_KEY': 'aws-test-provider-key'})
    monkeypatch.delenv('FLASK_SECRET_KEY')
    monkeypatch.setenv('TWEETMAPPER_IDENTITY_MODE', 'gateway')
    monkeypatch.setenv('TWEETMAPPER_IDENTITY_HEADER', 'X-Trusted-User')
    application = app()
    assert application.secret_key is None
    first, second = application.test_client(), application.test_client()
    denied = first.get('/api/team/me')
    assert denied.status_code == 401 and 'Set-Cookie' not in denied.headers
    headers = {'X-Trusted-User': 'principal-one'}
    actor = first.get('/api/team/me', headers=headers)
    assert actor.get_json()['actor']['id'] == 'upstream:principal-one'
    assert 'Set-Cookie' not in actor.headers
    assert second.get('/api/team/me', headers=headers).get_json()['actor']['id'] == 'upstream:principal-one'
    assert first.patch('/api/team/me', headers=headers, json={'name': 'No cookie writes'}).status_code == 403
    # Strict mode stays pinned even if process environment is later cleared.
    monkeypatch.delenv('TWEETMAPPER_IDENTITY_HEADER')
    monkeypatch.setenv('TWEETMAPPER_IDENTITY_MODE', 'auto')
    assert first.get('/api/team/me').status_code == 401


def test_gateway_owned_project_rejects_other_principal_without_session_cookie(monkeypatch):
    monkeypatch.setenv('TWEETMAPPER_IDENTITY_MODE', 'gateway')
    monkeypatch.setenv('TWEETMAPPER_IDENTITY_HEADER', 'X-Trusted-User')
    monkeypatch.delenv('FLASK_SECRET_KEY')
    application = app()
    client = application.test_client()
    created = client.post('/api/projects', headers={'X-Trusted-User': 'owner'}, json={'name': 'Gateway owned project'})
    assert created.status_code == 201
    key = created.get_json()['project']['key']
    state = client.get('/api/team/projects/' + key + '/state', headers={'X-Trusted-User': 'owner'}).get_json()
    denied = client.post('/api/team/projects/' + key + '/lease', headers={'X-Trusted-User': 'other', 'If-Match': str(state['revision'])}, json={})
    assert denied.status_code == 403
    assert 'Set-Cookie' not in created.headers


def test_signing_key_rotation_preserves_existing_browser_actor(monkeypatch):
    monkeypatch.setenv('FLASK_SECRET_KEY', OLD_KEY)
    first = app().test_client()
    original = first.get('/api/team/me').get_json()['actor']['id']
    cookie = first.get_cookie('session').value
    monkeypatch.setenv('FLASK_SECRET_KEY', KEY)
    monkeypatch.setenv('FLASK_SECRET_KEY_FALLBACKS', json.dumps([OLD_KEY]))
    second = app().test_client()
    second.set_cookie('session', cookie)
    assert second.get('/api/team/me').get_json()['actor']['id'] == original
    assert second.get_cookie('session').value != cookie


def test_check_command_path_creates_no_app_or_background_jobs(monkeypatch):
    import backend_api.app as app_module
    create = Mock(side_effect=AssertionError('No app should start'))
    monkeypatch.setattr(app_module, 'create_app', create)
    assert secrets.check_configuration() == {'status': 'ok', 'secrets_provider': 'environment', 'identity_mode': 'auto'}
    create.assert_not_called()


@pytest.mark.parametrize('provider', ['environment', 'aws_secrets_manager'])
def test_invalid_utf8_fallback_fails_at_startup_instead_of_breaking_browser_sessions(monkeypatch, provider):
    if provider == 'aws_secrets_manager':
        aws(monkeypatch, {'TWITTERAPIIO_KEY': 'aws-test-key', 'FLASK_SECRET_KEY': KEY,
                          'FLASK_SECRET_KEY_FALLBACKS': ['\ud800']})
    else:
        monkeypatch.setenv('FLASK_SECRET_KEY_FALLBACKS', json.dumps(['\ud800']))
    with pytest.raises(secrets.SecretsConfigurationError, match='UTF-8'):
        app()


@pytest.mark.parametrize('header', ['Authorization', 'COOKIE', 'X-API-Key', 'X-Amzn-Oidc-Data', 'X-Auth-Request-Access-Token'])
def test_credential_header_cannot_be_configured_as_an_identity(monkeypatch, header):
    factory, _ = aws(monkeypatch)
    monkeypatch.setenv('TWEETMAPPER_IDENTITY_MODE', 'gateway')
    monkeypatch.setenv('TWEETMAPPER_IDENTITY_HEADER', header)
    with pytest.raises(RuntimeError, match='stable user principal'):
        app()
    factory.assert_not_called()


def test_gateway_rejects_authorization_value_without_persisting_it_as_actor(monkeypatch):
    monkeypatch.setenv('TWEETMAPPER_IDENTITY_MODE', 'gateway')
    monkeypatch.setenv('TWEETMAPPER_IDENTITY_HEADER', 'X-Trusted-User')
    monkeypatch.delenv('FLASK_SECRET_KEY')
    application = app()
    response = application.test_client().get('/api/team/me', headers={'X-Trusted-User': 'Bearer credential-sentinel'})
    assert response.status_code == 401
    assert 'credential-sentinel' not in response.get_data(as_text=True)
    from backend_api.services.control_store import db
    with db() as connection:
        assert connection.execute('SELECT COUNT(*) FROM actors').fetchone()[0] == 0
