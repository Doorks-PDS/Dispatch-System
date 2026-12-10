from datetime import datetime, timezone
from types import SimpleNamespace

from app.services import pds_desktop_directory as directory, pds_desktop_references as refs
from app.services import pds_quickbooks_numbering as numbering, pds_native_receivables as ar
from app.services import pds_native_purchase_orders as po, pds_invoice_tracker as tracker


def test_complete_pages_drive_linked_values_and_missing_review(tmp_path,monkeypatch):
    req=SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(data_dir=tmp_path)))
    record=dict(username='fixture',file='fixture.qbw',company='Fixture')
    scope=directory.company_scope(record)
    monkeypatch.setattr(refs,'profile',lambda _:record)
    monkeypatch.setattr(refs,'receipts',lambda *_:{'invoice:JS1':{'txn':'i'},'supplier_po:PO-1':{'txn':'p'}})
    monkeypatch.setattr(numbering,'_references',lambda _: {})
    local=dict(id='local',po_number='PO-1',total=100)
    def order():return po.payable_orders(req,[local],include_external=False)[0]
    def invoice():return ar.linked_amounts(req,record)['JS1']
    for run,cost in [('first','100'),('freight','115')]:
        ar.store_page(po.location(req),scope,run,1,[dict(txn='p',po_number='42',total=cost,lines=[{'amount':cost}])],0)
        ar.store_page(ar.location(req),scope,run,1,[dict(txn='i',total=cost,balance=cost,qb_number='35')],0)
        assert order()['desktop_order']['total']==invoice()['total']==cost
    ar.store_page(ar.location(req),scope,'void',1,[dict(txn='i',total='0',balance='0',qb_number='35')],1)
    assert invoice()['total']=='115'
    ar.store_page(ar.location(req),scope,'void',2,[],0)
    monkeypatch.setattr(tracker,'details',lambda *_:({'balance':'115','closed':False,'payment_url':'example'},'today'))
    now=datetime.now(timezone.utc)
    def evaluate():
        return tracker.evaluate(req,record,'JS1',[],{},now,{}, {'JS1':{'desktop_header':invoice()}},{})
    row,day=evaluate()
    assert row['closed'] and row['document_total']=='0' and not day and 'payment_url' not in row
    for path in [ar.location(req),po.location(req)]:ar.store_page(path,scope,'empty',1,[],0)
    assert invoice()['missing'] and order()['desktop_order_missing']
    assert evaluate()[0]['balance'] is None and evaluate()[1] is None
    assert local['total']==100


def test_atlas_ordinal_correction_stays_in_review():
    from app.services import atlas_workflow_review as workflow
    req=SimpleNamespace(app=SimpleNamespace(url_path_for=lambda *args,**kwargs:'/fixture'))
    turns=[dict(role='user',content='PDS workflow'),dict(role='assistant',content=workflow.PLAN),
           dict(role='assistant',content='Dispatch · installed workflow')]
    for text,expected in [('actually the second one instead','separate confirmation'),('try the third step','incoming quantities')]:
        assert expected in workflow.review(req,SimpleNamespace(message=text,saved_thread='fixture',history=turns))
