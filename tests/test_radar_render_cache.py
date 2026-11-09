"""Persistent native reuse/singleflight, using temporary immutable evidence only."""
from copy import deepcopy
from datetime import datetime, timedelta, timezone
import hashlib
import importlib
import json
from pathlib import Path
import threading

from PIL import Image
import pytest

from backend_api.services import radar_render_cache as cache
from backend_services.nexrad.fields import ALL_FIELDS, FIELD_SPECS

KEY = 'radar-cache-project'
LOOP = 'rad_20261110T120000_aaaaaa'
START = '2025-03-15T02:00:00Z'
END = '2025-03-15T03:15:00Z'


def write(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value))


@pytest.fixture
def project(tmp_path, monkeypatch):
    root = tmp_path/'projects'
    monkeypatch.setenv('TWEETMAPPER_PROJECTS_DIR', str(root))
    directory = root/KEY
    directory.mkdir(parents=True)
    write(directory/'manifest.json', {'key':KEY,'name':'Synthetic cache fixtures'})
    write(directory/'domain_selection.json', {
        'executed_at':'2026-11-10T12:00:00Z',
        'geojson':{'type':'FeatureCollection','features':[{'type':'Feature','properties':{},
            'geometry':{'type':'Polygon','coordinates':[[[-91,38],[-90,38],[-90,39],[-91,39],[-91,38]]]}}]},
        'collection_config':{'mode':'archive','start_time':START,'end_time':END}})
    cache._png_cache.clear()
    return directory


def request(**kwargs):
    return cache.build_render_request(KEY, site='KLSX', start=START, end=END,
                                      quality='maximum', max_frames=15, **kwargs)


def png(path, pixels):
    path.parent.mkdir(parents=True, exist_ok=True)
    # Thin fixtures validate actual dimensions/CRC without allocating 8K² RAM.
    Image.new('RGBA',(pixels,2),(20,90,170,255)).save(path)


def seed(project, wanted, *, loop_id=LOOP, fields=ALL_FIELDS, frames=3,
         available=None, requested=None, effective=None, stamped=False, completed_job=True):
    identity = wanted['identity']
    requested = requested or identity['frame_cap']['requested']
    effective = effective or identity['frame_cap']['effective']
    directory = project/'radar/loops'/loop_id
    pixels = identity['target_pixels']
    fields = list(fields)
    bins = 24 if identity['quality']=='preview' else 256
    meta, rows, keys = {}, [], []
    for field in fields:
        spec = FIELD_SPECS[field]
        legend = f'legends/{field}.png'
        png(directory/legend,64)
        meta[field] = {'legend':legend, 'vmin':spec['vmin'],'vmax':spec['vmax'],
            'color_levels':[spec['vmin']+(spec['vmax']-spec['vmin'])*i/bins for i in range(bins+1)]}
    for index in range(frames):
        stamp = datetime(2025,3,15,2,tzinfo=timezone.utc)+timedelta(minutes=index)
        keys.append('2025/03/15/KLSX/KLSX'+stamp.strftime('%Y%m%d_%H%M%S')+'_V06')
        pngs, processing = {}, {}
        for field in fields:
            asset = f'frames/{index:03d}_{field}.png'
            png(directory/asset,pixels)
            pngs[field] = asset
            processing[field] = {'requested_tilt':identity['tilt'],'spatial_interpolation':'none',
                                 'mode':'dealiased' if field=='velocity' and identity['dealias_velocity'] else 'raw'}
        rows.append({'index':index,'time_utc':stamp.isoformat().replace('+00:00','Z'),
                     'pngs':pngs,'processing_by_field':processing})
    value = {'loop_id':loop_id,'project_key':KEY,'site':'KLSX','tilt':identity['tilt'],
        'quality':identity['quality'],'render_px':pixels,'pad_frac':identity['pad_fraction'],
        'window':identity['window'],'fields':fields,'field_meta':meta,'frames':rows,
        'frame_count':frames,'frames_available':frames if available is None else available,
        'frames_attempted':frames,'frames_failed':0,'incomplete':False,
        'truncated':available is not None and available>frames,
        'frame_limit':{'requested':requested,'effective':effective,'quality_cap':None},
        'rendering':{'gate_rendering':'native_polar_gate_edges','spatial_interpolation':'none',
                     'color_bins':bins,'extent_basis':'padded_domain_intersection_full_station_coverage'},
        'source':{'product':'NEXRAD Level II','bucket':'https://unidata-nexrad-level2.s3.amazonaws.com','keys':keys}}
    if stamped:
        value.update(render_request=deepcopy(identity),request_fingerprint=wanted['fingerprint'],
                     render_version=cache.RENDER_VERSION)
    write(directory/'manifest.json',value)
    write(project/'radar/index.json',{'loops':[{'loop_id':loop_id}], 'active_loop_id':None})
    if completed_job:
        write(project/'jobs/job_fixture.json',job(wanted, status='completed', result={'loop_id':loop_id}))
    return directory,value


