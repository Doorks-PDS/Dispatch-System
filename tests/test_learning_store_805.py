"""Learning enrollment metadata, localized inquiries and no paid-content leaks."""
from html import unescape
from fastapi import FastAPI
from fastapi.testclient import TestClient
import pytest
from app.routers import atlas_training, doorks_storefront
from app.services.atlas_training_host import REG


@pytest.fixture
def shop(tmp_path):
    app = FastAPI()
    app.state.data_dir = str(tmp_path)
    app.include_router(doorks_storefront.router)
    app.include_router(atlas_training.router)
    with TestClient(app) as client:
        yield client


@pytest.mark.parametrize('language', REG['locales'], ids=lambda l:l['id'])
def test_learning_help_keeps_only_public_selections(shop,language):
    locale=language['id']
    html=unescape(shop.get('/software/learning',params={'locale':locale}).text)
    assert html.count('class="subject-icon"') == 6
    assert html.count('What you’ll learn') == 6
    for product in REG['products']:
        contact=unescape(shop.get('/software/contact',params={
            'topic':'Atlas Learning','locale':locale,'product':product['id']}).text)
        assert '<option>Atlas Learning</option>' in contact
        expected='' if product.get('salesChannel')=='inquiry' else product['name']+' · '+language['native']
        assert f'data-learning-note="{expected}"' in contact
    for course in REG['courses']:
        if course.get('salesChannel')!='inquiry':
            assert course['durationLabel'] in html
            assert REG['localeCatalog'][locale][course['id']]['outcomes'][0] in html


def test_install_status_and_unsupported_inquiry(shop,tmp_path,monkeypatch):
    monkeypatch.setenv('ATLAS_TRAINING_MODE','live')
    assert 'How do I enroll?' not in shop.get('/software/learning').text
    assert not shop.get('/api/atlas-learning/catalog').json()['translatedCourses']
    (tmp_path/'atlas_training'/'editions'/REG['version']).mkdir(parents=True)
    assert 'How do I enroll?' in shop.get('/software/learning').text
    assert shop.get('/api/atlas-learning/catalog').json()['translatedCourses']
    html=shop.get('/software/contact',params={'topic':'Atlas Learning','product':'unknown-805'}).text
    assert 'unknown-805' not in html
