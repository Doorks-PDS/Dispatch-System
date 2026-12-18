from browser_quickbooks_batch_680 import ENV,SEED,FIXTURE_SERVER,run_fixture,sync_playwright,expect
MORE="""
from app.services import pds_native_purchase_orders as orders
session={}
orders.start(session)
orders.query(session)
root=ET.fromstring('<QBXML><QBXMLMsgsRs><PurchaseOrderQueryRs requestID="ap-1" statusCode="0"><PurchaseOrderRet><TxnID>fixture-po</TxnID><VendorRef><FullName>Widget Factory</FullName></VendorRef><TxnDate>2026-12-02</TxnDate><RefNumber>112233</RefNumber><TotalAmount>75</TotalAmount><PurchaseOrderLineRet><ItemRef><ListID>roller</ListID><FullName>Roller</FullName></ItemRef><Desc>Fixture roller</Desc><Quantity>3</Quantity><ReceivedQuantity>1</ReceivedQuantity></PurchaseOrderLineRet><PurchaseOrderLineRet><Desc>Please ship UPS ground</Desc></PurchaseOrderLineRet></PurchaseOrderRet></PurchaseOrderQueryRs></QBXMLMsgsRs></QBXML>')
orders.consume(req,record,session,root)
from app.services import pds_native_supplier_bills as bills
bills.start(session)
assert ET.fromstring(bills.query(session)).find('.//BillQueryRq') is not None
root=ET.fromstring('<QBXML><QBXMLMsgsRs><BillQueryRs requestID="bill-1" statusCode="0"><BillRet><TxnID>bill-fixture</TxnID><TxnDate>2026-12-02</TxnDate><RefNumber>B-012</RefNumber><VendorRef><FullName>Widget Factory</FullName></VendorRef><AmountDue>75</AmountDue><OpenAmount>20</OpenAmount><LinkedTxn><TxnType>PurchaseOrder</TxnType><TxnID>fixture-po</TxnID></LinkedTxn></BillRet></BillQueryRs></QBXMLMsgsRs></QBXML>')
bills.consume(req,record,session,root)
"""
def check(base,chrome,_):
 with sync_playwright() as pw:
  browser=pw.chromium.launch(executable_path=chrome,args=['--no-sandbox'])
  ctx=browser.new_context();api=ctx.request
  for path,data in [('login',dict(username='officeqa',password='localtest-only-662')),('login-pin',dict(pin='8341'))]:
   assert api.post(base+'/auth/'+path,data=data).ok
  assert api.get(base+'/pds-purchase-orders?payables=true').status==403
  p=ctx.new_page();p.goto(base+'/ui')
  p.locator('#navAccounting').evaluate('e=>e.click()')
  p.get_by_label('Office PIN').fill('1234')
  p.get_by_role('button',name='Unlock',exact=True).click()
  expect(p.get_by_label('Office PIN')).to_be_hidden()
  p.get_by_role('button',name='Accounts Payable',exact=False).last.click()
  row=p.locator('#apRows>.card').filter(has_text='Widget Factory')
  p.get_by_label('Report month').or_(p.get_by_label('Office PIN')).first.wait_for()
  if p.get_by_label('Office PIN').is_visible():
   p.get_by_label('Office PIN').fill('1234')
   p.get_by_role('button',name='Unlock',exact=True).click()
  month=p.get_by_label('Report month')
  expect(p.get_by_role('button',name='Month',exact=True)).to_have_attribute('aria-pressed','true')
  month.fill('2026-12');expect(row).to_contain_text('112233')
  period=p.get_by_role('group',name='Reporting period')
  period.get_by_text('Year',exact=True).click()
  p.get_by_label('Report year').fill('2025');p.get_by_label('Report year').press('Tab');expect(row).to_have_count(0)
  period.get_by_text('Custom',exact=True).click()
  p.get_by_label('Period start').fill('2026-12-02');p.get_by_label('Period end').fill('2026-12-02');expect(row).to_be_visible()
  period.get_by_text('All time',exact=True).click();expect(row).to_be_visible()
  p.get_by_role('button',name='Ordered PO value',exact=False).click()
  p.get_by_role('button',name='112233',exact=False).click()
  expect(p.locator('.drawer').last).to_contain_text('Fixture roller')
  p.locator('.drawer-close').last.click()
  p.get_by_label('Bill source').select_option('qb')
  data=api.post(base+'/accounting-ledger/pds/bills',data={'data':{'bill_number':'B-012','supplier':'Widget Factory','amount':'75','bill_date':'2026-12-02'}})
  assert data.ok,data.text()
  # Reenter Payables so the new local bill is available for reconciliation.
  p.locator('#apBack').click()
  p.get_by_role('button',name='Accounts Payable',exact=False).last.click()
  expect(p.get_by_label('Bill source')).to_have_value('combined')
  p.get_by_role('group',name='Reporting period').get_by_text('All time',exact=True).click()
  p.locator('summary').filter(has_text='Combined bills (1)').click()
  expect(p.get_by_role('button',name='Supplier balance due',exact=False)).to_contain_text('$20.00')
  expect(p.get_by_role('button',name='Widget Factory · B-012 · Partially paid · $20.00 · Doorks + QuickBooks')).to_be_visible()
  p.get_by_label('Bill source').select_option('qb')
  p.get_by_role('group',name='Reporting period').get_by_text('All time',exact=True).click()
  p.get_by_role('button',name='Supplier balance due',exact=False).click()
  p.get_by_role('button',name='Widget Factory · B-012 · $20.00').click()
  expect(p.locator('.drawer').last).to_contain_text('Partially paid')
  p.get_by_role('button',name='Link Doorks bill B-012').click()
  expect(p.locator('.drawer').last).to_contain_text('Linked Doorks bill B-012')
  layers=p.locator('.overlay:has(>.drawer)').evaluate_all('els=>els.map(el=>el.getBoundingClientRect().top)')
  assert len(layers)>=2 and min(layers)>0 and max(layers)-min(layers)<1,layers
  assert api.get(base+'/accounting-ledger/pds/desktop-supplier-bills').json()['items'][0]['local_id']
  p.get_by_role('button',name='Open PO 112233').click()
  expect(p.locator('.drawer').last).to_contain_text('Fixture roller')
  while p.locator('.drawer-close:visible').count():p.locator('.drawer-close:visible').last.click()
  row.get_by_role('button',name='View order details').click()
  ticket=p.locator('.drawer').last
  expect(ticket).to_contain_text('Quantity 3 · Received 1')
  expect(ticket).to_contain_text('Please ship UPS ground')
  expect(ticket.get_by_role('button',name='Catalog match')).to_have_count(1)
  p.locator('.drawer-close:visible').last.click()
  row.get_by_role('button',name='Enter supplier bill').click()
  form=p.locator('#mlForm')
  expect(form.locator('[name=po_number]')).to_have_value('112233')
  form.locator('[name=bill_number]').fill('B0001')
  form.locator('[name=amount]').fill('50')
  form.locator('button[type=submit]').click()
  expect(form).to_be_hidden()
  rows=api.get(base+'/accounting-ledger/pds/bills').json()['items']
  assert any(r['bill_number']=='B0001' and r['po_id'].startswith('qbpo-') for r in rows)
  assert not any(r['po_number']=='112233' for r in api.get(base+'/pds-purchase-orders').json()['items'])
  print('Verified PIN, imported PO ticket, line quantities, bill entry and persistent order link.')
  browser.close()
run_fixture(ENV+"os.environ['DOORKS_ACCOUNTING_PIN']='1234'\n"+FIXTURE_SERVER.replace('uvicorn.run',SEED+MORE+'\nuvicorn.run'),check)
