const test=require('node:test');
const assert=require('node:assert/strict');
global.window={};
const review=require('../static/pds_office_review_635.js');
require('../static/pds_financial_report.js');
const seed={category:'Fuel', amount:64.45, date:'2026-12-21', authorization_status:'Authorized', expense_lines:[
  {description:'Unleaded',amount:62,category:'Fuel'},
  {description:'Member discount',amount:-2,category:'Fuel'},
  {description:'Personal item',amount:3.45,category:'Personal / Nonbusiness'},
]};
function report(...receipts){
  return window.PDSFinancialReport.summarize({receipts},()=>true);
}
test('a personal line is excluded while a fuel discount and unallocated tax remain business',()=>{
  const result=report(seed);
  assert.equal(result.totals.expenses,6100);
  assert.deepEqual(result.entries.map(e=>e.category),['Fuel']);
  assert.deepEqual(review.receiptSplit(seed),{business:6100,personal:345});
});
test('personal at receipt level overrides business lines, while Other remains a business category',()=>{
  for(const category of ['Personal / Nonbusiness','Personal',' personal ']){
    const personal={...seed,category};
    assert.equal(report(personal).totals.expenses,0);
    assert.equal(report(personal).entries.length,0);
    assert.equal(review.receiptSplit(personal).personal,6445);
  }
  assert.equal(report({...seed,expense_lines:[],category:'Other'}).totals.expenses,6445);
});
