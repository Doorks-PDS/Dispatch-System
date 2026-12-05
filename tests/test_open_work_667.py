from types import SimpleNamespace
import pytest
from fastapi import HTTPException
from app.routers import pds_calendar_queue as queue
from app.services.pds_open_work_value import native_total
from test_moses_office_662 import desk,ctx


def test_rank_before_paging_and_reopen(desk):
    request,_=desk
    store=request.app.state.calendar_store
    def job(name, kind='dispatch',status='Dispatch'):
        return store.create_job(dict(customer=name,date='2026-12-10',kind=kind,status=status))
    old,low,high=job('Older'),job('Low'),job('High')
    parts=job('Parts',status='Parts on Order')
    lead=job('Lead','sales_lead','Sales Lead')
    docs=[dict(type='estimate',job_id=j['id'],items=[dict(qty=2,rate=rate,taxable=True)],tax_rate=8,number=num)
          for j,rate,num in [(low,25,'RE01'),(high,500,'RE02'),(parts,80,'RE03')]]
    request.app.state.documents_store=SimpleNamespace(list_indexed_documents=lambda:docs)
    def page(kind=None,offset=0,limit=50):
        return queue.listing(request,'',kind,offset,limit)['items']
    assert page(limit=1)[0]['id']==high['id']
    assert page('dispatch')[0]['estimate_total']==1080
    assert [x['id'] for x in page('dispatch')]==[high['id'],low['id'],old['id']]
    assert page('parts_on_order')[0]['estimate_total']==172.8
    assert 'estimate_total' not in page('sales_lead')[0]
    assert queue.reopen(parts['id'],request)['status']=='Dispatch'
    assert store.get_job(parts['id'])['date']==parts['date']
    assert parts['id'] in {r['id'] for r in page('dispatch')}
    for role in ('tech','lead','hybrid'):
        request.state.auth_role=role
        with pytest.raises(HTTPException) as err:page()
        assert err.value.status_code==403


def test_unknown_and_zero_values():
    assert native_total(dict(items=[dict(qty=1,rate=0)],tax_rate=0))==0
    assert native_total(dict(items=[dict(qty=1)],tax_rate=0)) is None


def test_uploaded_estimate_uses_printed_total_and_exact_site(desk):
    from reportlab.pdfgen.canvas import Canvas
    from app.routers import document_vault
    request,_=desk
    store=request.app.state.calendar_store
    sites=[store.create_job(dict(customer='Shared customer',address=address,date='2026-12-10'))
           for address in ('111 First St','222 Second St')]
    request.app.state.documents_store=SimpleNamespace(list_indexed_documents=lambda:[])
    folder,index=document_vault.paths(request,'pds')
    files=folder/'attachments'
    files.mkdir(exist_ok=True)
    pdf=Canvas(str(files/'estimate.pdf'))
    for y,line in [(640,'Subtotal $100.00'),(620,'Sales tax $8.00'),(600,'Total $108.00')]:
        pdf.drawString(40,y,line)
    pdf.save()
    metadata=dict(id='external-fixture',document_type='estimate',library_scope='business',source='external',
                  job_number=sites[1]['job_number'],document_number='QB501',attachment='estimate.pdf')
    document_vault.write(index,[metadata])
    rows=queue.listing(request,'','dispatch',0,5)['items']
    assert rows[0]['id']==sites[1]['id'] and rows[0]['estimate_total']==108
    assert rows[0]['estimate_sources']==[{'number':'QB501','url':'/document-vault/pds/external-fixture/file?inline=true'}]
    assert 'estimate_total' not in rows[1]