def job(wanted, *, status='running', fields=ALL_FIELDS, result=None, stamped=False):
    identity = wanted['identity']
    config = {'domain_signature':identity['domain_signature'],'site':identity['site'],
              'start':identity['window']['start'],'end':identity['window']['end'],
              'tilt':identity['tilt'],'quality':identity['quality'],
              'max_frames':identity['frame_cap']['requested'],'fields':list(fields)}
    if stamped:
        config.update(render_request=deepcopy(identity),request_fingerprint=wanted['fingerprint'],
                      render_version=cache.RENDER_VERSION)
    return {'project_key':KEY,'job_id':'job_fixture','type':'radar_render','status':status,
            'cancel_requested':False,'config':config,'result':result}


def test_timezones_site_case_and_field_order_share_native_fingerprint(project):
    first = request(fields=['reflectivity','velocity'])
    second = cache.build_render_request(KEY,site='klsx',start='2025-03-14T21:00:00-05:00',
        end='2025-03-14T22:15:00-05:00',quality='maximum',max_frames=15,fields=['velocity'])
    assert first['fingerprint']==second['fingerprint']
    assert first['identity']['window']=={'start':START,'end':END}


def test_different_polygon_with_same_bbox_cannot_reuse(project):
    wanted = request()
    seed(project,wanted)
    domain = json.loads((project/'domain_selection.json').read_text())
    domain['geojson']['features'][0]['geometry']['coordinates'].append(
        [[-90.8,38.2],[-90.8,38.4],[-90.6,38.4],[-90.6,38.2],[-90.8,38.2]])
    write(project/'domain_selection.json',domain)
    changed = request()
    assert changed['fingerprint']!=wanted['fingerprint']
    assert cache.find_reusable_loop(KEY,changed) is None


def test_unexecuted_draft_is_not_a_cache_scope(project):
    domain = json.loads((project/'domain_selection.json').read_text())
    domain.pop('executed_at')
    write(project/'domain_selection.json',domain)
    with pytest.raises(ValueError,match='Execute'):
        request()


@pytest.mark.parametrize('quality,pixels',[('preview',1000),('analysis',4096),('maximum',8192)])
def test_exact_completed_native_pixels_reuse_without_mutating_history(project,quality,pixels):
    wanted = cache.build_render_request(KEY,site='KLSX',start=START,end=END,quality=quality,max_frames=15)
    directory,value = seed(project,wanted)
    frozen = {path:path.read_bytes() for path in project.rglob('*.json')}
    assert wanted['identity']['target_pixels']==pixels
    assert cache.find_reusable_loop(KEY,wanted)==value
    assert all(path.read_bytes()==data for path,data in frozen.items())
    assert not (project.parent/'.control.sqlite3').exists()


def test_saved_provenance_survives_process_reload_without_old_job_file(project):
    wanted = request()
    _,value = seed(project,wanted,stamped=True,completed_job=False)
    reloaded = importlib.reload(cache)
    assert reloaded.find_reusable_loop(KEY,wanted)==value


def test_old_hd_without_new_manifest_keys_uses_completed_domain_job_proof(project):
    wanted = request()
    directory,value = seed(project,wanted)
    assert 'render_request' not in value
    assert cache.find_reusable_loop(KEY,wanted)['loop_id']==LOOP
    (project/'jobs/job_fixture.json').unlink()
    assert cache.find_reusable_loop(KEY,wanted) is None


