"""Reversible, conservative display floors on actual Agg/NWSRef PNG colors."""
import hashlib
import io
import json
import math
import sqlite3
import queue
from collections import OrderedDict
from types import SimpleNamespace

import numpy as np
import pytest
from PIL import Image

from backend_api.services import radar_display_tiles as display
from backend_api.services.radar_service import RadarService

PROJECT='test-project-123'
LOOP='rad_20250315T021644_aaaaaa'
VALUES=[-10,0,6,9,14,15,19,20,50,65,90]


def seed(project, *, bins=256, field='reflectivity'):
    from backend_services.nexrad.render import color_scale
    from matplotlib.figure import Figure
    from matplotlib.backends.backend_agg import FigureCanvasAgg
    directory=project/'radar/loops'/LOOP
    (directory/'frames').mkdir(parents=True)
    path=directory/'frames'/f'000_{field}.png'
    cmap,norm,levels=color_scale('reflectivity',quality='preview' if bins==24 else 'analysis')
    figure=Figure(figsize=(5.12,5.12),dpi=100);FigureCanvasAgg(figure)
    axes=figure.add_axes([0,0,1,1]);axes.set_axis_off()
    axes.pcolormesh(np.arange(len(VALUES)+1),[0,1],[VALUES],cmap=cmap,norm=norm,shading='flat',antialiased=False)
    axes.set_xlim(0,len(VALUES));axes.set_ylim(0,1)
    figure.savefig(path,dpi=100,transparent=True)
    figure.clear()
    with Image.open(path) as original:
        image=original.convert('RGBA')
    image.paste((17,18,19,255),(0,384,32,416))
    weak=image.getpixel((int(512*1.5/len(VALUES)),128))
    image.paste((*weak[:3],128),(32,384,64,416));image.save(path);image.close()
    meta={'units':'dBZ','label':'Reflectivity','vmin':-5.,'vmax':75.,'color_levels':levels.tolist()}
    # Actual old analysis2000 loops have25levels; quality alone is not enough.
    manifest={'loop_id':LOOP,'quality':'analysis','render_px':2000 if bins==24 else 8192,
        'bounds':[[0.,-90.],[math.degrees(math.atan(math.sinh(math.pi/2))),0.]],
        'field_meta':{field:meta},'fields':[field],
        'frames':[{'index':0,'pngs':{field:f'frames/000_{field}.png'}}]}
    (directory/'manifest.json').write_text(json.dumps(manifest))
    return path,manifest,display._source(PROJECT,LOOP,0,field)


@pytest.mark.parametrize('bins,floor,hidden',[
    (256,10,{-10,0,6,9}),(256,15,{-10,0,6,9,14}),
    (256,20,{-10,0,6,9,14,15,19}),
    (24,10,{-10,0,6}),(24,15,{-10,0,6,9,14}),
    (24,20,{-10,0,6,9,14,15}),
])
def test_actual_native_rgb_bins_hide_only_verified_below_floor_and_preserve_strong_unknown_alpha(temp_project_dir,bins,floor,hidden):
    path,manifest,source=seed(temp_project_dir,bins=bins)
    source_hash=hashlib.sha256(path.read_bytes()).hexdigest()
    display.build(source)
    with Image.open(io.BytesIO(display.tile(PROJECT,LOOP,0,'reflectivity',3,1,1))) as raw, \
         Image.open(io.BytesIO(display.tile(PROJECT,LOOP,0,'reflectivity',3,1,1,min_dbz=floor))) as filtered:
        for index,value in enumerate(VALUES):
            point=(int(512*(index+.5)/len(VALUES)),128)
            assert filtered.getpixel(point)==((0,0,0,0) if value in hidden else raw.getpixel(point)),(bins,floor,value)
        assert filtered.getpixel((16,400))==raw.getpixel((16,400))==(17,18,19,255)
        assert filtered.getpixel((48,400))==raw.getpixel((48,400))
    assert hashlib.sha256(path.read_bytes()).hexdigest()==source_hash
    assert json.loads((path.parent.parent/'manifest.json').read_text())==manifest


