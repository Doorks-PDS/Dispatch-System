const test = require('node:test');
const assert = require('node:assert/strict');
const {estimateChecks,allocations} = require('../static/pds_office_review_635.js');

test('freight suggestions aggregate identical parts, respect stock and price one shipment',()=>{
  const lines=[{kind:'part',catalog_part_id:'c',code:'C',description:'Adjustable closer',qty:2},
               {kind:'part',catalog_part_id:'c',code:'C',description:'Adjustable closer',qty:1}];
  const catalog=[{id:'c',stock_on_hand:3}];
  assert.deepEqual(estimateChecks(lines,catalog).suggestions,[]);
  catalog[0].stock_on_hand=2;
  assert.equal(estimateChecks(lines,catalog).suggestions[0].rate,35);
  catalog[0].ship_weight_lb=24;
  assert.equal(estimateChecks(lines,catalog).suggestions[0].rate,50);
  assert.deepEqual(estimateChecks([...lines,{kind:'part',code:'FREIGHT',qty:1,rate:12}],catalog).suggestions,[]);
});

test('custom assemblies prompt for a supplier quote and labor suggests only missing charges',()=>{
  const custom={kind:'part',qty:1,description:'New hollow metal door and frame'};
  const plan=estimateChecks([custom,{kind:'labor',qty:9,code:'CREW'},{kind:'trip',qty:1,code:'TRIP'},{kind:'fuel',qty:2,code:'FUEL'}],[]);
  assert.match(plan.notes[0],/supplier pricing/i);
  assert.deepEqual(plan.suggestions.map(({code,qty})=>[code,qty]),[['TRIP',1]]);
  assert.deepEqual(estimateChecks([{kind:'labor',qty:8}],[]).suggestions,[]);
});

test('expense allocations retain exact receipt total including unitemized balance',()=>{
  assert.deepEqual(allocations([{amount:52.41,category:'Meals',expense_lines:[{description:'Tape',amount:11,category:'Supplies'},{description:'Coupon',amount:-1,category:'Supplies'}]}]),[['Meals',4241],['Supplies',1000]]);
});
