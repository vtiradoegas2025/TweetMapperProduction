"""Two-analyst conflict handling and isolated ten-analyst collaboration."""
from concurrent.futures import ThreadPoolExecutor
import io
import json
import threading
import time
import zipfile
from unittest.mock import Mock

import pytest

from backend_api.services.control_store import Actor, db
from backend_api.services.project_service import ProjectService
from backend_api.services.tweet_storage import TweetStorage


def feature(label):
    return {'type':'Feature','id':label,'geometry':{'type':'Point','coordinates':[-97.5,35.5]},'properties':{'label':label}}


def fc(label):
    return {'type':'FeatureCollection','features':[feature(label)]}


@pytest.fixture
def analysts(app):
    a,b=app.test_client(),app.test_client()
    actor_a=a.patch('/api/team/me',json={'name':'Analyst A'}).get_json()['actor']
    actor_b=b.patch('/api/team/me',json={'name':'Analyst B'}).get_json()['actor']
    project=a.post('/api/projects',json={'name':'Shared team project'}).get_json()['project']
    return a,b,project['key'],actor_a,actor_b


def own_layer(client,key):
    actor=client.get('/api/team/me').get_json()['actor']
    return next(row for row in client.get(f'/api/team/projects/{key}/layers').get_json()['layers'] if row['owner_id']==actor['id'])


def editing_headers(client,key):
    state=client.get(f'/api/team/projects/{key}/state').get_json()
    lease=state.get('lease') or {}
    token=lease.get('token')
    result=client.post(f'/api/team/projects/{key}/lease',json={'revision':state['revision'],'lease_token':token}).get_json()
    assert result['success'],result
    return {'If-Match':str(result['revision']),'X-Project-Lease':result['lease']['token']}


@pytest.mark.parametrize('deleted', [False, True])
def test_missing_project_view_and_presence_return_404_without_recreating_paths(analysts, deleted):
    from backend_api.utils.project_config import get_project_dir
    owner, viewer, existing, _, _ = analysts
    if deleted:
        key = existing
        assert owner.delete(f'/api/projects/{key}', headers=editing_headers(owner,key)).status_code == 200
    else:
        key = 'missing-collaboration-project'
    project_path = get_project_dir(key)
    assert not project_path.exists()
    # These all enter the real retention_guard before reaching _project().
    # Flask TESTING propagates the old unhandled FileNotFoundError, so the
    # regression checks both the error mapping and absence of resurrection.
    for method, suffix, body in (
        ('get', 'view', None),
        ('put', 'view', {'view': {'zoom': 8}}),
        ('post', 'presence', {'tab_id': 'late-viewer-tab', 'viewing': 'map'}),
    ):
        response = getattr(viewer,method)(f'/api/team/projects/{key}/{suffix}',
                                          **({'json':body} if body is not None else {}))
        assert response.status_code == 404
        assert response.get_json() == {'success':False,'error':'Project or evidence not found'}
        assert str(project_path) not in response.get_data(as_text=True)
        assert not project_path.exists()


def test_separate_analysts_keep_own_layers_and_reject_foreign_writes(analysts):
    a,b,key,_,_=analysts
    la,lb=own_layer(a,key),own_layer(b,key)
    assert la['id']!=lb['id']
    for client,layer,label in ((a,la,'a'),(b,lb,'b')):
        response=client.put(f'/api/team/projects/{key}/layers/{layer["id"]}',json={'features':fc(label)},headers={'If-Match':'1'})
        assert response.status_code==200
        assert response.get_json()['layer']['features']['features'][0]['id']==label
    denied=b.put(f'/api/team/projects/{key}/layers/{la["id"]}',json={'features':fc('overwrite')},headers={'If-Match':'2'})
    assert denied.status_code==403
    visible=a.get(f'/api/team/projects/{key}/layers').get_json()['layers']
    assert {f['id'] for layer in visible for f in layer['features']['features']}=={'a','b'}
    assert a.get(f'/api/team/projects/{key}/state').get_json()['revision']==1


def test_stale_layer_save_fails_without_erasing_the_first_save(analysts):
    a,_,key,_,_=analysts
    layer=own_layer(a,key)
    path=f'/api/team/projects/{key}/layers/{layer["id"]}'
    assert a.put(path,json={'features':fc('first')},headers={'If-Match':'1'}).status_code==200
    stale=a.put(path,json={'features':fc('stale')},headers={'If-Match':'1'})
    assert stale.status_code==412
    assert stale.get_json()['revision']==2
    assert a.get(path).get_json()['layer']['features']['features'][0]['id']=='first'
    assert a.put(path,json={'features':fc('missing-revision')}).status_code==428


