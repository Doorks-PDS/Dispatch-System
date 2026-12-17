"""Rev75 customer approval: no SMTP, Stripe, or production data."""
import json
from io import BytesIO
from types import SimpleNamespace

import pytest
from fastapi import HTTPException
from pypdf import PdfReader
from app.routers import workspaces
from app.services import moses_estimate_acceptance as acceptance


def setup(tmp_path, platform='sdc'):
    folder=tmp_path/'business_workspaces'/platform
    folder.mkdir(parents=True)
    document={'id':'estimate-1','document_type':'estimate', 'document_number':'RE00076',
              'status':'Sent','customer':'Customer A','contact_email':'contact@example.com',
              'description':'Repair two door closers','total':'250.00','amount':250,
              'line_items':json.dumps([{'description':'Repair two door closers','quantity':1,'rate':250}]),
              'pricing_required':False,
              'requires_number_assignment':False}
    (folder/'estimates_invoices.json').write_text(json.dumps([document]))
    admin=SimpleNamespace(state=SimpleNamespace(auth_user={'id':'admin'}, auth_role='office_admin'),
                          session={'active_platform':platform},
                          app=SimpleNamespace(state=SimpleNamespace(data_dir=tmp_path)))
    public=SimpleNamespace(state=SimpleNamespace(auth_user=None,auth_role=None),
                           session={}, app=admin.app)
    return admin,public,folder


def test_retired_workspace_links_cannot_be_used(tmp_path):
    # Simulate a link issued before retirement without bypassing any access guards.
    admin,public,live=setup(tmp_path)
    link=acceptance.issue(admin,'sdc','estimate-1')
    archived,_,folder=setup(tmp_path,'doorks')
    original=live/'estimate_acceptance_links.json'
    rows=json.loads(original.read_text())
    rows[0]['platform']='doorks'
    (folder/'estimate_acceptance_links.json').write_text(json.dumps(rows))
    original.unlink()
    before={p.name:p.read_bytes() for p in folder.iterdir()}
    with pytest.raises(HTTPException) as exc:
        acceptance.issue(archived,'doorks','estimate-1')
    assert exc.value.status_code==410
    with pytest.raises(HTTPException) as exc:
        acceptance.inspect(public,link['token'])
    assert exc.value.status_code==404
    with pytest.raises(HTTPException) as exc:
        acceptance.accept(public,link['token'],'Taylor Customer')
    assert exc.value.status_code==404
    assert {p.name:p.read_bytes() for p in folder.iterdir()}==before


def test_customer_accept_updates_document_once(tmp_path):
    platform='sdc'
    admin,public,folder=setup(tmp_path,platform)
    link=acceptance.issue(admin,platform,'estimate-1')
    assert link['sent'] is False
    assert len(link['token']) >= 40
    stored=(folder/'estimate_acceptance_links.json').read_text()
    assert link['token'] not in stored
    assert acceptance.inspect(public,link['token'])['status']=='Awaiting acceptance'
    outcome=acceptance.accept(public,link['token'],'Taylor Customer')
    assert outcome['accepted'] is True
    saved=json.loads((folder/'estimates_invoices.json').read_text())[0]
    assert saved['status']=='Approved' and saved['accepted_by']=='Taylor Customer'
    history=acceptance.history(admin,platform,'estimate-1')
    assert history[0]['state']=='accepted'
    with pytest.raises(HTTPException) as e:
        acceptance.accept(public,link['token'],'Another Person')
    assert e.value.status_code==410


@pytest.mark.parametrize('fields', [
    {'amount': 269.375},
    {'total': '269.38'},
    {'amount': 269.375, 'total': '269.38'},
])
def test_customer_page_and_pdf_share_the_reviewed_tax_inclusive_total(tmp_path, fields):
    admin, public, folder = setup(tmp_path)
    path = folder / 'estimates_invoices.json'
    record = json.loads(path.read_text())[0]
    record.pop('total')
    record.pop('amount')
    record.update(fields, tax_rate=7.75, tax_amount=19.375)
    path.write_text(json.dumps([record]))
    token = acceptance.issue(admin, 'sdc', 'estimate-1')['token']
    assert acceptance.inspect(public, token)['total'] == '269.38'
    pdf = PdfReader(BytesIO(acceptance.document_pdf(public, token)))
    assert 'TOTAL: $269.38' in pdf.pages[0].extract_text()


