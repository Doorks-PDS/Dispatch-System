const {test} = require('node:test');
const assert = require('node:assert/strict');
const source = require('node:fs').readFileSync(require.resolve('../static/pds_moses_cards.js'),'utf8');
const document = {createElement:tag=>({tag, style:{}, setAttribute(k,v){this[k]=v;}})};
const window={};
require('node:vm').runInNewContext(source,{window,document});
const links = row=>Array.from(window.PdsMosesCards.phoneLinks(row),([label,a])=>[label,a.textContent,a.href]);

test('dispatch callbacks are separate dialable phone and cell links even without a contact',()=>{
  const phone='(555) 555-0101 ext. 20',cell_phone='+1 555 555 0111';
  const land=['Phone',phone,'tel:5555550101;ext=20'],cell=['Cell',cell_phone,'tel:+15555550111'];
  assert.deepEqual(links({phone,cell_phone}),[land,cell]);
  assert.deepEqual(links({phone}),[land]);
  assert.deepEqual(links({cell_phone}),[cell]);
  assert.deepEqual(links({phone:'(555) 555-0111',cell_phone}),[cell]);
  assert.deepEqual(links({contact:'Test',phone:'',cell_phone:'  '}),[]);
});

test('malformed callbacks never dial or become markup',()=>{
  for(const phone of ['<img src=x>', '555-555-0101 / 555-555-0102', '000\n<script>', '555#*']){
    assert.deepEqual(links({phone}),[['Phone',phone,undefined]]);
  }
});
