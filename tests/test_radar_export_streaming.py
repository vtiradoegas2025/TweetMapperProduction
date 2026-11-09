"""Large HD histories package from immutable paths into disk-backed ZIPs."""
import io
import json
from pathlib import Path
from types import SimpleNamespace
import zipfile

import pytest

from backend_api.services.control_store import artifact_is_pinned
from backend_api.services.radar_service import RadarService

PROJECT = 'test-project-123'


def seed_history():
    expected = {}
    for suffix, quality, pixels in [('aaaaaa','analysis',2000),('bbbbbb','maximum',8192)]:
        identifier = 'rad_20250315T021644_' + suffix
        directory = RadarService._loops_dir(PROJECT, ensure=True) / identifier
        (directory/'frames').mkdir(parents=True)
        (directory/'legends').mkdir()
        frame = b'\x89PNG\r\n\x1a\n' + suffix.encode() + bytes(range(256))*256
        legend = b'\x89PNG\r\n\x1a\nlegend-' + suffix.encode()
        (directory/'frames/000_reflectivity.png').write_bytes(frame)
        (directory/'legends/reflectivity.png').write_bytes(legend)
        meta = {'loop_id':identifier,'created_at':'2025-03-15T02:16:44Z','site':'KLSX',
                'quality':quality,'render_px':pixels,'fields':['reflectivity'],
                'field_meta':{'reflectivity':{'legend':'legends/reflectivity.png'}},
                'frames':[{'index':0,'time_utc':'2025-03-15T02:16:44Z','pngs':{'reflectivity':'frames/000_reflectivity.png'}}],
                'frame_count':1,'source':{'keys':['2025/03/15/KLSX/KLSX20250315_021644_V06']}}
        (directory/'manifest.json').write_text(json.dumps(meta))
        RadarService._register_loop(PROJECT,identifier,meta,set_active=False)
        expected[f'radar/loops/{identifier}/frames/000_reflectivity.png'] = frame
        expected[f'radar/loops/{identifier}/legends/reflectivity.png'] = legend
    return expected


@pytest.mark.parametrize('kind',['radar','bundle'])
def test_http_history_exports_stream_png_files_and_keep_exact_old_new_contents(client,temp_project_dir,monkeypatch,kind):
    import backend_api.routes.export as export
    expected=seed_history()
    original=Path.read_bytes
    def no_eager_png_bytes(path):
        if path.suffix.lower()=='.png':
            raise AssertionError('HD PNGs must be written to ZIP from paths, never all read into memory')
        return original(path)
    monkeypatch.setattr(Path,'read_bytes',no_eager_png_bytes)
    def no_zip_buffer(*args,**kwargs):
        raise AssertionError('The final HD ZIP must be disk-backed')
    monkeypatch.setattr(export,'io',SimpleNamespace(BytesIO=no_zip_buffer))
    suffix='radar?include_all=true' if kind=='radar' else 'bundle'
    response=client.get(f'/api/export/project/{PROJECT}/{suffix}',buffered=True)
    try:
        assert response.status_code==200,response.get_json()
        with zipfile.ZipFile(io.BytesIO(response.data)) as archive:
            assert archive.testzip() is None
            for path,content in expected.items():assert archive.read(path)==content
            index=json.loads(archive.read('radar/index.json'))
            assert len(index['loops'])==2 and index['active_loop_id'] is None
            old=json.loads(archive.read('radar/loops/rad_20250315T021644_aaaaaa/manifest.json'))
            new=json.loads(archive.read('radar/loops/rad_20250315T021644_bbbbbb/manifest.json'))
            assert old['render_px']==2000 and new['render_px']==8192
        assert not artifact_is_pinned(PROJECT,reason='export')
    finally:
        response.close()


@pytest.mark.parametrize('buffered',[True,False])
def test_disk_radar_archive_cleanup_on_download_completion_or_disconnect(client,temp_project_dir,monkeypatch,tmp_path,buffered):
    import backend_api.routes.export as export
    seed_history()
    original=export.tempfile.NamedTemporaryFile
    def temporary_archive(*args,**kwargs):return original(*args,**{**kwargs,'dir':tmp_path})
    monkeypatch.setattr(export.tempfile,'NamedTemporaryFile',temporary_archive)
    response=client.get(f'/api/export/project/{PROJECT}/radar?include_all=true',buffered=buffered)
    assert response.status_code==200
    if buffered:assert zipfile.is_zipfile(io.BytesIO(response.data))
    assert not artifact_is_pinned(PROJECT,reason='export')
    response.close()
    assert list(tmp_path.glob('tm_radar_*.zip'))==[]


def test_ambiguous_radar_history_selection_fails_without_a_partial_archive_or_pin(client,temp_project_dir):
    seed_history()
    response=client.get(f'/api/export/project/{PROJECT}/radar?include_all=true&loop_id=rad_20250315T021644_aaaaaa')
    assert response.status_code==400
    assert not artifact_is_pinned(PROJECT,reason='export')
