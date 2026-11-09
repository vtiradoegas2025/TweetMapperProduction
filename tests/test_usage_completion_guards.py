"""A response ledger failure must not repeat a paid provider request."""
from datetime import datetime, timezone
import time
from unittest.mock import Mock

import pytest
import requests

from backend_api.services import usage_service as usage
from backend_api.services.control_store import db
from backend_services.twitter_api_io_v2.client import TwitterApiIOClient


@pytest.fixture
def reservation(tmp_path,monkeypatch):
    monkeypatch.setenv('TWEETMAPPER_CONTROL_DB',str(tmp_path/'control.sqlite3'))
    monkeypatch.setenv('TWEETMAPPER_PROJECTS_DIR',str(tmp_path/'projects'))
    monkeypatch.setenv('TWITTERAPIIO_KEY','dummy-no-real-provider')
    with db(write=True) as connection:
        usage._schema(connection)
        connection.execute('INSERT INTO provider_attempts(id,day,actor_id,policy_id,run_id,kind,state,created_at) VALUES(?,?,?,?,?,?,?,?)',
                           ('reservation',datetime.now(timezone.utc).date().isoformat(),'analyst:test','policy','run','search','in_flight',time.time()))
    return 'reservation'


def response(content=b'{"tweets":[{"id":"one"}]}'):
    result=requests.Response()
    result.status_code=200
    result._content=content
    return result


@pytest.mark.parametrize('automatic',[False,True])
@pytest.mark.parametrize('marker_fails',[False,True])
def test_final_accounting_failure_never_repeats_the_provider_http_call(reservation,monkeypatch,automatic,marker_fails):
    context={'actor_id':'analyst:test',**({'policy_id':'policy','run_id':'run'} if automatic else {})}
    client=TwitterApiIOClient(usage_context=context)
    client.session.request=Mock(return_value=response())
    reserve=Mock(return_value=reservation)
    monkeypatch.setattr(usage,'reserve',reserve)
    original=usage.complete
    def flaky_complete(identifier,**values):
        if 'rows' in values or (marker_fails and values.get('state')=='uncertain'):
            raise OSError('simulated final accounting failure')
        return original(identifier,**values)
    monkeypatch.setattr(usage,'complete',flaky_complete)
    with pytest.raises(usage.ProviderAttemptUncertain,match='accounting is uncertain'):
        client._request('GET','/twitter/tweet/advanced_search',{'query':'tornado'})
    assert client.session.request.call_count==1
    assert reserve.call_count==1
    with db() as connection:
        record=dict(connection.execute('SELECT * FROM provider_attempts WHERE id=?',(reservation,)).fetchone())
    assert record['state']==('response_received' if marker_fails else 'uncertain')
    assert usage.uncertain_for_run('run')==1
    assert usage.summary(include_all=True)['uncertain']==1


def test_receipt_accounting_failure_preserves_original_inflight_reservation(reservation,monkeypatch):
    client=TwitterApiIOClient(usage_context={'actor_id':'analyst:test','policy_id':'policy','run_id':'run'})
    client.session.request=Mock(return_value=response())
    monkeypatch.setattr(usage,'reserve',Mock(return_value=reservation))
    monkeypatch.setattr(usage,'complete',Mock(side_effect=OSError('ledger unavailable')))
    with pytest.raises(usage.ProviderAttemptUncertain):
        client._request('GET','/twitter/tweet/advanced_search')
    assert client.session.request.call_count==1
    with db() as connection:
        assert connection.execute('SELECT state FROM provider_attempts WHERE id=?',(reservation,)).fetchone()[0]=='in_flight'
    assert usage.uncertain_for_run('run')==1


def test_received_response_checkpoint_blocks_automatic_reservation_after_restart(reservation):
    usage.complete(reservation,state='response_received')
    with pytest.raises(usage.ProviderAttemptUncertain,match='automatic replay is disabled'):
        usage.reserve({'actor_id':'analyst:test','policy_id':'policy','run_id':'run'})
    with db() as connection:
        assert connection.execute('SELECT COUNT(*) FROM provider_attempts').fetchone()[0]==1


def test_known_empty_response_commits_completed_zero_rows(reservation,monkeypatch):
    client=TwitterApiIOClient(usage_context={'actor_id':'analyst:test','policy_id':'policy','run_id':'run'})
    client.session.request=Mock(return_value=response(b''))
    monkeypatch.setattr(usage,'reserve',Mock(return_value=reservation))
    assert client._request('GET','/twitter/tweet/advanced_search')=={}
    with db() as connection:
        record=connection.execute('SELECT state,rows_received FROM provider_attempts WHERE id=?',(reservation,)).fetchone()
    assert tuple(record)==('completed',0)
    assert usage.uncertain_for_run('run')==0
