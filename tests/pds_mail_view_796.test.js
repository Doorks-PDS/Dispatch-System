const {test}=require('node:test');
const assert=require('node:assert/strict');
const source=require('node:fs').readFileSync(require.resolve('../static/pds_moses_center.js'),'utf8');
const view=require('node:vm').runInNewContext(source+'\n;pdsMailView',{window:{},URL});
const portal='https://portal.example.test/view?order=452&tracking=1234';
const request='Please repair the storefront entrance on Friday.';
const body=[
  'Get Outlook for iOS<https://aka.ms/o0ukef> _______________________',
  'From: Pat <pat@example.test>','Sent: Wednesday 8 AM','To: Office <office@example.test>',
  'Subject: Storefront [thread::AB-123::]','',request,'View request <'+portal+'>',
  '[cid:logo.png@example.test]<https://www.linkedin.com/company/example>',
  'Unsubscribe <https://list.example.test/unsubscribe?key=123>',
  'On Tuesday, Lee wrote:', 'Old request'
].join('\r\n');

test('a forwarded Outlook signature never replaces the current customer request',()=>{
  const row=Object.freeze({subject:'FW: Storefront [thread::AB-123::]',body,forwarded_by:'office@example.test'});
  const result=view.message(row);
  assert.equal(view.subject(row),'FW: Storefront');
  assert.equal(result.cover,'');
  assert.equal(result.text,request+'\nView request <'+portal+'>');
  assert.equal(result.quoted,'On Tuesday, Lee wrote:\nOld request');
  assert.ok(result.showOriginal);
  for(const excerpt of ['Get Outlook for iOS< ______', 'Get Outlook for iOS<> ______', row.subject,
    '[cid:logo@example.test] [thread::AB-123::]', request+' View request < <']){
    assert.equal(view.excerpt(row,excerpt,170),request+' View request');
  }
  assert.equal(row.body,body);
});

test('keep an office instruction distinct from customer text and earlier quoted history',()=>{
  const row={subject:'Fwd: RE: storefront',body:'Call first.\n'+body};
  const result=view.message(row);
  assert.equal(result.cover,'Call first.');
  assert.ok(result.text.startsWith(request));
  assert.equal(view.excerpt(row,'Call first.',170),'Call first.');
  assert.match(result.quoted,/Old request/);
});

test('explicitly forwarded quoted text is readable, and deeper replies remain folded',()=>{
  const row={subject:'Fwd: delivery',body:'Begin forwarded message:\n> From: Pat <pat@example.test>\n> Date: Wednesday\n> Subject: Delivery\n> Use dock two\n>> Prior request'};
  const result=view.message(row);
  assert.equal(result.text,'Use dock two');
  assert.equal(result.quoted,'> Prior request');
});

test('a reply never surfaces stale work as the current request',()=>{
  for(const divider of ['-----Original Message-----','From: Pat <pat@example.test>\nSent: Tuesday','On Monday, Lee wrote:', '> Old message']){
    for(const line of ['','Thanks!','Please cancel.','Get Outlook for iOS<https://aka.ms/o0ukef>']){
      const row={subject:'Re: FW: Work order',body:line+'\n'+divider+'\nDispatch a technician.',forwarded_by:'office@example.test'};
      assert.equal(view.message(row).text,line.startsWith('Get Outlook')?'':line);
      assert.match(view.message(row).quoted,/Dispatch a technician/);
      assert.doesNotMatch(view.excerpt(row,'',170),/Dispatch/);
    }
  }
});

test('preview keeps meaningful PO references, limits and portal names',()=>{
  const row={subject:'PO #452 [cid:1] [thread::AB-123::]'};
  assert.equal(view.subject(row),'PO #452');
  assert.equal(view.excerpt(row,'NTE < $500 [cid:logo] View order <'+portal+'>',170),'NTE < $500 View order');
  assert.equal(view.excerpt(row,'Shipment · PO #452 · Tracking 1234',170),'Shipment · PO #452 · Tracking 1234');
  assert.equal(view.excerpt(row,'x'.repeat(500),170).length,170);
  assert.equal(view.promotional(new URL(portal)),false);
  assert.equal(view.promotional(new URL('https://www.instagram.com/company')),true);
  assert.equal(view.promotional(new URL('https://www.example.test/manage-subscriptions')),true);
});