def test_all_styles_persist_once_and_off_returns_exact_original_cached_bytes(client,temp_project_dir,monkeypatch):
    path,manifest,source=seed(temp_project_dir)
    display.build(source)
    before=display.tile(PROJECT,LOOP,0,'reflectivity',3,1,1)
    with sqlite3.connect(source.cache) as connection:
        raw_count=connection.execute('SELECT count(*) FROM tiles').fetchone()[0]
        assert connection.execute('SELECT count(*) FROM filtered_tiles').fetchone()[0]==raw_count*3
        assert connection.execute('SELECT DISTINCT min_dbz FROM filtered_tiles ORDER BY min_dbz').fetchall()==[(10,),(15,),(20,)]
    monkeypatch.setattr(Image.Image,'transform',lambda *args,**kwargs:pytest.fail('A cached display style must never rebake the source'))
    prefix=f'/api/radar/{PROJECT}'
    prepared=client.get(f'{prefix}/display/{LOOP}/0/reflectivity')
    assert prepared.status_code==200
    assert prepared.get_json()['weak_echo_filter']=={'supported':True,'options':[10,15,20]}
    url=f'{prefix}/tile/{LOOP}/0/reflectivity/3/1/1.png'
    raw=client.get(url+'?min_dbz=0');filtered=client.get(url+'?min_dbz=15')
    assert raw.status_code==filtered.status_code==200
    assert raw.data==before and filtered.data!=raw.data
    assert raw.headers['ETag']!=filtered.headers['ETag']
    assert client.get(url+'?min_dbz=0').data==before
    descriptor=client.get(f'{prefix}?loop_id={LOOP}').get_json()['loop']['display_tiles']
    assert descriptor['weak_echo_filter']['supported'] is True
    assert 'min_dbz' not in json.dumps(manifest) and 'weak_echo_filter' not in json.dumps(manifest)


@pytest.mark.parametrize('field',['velocity','cc','zdr'])
def test_non_reflectivity_products_are_byte_identical_for_every_valid_floor(temp_project_dir,field):
    _,_,source=seed(temp_project_dir,field=field)
    display.build(source)
    raw=display.tile(PROJECT,LOOP,0,field,3,1,1)
    for floor in [0,10,15,20]:
        assert display.tile(PROJECT,LOOP,0,field,3,1,1,min_dbz=floor)==raw
    assert display.prepare(PROJECT,LOOP,0,field)[0]['weak_echo_filter']['supported'] is False


@pytest.mark.parametrize('change',['missing','custom','nonuniform'])
def test_unknown_palette_metadata_keeps_raw_available_and_explicitly_rejects_filter(client,temp_project_dir,change):
    path,manifest,_=seed(temp_project_dir)
    meta=manifest['field_meta']['reflectivity']
    if change=='missing':meta.pop('color_levels')
    elif change=='custom':meta['cmap']='unknown-custom-radar-palette'
    else:meta['color_levels'][5]+=.01
    (path.parent.parent/'manifest.json').write_text(json.dumps(manifest))
    source=display._source(PROJECT,LOOP,0,'reflectivity')
    assert source.filter_info['supported'] is False
    display.build(source)
    url=f'/api/radar/{PROJECT}/tile/{LOOP}/0/reflectivity/3/1/1.png'
    assert client.get(url+'?min_dbz=0').status_code==200
    response=client.get(url+'?min_dbz=15')
    assert response.status_code==422 and response.get_json()['retryable'] is False
    result=client.get(f'/api/radar/{PROJECT}/display/{LOOP}/0/reflectivity').get_json()
    assert result['weak_echo_filter']['supported'] is False and result['weak_echo_filter']['unsupported_reason']


def test_unavailable_native_palette_does_not_break_full_raw_display(temp_project_dir,monkeypatch):
    _,_,source=seed(temp_project_dir)
    import backend_services.nexrad.render as native
    monkeypatch.setattr(native,'color_scale',lambda *args,**kwargs:(_ for _ in ()).throw(RuntimeError('palette unavailable')))
    result=display.build(source)
    assert result['weak_echo_filter']['supported'] is False
    assert display.prepare(PROJECT,LOOP,0,'reflectivity')[0]['weak_echo_filter']['supported'] is False
    assert display.tile(PROJECT,LOOP,0,'reflectivity',3,1,1)
    with pytest.raises(display.DisplayTileError) as error:
        display.tile(PROJECT,LOOP,0,'reflectivity',3,1,1,min_dbz=15)
    assert error.value.status==422


