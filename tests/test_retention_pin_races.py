"""Pin admission and pruning share one lock; stale selections fail honestly."""
import json
import threading

import pytest

from backend_api.services import control_store as control
from backend_api.services.tweet_storage import TweetStorage
from backend_api.utils.artifact_retention import artifact_exists


@pytest.fixture
def team(app):
    owner,viewer=app.test_client(),app.test_client()
    owner.get('/api/team/me');viewer.get('/api/team/me')
    project=owner.post('/api/projects',json={'name':'Retention race project'}).get_json()['project']['key']
    return owner,viewer,project


def artifacts(key,kind,monkeypatch):
    if kind=='tweet_collection':
        import backend_api.services.tweet_storage as module
        monkeypatch.setattr(module,'MAX_COLLECTIONS_PER_PROJECT',2)
        def create(number):
            return TweetStorage.save_collection(key,[{'id':str(number)}],[{'id':str(number)}],{})
        first=create(1);create(2)
        return first,lambda:create(3),'collection_id',TweetStorage,'_prune_oldest_collections'
    if kind=='dat_snapshot':
        import backend_api.services.damage_service as module
        service=module.DamageService
        monkeypatch.setattr(module,'MAX_DAT_SNAPSHOTS_PER_PROJECT',2)
        def create(number):
            identifier=f'dat_20261109T12000{number}_aaaaaa'
            layers={layer:{'type':'FeatureCollection','features':[]} for layer in (0,1,2)}
            meta={'created_at':f'2026-11-09T12:00:0{number}Z','counts':{},'total':0}
            service._write_snapshot(key,identifier,layers,{},meta,{'points':[],'lines':[],'polygons':[]})
            service._register_snapshot(key,identifier,meta,set_active=number==2)
            return identifier
        first=create(1);create(2)
        return first,lambda:create(3),'dat_snapshot_id',service,'_prune_snapshots'
    import backend_api.services.radar_service as module
    service=module.RadarService
    monkeypatch.setattr(module,'MAX_RADAR_LOOPS_PER_PROJECT',2)
    def create(number):
        identifier=f'rad_20261109T12000{number}_aaaaaa'
        folder=service._loops_dir(key,ensure=True)/identifier
        folder.mkdir()
        meta={'loop_id':identifier,'created_at':f'2026-11-09T12:00:0{number}Z','fields':[],'frames':[]}
        (folder/'manifest.json').write_text(json.dumps(meta))
        service._register_loop(key,identifier,meta,set_active=number==2)
        return identifier
    first=create(1);create(2)
    return first,lambda:create(3),'radar_loop_id',service,'_prune_loops'


@pytest.mark.parametrize('kind',['tweet_collection','dat_snapshot','radar_loop'])
def test_pin_started_before_prune_is_committed_before_any_deletion(team,monkeypatch,kind):
    _,viewer,key=team
    identifier,prune,field,_,_=artifacts(key,kind,monkeypatch)
    inserting,release,pruned=threading.Event(),threading.Event(),threading.Event()
    original=control._view_pins
    responses=[];errors=[]
    def pause_before_pin(*args,**kwargs):
        inserting.set()
        assert release.wait(3)
        return original(*args,**kwargs)
    monkeypatch.setattr(control,'_view_pins',pause_before_pin)
    def select():
        responses.append(viewer.put(f'/api/team/projects/{key}/view',json={'view':{field:identifier}}))
    def publish():
        try:prune()
        except Exception as error:errors.append(error)
        finally:pruned.set()
    a=threading.Thread(target=select);a.start();assert inserting.wait(2)
    b=threading.Thread(target=publish);b.start()
    try:
        assert not pruned.wait(.15), 'Pruning must wait for the in-progress pin transaction'
    finally:
        release.set();a.join(3);b.join(3)
    assert errors==[]
    assert responses[0].status_code==200
    assert artifact_exists(key,kind,identifier)
    assert control.artifact_is_pinned(key,kind,identifier)


@pytest.mark.parametrize('kind',['tweet_collection','dat_snapshot','radar_loop'])
def test_pin_started_after_prune_plan_waits_then_rejects_deleted_evidence(team,monkeypatch,kind):
    _,viewer,key=team
    identifier,prune,field,service,method=artifacts(key,kind,monkeypatch)
    planning,release,selected=threading.Event(),threading.Event(),threading.Event()
    original=getattr(service,method)
    responses=[];errors=[]
    def pause_prune(*args,**kwargs):
        planning.set()
        assert release.wait(3)
        return original(*args,**kwargs)
    monkeypatch.setattr(service,method,staticmethod(pause_prune))
    def publish():
        try:prune()
        except Exception as error:errors.append(error)
    def select():
        try:responses.append(viewer.put(f'/api/team/projects/{key}/view',json={'view':{field:identifier}}))
        except Exception as error:errors.append(error)
        finally:selected.set()
    a=threading.Thread(target=publish);a.start();assert planning.wait(2)
    b=threading.Thread(target=select);b.start()
    try:
        assert not selected.wait(.15), 'Selection must wait until the prune operation finishes'
        # A request waiting on the filesystem lock must not hold a DB writer.
        with control.db(write=True) as connection:
            assert connection.execute('SELECT 1').fetchone()[0]==1
    finally:
        release.set();a.join(3);b.join(3)
    assert errors==[]
    assert not artifact_exists(key,kind,identifier)
    assert responses[0].status_code==404
    assert viewer.get(f'/api/team/projects/{key}/view').get_json()['view']=={}
    assert not control.artifact_is_pinned(key,kind,identifier)


@pytest.mark.parametrize('kind',['tweet_collection','dat_snapshot','radar_loop'])
def test_private_view_rejects_missing_artifact_without_replacing_previous_state(team,monkeypatch,kind):
    _,viewer,key=team
    identifier,_,field,_,_=artifacts(key,kind,monkeypatch)
    path=f'/api/team/projects/{key}/view'
    assert viewer.put(path,json={'view':{'zoom':5,field:identifier}}).status_code==200
    missing={'tweet_collection':'col_20261109T000000_ffffff',
             'dat_snapshot':'dat_20261109T000000_ffffff','radar_loop':'rad_20261109T000000_ffffff'}[kind]
    assert viewer.put(path,json={'view':{field:missing}}).status_code==404
    assert viewer.get(path).get_json()['view']=={'zoom':5,field:identifier}


def test_read_before_view_save_temporarily_pins_collection(team,monkeypatch):
    _,viewer,key=team
    identifier,prune,_,_,_=artifacts(key,'tweet_collection',monkeypatch)
    response=viewer.get(f'/api/tweets/{key}/collections/{identifier}')
    assert response.status_code==200
    with control.db() as connection:
        assert connection.execute("SELECT 1 FROM artifact_pins WHERE project_key=? AND artifact_id=? AND reason='read'",(key,identifier)).fetchone()
    prune()
    assert artifact_exists(key,'tweet_collection',identifier)
