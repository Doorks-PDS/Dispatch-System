"""A ticket can link by a separately selected Desktop identity across two spellings."""
import pytest
from app.services.calendar_store import CalendarStore
from test_pds_desktop_matching_639 import (
    BASE, DAY, accept, begin, client, close, element, ready, response, send
)


@pytest.fixture
def case(client, ready, tmp_path):
    auth, _ = ready
    crm = client.app.state.crm_store
    account = crm.create_customer({'company_name': 'The Cheesecake Factory'})
    calendar = client.app.state.calendar_store = CalendarStore(tmp_path)
    job = calendar.create_job(dict(kind='dispatch', customer=account['company_name'],
                                   date=DAY, address='Local test site', customer_id=account['id']))
    url = BASE+'/lead-customer/'+job['id']
    office = {'office-role':'office'}
    assert client.get(url+'/directory', headers=office).json()['run'] == ''
    assert client.post(url+'/directory/read', json={'confirm':True}, headers=office).is_success
    ticket, _ = begin(client, auth)
    rs = response(send(client, ticket), iteratorRemainingCount='0')
    for lid, name in [('cc1','Cheese Cake Factory'), ('cc2','Cheese Cake Factory West'),
                      ('other','Unrelated Holdings'), ('child','Cheese Cake Factory:Old Site')]:
        element(rs, 'CustomerRet', dict(ListID=lid, FullName=name, IsActive='true',
                                        BillAddress={'Addr1':lid+' Sample Street'}))
    assert accept(client,ticket,rs) == '50'
    assert accept(client,ticket,response(send(client,ticket),iteratorRemainingCount='0')) == '100'
    close(client,ticket)
    return url, account, auth


def selection(client, url, account, remote='cc1'):
    result=client.get(url+'/directory',params={'term':'factory'}).json()
    return dict(revision=client.get(url).json()['revision'], customer_id=account['id'], create=False,
                account_name=account['company_name'], qb_name='Cheese Cake Factory',
                desktop_id=remote, directory_run=result['run'],confirm=True)


@pytest.mark.parametrize('query',['The Cheesecake Factory','cheese cake factory','cheesecake','The CHEESE-CAKE','Factory'])
def test_each_spelling_searches_both_ticket_and_hub(client, case, query):
    url, account, _ = case
    for endpoint, params in [(url+'/directory',{}),(BASE+'/directory/customers',{'local':account['id']})]:
        data = client.get(endpoint,params={**params,'term':query}).json()
        assert [r['id'] for r in data['items']] == ['cc1','cc2']
        assert data['items'][0]['address'] == 'cc1 Sample Street'
    assert any(row['id']==account['id'] for row in client.get(BASE+'/directory/customers',
               params={'term':'Cheese Cake Factory'}).json()['items'])


def test_manual_search_select_retry_and_no_add_request(client, case):
    url, account, auth = case
    assert client.get(url+'/directory',params={'term':'unrelated'}).json()['items'][0]['id']=='other'
    payload=selection(client,url,account,'other')
    for _ in range(2):
        linked=client.post(url,json=payload,headers={'office-role':'office'})
        assert linked.is_success and linked.json()['status']=='linked', linked.text
    assert client.get(url).json()['linked']
    assert client.get(BASE+'/directory/customers',params={'local':account['id']}).json()['linked_id']=='other'
    ticket,progress=begin(client,auth)
    assert progress=='100'
    close(client,ticket)


def test_unbound_lead_local_create_remote_link(client,case):
    _,_,auth=case
    cal=client.app.state.calendar_store
    lead=cal.create_job(dict(kind='sales_lead',date=DAY,customer='New Local Name'))
    url=BASE+'/lead-customer/'+lead['id']
    p=selection(client,url,dict(id='',company_name='New Local Name'))
    p['create']=True
    first=client.post(url,json=p)
    assert first.is_success, first.text
    assert client.post(url,json=p).json()==first.json()
    assert first.json()['status']=='linked'
    assert cal.get_job(lead['id'])['customer_id']==first.json()['customer_id']
    ticket,progress=begin(client,auth)
    assert progress=='100'
    close(client,ticket)


def test_conflicting_link_and_stale_or_invalid_record_do_not_change_ticket(client,case):
    url,account,_=case
    p=selection(client,url,account)
    for change in [dict(directory_run='a'*32),dict(desktop_id='child'),dict(desktop_id='bad')]:
        assert client.post(url,json={**p,**change}).status_code==409
    assert client.post(url,json=p).is_success
    conflicting=selection(client,url,account,'cc2')
    assert client.post(url,json=conflicting).status_code==409
    cal=client.app.state.calendar_store
    lead=cal.create_job(dict(kind='sales_lead',date=DAY,customer='Another Local Name'))
    second=BASE+'/lead-customer/'+lead['id']
    duplicate=selection(client,second,dict(id='',company_name='Another Local Name'))
    assert client.post(second,json={**duplicate,'create':True}).status_code==409
    assert not cal.get_job(lead['id']).get('customer_id')
    assert not any(r['company_name']=='Another Local Name' for r in client.app.state.crm_store.list_customers())


def test_ticket_roster_access_and_customer_queue_replaced_before_transmission(client,case):
    url,account,auth=case
    p=selection(client,url,account)
    for role in ['tech','lead','hybrid']:
        headers={'office-role':role}
        assert client.get(url+'/directory',headers=headers).status_code==403
        assert client.post(url+'/directory/read',json={'confirm':True},headers=headers).status_code==403
        assert client.post(url,json=p,headers=headers).status_code==403
    assert client.get(url+'/directory',headers={'workspace':'sdc'}).status_code==403
    new={k:v for k,v in p.items() if k not in ('desktop_id','directory_run')}
    new['qb_name']='Unique new billing identity'
    assert client.post(url,json=new).json()['status']=='needs_match'
    # A local setup queued before a subsequent Desktop refresh can be replaced by an explicit link.
    from app.services import pds_desktop_directory as directory
    from types import SimpleNamespace
    with directory.connection(SimpleNamespace(app=client.app)) as db:
        db.execute("UPDATE names SET data=json_set(data,'$.name','Other') WHERE id='cc1'")
    new['qb_name']='Fresh temporary setup'
    assert client.post(url,json=new).json()['status']=='queued'
    with directory.connection(SimpleNamespace(app=client.app)) as db:
        db.execute("UPDATE names SET data=json_set(data,'$.name','Cheese Cake Factory') WHERE id='cc1'")
    assert client.post(url,json=p).json()['status']=='linked'
    ticket,progress=begin(client,auth)
    assert progress=='100'
    close(client,ticket)


def test_second_job_reuses_confirmed_account_without_rewriting_site(client,case):
    url,account,_=case
    assert client.post(url,json=selection(client,url,account)).is_success
    store=client.app.state.calendar_store
    second=store.create_job(dict(kind="dispatch",date=DAY,customer=account["company_name"],address="Second test site"))
    read=lambda:client.get(BASE+'/lead-customer/'+second["id"]).json()
    assert read()["linked"] and read()["customer_id"]==account["id"] and read()["address"]=="Second test site"
    assert not store.get_job(second["id"]).get("customer_id")
    other=client.app.state.crm_store.create_customer({"company_name":"Another test company"})
    store.update_job(second["id"],{"customer_id":other["id"]})
    assert read()["customer_id"]==other["id"] and not read()["linked"]
