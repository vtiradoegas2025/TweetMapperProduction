"""Derived radar tiles preserve colors/geography without rereading NEXRAD."""
from collections import OrderedDict
from concurrent.futures import ThreadPoolExecutor
import hashlib
import io
import json
import math
from pathlib import Path
import queue
import shutil
import sqlite3
import threading
from types import SimpleNamespace

import pytest
from PIL import Image

from backend_api.services import radar_display_tiles as display
from backend_api.services.radar_service import RadarService

PROJECT = 'test-project-123'
LOOP = 'rad_20250315T021644_aaaaaa'


def seed(project, *, blank=False):
    directory = project/'radar'/'loops'/LOOP
    (directory/'frames').mkdir(parents=True)
    (directory/'legends').mkdir()
    # Exactly the (1,1) tile of map zoom 3 with tileSize=512, not XYZ512 z=3.
    north = math.degrees(math.atan(math.sinh(math.pi / 2)))
    bounds = [[0., -90.], [north, 0.]]
    image = Image.new('RGBA', (512, 512))
    if not blank:
        colors = [(255,0,0,255), (0,255,0,255), (0,0,255,255), (0,0,0,0)]
        for index, color in enumerate(colors):
            x, y = index % 2 * 256, index // 2 * 256
            image.paste(color, (x,y,x+256,y+256))
    image.save(directory/'frames'/'000_reflectivity.png')
    Image.new('RGBA', (2,2)).save(directory/'legends'/'reflectivity.png')
    manifest = {'loop_id':LOOP,'bounds':bounds,'quality':'maximum','render_px':8192,
                'fields':['reflectivity'],'frames':[{'index':0,'pngs':{'reflectivity':'frames/000_reflectivity.png'}}],
                'field_meta':{'reflectivity':{'legend':'legends/reflectivity.png'}},'frame_count':1}
    (directory/'manifest.json').write_text(json.dumps(manifest))
    RadarService._register_loop(PROJECT, LOOP, manifest, set_active=False)
    return directory, manifest, display._source(PROJECT,LOOP,0,'reflectivity')


def test_leaflet_512_grid_geography_color_alpha_and_native_resolution(temp_project_dir):
    directory, manifest, source = seed(temp_project_dir)
    assert source.max_zoom == 3
    original = (directory/'frames/000_reflectivity.png').read_bytes()
    display.build(source)
    data = display.tile(PROJECT,LOOP,0,'reflectivity',3,1,1)
    with Image.open(io.BytesIO(data)) as tile:
        assert tile.size == (512,512)
        assert [tile.getpixel(point) for point in [(128,128),(384,128),(128,384),(384,384)]] == [
            (255,0,0,255),(0,255,0,255),(0,0,255,255),(0,0,0,0)]
        assert set(tile.getdata()) == {(255,0,0,255),(0,255,0,255),(0,0,255,255),(0,0,0,0)}
    assert (directory/'frames/000_reflectivity.png').read_bytes() == original
    assert json.loads((directory/'manifest.json').read_text()) == manifest
    assert display._ready(source)
    with sqlite3.connect(source.cache) as connection:
        assert connection.execute('SELECT count(*) FROM tiles').fetchone()[0] == 4
        assert connection.execute("SELECT value FROM metadata WHERE key='source_sha256'").fetchone()[0] == hashlib.sha256(original).hexdigest()


def test_transparent_rows_are_distinct_from_missing_or_unprepared_tiles(temp_project_dir):
    _, _, source = seed(temp_project_dir, blank=True)
    with pytest.raises(display.DisplayTileError, match='not found'):
        display.tile(PROJECT,LOOP,0,'reflectivity',3,1,1)
    display.build(source)
    with sqlite3.connect(source.cache) as connection:
        assert connection.execute('SELECT data FROM tiles WHERE z=3 AND x=1 AND y=1').fetchone() == (None,)
    with Image.open(io.BytesIO(display.tile(PROJECT,LOOP,0,'reflectivity',3,1,1))) as image:
        assert image.getchannel('A').getbbox() is None
    with pytest.raises(display.DisplayTileError, match='not found'):
        display.tile(PROJECT,LOOP,0,'reflectivity',3,0,0)
    with sqlite3.connect(source.cache) as connection:
        connection.execute('DELETE FROM tiles WHERE z=3 AND x=1 AND y=1')
    with pytest.raises(display.DisplayTileError, match='not found'):
        display.tile(PROJECT,LOOP,0,'reflectivity',3,1,1)


