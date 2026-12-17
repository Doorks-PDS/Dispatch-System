import pytest
from app.services import pds_consumables as supplies, pds_shipment_tracking as tracking, pds_field_parts, pds_center_chat
from test_inbound_actions_798 import deliver, req, orders, actions, ctx
from test_pds_billing_board_725 import invoice, board
from test_mail_finance_776 import BILL
from types import SimpleNamespace


@pytest.mark.parametrize("text",["six screws used","(6x) screws","lube and shims","lubricant","two Dolphin connectors","wire materials","fasteners"])
def test_small(text):
    assert supplies.summary([text,text],True)['rate']==25


@pytest.mark.parametrize("text",["no screws","not used lube","screws and a closer","customer supplied shims","will need screws","screws $48","lubricant?"])
def test_no_charge(text):
    assert not supplies.summary([text],True)


@pytest.mark.parametrize("lines",[["100 screws"],["boxes of screws"],["ten shims","six screws"],["13 fasteners"]])
def test_bulk(lines):
    assert supplies.summary(lines,False)['rate'] is None


@pytest.mark.parametrize('kind',['invoice','estimate'])
def test_board(invoice,kind):
    req,job=invoice
    job={**job,'completion_forms':[dict(form_kind='completion',tech_notes='Used six screws.',parts_used='six screws; lube')],
         'recommendation_forms':[dict(parts_required='shims; screws',recommendations='Install new shims.')]}
    editor,issues=board.build(req,job,kind)
    parts=[i for i in editor['items'] if i['code']=='MISC']
    assert len(parts)==1 and parts[0]['rate']==25 and parts[0]['qty']==1
    assert any('one $25' in i for i in issues)
    assert not req.app.state.documents_store.list_indexed_documents()


def test_suggestion(invoice):
    request,_=invoice
    data=pds_field_parts.suggestions(request,'six screws used\nlube','invoice')
    assert len(data['groups'])==1 and data['groups'][0]['allowance']['rate']==25


def seed(req):
    req.session['active_platform']='pds'
    path,_=orders._paths(req)
    orders._write(path,[dict(id='one',po_number='PO-201',status='Ordered',job_id='job',supplier='Valley Lumber',supplier_id='v')])


@pytest.mark.parametrize('title,body,label',[('Order confirmation','Attached is your order confirmation.','Order confirmed'),
 ('Will call','All set for will call.','Ready for pickup')])
def test_automatic_ack(req,monkeypatch,title,body,label):
    seed(req)
    subject=title+' PO-201'
    for extra in [' Please confirm the size.', ' PO-202', ' on hold', ' Can you change the length?']:
        assert not deliver(req,monkeypatch,subject,body+extra).get('auto_notice')
    assert not deliver(req,monkeypatch,subject,body,auth='fail').get('auto_notice')
    row=deliver(req,monkeypatch,subject,body)
    assert row.get('auto_notice'),(row['kind'],row.get('auto_reason'),row['warnings'])
    job={'id':'job'}
    tracking.attach_to_jobs(req,[job])
    assert label in job['shipment_labels'][0]
    assert job['shipments']==[dict(po='PO-201',status=label)]
    if label=='Ready for pickup':
        p=SimpleNamespace(message="Moses, what's ready for pickup?",task_context=None,job_context=None)
        reply=pds_center_chat.handle(req,p)
        assert reply['read_only'] and 'PO-201' in reply['answer']
    actions.undo(req,row['id'],row['version'],'Test')
    job={'id':'job'}
    tracking.attach_to_jobs(req,[job])
    assert not job.get('shipment_labels')


def test_auto_bill(req,monkeypatch):
    seed(req)
    row=deliver(req,monkeypatch,'Supplier invoice PO-201',BILL)
    assert row.get('auto_filing',{}).get('collection')=='bills',(row['kind'],row.get('auto_reason'),row['warnings'])


def test_morning(req,monkeypatch):
    from app.routers import pds_moses_center as center
    from datetime import datetime,timezone,timedelta
    seed(req)
    class Clock(datetime):
        current=datetime(2026,12,14,16,10,tzinfo=timezone.utc)
        @classmethod
        def now(cls,tz=None):
            return cls.current.astimezone(tz)
    monkeypatch.setattr(center,'datetime',Clock)
    row=deliver(req,monkeypatch,'Order confirmation PO-201','Here is your order confirmation.')
    deliver(req,monkeypatch,'Order confirmation PO-201','Please confirm the requested change.')
    Clock.current+=timedelta(minutes=1)
    first=center.morning_review(req)
    assert first['completed']['groups']==[dict(label='Order confirmation',items=[dict(id=row['id'],title='PO-201 · Order confirmation PO-201')])]
    assert first['review_brief']['actions']
    assert center.morning_review(req)=={'show':False}
    Clock.current+=timedelta(days=1)
    row=deliver(req,monkeypatch,'Will call PO-201','All set for will call.')
    Clock.current+=timedelta(days=2)
    second=center.morning_review(req)
    assert [i['id'] for g in second['completed']['groups'] for i in g['items']]==[row['id']]
    Clock.current+=timedelta(days=1)
    assert 'completed' not in center.morning_review(req)


def test_vendor(req,monkeypatch):
    from app.services import moses_pds_po_sources_613 as vendors
    seed(req)
    monkeypatch.setattr(vendors,'_suppliers',lambda r:[dict(id='v',email='vendor@example.test'),dict(id='other',email='wrong@example.test')])
    def ack(sender):
        return deliver(req,monkeypatch,'Will call PO-201','All set for will call.',sender)
    assert not ack('wrong@example.test').get('auto_notice')
    assert ack('vendor@example.test')['order_id']=='one'


def test_atlas_summary(req):
    from app.services import sdc_mail_intake as atlas
    for message in ('Atlas, what needs my attention?', 'What got filed automatically?'):
        result=atlas.chat(req,SimpleNamespace(message=message))
        assert result['workspace']=='sdc' and result['read_only']
