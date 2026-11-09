"""No live rules: graceful lifecycle and exact owned-rule crash recovery."""
import json
import signal
import threading
import time
from unittest.mock import Mock

import pytest
import requests

from backend_api.services import stream_rule_service as owned
from backend_api.services import streaming_lifecycle as lifecycle
from backend_api.services.control_store import Actor,db,register_project
from backend_services.twitter_api_io_v2.streaming_client import StreamingClient


@pytest.fixture(autouse=True)
def isolated(tmp_path,monkeypatch):
    monkeypatch.setenv('TWEETMAPPER_PROJECTS_DIR',str(tmp_path/'projects'))
    monkeypatch.setenv('TWEETMAPPER_CONTROL_DB',str(tmp_path/'control.sqlite3'))
    monkeypatch.setenv('TWITTERAPIIO_KEY','fake-owned-key')
    monkeypatch.setattr(lifecycle,'_requested',False)
    monkeypatch.setattr(lifecycle,'_requested_at',None)
    monkeypatch.setattr(lifecycle,'_started',False)
    monkeypatch.setattr(lifecycle,'_threads',[])


def response(body,status=200):
    result=requests.Response();result.status_code=status
    result._content=json.dumps(body).encode()
    return result


def test_rule_intent_and_id_are_durable_before_activation_and_cleanup(monkeypatch):
    client=StreamingClient(api_key='fake-owned-key',query='tornado')
    calls=[]
    def remote(method,url,**kwargs):
        calls.append((method,url,kwargs))
        with db() as connection:
            row=dict(connection.execute('SELECT * FROM stream_owned_rules').fetchone())
        if url.endswith('/add_rule'):
            assert row['state']=='creating'
            assert row['tag']==kwargs['json']['tag']
            return response({'rule_id':'owned-rule'})
        if url.endswith('/update_rule'):
            assert row['state']=='active' and row['rule_id']=='owned-rule'
        return response({'status':'success'})
    monkeypatch.setattr('backend_services.twitter_api_io_v2.streaming_client.requests.request',remote)
    client._register_and_activate_rule()
    client.stop()  # cleanup also works when the socket itself never started
    assert calls[-1][0]=='DELETE'
    assert client._rule_id is None
    with db() as connection:
        assert connection.execute('SELECT state FROM stream_owned_rules').fetchone()[0]=='deleted'


def test_crash_recovery_deletes_only_exact_deployment_tag_and_account(monkeypatch):
    tag=owned.prepare('fake-owned-key')
    owned.record_id(tag,'owned-rule')
    monkeypatch.setattr(owned,'BOOT_ID','next-process')
    remote=Mock(side_effect=[response({'rules':[{'rule_id':'owned-rule','tag':tag},
        {'rule_id':'unrelated-rule','tag':'tweetmapper_another_deployment'}]}),response({'status':'success'})])
    monkeypatch.setattr('backend_services.twitter_api_io_v2.streaming_client.requests.request',remote)
    assert owned.recover()['pending']==0
    assert remote.call_count==2
    assert remote.call_args_list[0].args[0]=='GET'
    assert 'json' not in remote.call_args_list[0].kwargs
    assert remote.call_args_list[1].kwargs['json']=={'rule_id':'owned-rule'}
    owned.recover()
    assert remote.call_count==2


def test_changed_api_key_never_cleans_another_account(monkeypatch):
    tag=owned.prepare('original-key');owned.record_id(tag,'original-rule')
    monkeypatch.setattr(owned,'BOOT_ID','next-process')
    remote=Mock()
    monkeypatch.setattr('backend_services.twitter_api_io_v2.streaming_client.requests.request',remote)
    assert owned.recover('different-key')['pending']==0
    remote.assert_not_called()
    assert len(owned.pending('original-key'))==1


def test_unknown_creation_is_recovered_by_exact_tag(monkeypatch):
    tag=owned.prepare('fake-owned-key')
    monkeypatch.setattr(owned,'BOOT_ID','next-process')
    remote=Mock(side_effect=[response({'rules':[{'rule_id':'late-rule','tag':tag}]}),response({'status':'success'})])
    monkeypatch.setattr('backend_services.twitter_api_io_v2.streaming_client.requests.request',remote)
    assert owned.recover()['pending']==0
    assert remote.call_args_list[-1].kwargs['json']=={'rule_id':'late-rule'}