def test_source_hash_bounds_and_version_invalidate_persistent_cache(temp_project_dir, monkeypatch):
    directory, manifest, source = seed(temp_project_dir)
    display.build(source)
    display._hashes.clear()  # Simulate a fresh worker with only durable files.
    assert display._ready(display._source(PROJECT,LOOP,0,'reflectivity'))
    version=display.VERSION
    monkeypatch.setattr(display,'VERSION','new-derived-version')
    assert not display._ready(display._source(PROJECT,LOOP,0,'reflectivity'))
    monkeypatch.setattr(display,'VERSION',version)
    manifest['bounds'][0][1] = -89.9
    (directory/'manifest.json').write_text(json.dumps(manifest))
    assert not display._ready(display._source(PROJECT,LOOP,0,'reflectivity'))
    manifest['bounds'][0][1] = -90.
    (directory/'manifest.json').write_text(json.dumps(manifest))
    Image.new('RGBA',(512,512),'yellow').save(directory/'frames/000_reflectivity.png')
    assert not display._ready(display._source(PROJECT,LOOP,0,'reflectivity'))


def test_two_builders_share_os_lock_and_only_one_bakes_the_source(temp_project_dir, monkeypatch):
    _, _, source = seed(temp_project_dir)
    original = Image.Image.transform
    entered = threading.Event(); release = threading.Event(); calls = []
    def transform(image,*args,**kwargs):
        calls.append(threading.get_ident())
        entered.set(); assert release.wait(5)
        return original(image,*args,**kwargs)
    monkeypatch.setattr(Image.Image,'transform',transform)
    with ThreadPoolExecutor(max_workers=2) as executor:
        first = executor.submit(display.build,source)
        assert entered.wait(5)
        second = executor.submit(display.build,source)
        release.set()
        assert first.result(timeout=10)['status'] == second.result(timeout=10)['status'] == 'ready'
    assert len(set(calls)) == 1 and len(calls) == 4


def test_failed_cache_build_is_atomic_and_retry_preserves_source(temp_project_dir, monkeypatch):
    directory, _, source = seed(temp_project_dir)
    original = Image.Image.transform
    monkeypatch.setattr(Image.Image,'transform',lambda *args,**kwargs: (_ for _ in ()).throw(RuntimeError('synthetic cache error')))
    with pytest.raises(RuntimeError, match='synthetic'):
        display.build(source)
    assert not source.cache.exists()
    assert not list(source.cache.parent.glob('*.building-*'))
    assert (directory/'manifest.json').is_file() and source.path.is_file()
    monkeypatch.setattr(Image.Image,'transform',original)
    assert display.build(source)['status'] == 'ready'


def test_restart_rebuild_removes_interrupted_partial_database_without_reusing_it(temp_project_dir):
    _, _, source=seed(temp_project_dir)
    source.cache.parent.mkdir(parents=True)
    interrupted=source.cache.with_name(source.cache.name+'.building-interrupted')
    interrupted.write_bytes(b'partial cache from a terminated worker')
    Path(str(interrupted)+'-journal').write_bytes(b'partial journal')
    assert display.build(source)['status']=='ready'
    assert not list(source.cache.parent.glob('*.building-*'))
    assert display._ready(source)


def test_retention_during_build_never_resurrects_a_deleted_loop(temp_project_dir, monkeypatch):
    directory, _, source = seed(temp_project_dir)
    original = Image.Image.transform
    def transform(image,*args,**kwargs):
        if directory.exists(): shutil.rmtree(directory)
        return original(image,*args,**kwargs)
    monkeypatch.setattr(Image.Image,'transform',transform)
    with pytest.raises((display.DisplayTileError,sqlite3.Error,OSError)):
        display.build(source)
    assert not directory.exists()


def test_ten_concurrent_prepares_queue_one_build_without_http_rendering(temp_project_dir,monkeypatch):
    seed(temp_project_dir)
    pending = queue.Queue(maxsize=32)
    monkeypatch.setattr(display,'_pending',pending)
    monkeypatch.setattr(display,'_states',OrderedDict())
    monkeypatch.setattr(display,'_worker',SimpleNamespace(is_alive=lambda:True))
    with ThreadPoolExecutor(max_workers=10) as executor:
        results=list(executor.map(lambda _:display.prepare(PROJECT,LOOP,0,'reflectivity'),range(10)))
    assert pending.qsize() == 1
    assert all(status==202 and result['status']=='queued' for result,status in results)
    assert all(result['tile_size']==512 and result['max_native_zoom']==3 for result,status in results)


def test_prepare_backpressure_is_explicit_and_does_not_drop_queued_sources(temp_project_dir,monkeypatch):
    seed(temp_project_dir)
    pending = queue.Queue(maxsize=1); pending.put(object())
    monkeypatch.setattr(display,'_pending',pending)
    monkeypatch.setattr(display,'_states',OrderedDict())
    with pytest.raises(display.DisplayTileError,match='busy') as error:
        display.prepare(PROJECT,LOOP,0,'reflectivity')
    assert error.value.status == 503 and error.value.retryable is True and pending.qsize()==1


