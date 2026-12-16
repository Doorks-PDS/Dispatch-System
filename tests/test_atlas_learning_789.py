"""Public catalog, protected release envelopes and compatibility with existing seats."""
from html import unescape
import hashlib
import io
import json
from zipfile import ZIP_STORED, ZipFile

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.routers import atlas_training, doorks_storefront
from app.services import atlas_training_host as host
from app.services.atlas_training_policy import LearningError


def zipped(files):
    out = io.BytesIO()
    with ZipFile(out, 'w', ZIP_STORED) as archive:
        for name, content in files.items():
            archive.writestr(name, content)
    return out.getvalue()


@pytest.mark.parametrize('locale', host.REG['localeFiles'])
def test_storefront_locale_continues_through_sample_and_order(tmp_path, locale):
    app = FastAPI()
    app.state.data_dir = str(tmp_path)
    app.include_router(doorks_storefront.router)
    app.include_router(atlas_training.router)
    with TestClient(app) as client:
        catalog = client.get('/api/atlas-learning/catalog', params={'locale': locale}).json()
        html = client.get('/software/learning', params={'locale': locale}).text
        assert catalog['locale'] == locale
        assert catalog['contentEdition'] is None
        assert catalog['courses'][0]['title'] in unescape(html)
        assert f'sample.html?locale={locale}' in html
        assert f'product=course-ai101&amp;locale={locale}' in html
        assert html.count('/learning?product=') == 9
        assert 'product=course-rsi' not in html


def test_author_handoff_and_private_import_use_same_payload():
    private = zipped({'content/example.json': '{}'})
    full = zipped({'release/output/Atlas_Multilingual_Private_Import.zip': private})
    assert host.import_payload(private) == private
    assert host.import_payload(full) == private
    with pytest.raises(LearningError):
        host.import_payload(b'incomplete')
    with pytest.raises(LearningError):
        host.import_payload(zipped({'a/Atlas_Multilingual_Private_Import.zip': private,
                                    'b/Atlas_Multilingual_Private_Import.zip': private}))


def test_previous_canonical_edition_serves_during_installation(tmp_path, monkeypatch):
    previous = tmp_path / 'atlas_training' / 'editions' / '1.0.0-rc2'
    files = {host.WORKBOOK: b'fixture workbook'}
    for course in host.REG['courses']:
        files['content/' + course['id'].lower() + '.json'] = json.dumps(
            {'id':course['id'], 'version':course['version'],
             'modules':[{'id':m, 'check':{'correct':0, 'options':['one','two']}} for m in course['moduleIds']],
             'final':[{'id':q, 'moduleId':course['moduleIds'][0], 'correct':0, 'options':['one','two']}
                      for q in course['assessmentQuestionIds']]}).encode()
    for name, data in files.items():
        path = previous / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
    monkeypatch.setitem(host.REG, 'privateFiles', {k:hashlib.sha256(v).hexdigest() for k,v in files.items()})
    host.host.cache_clear()
    try:
        assert host.installed_edition(tmp_path) == previous.name
        assert host.host(str(tmp_path), 'test')[3] == previous
        host.host.cache_clear()
        (previous / host.WORKBOOK).write_bytes(b'changed')
        with pytest.raises(LearningError):
            host.host(str(tmp_path), 'test')
    finally:
        host.host.cache_clear()
