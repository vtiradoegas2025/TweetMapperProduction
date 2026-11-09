"""Explicit production identity mode, with legacy auto mode for local use."""
from dataclasses import dataclass
import os
import re


@dataclass(frozen=True)
class IdentitySettings:
    mode: str
    header: str

    @property
    def gateway_only(self):
        return self.mode == 'gateway'


def identity_settings():
    mode = os.getenv('TWEETMAPPER_IDENTITY_MODE', 'auto').strip().lower()
    header = os.getenv('TWEETMAPPER_IDENTITY_HEADER', '').strip()
    if mode not in ('auto', 'browser', 'gateway'):
        raise RuntimeError('TWEETMAPPER_IDENTITY_MODE must be auto, browser, or gateway')
    if header and (len(header) > 128 or not re.fullmatch(r"[!#$%&'*+.^_`|~0-9A-Za-z-]+", header)):
        raise RuntimeError('TWEETMAPPER_IDENTITY_HEADER must be a valid HTTP header name')
    if header.lower() in {'authorization', 'proxy-authorization', 'cookie', 'set-cookie', 'x-api-key',
                          'x-forwarded-authorization', 'x-forwarded-access-token', 'x-auth-request-access-token',
                          'x-amzn-oidc-data', 'x-amzn-oidc-accesstoken'}:
        raise RuntimeError('TWEETMAPPER_IDENTITY_HEADER must carry a stable user principal, not credentials or a signed authorization token')
    if mode == 'gateway' and not header:
        raise RuntimeError('Gateway identity mode requires TWEETMAPPER_IDENTITY_HEADER; browser fallback is disabled')
    if mode == 'browser' and header:
        raise RuntimeError('Browser identity mode requires an empty TWEETMAPPER_IDENTITY_HEADER')
    return IdentitySettings(mode, header)
