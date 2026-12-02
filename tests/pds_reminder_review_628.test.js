const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const scope = {window:{}};
vm.runInNewContext(fs.readFileSync(path.join(__dirname,'../static/pds_workflows_617.js'),'utf8'), scope);
const {deliveryReview} = scope.window.PdsWork617;
const staff = ['Richard','Steven','Erick','Drew','Alfredo','Caleb','Jason','Aurelio'];
const row = (employee,channel,status) => ({employee,channel,status});
const results = staff.flatMap(name=>[
  row(name,'email','Already submitted'),
  row(name,'sms',name==='Jason'?'Ready':'Text opt-in required')
]);

test('the dispatch review names the only ready recipient and counts each skipped channel',()=>{
  const view = deliveryReview(results);
  assert.equal(view.button,'Send 1 text');
  assert.equal(view.canSend,true);
  assert.deepEqual(Array.from(view.recipients),['Jason']);
  assert.deepEqual(Array.from(view.reasons),['8 emails previously submitted','7 texts need opt-in']);
  assert.deepEqual(Array.from(view.ready),[results.find(r=>r.status==='Ready')]);
});

test('email-only replay and an empty day leave the send button disabled',()=>{
  for (const rows of [[],results.filter(r=>r.channel==='email')]) {
    const view = deliveryReview(rows);
    assert.equal(view.canSend,false);
    assert.equal(view.button,'Nothing to send');
  }
});

test('a mixed-channel preview names recipients per channel and receipts count only new submissions',()=>{
  const pending = [row('Alfredo','email','Ready'),row('Richard','sms','Ready')];
  const preview = deliveryReview(pending);
  assert.deepEqual(Array.from(preview.recipients),['Email · Alfredo','Text · Richard']);
  assert.equal(preview.button,'Send 1 email and 1 text');
  const receipt = deliveryReview(results.map(r=>r.status==='Ready'?{...r,status:'Submitted'}:r),true);
  assert.equal(receipt.headline,'Submitted 1 text');
  assert.equal(receipt.canSend,false);
  assert.deepEqual(Array.from(receipt.recipients),['Jason']);
  const unknown = deliveryReview([row('Jason','email','Check provider before resending')],true);
  assert.equal(unknown.headline,'No new submissions confirmed');
  assert.equal(unknown.canSend,false);
});