def test_http_queue_backpressure_can_retry_but_a_failed_build_stops_automatic_polling(client,temp_project_dir,monkeypatch):
    _,_,source=seed(temp_project_dir)
    pending=queue.Queue(maxsize=1);pending.put(object())
    monkeypatch.setattr(display,'_pending',pending)
    monkeypatch.setattr(display,'_states',OrderedDict())
    url=f'/api/radar/{PROJECT}/display/{LOOP}/0/reflectivity'
    response=client.get(url)
    assert response.status_code==503 and response.get_json()['retryable'] is True
    assert response.headers['Retry-After']=='2'
    pending.get_nowait()
    display._set_state(source,'failed','Synthetic source decode failure')
    response=client.get(url)
    assert response.status_code==503 and response.get_json()['retryable'] is False
    assert 'Retry-After' not in response.headers


def test_http_descriptor_prepare_tile_etag_and_export_manifest_separation(client,temp_project_dir,monkeypatch):
    directory, manifest, source = seed(temp_project_dir)
    response=client.get(f'/api/radar/{PROJECT}?loop_id={LOOP}')
    assert response.status_code==200
    derived=response.get_json()['loop']['display_tiles']
    assert derived['scheme']=='leaflet-mercator' and derived['tile_size']==512
    assert '{frame}/{field}/{z}/{x}/{y}.png' in derived['url_template']
    assert 'display_tiles' not in RadarService.read_loop(PROJECT,LOOP)
    pending = queue.Queue(maxsize=32)
    monkeypatch.setattr(display,'_pending',pending)
    monkeypatch.setattr(display,'_states',OrderedDict())
    monkeypatch.setattr(display,'_worker',SimpleNamespace(is_alive=lambda:True))
    url=f'/api/radar/{PROJECT}/display/{LOOP}/0/reflectivity'
    response=client.get(url)
    assert response.status_code==202 and response.headers['Retry-After']=='1'
    assert response.get_json()['max_native_zoom']==3
    display.build(source)
    assert client.get(url).get_json()['status']=='ready'
    url=f'/api/radar/{PROJECT}/tile/{LOOP}/0/reflectivity/3/1/1.png'
    response=client.get(url)
    assert response.status_code==200 and response.mimetype=='image/png'
    assert 'immutable' in response.headers['Cache-Control']
    assert client.get(url,headers={'If-None-Match':response.headers['ETag']}).status_code==304
    from backend_api.services.radar_export import radar_export_files
    files=radar_export_files(PROJECT,LOOP,asset_paths=True)
    assert json.loads(files[f'loops/{LOOP}/manifest.json']) == manifest
    assert not any('derived' in name or name.endswith('.sqlite3') for name in files)


def test_export_snapshot_never_reads_mutable_derived_sqlite_or_journals(temp_project_dir,tmp_path,monkeypatch):
    from backend_api.services.export_snapshot import _copy_project
    directory,manifest,source=seed(temp_project_dir)
    source.cache.parent.mkdir(parents=True)
    source.cache.write_bytes(b'display cache')
    journal=source.cache.with_name(source.cache.name+'-journal');journal.write_bytes(b'active transaction')
    original=__import__('os').link
    def guarded_link(source_path,destination_path):
        assert 'derived' not in Path(source_path).parts, 'An export must not observe mutable tile transactions'
        return original(source_path,destination_path)
    monkeypatch.setattr('os.link',guarded_link)
    target=tmp_path/'captured'
    _copy_project(temp_project_dir,target)
    copied=target/'radar/loops'/LOOP
    assert not (copied/'derived').exists()
    assert json.loads((copied/'manifest.json').read_text())==manifest
    assert (copied/'frames/000_reflectivity.png').read_bytes()==source.path.read_bytes()


@pytest.mark.parametrize('suffix',[
    'display/{loop}/5/reflectivity','display/{loop}/0/velocity',
    'tile/{loop}/0/reflectivity/4/1/1.png','tile/{loop}/0/reflectivity/3/0/0.png'])
def test_invalid_or_missing_selections_are_explicit_404(client,temp_project_dir,suffix):
    seed(temp_project_dir)
    response=client.get(f'/api/radar/{PROJECT}/'+suffix.format(loop=LOOP))
    assert response.status_code==404 and response.get_json()['success'] is False


def test_symlink_cache_and_source_paths_are_rejected(temp_project_dir,tmp_path):
    directory, _, source=seed(temp_project_dir)
    elsewhere=tmp_path/'elsewhere';elsewhere.mkdir()
    (directory/'derived').symlink_to(elsewhere,target_is_directory=True)
    with pytest.raises(display.DisplayTileError,match='cache path'):
        display._source(PROJECT,LOOP,0,'reflectivity')
    (directory/'derived').unlink()
    source.path.unlink();source.path.symlink_to(elsewhere/'outside.png')
    with pytest.raises((display.DisplayTileError,ValueError)):
        display._source(PROJECT,LOOP,0,'reflectivity')