def _api_request_body(**overrides):
    return {'site':'KLSX','start':START,'end':END,'quality':'maximum','max_frames':15,
            'fields':['reflectivity'],**overrides}


def test_render_http_reuses_completed_all_field_snapshot_for_subset_without_admitting_job(client,project,monkeypatch):
    from unittest.mock import Mock
    import backend_api.routes.radar as route
    wanted=request()
    seed(project,wanted,stamped=True)
    create=Mock(side_effect=AssertionError('A cached read must not create native work'))
    launch=Mock()
    monkeypatch.setattr(route.JobService,'create_job_if_none_active',create)
    monkeypatch.setattr(route.JobService,'run_in_background',launch)
    response=client.post(f'/api/radar/{KEY}/render',json=_api_request_body())
    assert response.status_code==200,response.get_json()
    assert response.get_json()['cache_hit'] is True and response.get_json()['loop_id']==LOOP
    create.assert_not_called();launch.assert_not_called()


def test_render_http_joins_existing_request_instead_of_starting_another_render(client,project,monkeypatch):
    from unittest.mock import Mock
    import backend_api.routes.radar as route
    wanted=request()
    active=job(wanted)
    monkeypatch.setattr(route.JobService,'get_active_jobs',lambda *_args:[active])
    create=Mock(side_effect=AssertionError('An identical active render must be joined'))
    monkeypatch.setattr(route.JobService,'create_job_if_none_active',create)
    response=client.post(f'/api/radar/{KEY}/render',json=_api_request_body(force_refresh=True))
    assert response.status_code==202,response.get_json()
    assert response.get_json()['reused_job'] is True
    assert response.get_json()['job_id']==active['job_id']
    create.assert_not_called()


def test_explicit_source_rebuild_bypasses_completed_cache_and_stamps_native_provenance(client,project,monkeypatch):
    from unittest.mock import Mock
    import backend_api.routes.radar as route
    wanted=request()
    seed(project,wanted,stamped=True)
    create=Mock(return_value=({'job_id':'new-explicit-render'},None));launch=Mock()
    monkeypatch.setattr(route.JobService,'get_active_jobs',lambda *_args:[])
    monkeypatch.setattr(route.JobService,'create_job_if_none_active',create)
    monkeypatch.setattr(route.JobService,'run_in_background',launch)
    response=client.post(f'/api/radar/{KEY}/render',json=_api_request_body(force_refresh=True))
    assert response.status_code==202,response.get_json()
    config=create.call_args.args[2]
    assert config['render_request']==wanted['identity']
    assert config['request_fingerprint']==wanted['fingerprint']
    assert launch.call_args.kwargs['kwargs']['render_request']==wanted['identity']


def test_render_http_rejects_nonboolean_force_refresh_before_work(client,project,monkeypatch):
    from unittest.mock import Mock
    import backend_api.routes.radar as route
    create=Mock();monkeypatch.setattr(route.JobService,'create_job_if_none_active',create)
    response=client.post(f'/api/radar/{KEY}/render',json=_api_request_body(force_refresh='false'))
    assert response.status_code==400
    create.assert_not_called()


def test_native_algorithm_change_cannot_upgrade_unstamped_legacy_proof(project,monkeypatch):
    wanted=request()
    seed(project,wanted)
    monkeypatch.setattr(cache,'RENDER_VERSION','native-polar-hd-v2')
    changed=request()
    assert changed['fingerprint']!=wanted['fingerprint']
    assert cache.find_reusable_loop(KEY,changed) is None


def test_domain_changed_after_preparing_request_cannot_reuse_active_job(project):
    wanted=request()
    active=job(wanted,stamped=True)
    domain=json.loads((project/'domain_selection.json').read_text())
    domain['executed_at']='2026-11-10T12:01:00Z'
    write(project/'domain_selection.json',domain)
    assert cache.find_matching_active_job(wanted,[active]) is None