def test_old_link_rounds_fractional_cents_and_rejects_a_changed_price(tmp_path):
    admin, public, folder = setup(tmp_path)
    path = folder / 'estimates_invoices.json'
    docs = json.loads(path.read_text())
    docs[0].update(amount=269.375, total='269.375', tax_rate=7.75, tax_amount=19.375)
    path.write_text(json.dumps(docs))
    token = acceptance.issue(admin, 'sdc', 'estimate-1')['token']
    ledger = folder / 'estimate_acceptance_links.json'
    rows = json.loads(ledger.read_text())
    rows[0]['total'] = '269.375'
    ledger.write_text(json.dumps(rows))
    assert acceptance.inspect(public, token)['total'] == '269.38'
    rows[0]['total'] = '269.39'
    ledger.write_text(json.dumps(rows))
    with pytest.raises(HTTPException) as exc:
        acceptance.accept(public, token, 'Taylor Customer')
    assert exc.value.status_code == 409
    assert json.loads(path.read_text())[0]['status'] == 'Sent'


def test_declines_stale_document_and_allows_reissue_after_revocation(tmp_path):
    admin,public,folder=setup(tmp_path)
    link=acceptance.issue(admin,'sdc','estimate-1')
    with pytest.raises(HTTPException):
        acceptance.issue(admin,'sdc','estimate-1')
    record=json.loads((folder/'estimates_invoices.json').read_text())
    record[0]['total']='450'
    (folder/'estimates_invoices.json').write_text(json.dumps(record))
    with pytest.raises(HTTPException) as e:
        acceptance.accept(public,link['token'],'Taylor Customer')
    assert e.value.status_code==409
    assert json.loads((folder/'estimates_invoices.json').read_text())[0]['status']=='Sent'
    acceptance.revoke(admin,'sdc',link['link_id'])
    with pytest.raises(HTTPException) as e:
        acceptance.inspect(public,link['token'])
    assert e.value.status_code==410
    # A changed total must reconcile to the line items before a new link can be issued.
    with pytest.raises(HTTPException) as exc:
        acceptance.issue(admin,'sdc','estimate-1')
    assert exc.value.status_code==409
    items=json.loads(record[0]['line_items'])
    items[0]['rate']=425
    # The active editor submits reviewed lines plus amount, without a separate total.
    payload=workspaces.Record(data={'amount':425,'line_items':json.dumps(items)})
    saved=workspaces.update('sdc','estimates_invoices','estimate-1',payload,admin)['item']
    assert saved['total']==saved['amount']==425
    new=acceptance.issue(admin,'sdc','estimate-1')
    assert new['token']!=link['token']
    assert acceptance.inspect(public,new['token'])['total']=='425.00'


def test_workspace_and_unsent_guards(tmp_path):
    admin,public,folder=setup(tmp_path)
    admin.session['active_platform']='pds'
    with pytest.raises(HTTPException) as e: acceptance.issue(admin,'sdc','estimate-1')
    assert e.value.status_code==403
    admin.session['active_platform']='sdc'
    record=json.loads((folder/'estimates_invoices.json').read_text())
    record[0]['status']='Draft'
    (folder/'estimates_invoices.json').write_text(json.dumps(record))
    with pytest.raises(HTTPException) as e: acceptance.issue(admin,'sdc','estimate-1')
    assert e.value.status_code==409
    with pytest.raises(HTTPException) as e: acceptance.inspect(public,'not_a_valid_token')
    assert e.value.status_code==404


def test_expiry_and_review_flags(tmp_path):
    admin,public,folder=setup(tmp_path)
    link=acceptance.issue(admin,'sdc','estimate-1')
    path=folder/'estimate_acceptance_links.json'
    links=json.loads(path.read_text())
    links[0]['expires_at']='2020-01-01T00:00:00+00:00'
    path.write_text(json.dumps(links))
    with pytest.raises(HTTPException) as e: acceptance.accept(public,link['token'],'Taylor Customer')
    assert e.value.status_code==410
    acceptance.revoke(admin,'sdc',link['link_id'])
    record=json.loads((folder/'estimates_invoices.json').read_text())
    record[0]['pricing_required']=True
    (folder/'estimates_invoices.json').write_text(json.dumps(record))
    with pytest.raises(HTTPException) as e: acceptance.issue(admin,'sdc','estimate-1')
    assert e.value.status_code==409
