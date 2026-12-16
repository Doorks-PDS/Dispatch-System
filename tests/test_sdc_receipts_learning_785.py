import asyncio
from datetime import date, timedelta
from types import SimpleNamespace

import pytest
from fastapi import HTTPException
from app.routers import document_vault as vault, doorks_storefront as storefront
from app.services import pds_inquiry_jobs, sdc_receipt_details as reader, sdc_spending, statement_review
from test_pds_conversation_615 import ctx
from test_sdc_atlas_inbox_772 import req
from test_statement_review_774 import upload
from test_amex_expenses_782 import HEADER

CHARGE=b'12/02/2026,Shop Supply,Sample Person,-12345,10.00,Shop Supply,Merchandise\n'
def facts(**extra):
    return dict(dict(vendor='Shop Supply',document_date='2026-12-02',card_last4='2345',amount='10.00',currency='USD',
        purchaser='Sample Person',city='Sample City',card_brand='Amex',sales_tax='.60',donation='.40',
        items=[dict(description='Bolts',quantity='2',amount='9.00',category='Hardware / Parts')],receipt_read_version=1),**extra)


@pytest.mark.parametrize('receipt_first',[True,False])
def test_two_way_links_and_office_totals(req,receipt_first):
    def receipt():return upload(req,'receipt','photo.jpg',b'fixture image',facts())
    if receipt_first:r=receipt()
    st=upload(req,'statement','card.csv',HEADER+CHARGE)
    if not receipt_first:r=receipt()
    original,idx=vault.paths(req,'sdc')
    assert receipt()['id']==r['id']
    assert (original/'attachments'/r['attachment']).read_bytes()==b'fixture image'
    assert r['receipt_read_status']=='Itemized'
    report=sdc_spending.overview(req,period='all')
    assert report['summary']['net']=='10.00' and report['receipt_categories']=={'Hardware / Parts':'9.00','Sales tax':'0.60','Donations / Round-ups':'0.40'}
    line,=statement_review.sdc_report(req,st['id'])['items']
    assert line['receipt_ids']==[r['id']]
    charge,=vault.sdc_evidence(r['id'],req)['charges']
    assert charge['statements']==[dict(id=st['id'],line=line['line'])]
    with pytest.raises(HTTPException) as err:
        sdc_spending.save_expense(req,dict(date='2026-12-02',amount='10',document_id=r['id']))
    assert err.value.status_code==409
    row,=report['items']
    sdc_spending.save_expense(req,dict(expense_scope='personal',category='Reviewed'),row['record_id'])
    assert sdc_spending.overview(req,period='all')['items'][0]['category']=='Reviewed'
    assert vault.sdc_evidence(r['id'],req)['charges'][0]['amount']=='10.00'


@pytest.mark.parametrize('flags',[dict(card_last4='8777'),dict(card_brand='Cash'),dict(split_tender=True),dict(card_brand='Visa'),dict(currency='CAD')])
def test_incompatible_tender(req,flags):
    st=upload(req,'statement','card.csv',HEADER+CHARGE)
    doc=upload(req,'receipt','photo.jpg',b'receipt',facts(**flags))
    assert not vault.sdc_evidence(doc['id'],req)['charges']
    assert not statement_review.sdc_report(req,st['id'])['items'][0]['receipt_ids']


def test_legacy_reread_keeps_original_and_manual_values(req,monkeypatch):
    doc=upload(req,'receipt','old.jpg',b'original',{'amount':'10.00'},'Manually corrected vendor')
    calls=[]
    async def read(name,data):
        calls.append(data);return reader.clean(facts())
    monkeypatch.setattr(reader,'extract',read)
    for _ in range(2):
        current=asyncio.run(vault.reread_receipt(doc['id'],req))['item']
    assert current['vendor']=='Manually corrected vendor' and calls==[b'original']
    assert current['receipt_read_status']=='Itemized' and current['extracted']['purchaser']=='Sample Person'
    req.session['active_platform']='pds'
    with pytest.raises(HTTPException) as e:asyncio.run(vault.reread_receipt(doc['id'],req))
    assert e.value.status_code==403


def test_mismatched_and_unreadable_lines_stay_visible():
    for extra in [dict(amount='11.00'),dict(items=[dict(description='Blurred',amount='')]),dict(items=[])]:
        assert not reader.allocations(reader.clean(facts(**extra)))
    data=reader.from_text('Vendor: Tools\nDate: 2026-12-02\nBolts 9.00\nSales tax 0.60\nRound-up 0.40\nTotal 10.00\nCard: Amex ending 2345')
    assert reader.allocations(data)=={'Other':'9.00','Sales tax':'0.60','Donations / Round-ups':'0.40'}
    assert data['card_last4']=='2345'


