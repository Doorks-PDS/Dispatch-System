"""One approval can queue an unchanged document behind an identified Desktop item."""
import pytest
from test_office_revision_692 import client, ready, read_empty_items, setup_post, begin, close, accept, checks, poll, respond, response, element
from test_pds_desktop_posting_640 import check_replies, DAY, desktop_status


def pending_item(client,ready,kind):
    auth,number,url,body=setup_post(client,ready,kind)
    read_empty_items(client,auth)
    review=client.get(url).json()
    request=dict(token=review['token'],item_run=review['item_catalog']['run'],index=0,item_type='part',
                 name='New Fixture',income_account='Sales',expense_account='COGS',confirm=True,include_receipt=True)
    receipt=client.post(url+'/create-item',json=request).json()
    assert receipt['status']=='queued'
    assert client.post(url+'/create-item',json=request).json()==receipt
    assert client.get(url).json()['lines'][0]['master_request']==receipt['request_id']
    body.update(master_requests=[receipt['request_id']],items=[receipt['name']],item_ids=[''],item_run=request['item_run'])
    return auth,number,url,body


@pytest.mark.parametrize('kind,entity,party,remote',[('supplier_po','PurchaseOrder','VendorRef','v1'),('invoice','Invoice','CustomerRef','cu1')])
def test_create_then_post(client,ready,kind,entity,party,remote):
    auth,number,url,body=pending_item(client,ready,kind)
    key=kind+':'+number
    for bad in [dict(master_requests=['bogus']),dict(items=['Wrong item']),dict(item_ids=['wrong'])]:
        assert client.post(url,json=body|bad).status_code==409
    assert client.post(url,json=body).is_success
    assert client.post(url,json=body).status_code==409
    assert desktop_status(client)['postings'][key]['waiting_items']==['New Fixture']
    ticket,_=begin(client,auth)
    assert respond(client,ticket,checks(poll(client,ticket)))=='80'
    add,=poll(client,ticket)
    assert add.tag=='ItemNonInventoryAddRq'
    rs=response(add,statusSeverity='Info')
    element(rs,'ItemNonInventoryRet',dict(Name='New Fixture',ListID='hardware',IsActive='true'))
    assert accept(client,ticket,rs)=='90'
    queries=poll(client,ticket)
    assert queries[0].tag==entity+'QueryRq'
    assert respond(client,ticket,check_replies(queries))=='95'
    write,=poll(client,ticket)
    assert write.findtext(entity+'Add/'+entity+'LineAdd/ItemRef/ListID')=='hardware'
    assert poll(client,ticket) is None
    rs=response(write,statusSeverity='Info')
    fields=dict(TxnDate=DAY,TxnID='unique-id',RefNumber='12345',**{party:{'ListID':remote}})
    fields.update(dict(Subtotal='100.00',SalesTaxTotal='7.75') if kind=='invoice' else dict(TotalAmount='490.00'))
    element(rs,entity+'Ret',fields)
    assert accept(client,ticket,rs)=='100'
    close(client,ticket)
    assert desktop_status(client)['postings'][key]['reference']=='12345'


def test_rejected_account_blocks_po(client,ready):
    auth,number,url,body=pending_item(client,ready,'supplier_po')
    assert client.post(url,json=body).is_success
    ticket,_=begin(client,auth)
    respond(client,ticket,checks(poll(client,ticket),bad_account=True))
    assert not poll(client,ticket)
    close(client,ticket)
    state=desktop_status(client)['postings']['supplier_po:'+number]
    assert state['state']=='blocked' and 'New Fixture' in state['message']
