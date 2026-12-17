"""Company-scoped Desktop matches, prior unlinks, and successful receipt reuse."""
from types import SimpleNamespace
from xml.etree import ElementTree as ET

import pytest
from app.services import pds_desktop_directory as directory
from app.services import pds_desktop_items as items
from app.services import pds_desktop_posting as posting
from test_pds_desktop_matching_639 import BASE, catalog, client, ready


def test_hub_links_exact_payer_once_and_respects_unlink(client,ready):
    auth, local = ready
    run = catalog(client,auth)
    def preview():
        return client.get('/pds-quickbooks/invoices').json()['invoices'][0]
    # Same name with different contacts is not enough.
    assert 'matched_list_id' not in preview()
    client.app.state.crm_store.update_customer(local['id'], {'email':'office@example.test'})
    assert preview()['matched_list_id']=='cu1'
    path = BASE+'/directory/customers'
    assert client.get(path,params={'local':local['id']}).json()['linked_id']=='cu1'
    assert client.post(path+'/unlink',json=dict(local=local['id'],remote='cu1',run=run)).is_success
    assert 'matched_list_id' not in preview()
    assert catalog(client,auth)!=run
    assert 'matched_list_id' not in preview()


@pytest.fixture
def paired(tmp_path):
    request = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(data_dir=tmp_path)))
    record = dict(username='desk', file='Demo.QBW', company='Demo', verified_at='today')
    scope = directory.company_scope(record)
    record['directory'] = dict(run='directory',company=scope)
    def remote(entity,ident,name):
        return ET.fromstring(f'<{entity}><ListID>{ident}</ListID><FullName>{name}</FullName>'
                             f'<TaxRate>7.750</TaxRate></{entity}>')
    items.save_page(request,record,{'run':'r'},[
        remote('ItemSalesTaxRet','tax','Sales Tax'),
        remote('ItemSalesTaxRet','district','District'),
        remote('ItemNonInventoryRet','a','Closers:DC-01'),
        remote('ItemNonInventoryRet','b','DC-02'),
        remote('ItemServiceRet','c','Service'),
        remote('ItemNonInventoryRet','d','Commercial:DC-03'),
        remote('ItemNonInventoryRet','e','Residential:DC-03'),
        remote('ItemNonInventoryRet','f','DC-04'),
    ],0)
    with directory.connection(request) as db:
        yield request,record,db,scope


def test_catalog_ambiguity_exact_types_and_existing_link(paired):
    req,record,db,scope=paired
    def part(ident,number,kind='part'):
        return dict(id=ident,part_number=number,item_type=kind)
    rows=[part('1','dc-01'),part('2','DC-02'),part('3','DC-02'),part('4','Service'),
          part('5','DC-03'),part('6','DC-04')]
    db.execute("INSERT INTO links VALUES (?,?,?,?,?,?)",(scope,'parts','elsewhere','f','office','today'))
    assert directory.auto_link_exact(req,db,record,'parts',rows)=={'1':'a'}
    assert directory.auto_link_exact(req,db,record,'parts',rows)=={}
    incompatible = [dict(local_id='4',code='Service',source_type='part'),
                    dict(local_id='6',code='DC-04',source_type='part')]
    items.suggestions(db,record,dict(items={}), 'supplier_po',incompatible)
    assert all(not row['match'] and row['ambiguous'] for row in incompatible)
    rows[3]['item_type']='service'
    assert directory.auto_link_exact(req,db,record,'parts',rows)=={'4':'c'}
    lines=[dict(local_id='1',code='DC-01')]
    items.suggestions(db,record,dict(items={}), 'supplier_po',lines)
    assert lines[0]['match']['id']=='a'
    assert not directory.auto_link_exact(req,db,dict(record,company='Other'),'parts',rows)


def test_identity_requires_one_to_one_active_targets(paired):
    import json
    req,record,db,scope=paired
    for no,name in enumerate(['One Inc','Shared','Duplicate','Duplicate','Pending','Similar, Inc','Good','Another']):
        row=dict(name=name,id=str(no),phone='555-0123')
        db.execute("INSERT INTO names VALUES (?,?,?,?,?)",('directory','Vendor',row['id'],name,json.dumps(row)))
    rows=[dict(id='s'+str(i),name=n) for i,n in enumerate(
        ['One Inc','Shared','Duplicate','Pending','Similar Inc',' good ','Another','Another'])]
    rows[0]['phone']='555-0100'
    db.execute("INSERT INTO links VALUES (?,?,?,?,?,?)",(scope,'suppliers','manual','1','office','today'))
    record['master_queue']={'p':dict(scope=scope,kind='suppliers',local='s3',state='issued')}
    assert directory.auto_link_exact(req,db,record,'suppliers',rows)=={'s5':'6'}