def test_owner_lease_shared_revision_and_history_restore(analysts):
    a,b,key,_,_=analysts
    layer=next(row for row in a.get(f'/api/team/projects/{key}/layers').get_json()['layers'] if row['shared'])
    path=f'/api/team/projects/{key}/layers/{layer["id"]}'
    assert a.put(path,json={'features':fc('no-lease')},headers={'If-Match':'1'}).status_code==423
    headers=editing_headers(a,key)
    assert b.put(path,json={'features':fc('foreign')},headers=headers).status_code==403
    saved=a.put(path,json={'features':fc('shared')},headers=headers)
    assert saved.status_code==200
    assert saved.headers['X-Project-Revision']=='2'
    history=a.get(f'/api/team/projects/{key}/history?resource=layer&resource_id={layer["id"]}').get_json()['history']
    assert history[0]['actor_name']=='Analyst A'
    assert history[0]['feature_count']==0
    restored=a.post(path+'/restore',json={'history_id':history[0]['id']},headers={'If-Match':'2','X-Project-Lease':headers['X-Project-Lease']})
    assert restored.status_code==200
    assert restored.get_json()['layer']['features']['features']==[]


def test_legacy_project_requires_explicit_claim(analysts):
    a,b,_,actor_a,_=analysts
    legacy=ProjectService.create_project('Legacy claim')['key']
    state=a.get(f'/api/team/projects/{legacy}/state').get_json()
    assert state['owner_id'] is None
    denied=a.put(f'/api/projects/{legacy}',json={'name':'silent claim'},headers={'If-Match':'1'})
    assert denied.status_code==409
    claim=a.post(f'/api/team/projects/{legacy}/claim',json={'revision':1})
    assert claim.status_code==200 and claim.get_json()['owner_id']==actor_a['id']
    assert b.post(f'/api/team/projects/{legacy}/claim',json={'revision':2}).status_code==403


def test_expired_lease_and_admin_takeover_reject_old_owner(analysts,monkeypatch):
    a,b,key,_,actor_b=analysts
    old=editing_headers(a,key)
    with db(write=True) as connection:
        connection.execute('UPDATE project_leases SET expires_at=? WHERE project_key=?',(time.time()-1,key))
    assert a.put(f'/api/projects/{key}',json={'description':'expired'},headers=old).status_code==423
    monkeypatch.setenv('TWEETMAPPER_ADMIN_ACTORS',actor_b['id'])
    claim=b.post(f'/api/team/projects/{key}/claim',json={'revision':1,'takeover':True})
    assert claim.status_code==200
    fresh=editing_headers(b,key)
    assert fresh['X-Project-Lease']!=old['X-Project-Lease']
    assert a.put(f'/api/projects/{key}',json={'description':'late owner write'},headers=old).status_code==403


def test_personal_views_are_isolated_and_do_not_mutate_shared_defaults(analysts):
    a,b,key,_,_=analysts
    first=TweetStorage.save_collection(key,[{'id':'first'}],[{'id':'first'}],{})
    second=TweetStorage.save_collection(key,[{'id':'second'}],[{'id':'second'}],{})
    for client,zoom,collection in ((a,5,first),(b,9,second)):
        assert client.put(f'/api/team/projects/{key}/view',json={'view':{'zoom':zoom,'collection_id':collection}}).status_code==200
    assert a.get(f'/api/team/projects/{key}/view').get_json()['view']['zoom']==5
    assert b.get(f'/api/team/projects/{key}/view').get_json()['view']['zoom']==9
    assert TweetStorage.get_active_collection(key)==second
    assert a.get(f'/api/team/projects/{key}/state').get_json()['revision']==1
    with db() as connection:
        assert connection.execute("SELECT COUNT(*) FROM artifact_pins WHERE project_key=? AND reason='view'",(key,)).fetchone()[0]==2