def test_legacy_same_bbox_alone_and_wrong_job_result_are_insufficient(project):
    wanted = request()
    seed(project,wanted)
    value = json.loads((project/'jobs/job_fixture.json').read_text())
    value['config']['domain_signature']='bbox-is-not-full-domain-proof'
    write(project/'jobs/job_fixture.json',value)
    assert cache.find_reusable_loop(KEY,wanted) is None
    value['config']['domain_signature']=wanted['identity']['domain_signature']
    value['result']['loop_id']='rad_20261110T130000_bbbbbb'
    write(project/'jobs/job_fixture.json',value)
    assert cache.find_reusable_loop(KEY,wanted) is None


def test_field_subset_reuses_all_moments_but_missing_requested_field_does_not(project):
    wanted = request()
    directory,_ = seed(project,wanted)
    one = deepcopy(wanted); one['fields']=['velocity']
    assert cache.find_reusable_loop(KEY,one)['loop_id']==LOOP
    value=json.loads((directory/'manifest.json').read_text())
    del value['frames'][1]['pngs']['velocity']
    write(directory/'manifest.json',value)
    assert cache.find_reusable_loop(KEY,one) is None
    one['fields']=['reflectivity']
    assert cache.find_reusable_loop(KEY,one)['loop_id']==LOOP


def test_force_refresh_bypasses_completed_cache_but_not_matching_inflight(project):
    wanted=request()
    seed(project,wanted)
    assert cache.find_reusable_loop(KEY,wanted,force_refresh=True) is None
    active=job(wanted)
    assert cache.find_matching_active_job(wanted,[active]) is active
    with pytest.raises(ValueError,match='boolean'):
        cache.find_reusable_loop(KEY,wanted,force_refresh='false')


def test_old_2k_analysis_or_false_native_dimensions_never_satisfy_4k(project):
    wanted=cache.build_render_request(KEY,site='KLSX',start=START,end=END,quality='analysis',max_frames=15)
    directory,value=seed(project,wanted)
    value['render_px']=2000
    write(directory/'manifest.json',value)
    assert cache.find_reusable_loop(KEY,wanted) is None
    value['render_px']=4096
    write(directory/'manifest.json',value)
    png(directory/'frames/000_reflectivity.png',2000)
    assert cache.find_reusable_loop(KEY,wanted) is None


@pytest.mark.parametrize('failure',['incomplete','failed','bad_png','traversal','symlink','old_bins','wrong_version','wrong_time'])
def test_invalid_or_incomplete_outputs_cannot_be_cached(project,failure,tmp_path):
    wanted=request()
    directory,value=seed(project,wanted,stamped=True)
    if failure=='incomplete': value['incomplete']=True
    elif failure=='failed': value['frames_failed']=1
    elif failure=='bad_png': (directory/'frames/000_reflectivity.png').write_bytes(b'not a PNG')
    elif failure=='traversal': value['frames'][0]['pngs']['reflectivity']='../../outside.png'
    elif failure=='symlink':
        target=tmp_path/'outside.png';png(target,8192)
        (directory/'frames/000_reflectivity.png').unlink()
        (directory/'frames/000_reflectivity.png').symlink_to(target)
    elif failure=='old_bins': value['rendering']['color_bins']=24
    elif failure=='wrong_version': value['render_version']='another-native-algorithm'
    elif failure=='wrong_time': value['frames'][0]['time_utc']='2024-01-01T00:00:00Z'
    write(directory/'manifest.json',value)
    assert cache.find_reusable_loop(KEY,wanted) is None


def test_larger_new_cap_reuses_proven_all_available_legacy_hd_window(project,monkeypatch):
    import backend_api.services.radar_service as service
    monkeypatch.setattr(service,'MAXIMUM_QUALITY_MAX_FRAMES',120,raising=False)
    wanted=cache.build_render_request(KEY,site='KLSX',start=START,end=END,quality='maximum',max_frames=120)
    _,value=seed(project,wanted,frames=15,available=15,requested=120,effective=24)
    assert cache.find_reusable_loop(KEY,wanted)==value
    tiny=cache.build_render_request(KEY,site='KLSX',start=START,end=END,quality='maximum',max_frames=1)
    assert cache.find_reusable_loop(KEY,tiny) is None


