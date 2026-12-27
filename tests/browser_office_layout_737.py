from browser_document_integrity_719 import SERVER,TEST_PASSWORD,TEST_PIN
from browser_moses_office_662 import run_fixture
from playwright.sync_api import sync_playwright,expect

def check(base,chrome,_):
 with sync_playwright() as pw:
  browser=pw.chromium.launch(executable_path=chrome,args=['--no-sandbox'])
  ctx=browser.new_context();api=ctx.request
  for path,data in [('login',dict(username='documentqa',password=TEST_PASSWORD)),('login-pin',dict(pin=TEST_PIN))]:
   assert api.post(base+'/auth/'+path,data=data).ok
  p=ctx.new_page()
  p.set_default_timeout(20000)
  p.set_default_navigation_timeout(60000)
  expect.set_options(timeout=20000)
  p.goto(base+'/ui')
  def measure():
   return p.evaluate("""()=>['#pdsSidebar','.workspace','#navJobFlow'].map(s=>{const r=document.querySelector(s).getBoundingClientRect();return [r.left,r.width,r.top]})""")
  for width in (1280,1440,1920):
   p.set_viewport_size(dict(width=width,height=950))
   for _ in range(2):
    p.locator('#headerCalendarBtn').evaluate('e=>e.click()')
    rail=p.locator('.pds-office-month .pds-calendar-rail')
    expect(rail).to_be_visible()
    a=measure()
    box=rail.bounding_box();bar=p.locator('.pds-office-month .pds-planner-toolbar').bounding_box()
    assert abs(box['y']-bar['y'])<=2 and 5<width-box['x']-box['width']<80,(width,box,bar)
    p.get_by_role('button',name='Open workspace menu').click()
    pane=p.locator('.second-screen')
    expect(pane).to_be_visible()
    header=p.locator('.topbar').bounding_box()
    assert pane.bounding_box()['y']>=header['y']+header['height']-1
    pane.get_by_role('button',name='Open Work',exact=True).click()
    frame=p.frame_locator('#pdsSecondFrame')
    expect(frame.get_by_label('Search open work')).to_be_visible()
    expect(frame.get_by_label('Work type')).to_be_visible()
    expect(frame.locator('.cal-grid')).to_be_hidden()
    pane.get_by_role('button',name='Menu',exact=True).click()
    pane.get_by_role('button',name='Job Flow',exact=True).click()
    expect(p.frame_locator('#pdsSecondFrame').locator('#workspaceTitle')).to_have_text('Job Flow',timeout=20000)
    p.locator('#navJobFlow').evaluate('e=>e.click()')
    expect(p.locator('#workspaceTitle')).to_have_text('Job Flow')
    p.locator('#headerCalendarBtn').evaluate('e=>e.click()')
    expect(pane).to_be_hidden()
    expect(rail).to_be_visible()
    assert a==measure()
    print(width,box['x'],box['y'],flush=True)
  for width in (375,430,767):
   p.set_viewport_size(dict(width=width,height=820))
   p.locator('#headerCalendarBtn').evaluate('e=>e.click()')
   grid=p.locator('.pds-office-month>.cal-grid')
   expect(grid).to_be_visible()
   cal=grid.bounding_box()
   assert cal['y']+cal['height']<=rail.bounding_box()['y']+1,(width,cal,rail.bounding_box())
  p.set_viewport_size(dict(width=1280,height=900))
  p.locator('.pds-expand-work').first.click()
  drawer=p.locator('.overlay:has(.pds-expanded-work)')
  expect(drawer).to_be_visible()
  header=p.locator('.topbar').bounding_box()
  assert drawer.bounding_box()['y']>=header['y']+header['height']-1
  browser.close()
run_fixture(SERVER,check)