def test_ten_independent_analysts_save_layers_without_lost_work(app):
    owner=app.test_client()
    key=owner.post('/api/projects',json={'name':'Ten analyst project'}).get_json()['project']['key']
    clients=[app.test_client() for _ in range(10)]
    layers=[own_layer(client,key) for client in clients]
    ready=threading.Barrier(10)
    def save(index):
        ready.wait(5)
        response=clients[index].put(f'/api/team/projects/{key}/layers/{layers[index]["id"]}',json={'features':fc(str(index))},headers={'If-Match':'1'})
        return response.status_code
    with ThreadPoolExecutor(max_workers=10) as pool:
        assert list(pool.map(save,range(10)))==[200]*10
    visible=owner.get(f'/api/team/projects/{key}/layers').get_json()['layers']
    assert {f['id'] for layer in visible for f in layer['features']['features']}=={str(i) for i in range(10)}


def test_signed_browser_identity_and_trusted_header_are_not_body_spoofable(app,monkeypatch):
    a,b=app.test_client(),app.test_client()
    first=a.get('/api/team/me').get_json()['actor']['id']
    assert first==a.get('/api/team/me').get_json()['actor']['id']
    assert first!=b.get('/api/team/me').get_json()['actor']['id']
    a.patch('/api/team/me',json={'name':'Named analyst','id':'administrator','is_admin':True})
    assert a.get('/api/team/me').get_json()['actor']['id']==first
    assert a.get('/api/team/me').get_json()['actor']['is_admin'] is False
    monkeypatch.setenv('TWEETMAPPER_IDENTITY_HEADER','X-Trusted-Analyst')
    assert a.get('/api/team/me').status_code==401
    actor=a.get('/api/team/me',headers={'X-Trusted-Analyst':'someone@example.test'}).get_json()['actor']
    assert actor['id']=='upstream:someone@example.test'
    assert actor['source']=='upstream'


def test_bundle_contains_team_layers_and_only_exporters_personal_view(analysts):
    a,b,key,actor_a,actor_b=analysts
    la,lb=own_layer(a,key),own_layer(b,key)
    for client,layer,label in ((a,la,'a'),(b,lb,'b')):
        client.put(f'/api/team/projects/{key}/layers/{layer["id"]}',json={'features':fc(label)},headers={'If-Match':'1'})
    a.put(f'/api/team/projects/{key}/view',json={'view':{'zoom':3}})
    b.put(f'/api/team/projects/{key}/view',json={'view':{'zoom':9}})
    response=b.get(f'/api/export/project/{key}/bundle',buffered=True)
    try:
        assert response.status_code==200,response.get_json()
        with zipfile.ZipFile(io.BytesIO(response.data)) as bundle:
            layers=json.loads(bundle.read('team/annotation_layers.json'))
            assert {f['id'] for layer in layers for f in layer['features']['features']}=={'a','b'}
            assert json.loads(bundle.read('team/my_view.json'))['view']['zoom']==9
            assert json.loads(bundle.read('team/snapshot.json'))['exported_by']==actor_b['id']
            assert json.loads(bundle.read('map/deployment_map_state.json'))['zoom']==9
    finally:
        response.close()


def test_snapshot_remains_stable_during_later_view_and_file_changes(analysts,app):
    from backend_api.services.control_store import personal_view
    from backend_api.services.export_snapshot import capture_project
    from backend_api.utils.project_config import get_project_dir
    a,_,key,actor_a,_=analysts
    a.put(f'/api/team/projects/{key}/view',json={'view':{'zoom':3}})
    with app.test_request_context('/api/export/project/'+key+'/bundle'):
        from flask import g
        g.team_actor=Actor(**actor_a)
        with capture_project(key) as captured:
            a.put(f'/api/team/projects/{key}/view',json={'view':{'zoom':9}})
            thread=threading.Thread(target=lambda: ProjectService.update_project(key,{'name':'Later title'}))
            thread.start();thread.join(5)
            assert not thread.is_alive()
            assert personal_view(key)['view']['zoom']==3
            assert json.loads((get_project_dir(key)/'manifest.json').read_text())['name']=='Shared team project'
            assert captured.is_dir()
    assert a.get(f'/api/team/projects/{key}/view').get_json()['view']['zoom']==9


