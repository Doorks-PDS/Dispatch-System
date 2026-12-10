import secrets
from browser_quickbooks_batch_680 import ENV,SEED,FIXTURE_SERVER,run_fixture,sync_playwright,expect
pin=lambda: str(100000+secrets.randbelow(900000))
account_pin,report_pin,login_pin=pin(),pin(),pin()
password=secrets.token_urlsafe(18)
MORE="""
from app.services import pds_native_estimates as estimates, pds_native_receivables as ar
ar.store_page(ar.location(req),scope,"invoice-run",1,[dict(txn="taxfixture",qb_number="5000",invoice_date="2026-12-02",total="107.75",tax="7.75",balance="107.75",customer="Imported Fixture Co",ship_city="Vista",ship_address="100 Sample Way, Vista, CA",jobsite="100 Sample Way, Vista, CA",due="2027-01-01")],0)
session={}
estimates.start(session)
estimates.query(session)
estimates.consume(req,record,session,ET.fromstring('<QBXML><QBXMLMsgsRs><EstimateQueryRs requestID="estimate-1" statusCode="0"><EstimateRet><TxnID>fixture-test</TxnID><TxnDate>2026-12-01</TxnDate><RefNumber>E123</RefNumber><CustomerRef><FullName>Example Account</FullName></CustomerRef><ShipAddress><Addr1>114 Example Way</Addr1></ShipAddress><EstimateLineRet><Desc>Roller assembly</Desc></EstimateLineRet><Subtotal>1000</Subtotal><SalesTaxTotal>77.5</SalesTaxTotal></EstimateRet></EstimateQueryRs></QBXMLMsgsRs></QBXML>'))
s.crm_store.create_customer({'company_name':'Fixture Billing Office'})
s.calendar_store.create_job(dict(kind='dispatch',status='Dispatch',customer='Fixture Age', date='2026-12-01'))
"""
def check(base,chrome,_):
 with sync_playwright() as pw:
  browser=pw.chromium.launch(executable_path=chrome,args=['--no-sandbox'])
  ctx=browser.new_context();api=ctx.request
  for path,data in [('login',dict(username='officeqa',password=password)),('login-pin',dict(pin=login_pin))]:
   assert api.post(base+'/auth/'+path,data=data).ok
  assert api.get(base+'/pds-quickbooks/desktop/receivables-tax').status==403
  assert api.get(base+'/pds-office-reports/sales-tax?billed_tax=true').status==403
  assert api.post(base+'/accounting/unlock',data={'pin':account_pin}).ok
  assert api.post(base+'/pds-office-reports/unlock',data={'pin':report_pin}).ok
  registry=api.get(base+'/pds-quickbooks/desktop/receivables-tax');assert registry.ok,registry.text()
  tax=api.get(base+'/pds-office-reports/sales-tax?month=2026-12&billed_tax=true');assert tax.ok,tax.text()
  assert float(tax.json()['totals']['ar_billed_tax'])==sum(float(r['tax']) for r in registry.json()['billed_tax'])==7.75
  assert any(r['city']=='Vista' and r['ar_billed_tax']=='7.75' for r in tax.json()['rows'])
  page=ctx.new_page();page.goto(base+'/ui')
  expect(page.locator('.pds-open-age').first).to_be_attached()
  page.get_by_role('button',name='New Intake',exact=True).click()
  assert page.locator('.pds649-choices button').all_text_contents()==['New Dispatch','New Sales Lead','New Task','New Reminder']
  page.reload()
  page.locator('#navAccounting').evaluate('e=>e.click()')
  ar_page=page.get_by_role('button',name='Accounts Receivable',exact=False).last
  pin_field=page.get_by_label('Office PIN')
  pin_field.or_(ar_page).first.wait_for()
  if pin_field.is_visible():
   pin_field.fill(account_pin)
   page.get_by_role('button',name='Unlock',exact=True).click()
  ar_page.click()
  ticket=page.locator('article.qbh-batch-card').filter(has_text="Imported Fixture Co")
  ticket.get_by_role('button',name='Link a QuickBooks customer').click()
  drawer=page.locator('.drawer').last
  expect(drawer).to_contain_text('QuickBooks invoice #5000')
  drawer.get_by_role('searchbox').fill('Fixture Billing Office')
  drawer.get_by_label('Billing customer',exact=True).select_option(index=1)
  drawer.get_by_role('button',name='Save billing customer').click()
  expect(drawer).to_contain_text('Billing customer saved')
  expect(drawer.get_by_role('switch',name='Email reminders for Fixture Billing Office')).to_be_visible()
  fresh=api.get(base+'/pds-quickbooks/desktop/tracker').json()
  invoice=next(r for r in fresh['desktop_invoices'] if r['qb_number']=='5000')
  assert invoice['customer_id']==next(c['id'] for c in fresh['billing_customers'] if c['name']=='Fixture Billing Office')
  page.reload();page.locator('#navEstimateInvoice').evaluate('e=>e.click()')
  page.get_by_text('Search and manage saved estimates.',exact=True).click()
  page.locator('#doc_list_search').fill('E123')
  expect(page.get_by_text('#E123 · Example Account · 2026-12-01 · $1,077.50',exact=True)).to_be_visible()
  page.get_by_label('Search QuickBooks estimates').fill('Example Way')
  page.get_by_text('#E123 · Example Account · 2026-12-01 · $1,077.50',exact=True).click()
  expect(page.get_by_text('Roller assembly',exact=True)).to_be_visible()
  print('Verified age badge, four intake actions and searchable imported estimate on desktop.')
  browser.close()
import re
server=re.sub(r"(username='officeqa',name=.*?password=)'[^']+',pin='[^']+'",lambda m:m[1]+repr(password)+",pin="+repr(login_pin),FIXTURE_SERVER)
env=ENV+f"os.environ.update(DOORKS_ACCOUNTING_PIN={account_pin!r},PDS_OFFICE_REPORT_PIN={report_pin!r})\n"
run_fixture(env+server.replace('uvicorn.run',SEED+MORE+'\nuvicorn.run'),check)
