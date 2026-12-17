const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

function setup() {
  class Option {
    constructor(text,value) { this.textContent=text; this.value=value; this.dataset={}; }
  }
  class Field extends EventTarget {
    constructor(value='') { super(); this.value=value; this.options=[]; this.style={}; this.isConnected=true; }
    add(option) { this.options.push(option); option.remove=()=>{this.options=this.options.filter(o=>o!==option);}; }
    append(button) { this.button=button;button.remove=()=>{delete this.button;}; }
    enter(value,event='input') { this.value=value; this.dispatchEvent(new Event(event)); }
  }
  let next=0;
  const timers=new Map();
  const ctx={Option,window:{},document:{createElement:()=>new Field()},Event,Intl,Date,setTimeout(fn){timers.set(++next,fn);return next;},clearTimeout(id){timers.delete(id);}};
  vm.runInNewContext(fs.readFileSync(path.join(__dirname,'../static/pds_estimate_defaults.js'),'utf8'),ctx);
  function tick() {
    const jobs=[...timers.values()];timers.clear();
    return Promise.all(jobs.map(fn=>fn()));
  }
  return {fn:ctx.window.PdsEstimateDefaults,Field,tick};
}

test('customer terms persist across billing edits and follow a deliberate customer change',()=>{
  const {fn,Field}=setup();
  const dom={customer:new Field('Acme'),terms:new Field('Due on Receipt')};
  const rows=[{id:'a',company_name:'Acme',payment_terms:'Net 30'},{id:'b',company_name:'Doors',payment_terms:'Net 15'}];
  const identity=fn.customerTerms(dom,rows,'a',true);
  assert.equal(dom.terms.value,'Due on Receipt');
  dom.customer.enter('Doors');
  assert.equal(dom.terms.value,'Net 15');
  assert.equal(identity.id(),'b');
  dom.terms.enter('100% upfront','change');
  dom.customer.enter('Doors','change');
  assert.equal(dom.terms.value,'100% upfront');
  dom.customer.enter('Unlisted customer');
  assert.equal(identity.id(),'');
  assert.equal(dom.terms.value,'');
});

test('late lookup cannot replace a manual tax rate and prior-date documents retain their saved rate',async()=>{
  const {fn,Field,tick}=setup();
  const day=new Intl.DateTimeFormat('sv-SE',{timeZone:'America/Los_Angeles'}).format(new Date());
  const dom={address:new Field('450 N St, Sacramento, CA 95814'),date:new Field(day),taxRateSelect:new Field(),taxRateCustom:new Field(),taxRateHint:new Field()};
  const calls=[];
  const api=()=>new Promise(resolve=>calls.push(resolve));
  fn.addressTax(dom,api,value=>{dom.taxRateSelect.value=value;},()=>{},false);
  const first=tick();
  dom.taxRateSelect.enter('8','change');
  calls[0]({percent:8.75,jurisdiction:'Sacramento',address:dom.address.value});
  await first;
  assert.equal(dom.taxRateSelect.value,'8');
  dom.address.enter('123 Other Ave, San Diego, CA 92101');
  const second=tick();
  dom.date.enter('2024-01-02','change');
  calls[1]({percent:7.75,jurisdiction:'San Diego',address:dom.address.value});
  await second;
  assert.equal(dom.taxRateSelect.value,'');
  assert.match(dom.taxRateHint.textContent,/document date/);
  dom.taxRateSelect.value='9.25';
  fn.addressTax(dom,()=>{throw Error('unexpected lookup');},()=>{},()=>{},true);
  await tick();
  assert.equal(dom.taxRateSelect.value,'9.25');
});

