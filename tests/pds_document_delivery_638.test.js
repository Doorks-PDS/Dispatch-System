const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

const app = fs.readFileSync(path.join(__dirname, '../static/app.js'), 'utf8');
function isolatedFunction(name, next) {
  const source = app.slice(app.indexOf('  function ' + name + '('), app.indexOf(next));
  return vm.runInNewContext(source + '\n' + name);
}

const matches = isolatedFunction('pdsEmailRecipientsMatch', '  function pdsEmailHasMessagePreview');
for (const archive of ['estimates@prioritydoors.com', 'invoice@prioritydoors.com']) {
  test('the required copy is visible to the send check for ' + archive, () => {
    const submitted = {to:'customer@example.test', cc:''};
    const proposal = {to_recipients:['customer@example.test'], cc_recipients:[archive]};
    assert.ok(matches(submitted, proposal, archive));
    assert.ok(matches({...submitted, cc:archive.toUpperCase()}, proposal, archive));
    assert.ok(!matches(submitted, {...proposal, cc_recipients:[]}, archive));
    assert.ok(!matches(submitted, {...proposal, to_recipients:['other@example.test']}, archive));
    assert.ok(!matches(submitted, {...proposal, cc_recipients:[archive,'other@example.test']}, archive));
  });
}

test('To and CC can be reordered, duplicated or supplied with different capitalization', () => {
  const archive = 'invoice@prioritydoors.com';
  assert.ok(matches({to:archive + '; customer@example.test', cc:'CC@example.test, customer@example.test'},
    {to_recipients:['customer@example.test', archive], cc_recipients:['cc@example.test']}, archive));
});

test('a dispatch ticket uses the saved PO job ID or a legacy work order number', () => {
  const linked = isolatedFunction('purchaseOrderBelongsToJob','  async function reviewPurchaseOrderEmail');
  const job = {id:'job-a', job_number:'1226-10'};
  assert.ok(linked({job_id:'job-a'},job));
  assert.ok(linked({work_order_number:' 1226-10 '},job));
  assert.ok(!linked({job_id:'job-b',work_order:'1226-10'},job));
  assert.ok(!linked({},{}));
});
