"""Token endpoint responses that must not be confused with a Dex outage."""
import httpx
import pytest

from app import security
from app.errors import Problem


@pytest.mark.parametrize('status,body', [
    (500, {'error': 'invalid_request'}),
    (503, {'error': 'invalid_grant'}),
    (400, {'error': 'invalid_request', 'error_description': 'Missing parameter'}),
    (401, {'error': 'invalid_client'}),
    (429, {}),
])
def test_provider_failure_preserves_retryable_error(monkeypatch, status, body):
    def request(method, url, *args, **kwargs):
        return httpx.Response(status, json=body, request=httpx.Request(method, url))

    monkeypatch.setattr(security, 'oidc_http', request)
    with pytest.raises(Problem) as exc:
        security.token_request({'token_endpoint': security.settings.oidc_issuer + '/token'},
                               {'grant_type': 'refresh_token'})
    assert (exc.value.status, exc.value.code) == (503, 'DEPENDENCY_UNAVAILABLE')


@pytest.mark.parametrize('body', [
    {'error': 'invalid_grant'},
    {'error': 'invalid_request', 'error_description': 'Refresh token expired.'},
])
def test_expired_refresh_grant_requires_reauthentication(monkeypatch, body):
    monkeypatch.setattr(security, 'oidc_http', lambda *a, **kw: httpx.Response(400, json=body))
    with pytest.raises(security.RefreshRejected):
        security.token_request({'token_endpoint': security.settings.oidc_issuer + '/token'},
                               {'grant_type': 'refresh_token'})