def test_ambiguous_rgb_used_by_a_stronger_bin_is_preserved_even_when_it_is_blue(temp_project_dir,monkeypatch):
    from matplotlib.colors import ListedColormap, BoundaryNorm
    import backend_services.nexrad.render as native
    _,_,source=seed(temp_project_dir)
    levels=np.linspace(-5,75,257)
    colors=np.array([[index/255,0,1/255,1] for index in range(256)])
    colors[16]=colors[200]=[0,0,1,1]
    cmap=ListedColormap(colors,name='NWSRef');norm=BoundaryNorm(levels,256,clip=False)
    monkeypatch.setattr(native,'color_scale',lambda *args,**kwargs:(cmap,norm,levels))
    lookup=display._reflectivity_lookup(source.reflectivity_scale)
    image=Image.new('RGBA',(512,512),(0,0,255,255))
    image.paste((0,0,1,255),(0,0,32,32))
    raw=display._encode_tile(image)
    variants=display._filtered_variants(image,lookup,raw)
    with Image.open(io.BytesIO(variants[20])) as result:
        assert result.getpixel((100,100))==(0,0,255,255)
        assert result.getpixel((10,10))==(0,0,0,0)
    image.close()


@pytest.mark.parametrize('floor',['5','-1','10.0','NaN','true',''])
def test_invalid_filter_queries_are_rejected_before_reading_or_building_tiles(client,temp_project_dir,monkeypatch,floor):
    monkeypatch.setattr(display,'tile',lambda *args,**kwargs:pytest.fail('Invalid style must not read artifacts'))
    response=client.get(f'/api/radar/{PROJECT}/tile/{LOOP}/0/reflectivity/3/1/1.png?min_dbz={floor}')
    assert response.status_code==400


def test_filter_metadata_change_invalidates_only_the_derived_cache(temp_project_dir):
    path,manifest,source=seed(temp_project_dir)
    display.build(source)
    png=path.read_bytes()
    manifest['field_meta']['reflectivity']['cmap']='unknown'
    (path.parent.parent/'manifest.json').write_text(json.dumps(manifest))
    changed=display._source(PROJECT,LOOP,0,'reflectivity')
    assert changed.identity!=source.identity and not display._ready(changed)
    assert path.read_bytes()==png


def test_fully_filtered_tile_has_explicit_null_row_and_missing_style_row_is_an_error(temp_project_dir):
    path,_,_=seed(temp_project_dir)
    from backend_services.nexrad.render import color_scale
    cmap,norm,_=color_scale('reflectivity',quality='analysis')
    color=tuple(np.floor(np.asarray(cmap(norm(0)))*255+.5).astype('uint8'))
    Image.new('RGBA',(512,512),color).save(path)
    source=display._source(PROJECT,LOOP,0,'reflectivity');display.build(source)
    with sqlite3.connect(source.cache) as connection:
        assert connection.execute('SELECT data FROM filtered_tiles WHERE z=3 AND x=1 AND y=1 AND min_dbz=15').fetchone()==(None,)
    with Image.open(io.BytesIO(display.tile(PROJECT,LOOP,0,'reflectivity',3,1,1,min_dbz=15))) as image:
        assert image.getchannel('A').getbbox() is None
    assert display.tile(PROJECT,LOOP,0,'reflectivity',3,1,1,min_dbz=0)
    with sqlite3.connect(source.cache) as connection:
        connection.execute('DELETE FROM filtered_tiles WHERE z=3 AND x=1 AND y=1 AND min_dbz=15')
    with pytest.raises(display.DisplayTileError) as error:
        display.tile(PROJECT,LOOP,0,'reflectivity',3,1,1,min_dbz=15)
    assert error.value.status==404


def test_http_metadata_and_queue_admission_do_not_decode_native_palette(temp_project_dir,monkeypatch):
    _,manifest,_=seed(temp_project_dir)
    monkeypatch.setattr(display,'_reflectivity_lookup',lambda *args:pytest.fail('Native palette decoding belongs only in the background builder'))
    monkeypatch.setattr(display,'_pending',queue.Queue(maxsize=32))
    monkeypatch.setattr(display,'_states',OrderedDict())
    monkeypatch.setattr(display,'_worker',SimpleNamespace(is_alive=lambda:True))
    assert display.descriptor(PROJECT,manifest)['weak_echo_filter']['supported'] is True
    result,status=display.prepare(PROJECT,LOOP,0,'reflectivity')
    assert status==202 and result['weak_echo_filter']['supported'] is True
