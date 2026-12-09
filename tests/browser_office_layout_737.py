from browser_document_integrity_719 import SERVER,TEST_PASSWORD,TEST_PIN
from browser_moses_office_662 import run_fixture
from playwright.sync_api import sync_playwright,expect

def check(base,chrome,_):
 with sync_playwright() as pw:
  browser=pw.chromium.launch(executable_path=chrome,args=['--no-sandbox'])
  ctx=browser.new_context();api=ctx.request
  for path,data in [('login',dict(username='documentqa',password=TEST_PASSWORD)),('login-pin',dict(pin=TEST_PIN))]:
   assert api.post(base+'/auth/'+path,data=data).ok
  p=ctx.new_page();p.goto(base+'/ui');p.set_default_timeout(10000)
  def measure():
   return p.evaluate("""()=>['#pdsSidebar','.workspace','#navJobFlow'].map(s=>{const r=document.querySelector(s).getBoundingClientRect();return [r.left,r.width,r.top]})""")
  for width in (1280,1440,1920):
   p.set_viewport_size(dict(width=width,height=950))
   for opened in (False,True):
    p.locator('#headerCalendarBtn').evaluate('e=>e.click()')
    expect(p.locator('.pds-office-month')).to_be_visible()
    if opened:
     p.locator('#navJobFlow').evaluate('e=>e.click()')
     p.locator('.second-handle').click()
     p.locator('#headerCalendarBtn').evaluate('e=>e.click()')
     expect(p.locator('.pds-office-month')).to_be_visible()
     expect(p.locator('.second-screen')).to_be_visible()
    a=measure()
    rail=p.locator('.pds-office-month .pds-calendar-rail').bounding_box()
    edge=p.locator('.second-screen').bounding_box()['x'] if opened else width
    assert 5 < edge-rail['x']-rail['width'] < 80,(width,opened,rail,edge)
    p.locator('#navJobFlow').evaluate('e=>e.click()')
    expect(p.locator('#workspaceTitle')).to_have_text('Job Flow')
    b=measure()
    assert all(abs(x-y)<=1 for first,second in zip(a,b) for x,y in zip(first,second)),(width,opened,a,b)
    p.locator('#headerCalendarBtn').evaluate('e=>e.click()')
    expect(p.locator('.pds-office-month')).to_be_visible()
    assert a==measure()
    if opened:p.locator('.second-screen [aria-label=Collapse]').click()
    print(width,opened,a,flush=True)
  browser.close()
run_fixture(SERVER,check)
