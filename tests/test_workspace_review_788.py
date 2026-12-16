"""Owner-reviewed historical spending and crew rotation regressions."""
import json
from datetime import date, timedelta
from types import SimpleNamespace
from app.services import pds_week_planner as planner, sdc_spending as spending
from app.services import sdc_accounting_overview as accounts
from fastapi import FastAPI
from fastapi.testclient import TestClient
from app.routers import doorks_storefront


def test_historical_classification_preserves_other_payers_manual_edits_and_sources(tmp_path):
    app = FastAPI()
    app.state.data_dir = tmp_path
    source = tmp_path / 'saddleback_data.json'
    day = '2026-11-30'
    items = [dict(id=str(i), date=day, amount='10.00', vendor='Sample supplier') for i in range(5)]
    items[1]['expense_scope'] = 'personal'
    items[2]['person_id'] = 'sdc:reese-brewster'
    items[3]['date'] = '2027-01-01'
    items[4]['category_reviewed_at'] = day
    source.write_text(json.dumps({'expenses': items}))
    original = source.read_bytes()
    req = SimpleNamespace(app=app,state=SimpleNamespace(auth_role='office_admin', auth_user={'name':'Owner'}),session={'active_platform':'sdc'})
    path = spending.paths(req)[0]
    spending.save_atomic(path,[dict(id='new',date=day,amount='2.00',expense_scope='personal')])
    spending.classify_historical_spending(app)
    current = json.loads(path.read_text())
    assert len(current) == 2 and current[0]['expense_scope'] == 'personal'
    assert current[1]['person_id'] == 'sdc:jason-brewster' and current[1]['expense_scope'] == 'business'
    assert current[1]['legacy_saddleback_key'] == 'expenses:0'
    assert source.read_bytes() == original
    saved = path.read_bytes()
    spending.classify_historical_spending(app)
    assert path.read_bytes() == saved
    report = accounts.overview(req,period='all')['summary']
    assert report['business_expenses']=='10.00'
    assert report['personal_expenses']=='12.00'
    assert report['order_sales_less_business_expenses']=='-10.00'


def test_leads_and_partners_share_available_work():
    names = ('Lead A', 'Lead B', 'Lead C', 'Partner A', 'Partner B', 'Solo')
    staff = [dict(id=n,name=n,role='lead' if n.startswith('Lead') else 'tech') for n in names]
    profiles = {n:dict(can_lead_crew=n.startswith('Lead'),crew_preference='partner_required' if n.startswith('Partner') else 'flexible') for n in names}
    days = [(date(2026,12,14)+timedelta(days=i)).isoformat() for i in range(5)]
    jobs=[dict(id=str(i),customer='Fixture',kind='dispatch',status='Dispatch',description='Two technicians, 3 hours on site') for i in range(8)]
    p=planner.propose(jobs,staff,{},profiles,days,{d:set() for d in days},flex_count=0)
    assert len(p['rows'])==8
    assert set(names[:3]) == {r['staff'][0] for r in p['rows']}
    assert set(names) == {person for r in p['rows'] for person in r['staff']}
    assert {r['hours'] for r in p['rows']} == {3}
    assert all(len(set(r['staff'])) == len(r['staff']) for r in p['rows'])


def test_public_paths_keep_learner_checkout_and_inquiries_distinct():
    app=FastAPI();app.include_router(doorks_storefront.router)
    with TestClient(app) as client:
        home=client.get('/software').text
        learning=client.get('/software/learning').text
        custom=client.get('/software/custom').text
        contact=client.get('/software/contact').text
        assert '/software/learning' in home and '/software/custom' in home and 'id="lead"' not in home
        assert learning.count('/learning?product=')==9
        assert 'topic=On-site+AI+training' in learning
        assert 'id="lead"' in contact and 'id="lead"' not in custom
        assert 'atlas_workflows/quote.mp4' in custom