def test_interrupted_raw_is_preserved_and_recovered_without_replotting(analysts):
    a,b,key,_,_=analysts
    TweetStorage.start_incremental_collection(key,'interrupted_job',{'mode':'realtime'})
    TweetStorage.append_tweets_incremental(key,'interrupted_job',[{'id':'evidence'}])
    assert TweetStorage.reap_in_progress(key)==1
    assert TweetStorage.get_in_progress_tweets(key,'interrupted_job')==[{'id':'evidence'}]
    assert b.post(f'/api/team/projects/{key}/recovery/interrupted_job/finalize',headers={'If-Match':'1'}).status_code==403
    recovered=a.post(f'/api/team/projects/{key}/recovery/interrupted_job/finalize',headers=editing_headers(a,key))
    assert recovered.status_code==200
    collection=recovered.get_json()['collection_id']
    assert TweetStorage.get_collection_tweets(key,collection,'raw')==[{'id':'evidence'}]
    assert TweetStorage.get_collection_tweets(key,collection,'filtered')==[]


def seed_dat(key):
    from backend_api.services.damage_service import DamageService
    snapshot='dat_20261109T000000_abcdef'
    point=feature('noaa')
    point['properties']['objectid']=1
    layers={0:{'type':'FeatureCollection','features':[point]},
            1:{'type':'FeatureCollection','features':[]},2:{'type':'FeatureCollection','features':[]}}
    DamageService._write_snapshot(key,snapshot,layers,{}, {'snapshot_id':snapshot}, {'points':[1],'lines':[],'polygons':[]})
    return snapshot


def test_review_notes_and_assignments_are_versioned_without_changing_noaa(analysts):
    from backend_api.services.damage_service import DamageService
    a,b,key,actor_a,actor_b=analysts
    snapshot=seed_dat(key)
    original=DamageService.read_snapshot(key,snapshot)['layers']
    note=f'/api/team/projects/{key}/notes/{snapshot}/points/1'
    assert a.put(note,json={'note':{'text':'A observation'}},headers={'If-Match':'0'}).status_code==200
    assert b.put(note,json={'note':{'text':'B observation'}},headers={'If-Match':'0'}).status_code==200
    assert a.put(note,json={'note':{'text':'stale'}},headers={'If-Match':'0'}).status_code==412
    notes=a.get(f'/api/team/projects/{key}/notes').get_json()['notes']
    assert {row['actor_id'] for row in notes}=={actor_a['id'],actor_b['id']}
    assignment=f'/api/team/projects/{key}/assignments/{snapshot}/points/1'
    assert a.put(assignment,json={'assignee_id':actor_a['id'],'status':'in_progress'},headers={'If-Match':'0'}).status_code==200
    assert b.put(assignment,json={'assignee_id':actor_b['id'],'status':'in_progress'},headers={'If-Match':'1'}).status_code==403
    headers=editing_headers(a,key)
    headers['If-Match']='1'
    reassigned=a.put(assignment,json={'assignee_id':actor_b['id'],'status':'open'},headers=headers)
    assert reassigned.status_code==200
    assert reassigned.get_json()['assignment']['assignee_name']=='Analyst B'
    assert b.put(assignment,json={'assignee_id':actor_b['id'],'status':'done'},headers={'If-Match':'2'}).status_code==200
    assert DamageService.read_snapshot(key,snapshot)['layers']==original


def test_published_view_requires_owner_lease_and_revision_and_keeps_private_views(analysts):
    a,b,key,_,_=analysts
    a.put(f'/api/team/projects/{key}/view',json={'view':{'zoom':3}})
    b.put(f'/api/team/projects/{key}/view',json={'view':{'zoom':9}})
    endpoint=f'/api/team/projects/{key}/publish'
    assert b.post(endpoint,json={'view':{'zoom':7}},headers={'If-Match':'1'}).status_code==403
    headers=editing_headers(a,key)
    published=a.post(endpoint,json={'view':{'zoom':5}},headers=headers)
    assert published.status_code==200 and published.headers['X-Project-Revision']=='2'
    assert a.post(endpoint,json={'view':{'zoom':6}},headers=headers).status_code==412
    assert b.get(f'/api/team/projects/{key}/view').get_json()['view']['zoom']==9
    assert b.get(f'/api/team/projects/{key}/state').get_json()['published_view']['zoom']==5


def test_export_pin_blocks_owner_deletion_only_while_capture_is_active(analysts,app):
    from backend_api.services.export_snapshot import capture_project
    from flask import g
    a,_,key,actor_a,_=analysts
    headers=editing_headers(a,key)
    with app.test_request_context('/export'):
        g.team_actor=Actor(**actor_a)
        with capture_project(key):
            assert a.delete(f'/api/projects/{key}',headers=headers).status_code==409
    assert a.delete(f'/api/projects/{key}',headers=headers).status_code==200