def test_truncated_legacy_quality_cap_cannot_satisfy_new_uncapped_window(project,monkeypatch):
    import backend_api.services.radar_service as service
    monkeypatch.setattr(service,'MAXIMUM_QUALITY_MAX_FRAMES',120,raising=False)
    wanted=cache.build_render_request(KEY,site='KLSX',start=START,end=END,quality='maximum',max_frames=120)
    seed(project,wanted,frames=24,available=72,requested=120,effective=24)
    assert cache.find_reusable_loop(KEY,wanted) is None


def test_new_stamped_complete_window_also_allows_cap_increase(project,monkeypatch):
    import backend_api.services.radar_service as service
    monkeypatch.setattr(service,'MAXIMUM_QUALITY_MAX_FRAMES',24,raising=False)
    old=cache.build_render_request(KEY,site='KLSX',start=START,end=END,quality='maximum',max_frames=120)
    seed(project,old,frames=15,available=15,stamped=True)
    monkeypatch.setattr(service,'MAXIMUM_QUALITY_MAX_FRAMES',120)
    current=cache.build_render_request(KEY,site='KLSX',start=START,end=END,quality='maximum',max_frames=120)
    assert old['fingerprint']!=current['fingerprint']
    assert cache.find_reusable_loop(KEY,current)['loop_id']==LOOP


@pytest.mark.parametrize('change', ['window','site','tilt','quality','cancel','fields'])
def test_different_or_cancelling_active_request_is_not_same_flight(project,change):
    wanted=request()
    active=job(wanted,stamped=False)
    if change=='window': active['config']['end']='2025-03-15T03:00:00Z'
    elif change=='site': active['config']['site']='KPAH'
    elif change=='tilt': active['config']['tilt']=1.5
    elif change=='quality': active['config']['quality']='analysis'
    elif change=='cancel': active['cancel_requested']=True
    elif change=='fields': active['config']['fields']=['reflectivity']
    assert cache.find_matching_active_job(wanted,[active]) is None


def test_auto_request_is_not_silently_equal_to_explicit_station(project):
    explicit=request()
    seed(project,explicit)
    automatic=cache.build_render_request(KEY,start=START,end=END,quality='maximum',max_frames=15)
    assert explicit['fingerprint']!=automatic['fingerprint']
    assert cache.find_reusable_loop(KEY,automatic) is None


def test_project_isolation_and_corrupt_index_do_not_copy_or_promote(project):
    wanted=request()
    seed(project,wanted)
    (project/'radar/index.json').write_text('{broken index')
    assert cache.find_reusable_loop(KEY,wanted)['loop_id']==LOOP
    assert (project/'radar/index.json').read_text()=='{broken index'
    with pytest.raises(ValueError,match='different project'):
        cache.find_reusable_loop('another-project',wanted)
    assert not (project.parent/'another-project').exists()


def test_request_gate_serializes_concurrent_lookup_and_admission(project):
    wanted=request()
    jobs,seen,created=[],[],[]
    start=threading.Barrier(8)
    def caller():
        start.wait(timeout=3)
        with cache.request_lock(KEY):
            existing=cache.find_matching_active_job(wanted,jobs)
            if existing is None:
                existing=job(wanted);jobs.append(existing);created.append(existing['job_id'])
            seen.append(existing['job_id'])
    threads=[threading.Thread(target=caller) for _ in range(8)]
    for thread in threads:thread.start()
    for thread in threads:thread.join(timeout=5)
    assert all(not thread.is_alive() for thread in threads)
    assert len(created)==1 and len(seen)==8 and len(set(seen))==1


def test_warm_crc_validation_reuses_stat_cache_and_changed_png_is_rechecked(project,monkeypatch):
    wanted=request()
    directory,_=seed(project,wanted)
    assert cache.find_reusable_loop(KEY,wanted)
    with monkeypatch.context() as context:
        context.setattr(Image,'open',lambda *args:(_ for _ in ()).throw(AssertionError('Warm immutable PNG must not be re-read')))
        assert cache.find_reusable_loop(KEY,wanted)
    (directory/'frames/000_reflectivity.png').write_bytes(b'corrupt changed evidence')
    assert cache.find_reusable_loop(KEY,wanted) is None
