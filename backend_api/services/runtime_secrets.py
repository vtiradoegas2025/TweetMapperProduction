"""Load allowlisted startup secrets before clients or background work start.

No import-time network calls, secret files, or per-request AWS lookups. AWS mode
is authoritative and fails closed; it never falls back to stale environment
values. A new backend process is required to pick up a rotated secret version.
"""
import argparse
import json
import os
import re
import threading

from backend_api.utils.identity_settings import identity_settings

SECRET_KEYS = frozenset({'TWITTERAPIIO_KEY', 'GEOSERVER_USER', 'GEOSERVER_PASSWORD',
                         'FLASK_SECRET_KEY', 'FLASK_SECRET_KEY_FALLBACKS'})
_cache = {}
_lock = threading.Lock()
PLACEHOLDERS = frozenset({'dev-secret-key-change-in-production', 'replace-with-generated-secret',
                         'replace-with-twitterapiio-key', 'your-api-key-here'})


class SecretsConfigurationError(RuntimeError):
    pass


def _placeholder(value):
    return value.lower() in PLACEHOLDERS or value.lower().startswith(('replace-with-', 'your_', 'generate_'))


def _pairs(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise SecretsConfigurationError('AWS secret JSON contains duplicate fields')
        result[key] = value
    return result


def _fallbacks(value):
    if not isinstance(value, list) or len(value) > 10:
        raise SecretsConfigurationError('FLASK_SECRET_KEY_FALLBACKS must be a JSON array of at most 10 old signing keys')
    if any(not isinstance(key, str) or not key or len(key) > 4096 or '\x00' in key or _placeholder(key) for key in value):
        raise SecretsConfigurationError('FLASK_SECRET_KEY_FALLBACKS contains an invalid old signing key')
    try:
        for key in value:
            key.encode('utf-8')
    except UnicodeError:
        raise SecretsConfigurationError('FLASK_SECRET_KEY_FALLBACKS contains a key that is not valid UTF-8') from None
    return list(dict.fromkeys(value))


def _validate_payload(payload, require_flask):
    if not isinstance(payload, dict) or set(payload) - SECRET_KEYS:
        raise SecretsConfigurationError('AWS secret must be a JSON object containing only the documented TweetMapper secret fields')
    values = {}
    for key, value in payload.items():
        if key == 'FLASK_SECRET_KEY_FALLBACKS':
            values[key] = _fallbacks(value)
        else:
            if not isinstance(value, str) or not value or len(value) > 4096 or '\x00' in value or _placeholder(value):
                raise SecretsConfigurationError('AWS secret contains an invalid or placeholder credential field')
            try:
                value.encode('utf-8')
            except UnicodeError:
                raise SecretsConfigurationError('AWS secret contains a credential that is not valid UTF-8') from None
            values[key] = value
    if not values.get('TWITTERAPIIO_KEY') or any(char.isspace() for char in values['TWITTERAPIIO_KEY']):
        raise SecretsConfigurationError('AWS secret requires a nonempty TWITTERAPIIO_KEY without whitespace')
    if require_flask and not values.get('FLASK_SECRET_KEY'):
        raise SecretsConfigurationError('AWS secret requires FLASK_SECRET_KEY unless TWEETMAPPER_IDENTITY_MODE=gateway')
    if values.get('FLASK_SECRET_KEY') and len(values['FLASK_SECRET_KEY']) < 32:
        raise SecretsConfigurationError('AWS FLASK_SECRET_KEY must contain at least 32 characters')
    pair = (bool(values.get('GEOSERVER_USER')), bool(values.get('GEOSERVER_PASSWORD')))
    if pair[0] != pair[1] or (os.getenv('GEOSERVER_URL', '').strip() and not all(pair)):
        raise SecretsConfigurationError('AWS GeoServer credentials require both GEOSERVER_USER and GEOSERVER_PASSWORD when publishing is configured')
    return values


def _retrieve(secret_id, region):
    client = None
    try:
        import boto3
        from botocore.config import Config
        client = boto3.client('secretsmanager', region_name=region,
            config=Config(connect_timeout=3, read_timeout=10,
                          retries={'total_max_attempts': 2, 'mode': 'standard'}))
        result = client.get_secret_value(SecretId=secret_id, VersionStage='AWSCURRENT')
    except Exception as error:
        # Never include exception text, response bodies, credentials or request
        # metadata in startup logs. Error codes below are a fixed allowlist.
        response = getattr(error, 'response', {})
        details = response.get('Error', {}) if isinstance(response, dict) else {}
        code = details.get('Code') if isinstance(details, dict) else None
        safe = code if code in ('AccessDeniedException', 'ResourceNotFoundException', 'DecryptionFailure',
                                'InvalidRequestException', 'InvalidParameterException', 'InternalServiceError') else 'credentials_or_service_error'
        raise SecretsConfigurationError('AWS Secrets Manager startup lookup failed (' + safe + '); check region, secret ARN, instance role and network access') from None
    finally:
        if client is not None:
            try:
                client.close()
            except Exception:
                pass
    raw = result.get('SecretString') if isinstance(result, dict) else None
    try:
        size = len(raw.encode('utf-8')) if isinstance(raw, str) else 0
    except UnicodeError:
        raise SecretsConfigurationError('AWS SecretString is not valid UTF-8') from None
    if not isinstance(raw, str) or not raw or size > 65536:
        raise SecretsConfigurationError('AWS secret must contain a UTF-8 JSON SecretString of at most 64 KiB')
    try:
        return json.loads(raw, object_pairs_hook=_pairs)
    except SecretsConfigurationError:
        raise
    except (ValueError, TypeError, RecursionError):
        raise SecretsConfigurationError('AWS SecretString is not a valid TweetMapper JSON object') from None


def load_runtime_secrets(*, require_flask=True):
    provider = os.getenv('TWEETMAPPER_SECRETS_PROVIDER', 'environment').strip().lower()
    if provider == 'environment':
        return {'provider': provider}
    if provider != 'aws_secrets_manager':
        raise SecretsConfigurationError('TWEETMAPPER_SECRETS_PROVIDER must be environment or aws_secrets_manager')
    secret_id = os.getenv('TWEETMAPPER_AWS_SECRET_ID', '').strip()
    region = (os.getenv('AWS_REGION') or os.getenv('AWS_DEFAULT_REGION') or '').strip()
    if not secret_id or len(secret_id) > 2048 or any(ord(char) < 32 for char in secret_id):
        raise SecretsConfigurationError('AWS secrets mode requires TWEETMAPPER_AWS_SECRET_ID')
    if not region or not re.fullmatch(r'[a-z]{2}(?:-[a-z0-9]+)+-\d', region):
        raise SecretsConfigurationError('AWS secrets mode requires an explicit AWS_REGION or AWS_DEFAULT_REGION')
    with _lock:
        cache_key = (secret_id, region)
        payload = _cache.get(cache_key)
        if payload is None:
            payload = _retrieve(secret_id, region)
        values = _validate_payload(payload, require_flask)
        _cache[cache_key] = payload
        # Validate everything first. Omitted secret fields are deliberately
        # cleared, so an old env_file cannot supply a mixed credential version.
        for key in SECRET_KEYS:
            os.environ.pop(key, None)
        for key, value in values.items():
            os.environ[key] = json.dumps(value) if key == 'FLASK_SECRET_KEY_FALLBACKS' else value
    return {'provider': provider}


def session_configuration(*, gateway_only=False, debug=False):
    if gateway_only:
        return {'SECRET_KEY': None, 'SECRET_KEY_FALLBACKS': []}
    key = os.getenv('FLASK_SECRET_KEY', '')
    if (not key or _placeholder(key)) and not debug:
        raise SecretsConfigurationError('FLASK_SECRET_KEY is required for browser identity; supply a generated key or configure strict gateway identity')
    raw = os.getenv('FLASK_SECRET_KEY_FALLBACKS', '[]')
    try:
        fallbacks = _fallbacks(json.loads(raw))
    except SecretsConfigurationError:
        raise
    except (ValueError, TypeError):
        raise SecretsConfigurationError('FLASK_SECRET_KEY_FALLBACKS must be a valid JSON array') from None
    return {'SECRET_KEY': key or 'dev-secret-key-change-in-production', 'SECRET_KEY_FALLBACKS': fallbacks}


def check_configuration():
    """Validate configuration only: no Flask app, jobs or provider requests."""
    identity = identity_settings()
    metadata = load_runtime_secrets(require_flask=not identity.gateway_only)
    session_configuration(gateway_only=identity.gateway_only,
                          debug=os.getenv('FLASK_DEBUG', 'false').lower() == 'true')
    return {'status': 'ok', 'secrets_provider': metadata['provider'], 'identity_mode': identity.mode}


def main():
    parser = argparse.ArgumentParser(description='Validate startup secret/identity configuration without printing secrets or starting application work.')
    parser.add_argument('--check', action='store_true', required=True)
    parser.parse_args()
    try:
        print(json.dumps(check_configuration()))
    except (SecretsConfigurationError, RuntimeError) as error:
        parser.exit(1, str(error) + '\n')


if __name__ == '__main__':
    main()