@pytest.mark.parametrize('known_id',[False,True])
def test_provider_deleted_owned_entry_clears_local_state_without_redelete(monkeypatch,known_id):
    tag=owned.prepare('fake-owned-key')
    if known_id:owned.record_id(tag,'owned-rule')
    monkeypatch.setattr(owned,'BOOT_ID','next-process')
    remote=Mock(return_value=response({'rules':[{'rule_id':'owned-rule','tag':tag,'is_delete':1}]}))
    monkeypatch.setattr('backend_services.twitter_api_io_v2.streaming_client.requests.request',remote)
    assert owned.recover()['pending']==0
    assert remote.call_count==1


def test_provider_false_deleted_flag_still_cleans_the_owned_active_rule(monkeypatch):
    tag=owned.prepare('fake-owned-key');owned.record_id(tag,'owned-rule')
    monkeypatch.setattr(owned,'BOOT_ID','next-process')
    remote=Mock(side_effect=[response({'rules':[{'rule_id':'owned-rule','tag':tag,'is_delete':'0'}]}),response({'status':'success'})])
    monkeypatch.setattr('backend_services.twitter_api_io_v2.streaming_client.requests.request',remote)
    assert owned.recover()['pending']==0
    assert remote.call_count==2


def test_pending_rule_start_is_locked_instead_of_triggering_rest_fallback(client,temp_project_dir,monkeypatch):
    import os
    from backend_api.routes import streaming
    from backend_api.services.domain_service import DomainService
    DomainService.export_domain({'type':'FeatureCollection','features':[{'type':'Feature','properties':{},
        'geometry':{'type':'Point','coordinates':[-97.5,35.5]}}]},project_key='test-project-123')
    tag=owned.prepare(os.environ['TWITTERAPIIO_KEY'])
    owned.cleanup_pending(tag,'unknown creation')
    constructor=Mock()
    monkeypatch.setattr(streaming,'StreamingClient',constructor)
    result=client.post('/api/streaming/test-project-123/start',json={'config':{}})
    assert result.status_code==423
    assert result.get_json()['code']=='provider_cleanup_pending'
    constructor.assert_not_called()


def test_unknown_absent_creation_stays_quarantined_until_explicit_confirmation(monkeypatch):
    tag=owned.prepare('fake-owned-key')
    monkeypatch.setattr(owned,'BOOT_ID','next-process')
    remote=Mock(return_value=response({'rules':[]}))
    monkeypatch.setattr('backend_services.twitter_api_io_v2.streaming_client.requests.request',remote)
    assert owned.recover()['pending']==1
    assert remote.call_count==1
    with pytest.raises(ValueError,match='Explicit confirmation'):
        owned.acknowledge_absent(tag)
    assert owned.acknowledge_absent(tag,confirmed=True)
    assert owned.pending('fake-owned-key')==[]


def test_ambiguous_duplicate_tag_never_deletes_unidentified_rules(monkeypatch):
    tag=owned.prepare('fake-owned-key')
    monkeypatch.setattr(owned,'BOOT_ID','next-process')
    remote=Mock(return_value=response({'rules':[{'rule_id':'first','tag':tag},{'rule_id':'second','tag':tag}]}))
    monkeypatch.setattr('backend_services.twitter_api_io_v2.streaming_client.requests.request',remote)
    assert owned.recover()['pending']==1
    assert remote.call_count==1


def test_failed_delete_retains_id_for_retry(monkeypatch):
    client=StreamingClient(api_key='fake-owned-key',query='tornado')
    tag=owned.prepare(client.api_key);owned.record_id(tag,'owned-rule')
    client._owned_rule_tag=tag;client._rule_id='owned-rule'
    remote=Mock(side_effect=[requests.Timeout('simulated'),response({'status':'success'})])
    monkeypatch.setattr('backend_services.twitter_api_io_v2.streaming_client.requests.request',remote)
    assert client._delete_rule() is False
    assert client._rule_id=='owned-rule'
    assert owned.pending(client.api_key)[0]['state']=='cleanup_pending'
    assert client._delete_rule() is True
    assert owned.pending(client.api_key)==[]


def test_restore_hold_defers_owned_rule_recovery(monkeypatch):
    tag=owned.prepare('fake-owned-key');owned.record_id(tag,'owned-rule')
    monkeypatch.setattr(owned,'BOOT_ID','next-process')
    monkeypatch.setattr('backend_api.utils.execution_pause.execution_paused',lambda:True)
    remote=Mock()
    monkeypatch.setattr('backend_services.twitter_api_io_v2.streaming_client.requests.request',remote)
    assert owned.recover()['held'] is True
    remote.assert_not_called()