def test_purchasing_evidence_in_both_directions(req):
    from app.services import sdc_order_documents as orders, sdc_spending
    path=orders.workspace_path(req,'purchase_orders')
    sdc_spending.save_atomic(path,[dict(id='order1',po_number='PO-00123')])
    receipt=upload(req,'receipt','r.jpg',b'one',facts(po_number='PO-00123'))
    from io import BytesIO
    from fastapi import UploadFile
    packing=asyncio.run(vault.create('sdc',req,'packing_slip','Supply','SLIP-77','','PO-00123','','','{}','accounting',
                                     UploadFile(BytesIO(b'packing'),filename='packing.txt'),''))['item']
    assert {x['id'] for x in vault.purchase_evidence('order1',req)['items']}=={packing['id'],receipt['id']}
    result=vault.sdc_evidence(receipt['id'],req)
    assert result['po']['id']=='order1' and result['related'][0]['id']==packing['id']
    sdc_spending.save_atomic(path,[dict(id='order1',po_number='PO-00123'),dict(id='order2',po_number='PO-00123')])
    assert vault.sdc_evidence(receipt['id'],req)['po'] is None


@pytest.mark.parametrize('status,tentative,confirmed',[('Dispatch',False,False),('Scheduled',True,False),('Scheduled',False,True)])
def test_customer_date_requires_confirmed_visit(status,tentative,confirmed):
    future=(date.today()+timedelta(days=8)).isoformat()
    job=dict(id='j',job_number='S-99',customer='Example',date=future,status=status,assignment_tentative=tentative,calendar_queue_placed_date=future)
    request=SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(calendar_store=SimpleNamespace(list_jobs=lambda:[job]))))
    answer=pds_inquiry_jobs.reply(request,dict(kind='Schedule inquiry',job_number='S-99',job_id='j',reply_job_id='j'))
    assert ('on the schedule for' in answer)==confirmed


def test_learning_checkout_requires_approved_link_and_current_version(req):
    links=dict(AI101='https://buy.stripe.com/Example123',RSI='',TEAM='')
    for value in ('','https://unrelated.example/buy','https://buy.stripe.com.evil.example/abc','https://buy.stripe.com/test_example'):
        assert not storefront.valid_checkout(value)
    assert storefront.software_packages(req)['learning_packages'][0]['checkout_url']==''
    update=storefront.LearningLinks(revision=0,links=links)
    assert storefront.set_learning_links(update,req)['revision']==1
    assert storefront.learning_settings_view(req)['packages'][0]['checkout_url']==links['AI101']
    assert storefront.software_packages(req)['learning_packages'][0]['checkout_url']==''
    with pytest.raises(HTTPException) as e:storefront.set_learning_links(update,req)
    assert e.value.status_code==409
    req.session['active_platform']='pds'
    with pytest.raises(HTTPException) as e:storefront.learning_settings_view(req)
    assert e.value.status_code==403


@pytest.mark.parametrize('request_text',['Can we have someone out to take a look?', 'Could you send a technician by to inspect it?', 'Could someone come over and assess it?'])
def test_request_for_onsite_assessment(request_text):
    from app.routers import pds_moses_center as center
    msg=center.Input(sender='buyer@example.test',subject='Back entrance door',body='The back entrance latch sticks. '+request_text)
    row=center.classify(msg,'')
    assert (row['kind'],row['estimate_review'])==('Estimate request','site_visit')


def test_review_receipt_repairs_match_and_protects_manual_edits(req):
    doc=upload(req,'receipt','test.jpg',b'old receipt',facts(document_date='2022-12-02',purchaser='Cashier'))
    st=upload(req,'statement','card.csv',HEADER+CHARGE)
    assert not vault.sdc_evidence(doc['id'],req)['charges']
    review=vault.ReceiptCorrection(revision=doc['receipt_revision'],fields=facts(purchaser=''))
    corrected=vault.review_receipt(doc['id'],review,req)['item']
    assert corrected['receipt_verified'] and corrected['extracted']['purchaser']==''
    assert statement_review.sdc_report(req,st['id'])['items'][0]['receipt_ids']==[doc['id']]
    assert vault.sdc_evidence(doc['id'],req)['charges'][0]['statements'][0]['id']==st['id']
    reader.save_read(corrected,reader.clean(facts(purchaser='Other Person')))
    assert corrected['extracted']['purchaser']==''
    with pytest.raises(HTTPException) as stale:vault.review_receipt(doc['id'],review,req)
    assert stale.value.status_code==409
    req.session['active_platform']='pds'
    with pytest.raises(HTTPException) as wrong:vault.review_receipt(doc['id'],review,req)
    assert wrong.value.status_code==403


def test_photo_detail_crops_and_trading_name():
    from io import BytesIO
    from PIL import Image, ImageDraw
    image=Image.new('RGB',(2400,1600),'#614a31')
    ImageDraw.Draw(image).rectangle((50,580,2300,1020),fill='white')
    stream=BytesIO();image.save(stream,'JPEG')
    views=reader.photo_views(stream.getvalue(),{'type':'input_image'})
    assert len(views)==3
    tx=dict(issuer='American Express',vendor='Wal-Mart SupercenterExample XY',card_last4='1234',amount='10.50',date='2026-12-09')
    receipt=dict(vendor='Walmart WM Supercenter',card_last4='1234',amount='10.50',date='2026-12-09')
    assert statement_review.compatible(tx,receipt)
    assert not statement_review.compatible(tx,dict(receipt,card_last4='3456'))
