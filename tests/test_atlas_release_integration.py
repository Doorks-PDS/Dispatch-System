"""Atlas storefront deployment checks using synthetic, isolated lead data."""
import json
from pathlib import Path

from fastapi.testclient import TestClient

import main


def test_atlas_redesign_video_and_inquiry_are_connected(tmp_path):
    original_data_dir = main.app.state.data_dir
    main.app.state.data_dir = tmp_path
    try:
        with TestClient(main.app) as client:
            home = client.get('/software')
            assert '/software/custom' in home.text and '/software/learning' in home.text
            page = client.get('/software/custom')
            assert page.status_code == 200
            assert 'Software built' in page.text and 'Bring the records you already have.' in page.text
            assert 'id="atlas-real-stage"' in page.text
            assert 'id="atlas-real-next"' in page.text
            assert 'id="atlas-demo-video"' in page.text
            assert 'atlas_preview_1.webp' not in page.text
            assert '/static/atlas_real_team.webp' in page.text
            assert 'id="atlas-moses-workflows"' in page.text
            assert 'id="atlas-butler-briefing"' in page.text
            assert 'data-endpoint="/api/software/inquiries"' in client.get('/software/contact').text
            script = client.get('/static/atlas_storefront_612.js')
            assert script.status_code == 200
            assert 'fetch(form.dataset.endpoint' in script.text

            inquiry = {
                'company': 'Synthetic Atlas Company',
                'contact': 'Synthetic Demo Requester',
                'email': 'synthetic@example.test',
                'package': 'Basic',
                'notes': 'Release integration test only',
                'utm_source': 'google',
                'utm_medium': 'paid',
                'utm_campaign': 'release_smoke',
                'landing_page': '/software?utm_source=google',
            }
            result = client.post('/api/software/inquiries', json=inquiry)
            assert result.status_code == 201, result.text
            assert result.json()['reference']
            path = tmp_path / 'business_workspaces' / 'sdc' / 'software_leads.json'
            rows = json.loads(path.read_text(encoding='utf-8'))
            assert len(rows) == 1
            assert rows[0]['company'] == inquiry['company']
            assert rows[0]['utm_source'] == 'google'
            assert rows[0]['package'] == 'Basic'
            assert rows[0]['status'] == 'New'

            duplicate = client.post('/api/software/inquiries', json=inquiry)
            assert duplicate.status_code == 201
            assert duplicate.json().get('duplicate') is True
            assert len(json.loads(path.read_text(encoding='utf-8'))) == 1
    finally:
        main.app.state.data_dir = original_data_dir