def test_independent_receipts_reuse_terms_codes_standard_and_block_conflicts(paired):
    _,record,db,scope=paired
    def posted(payer,taxable,**overrides):
        values=dict(site='12 Main',tax_rate='7.750',terms='30 Days',source_terms='Net 30',
                    lines=[dict(taxable=taxable)],taxable_code='Tax',exempt_code='Non')
        values.update(overrides)
        return dict(state='created',txn='t',reference='R',scope=scope,kind='invoice',
                    check=dict(party=payer),values=values,
                    ids=dict(tax_item='tax',taxable_code='tc',exempt_code='nc',terms='n30'))
    first=posted('A',True)
    second=posted('B',False)
    ledger=dict(items=dict(a=first,b=second))
    check=dict(party='C')
    values=dict(terms='Net-30',site='New site',tax_rate='7.75',
                lines=[dict(taxable=t,match={'verified_code':True,'id':str(t)}) for t in (True,False)])
    def saved():
        return posting.saved_settings(db,record,ledger,'invoice',check,values)
    assert saved()==dict(terms='30 Days',taxable_code='Tax',exempt_code='Non',tax_item_id='tax',tax_item='Sales Tax')
    fields,expected=posting.learned_settings(db,record,ledger,'invoice',check,values)
    assert expected==dict(terms='n30',exempt_code='nc',taxable_code='tc')
    values['lines'][0]['match']=None
    assert saved() is None
    assert posting.learned_settings(db,record,ledger,'invoice',check,values)[0]==fields
    values['lines'][0]['match']={'verified_code':True,'id':'item'}
    first['ids']['tax_item']='district'
    assert saved() is None
    check['party']='A'
    values['site']='12 Main'
    assert saved()['tax_item_id']=='district'
    first['state']='queued'
    assert saved() is None
    first['state']='created'
    first['scope']='other'
    assert saved() is None
    first['scope']=scope
    ledger['items']['c']=posted('A',False,terms='Another mapping')
    assert saved() is None
    ledger['items'].pop('c')
    values['tax_rate']='7.76'
    assert saved() is None


def test_no_shared_payer_cross_learning(paired):
    _,record,db,scope=paired
    for local in ('one','two'):
        db.execute("INSERT INTO links VALUES (?,?,?,?,?,?)",(scope,'customers',local,'p','office','today'))
    def check(local):
        return dict(party='p',document_refs=dict(local_customer=local))
    values=dict(terms='Net 15',lines=[dict(taxable=False,match={'verified_code':True,'id':'item'})])
    ledger=dict(items=dict(old=dict(state='created',txn='t',reference='r',scope=scope,kind='invoice',
                                    check=check('one'),values=dict(values,exempt_code='Non'))))
    assert posting.saved_settings(db,record,ledger,'invoice',check('one'),values)
    assert not posting.saved_settings(db,record,ledger,'invoice',check('two'),values)


def test_account_examples_are_complete_active_and_company_scoped(paired):
    req,record,_,scope=paired
    def entry(ident,income='Parts',expense='Cost of Goods Sold:Materials',active='true',tag='ItemNonInventoryRet'):
        return ET.fromstring(f'<{tag}><ListID>{ident}</ListID><FullName>Item-{ident}</FullName>'
            f'<IsActive>{active}</IsActive><SalesAndPurchase><IncomeAccountRef><FullName>{income}</FullName>'
            f'</IncomeAccountRef><ExpenseAccountRef><FullName>{expense}</FullName></ExpenseAccountRef>'
            f'</SalesAndPurchase></{tag}>')
    session=dict(run='new')
    for _ in range(2):
        items.save_page(req,record,session,[entry(1),entry(2),entry(3,'Other','Outside')],1)
        assert items.status(record)['account_examples']==[]
    items.save_page(req,record,session,[entry(4),entry(5,active='0'),entry(6,active='false'),
        entry(7,tag='ItemServiceRet'),entry(8,expense='')],0)
    assert items.status(record)['account_examples']==[
        dict(income='Parts',expense='Cost of Goods Sold:Materials',count=3),
        dict(income='Other',expense='Outside',count=1)]
    assert 'account_examples' not in items.status(dict(record,company='Different'))
    items.save_page(req,record,dict(run='bounded'),[entry(i,income=f'Income {i}') for i in range(50)],0)
    assert len(items.status(record)['account_examples'])==40
