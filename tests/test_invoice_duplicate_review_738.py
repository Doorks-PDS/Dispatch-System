from xml.etree import ElementTree as ET

from test_pds_desktop_posting_640 import (begin, check_replies, client, close, desktop_status, poll, ready,
                                          respond, setup_post)


def test_same_price_different_jobs(client, ready):
    auth, number, url, payload=setup_post(client, ready,"invoice")
    assert client.post(url,json=payload).is_success
    def check(*candidates):
        ticket,_=begin(client,auth)
        replies=check_replies(poll(client,ticket))
        for txn,ref,memo in candidates:
            row=ET.SubElement(replies[0],"InvoiceRet")
            for key,val in dict(TxnID=txn,RefNumber=ref,Subtotal="100.00",SalesTaxTotal="7.75",Memo=memo).items():
                ET.SubElement(row,key).text=val
        return ticket,respond(client,ticket,replies)
    first=("txn-a","31500","")
    second=("txn-b","31501","")
    for candidates,txn in [([first],"txn-a"),([first,second],"txn-b")]:
        ticket,progress=check(*candidates)
        assert progress=="100" and poll(client,ticket) is None
        close(client,ticket)
        entry=desktop_status(client)["postings"]["invoice:"+number]
        assert entry["duplicate_candidate"]["txn"]==txn
        body=dict(post_id=entry["id"],txn=txn)
        assert client.post(url+"/other-invoice",json={**body,"txn":"wrong"}).status_code==409
        assert client.post(url+"/other-invoice",json=body).is_success
        assert client.post(url+"/other-invoice",json=body).status_code==409
    ticket,progress=check(first,second)
    assert progress=="95" and poll(client,ticket)[0].tag=="InvoiceAddRq"
    assert poll(client,ticket) is None


def test_local_receivables_before_desktop_link(client,ready):
    from test_pds_qbwc_621 import BASE
    docs=client.app.state.documents_store
    data=docs._load()
    row=data['items'][0]
    row.update(created_at='2026-12-01T09:00:00-08:00',date='2026-12-01',terms='Net 30')
    docs._save(data)
    def local():
        return [r for r in client.get(BASE+'/tracker').json()['invoices'] if r.get('local_receivable')]
    tracked,=local()
    assert tracked['number']==row['number'] and not tracked['qb_number']
    assert tracked['document_total']==107.75 and tracked['due']=='2026-12-31'
    row['created_at']='2026-12-01T07:59:59Z'
    docs._save(data)
    assert not local()