def test_public_collection_cannot_spoof_budget_or_actor_context(analysts):
    from backend_api.routes.tweets import _validate_collection_config
    from backend_api.services.domain_service import DomainService
    a,_,key,actor_a,_=analysts
    DomainService.export_domain(fc('domain'),project_key=key)
    with a.application.test_request_context('/api/tweets/collect'):
        from flask import g
        g.team_actor=Actor(**actor_a)
        error,normalized=_validate_collection_config({'project_key':key,'_actor_id':'other','_automation_policy_id':'forged',
                                                    '_automation_run_id':'forged','_queue_type_limit':100,'_unknown':'forged'})
    assert error is None
    assert normalized['_actor_id']==actor_a['id']
    assert not any(key.startswith('_automation') or key in ('_queue_type_limit','_unknown') for key in normalized)


def test_working_view_pin_protects_tweet_evidence_from_fifo_pruning(analysts,monkeypatch):
    import backend_api.services.tweet_storage as storage
    a,_,key,_,_=analysts
    monkeypatch.setattr(storage,'MAX_COLLECTIONS_PER_PROJECT',2)
    first=TweetStorage.save_collection(key,[{'id':'one'}],[{'id':'one'}],{})
    a.put(f'/api/team/projects/{key}/view',json={'view':{'collection_id':first}})
    TweetStorage.save_collection(key,[{'id':'two'}],[{'id':'two'}],{})
    TweetStorage.save_collection(key,[{'id':'three'}],[{'id':'three'}],{})
    assert TweetStorage.get_collection_tweets(key,first,'raw')==[{'id':'one'}]


def test_fallback_identity_cookie_survives_browser_restart(app):
    first=app.test_client()
    response=first.get('/api/team/me')
    assert 'Expires=' in response.headers['Set-Cookie']
    cookie=first.get_cookie('session')
    assert cookie.expires is not None
    reopened=app.test_client()
    reopened.set_cookie('session',cookie.value)
    assert reopened.get('/api/team/me').get_json()['actor']['id']==response.get_json()['actor']['id']


def test_manual_job_cancel_is_restricted_to_creator(analysts,monkeypatch):
    from backend_api.services.domain_service import DomainService
    from backend_api.services.job_service import JobService
    a,b,key,actor_a,_=analysts
    DomainService.export_domain(fc('domain'),project_key=key)
    monkeypatch.setattr(JobService,'run_in_background',lambda **kwargs:None)
    response=a.post('/api/tweets/collect/async',json={'config':{'project_key':key}})
    assert response.status_code==200
    job=response.get_json()['job_id']
    assert JobService.get_job(key,job)['actor_id']==actor_a['id']
    assert b.post(f'/api/jobs/{key}/{job}/cancel').status_code==403
    assert a.post(f'/api/jobs/{key}/{job}/cancel').status_code==200


def test_geoserver_publish_checks_owner_before_any_remote_client(analysts,monkeypatch):
    import backend_api.routes.export as routes
    from backend_services.geoserver.config import GeoServerConfig
    a,b,key,_,_=analysts
    remote=Mock()
    monkeypatch.setattr(routes,'GeoServerExportService',remote)
    monkeypatch.setattr(GeoServerConfig,'is_configured',lambda self:True)
    response=b.post('/api/export/geoserver',json={'project_key':key,'geojson':fc('map'),'layer_name':'team_map'},headers={'If-Match':'1'})
    assert response.status_code==403
    remote.assert_not_called()
    point={'id':'one','geo':{'coordinates':{'type':'Point','coordinates':[-97.5,35.5]}}}
    collection=TweetStorage.save_collection(key,[point],[point],{})
    response=b.post('/api/export/geoserver/tweets',json={'project_key':key,'collection_id':collection},headers={'If-Match':'1'})
    assert response.status_code==403
    remote.assert_not_called()


def test_remote_publication_namespace_is_project_scoped_and_idempotent():
    from backend_api.routes.export import _project_geoserver_layer
    first=_project_geoserver_layer('project-a','custom')
    assert first!=_project_geoserver_layer('project_a','custom')
    assert first==_project_geoserver_layer('project-a',first)


def test_team_rejects_invalid_project_paths_and_lease_payloads(analysts):
    a,_,key,_,_=analysts
    assert a.get('/api/team/projects/%2E%2E/state').status_code==400
    assert a.post(f'/api/team/projects/{key}/lease',json={'revision':1,'ttl_seconds':[]}).status_code==400