def test_locally_rejected_rule_reservation_does_not_create_false_orphan(monkeypatch):
    from backend_api.services import usage_service as usage
    client=StreamingClient(api_key='fake-owned-key',query='tornado',usage_context={'actor_id':'analyst:test'})
    monkeypatch.setattr(usage,'reserve',Mock(side_effect=usage.ProviderBudgetError('budget exhausted')))
    remote=Mock()
    monkeypatch.setattr('backend_services.twitter_api_io_v2.streaming_client.requests.request',remote)
    with pytest.raises(usage.ProviderBudgetError):
        client._register_and_activate_rule()
    remote.assert_not_called()
    with db() as connection:
        assert connection.execute('SELECT state FROM stream_owned_rules').fetchone()[0]=='deleted'


def test_stop_after_reservation_prevents_rule_transport_and_marks_known_unsent(monkeypatch):
    from backend_api.services import usage_service as usage
    client=StreamingClient(api_key='fake-owned-key',query='tornado',usage_context={'actor_id':'analyst:test'})
    original=usage.reserve
    def reserve_then_stop(*args,**kwargs):
        identifier=original(*args,**kwargs)
        client._stop_requested=True
        return identifier
    monkeypatch.setattr(usage,'reserve',reserve_then_stop)
    remote=Mock()
    monkeypatch.setattr('backend_services.twitter_api_io_v2.streaming_client.requests.request',remote)
    with pytest.raises(RuntimeError,match='stopped before provider rule request'):
        client._register_and_activate_rule()
    remote.assert_not_called()
    with db() as connection:
        assert connection.execute('SELECT state FROM stream_owned_rules').fetchone()[0]=='deleted'
        assert connection.execute('SELECT state FROM provider_attempts').fetchone()[0]=='cancelled_before_send'


def test_sigterm_requests_shutdown_before_gunicorn_previous_handler(monkeypatch):
    from backend_api import gunicorn_config
    installed={};observed=[]
    monkeypatch.setattr(lifecycle,'start_monitor',Mock())
    monkeypatch.setattr(signal,'getsignal',lambda signum:lambda *_:observed.append(lifecycle.shutting_down()))
    monkeypatch.setattr(signal,'signal',lambda signum,handler:installed.update({signum:handler}))
    gunicorn_config.post_worker_init(Mock())
    installed[signal.SIGTERM](signal.SIGTERM,None)
    assert observed==[True]


def test_shutdown_wait_is_bounded_and_keeps_unfinished_session(monkeypatch):
    from backend_api.routes import streaming
    release=threading.Event()
    class Session:
        def stop(self):release.wait(2)
    session=Session()
    monkeypatch.setattr(streaming,'_sessions',{'project':session})
    started=time.monotonic()
    try:
        assert lifecycle.shutdown_sessions(timeout=.05)['unfinished']==1
        assert time.monotonic()-started<.5
    finally:
        release.set()
        for thread in lifecycle._threads:thread.join(1)


def test_export_capture_waits_for_the_actual_audit_writer_lock(app,temp_project_dir):
    from flask import g
    from backend_api.services.export_snapshot import capture_project
    from backend_api.services.tweet_storage import timed_flock
    owner=Actor('analyst:lock-test','Lock test')
    register_project('test-project-123',owner)
    logs=temp_project_dir/'logs';logs.mkdir(exist_ok=True)
    writer_locked,release,captured=threading.Event(),threading.Event(),threading.Event()
    errors=[]
    def writer():
        with timed_flock(logs/'.audit_lock'):
            writer_locked.set();release.wait(2)
            (logs/'audit_20261109.jsonl').write_text('{"message":"complete event"}\n')
    def export():
        try:
            with app.test_request_context('/export'):
                g.team_actor=owner
                with capture_project('test-project-123') as target:
                    assert (target/'logs'/'audit_20261109.jsonl').read_text().endswith('\n')
                    captured.set()
        except Exception as error:errors.append(error)
    a=threading.Thread(target=writer);a.start();assert writer_locked.wait(1)
    b=threading.Thread(target=export);b.start()
    try:
        assert not captured.wait(.2)
    finally:
        release.set();a.join(2);b.join(2)
    assert errors==[]
    assert captured.is_set()
