const {test}=require('node:test');
const assert=require('node:assert/strict');
const source=require('node:fs').readFileSync(require.resolve('../static/pds_quickbooks_feedback.js'),'utf8');

function fixture(kind,number){
  const window={},calls=[];
  const document={createElement(tag){
    return {tag,isConnected:true,style:{},dataset:{},children:[],
      append(child){this.children.push(child);},setAttribute(key,value){this[key]=value;}};
  }};
  require('node:vm').runInNewContext(source,{window,document});
  let active=true;
  const api=window.pdsQuickBooksFeedback({kind,number,current:()=>active,review:(...args)=>calls.push(args)});
  const anchor={textContent:'Email accepted.',isConnected:true,after(node){this.card=node;}};
  const show=(state,fields)=>api.show(anchor,{quickbooks:{kind,number,state,...fields}},()=>calls.push('leave'));
  return {anchor,show,calls,api,logout(){active=false;}};
}

for(const [kind,number] of [['invoice','JS00125'],['supplier_po','PO-00126']]){
  test(kind+' keeps accounting progress distinct from accepted mail',()=>{
    for(const [state,label] of [['queued','Queued for Web Connector'],['issued','Awaiting QuickBooks receipt'],['linked','Linked']]){
      const {api,show,calls,anchor}=fixture(kind,number);
      assert.match(api.notice,/QuickBooks Desktop/);
      assert.equal(show(state,{message:'Linked to QuickBooks #4002',waiting_items:['Hardware:Closer','Rail']}),true);
      assert.equal(anchor.textContent,'Email accepted.');
      assert.equal(anchor.card.children[0].textContent,'QuickBooks · '+number+' · '+label);
      if(state==='queued')assert.match(anchor.card.children[1].textContent,/Hardware:Closer, Rail/);
      if(state==='linked')assert.match(anchor.card.children[1].textContent,/4002/);
      assert.equal(anchor.card.children.some(n=>n.tag==='button'),false);
      assert.deepEqual(calls,[]);
    }
  });
  test(kind+' review opens the exact document only at the user’s request',()=>{
    const {anchor,show,calls,logout}=fixture(kind,number);
    assert.equal(show('needs_review',{message:'Line 1 · choose the item'}),true);
    assert.equal(anchor.card.children[1].textContent,'Line 1 · choose the item');
    assert.deepEqual(calls,[]);
    const action=anchor.card.children.find(n=>n.tag==='button');
    assert.equal(action.type,'button');
    action.onclick();
    assert.deepEqual(calls,['leave',[kind,number]]);
    logout();
    action.onclick();
    assert.equal(calls.length,2);
  });
}

test('unrelated, stale, missing and ambiguous receipts never claim success',()=>{
  const {api,show,anchor,logout}=fixture('invoice','JS00999');
  assert.equal(show('queued',{number:'JS00123'}),false);
  assert.equal(show('linked',{kind:'supplier_po'}),false);
  assert.equal(show('unknown'),false);
  assert.equal(api.show(anchor,{}),false);
  assert.equal(anchor.card,undefined);
  assert.equal(api.show(anchor,{accounting_review:'prepared'}),true);
  assert.match(anchor.card.children[0].textContent,/Needs review/);
  logout();
  assert.equal(show('queued'),false);
  assert.equal(fixture('estimate','RE00123').api,null);
});