test('a failed jobsite lookup can be retried and a success recalculates using the verified rate',async()=>{
  const {fn,Field,tick}=setup();
  const day=new Intl.DateTimeFormat('sv-SE',{timeZone:'America/Los_Angeles'}).format(new Date());
  const dom={address:new Field('450 N St, Suite 200, Sacramento, CA 95814, USA'),date:new Field(day),taxRateSelect:new Field(),taxRateCustom:new Field(),taxRateHint:new Field()};
  let calls=0, totals=0;
  fn.addressTax(dom,async()=>++calls===1?{message:'Lookup temporarily unavailable'}:{percent:8.75,address:dom.address.value,jurisdiction:'Test district'},()=>{},()=>totals++,false);
  await tick();
  assert.match(dom.taxRateHint.textContent,/unavailable/);
  assert.equal(calls,1);
  assert.equal(totals,0);
  assert.equal(dom.taxRateSelect.value,'');
  // Leaving the unchanged address field retries a failed request.
  dom.address.dispatchEvent(new Event('blur'));
  await tick();
  assert.equal(calls,2);
  assert.equal(dom.taxRateSelect.value,'__cdtfa__');
  assert.equal(totals,1);
  assert.equal(dom.taxRateSelect.options[0].dataset.rate,'8.75');
  assert.equal(dom.taxRateSelect.options[0].hidden,false);
  dom.address.dispatchEvent(new Event('blur'));
  await tick();
  assert.equal(calls,2);
  assert.equal(totals,1);
});
test('a saved zero rate is preserved on the original document',async()=>{
  const {fn,Field,tick}=setup();
  const day=new Intl.DateTimeFormat('sv-SE',{timeZone:'America/Los_Angeles'}).format(new Date());
  for (const [saved,hasSite] of [['0',false],['__recorded__',true]]) {
    const dom={address:new Field('900 Billing St, Irvine, CA 92618'),date:new Field(day),taxRateSelect:new Field(saved),taxRateCustom:new Field(),taxRateHint:new Field()};
    if (saved==='__recorded__') dom.taxRateSelect.add({value:saved,dataset:{rate:'0'}});
    dom.taxRateHint.textContent='Rate saved on this document.';
    let calls=0;
    fn.addressTax(dom,async()=>{calls++;return {};},value=>{dom.taxRateSelect.value=value;},()=>{},true,()=>hasSite);
    await tick();
    dom.address.dispatchEvent(new Event('blur'));
    await tick();
    assert.equal(calls,0);
    assert.equal(dom.taxRateSelect.value,saved);
    if (saved==='__recorded__') assert.equal(dom.taxRateSelect.options[0].dataset.rate,'0');
    assert.equal(dom.taxRateHint.textContent,'Rate saved on this document.');
  }
});

test('an unconfirmed billing address never triggers lookup until a service site is selected',async()=>{
  const {fn,Field,tick}=setup();
  const day=new Intl.DateTimeFormat('sv-SE',{timeZone:'America/Los_Angeles'}).format(new Date());
  const dom={address:new Field('900 Billing St, Irvine, CA 92618'),date:new Field(day),taxRateSelect:new Field(),taxRateCustom:new Field(),taxRateHint:new Field()};
  let confirmed=false;
  const addresses=[];
  fn.addressTax(dom,async(url,options)=>{
    addresses.push(JSON.parse(options.body).address);
    return {percent:8.75,address:dom.address.value,jurisdiction:'Test district'};
  },()=>{},()=>{},false,()=>confirmed);
  await tick();
  dom.address.dispatchEvent(new Event('blur'));
  await tick();
  assert.deepEqual(addresses,[]);
  assert.match(dom.taxRateHint.textContent,/service address/);
  assert.equal(dom.taxRateSelect.value,'');
  confirmed=true;
  dom.address.enter('450 N St, Sacramento, CA 95814','doorks:address-selected');
  await tick();
  assert.deepEqual(addresses,['450 N St, Sacramento, CA 95814']);
  assert.equal(dom.taxRateSelect.value,'__cdtfa__');
});

test('prior invoice rate requires a deliberate choice and cannot follow a different customer',async()=>{
  const {fn,Field,tick}=setup();
  const day=new Intl.DateTimeFormat('sv-SE',{timeZone:'America/Los_Angeles'}).format(new Date());
  const dom={address:new Field('450 N St, Sacramento, CA 95814'),date:new Field(day),customer:new Field('original'),
    taxRateSelect:new Field(),taxRateCustom:new Field(),taxRateHint:new Field()};
  const calls=[];
  const api=async (url,params)=>{
    calls.push(JSON.parse(params.body).customer_id);
    return {previous:{date:'2026-01-02',percent:8.125}};
  };
  let changes=0;
  dom.taxRateSelect.addEventListener('change',()=>{changes++;});
  fn.addressTax(dom,api,value=>{dom.taxRateSelect.value=value;},()=>{},false,()=>true,()=>dom.customer.value);
  await tick();
  assert.equal(dom.taxRateSelect.value,'');
  assert.equal(changes,0);
  const previous=dom.taxRateHint.button;
  assert.equal(previous.textContent,'Use 8.125%');
  previous.onclick();
  assert.equal(changes,1);
  assert.equal(dom.taxRateSelect.value,'__prior_site__');
  assert.equal(dom.taxRateSelect.options.at(-1).dataset.rate,'8.125');
  assert.ok(!dom.taxRateHint.button);
  dom.customer.enter('replacement');
  previous.onclick();
  assert.equal(dom.taxRateSelect.value,'');
  assert.equal(dom.taxRateSelect.options.length,1);
  await tick();
  assert.deepEqual(calls,['original','replacement']);
  const replacement=dom.taxRateHint.button;
  dom.taxRateSelect.enter('7.75','change');
  replacement.onclick();
  assert.equal(dom.taxRateSelect.value,'7.75');
  assert.ok(!dom.taxRateHint.button);
});
