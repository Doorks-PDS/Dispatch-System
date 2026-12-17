/* QuickBooks Desktop list setup and customer invoice links. */
window.pdsDesktopRecords = function (master, payment, fetchJSON) {
  'use strict';
  const base = '/pds-quickbooks/desktop/';
  const kinds = {customers:'Customer', suppliers:'Purchasing supplier', vendors:'Service vendor', parts:'Part, service or supplier quote'};
  const labels = {
    available:'Available to add', new:'Available to add', missing:'Available to add', unlinked:'Available to add', ready:'Available to add',
    queued:'Saved in Doorks · Waiting for sync', created:'Created in QuickBooks', linked:'Linked to QuickBooks', review:'Review match',
    uncertain:'Check QuickBooks', blocked:'Needs review', issued:'Awaiting QuickBooks', rejected:'Rejected by QuickBooks'
  };
  const canQueue = new Set(['available','new','missing','unlinked','ready']);
  const showState = value => labels[value] || String(value || 'Review required').replace(/_/g,' ');
  const $ = (host, key) => host.querySelector('[data-'+key+']');
  const post = (suffix, data) => fetchJSON(base+suffix, {
    method:'POST', headers:{'Content-Type':'application/json'}, body:JSON.stringify(data)
  });
  function element(tag, text, cls) {
    const node=document.createElement(tag);
    if (text) node.textContent=text;
    if (cls) node.className=cls;
    return node;
  }
  master.classList.add('qbd-records');
  payment.classList.add('qbd-records');
  master.innerHTML=`
    <h4>Send a new record to QuickBooks</h4>
    <p>Choose a saved record. Web Connector checks for an existing match before creating it in QuickBooks.</p>
    <form data-search class="qbd-controls">
      <label>Record type<select class="input" data-kind></select></label>
      <label>Doorks name or part number<input class="input" type="search" data-term maxlength="160"></label>
      <button class="btn" type="submit">Find records</button>
    </form>
    <details data-auto class="qbd-auto">
      <summary>Automatically add future records <span data-auto-state></span></summary>
      <p>Applies to new records of the selected type. Web Connector processes up to 15 per run. Select older records individually.</p>
      <form data-auto-form class="qbd-edit" hidden>
        <label class="qbd-check"><input type="checkbox" data-auto-enable><span data-auto-label></span></label>
        <div data-auto-parts hidden>
          <label>Default QuickBooks part type<select class="input" data-auto-type aria-label="Default QuickBooks part type">
            <option value="non_inventory">Non-inventory · Purchase and resale</option>
            <option value="inventory">Tracked inventory</option>
          </select></label>
          <label data-auto-examples hidden>Accounts from QuickBooks<select class="input" data-auto-pairs></select></label>
          <div class="qbd-pair">
            <label>Default sales income account<input class="input" data-auto-income maxlength="159"></label>
            <label><span data-auto-expense-label>Default purchase expense account</span><input class="input" data-auto-expense maxlength="159"></label>
            <label data-auto-asset-label hidden>Default inventory asset account<input class="input" data-auto-asset maxlength="159"></label>
          </div>
          <small>New services use the sales income account. Choose an individual review for a purchased service.</small>
        </div>
        <small data-auto-help></small>
        <div class="qbd-actions"><button type="submit" class="btn btn-orange" data-auto-save>Save automatic sync setting</button></div>
      </form>
      <p role="status" data-auto-status class="qbd-status"></p>
    </details>
    <p data-find-status role="status" class="qbd-status"></p>
    <div data-results class="qbd-list"></div>
    <form data-editor class="qbd-edit" hidden>
      <strong data-selected></strong>
      <small data-prior-detail></small>
      <label>QuickBooks name<input class="input" data-name required autocomplete="off"></label>
      <div data-rates class="qbd-pair" hidden>
        <label>Saved sell rate<input class="input" data-price readonly></label>
        <label>Saved purchase rate<input class="input" data-cost readonly></label>
      </div>
      <label data-inventory-choice hidden>QuickBooks part type<select class="input" data-part-type aria-label="QuickBooks part type">
        <option value="non_inventory">Non-inventory · Purchase and resale</option>
        <option value="inventory">Tracked inventory</option>
      </select></label>
      <label data-examples hidden>Accounts from QuickBooks<select class="input" data-pairs></select></label>
      <div data-part-fields class="qbd-pair" hidden>
        <label>Sales income account<input class="input" data-income maxlength="159"></label>
        <label><span data-expense-label>Purchase expense or cost of goods sold account</span><input class="input" data-expense maxlength="159"></label>
        <label data-asset-label hidden>Inventory asset account<input class="input" data-asset maxlength="159"></label>
      </div>
      <small data-note></small>
      <div class="qbd-actions"><button class="btn btn-orange" data-approve type="submit">Approve for next sync</button>
        <button class="btn" type="button" data-cancel>Cancel</button></div>
    </form>
    <section data-activity hidden>
      <div class="qbd-queue-head"><h5>Recent QuickBooks activity</h5><button type="button" data-refresh class="btn">Check status</button></div>
      <p data-queue-status role="status" class="qbd-status"></p>
      <div data-recent class="qbd-list"></div>
    </section>`;
  payment.innerHTML=`
    <h4>Customer portal payments</h4>
    <p>Choose a PDS invoice with a confirmed QuickBooks number. Copy its Pay Now link from the QuickBooks invoice email. Leave the link blank for balance tracking only.</p>
    <form data-invoice class="qbd-edit">
      <div class="qbd-pair">
        <label>Doorks invoice number<input class="input" data-number placeholder="JS00021" maxlength="32" required autocapitalize="characters"></label>
        <label>QuickBooks invoice Pay Now link<input class="input" data-url type="url" inputmode="url" maxlength="2048" placeholder="https://" autocomplete="off"></label>
      </div>
      <label class="qbd-check"><input type="checkbox" required data-bill-check>
        <span>I checked the customer and invoice in QuickBooks.</span></label>
      <div class="qbd-actions"><button class="btn btn-orange" type="submit" data-bill-save>Save invoice settings</button></div>
    </form>
    <p data-bill-status role="status" class="qbd-status"></p>`;
  const kind = $(master,'kind'), term = $(master,'term'), results = $(master,'results'), recent = $(master,'recent');
  const editor = $(master,'editor'), name = $(master,'name'), message = $(master,'find-status');
  const income = $(master,'income'), expense = $(master,'expense');
  const invoice = $(payment,'invoice'), payMessage = $(payment,'bill-status');
  for (const [key,title] of Object.entries(kinds)) kind.add(new Option(title,key));
  let version = 0, scope = '', selected = null, approving = false, saving = false;
  const auto=$(master,'auto'), policyForm=$(master,'auto-form'), autoEnabled=$(master,'auto-enable');
  const autoType=$(master,'auto-type'), autoIncome=$(master,'auto-income'), autoExpense=$(master,'auto-expense'), autoAsset=$(master,'auto-asset');
  const autoMessage=$(master,'auto-status');
  let policy=null, policyVersion=0, defaults={}, examples=[], inventoryPolicy=false, company='';
  const activity=$(master,'activity'), queueStatus=$(master,'queue-status');
  let refreshTimer, historyVersion=0, trackingId=null, lastHistory='', pending=false;
  function ensureCompany(data) {
    if(company && data.scope && company!==data.scope)throw Error('The QuickBooks company changed. Reopen the hub.');
    if(kind.value==='parts'){
      defaults=data.account_defaults || {};
      if(data.account_examples)examples=data.account_examples;
      inventoryPolicy=Boolean(data.policy?.enabled && data.policy.inventory);
    }
    $(master,'auto-state').textContent=data.policy?.enabled?'On':'Off';
  }
  function fillAccounts(entity, autoForm=false) {
    const [sales,purchase,stock]=autoForm?[autoIncome,autoExpense,autoAsset]:[income,expense,asset];
    const prefix=autoForm?'auto-':'';
    const source=$(master,prefix+'pairs');
    // Pair indices belong to the open form even if a newer catalog arrives.
    const choices=examples;
    const allowed=entity==='ItemNonInventory' && choices.length;
    $(master,prefix+'examples').hidden=!allowed;
    source.replaceChildren(new Option('Enter accounts below',''));
    if(allowed)choices.forEach((pair,index)=>{
      source.add(new Option([pair.income,pair.expense,pair.count+' items'].join(' · '),String(index)));
    });
    const saved=defaults[entity] || {};
    sales.value=saved.income || '';purchase.value=saved.expense || '';stock.value=saved.asset || '';
    if(allowed)source.value=String(choices.findIndex(p=>p.income===sales.value && p.expense===purchase.value));
    if(source.selectedIndex<0)source.value='';
    source.onchange=()=>{
      const pair=choices[source.value];
      sales.value=pair?.income || '';purchase.value=pair?.expense || '';
    };
    sales.oninput=purchase.oninput=()=>{source.value='';};
  }
  function presentHistory(data) {
    const rows=data.recent || [];
    const key=JSON.stringify(rows);
    if(key!==lastHistory){
      recent.replaceChildren(...rows.map(item=>recordRow(item,true)));
      lastHistory=key;
    }
    const receipt=trackingId && rows.find(r=>r.kind===kind.value && (r.queue_local||r.local)===trackingId);
    if(receipt)message.textContent=[receipt.name,showState(receipt.state),receipt.detail].filter(Boolean).join(' · ');
    const waiting=rows.filter(item=>['queued','issued'].includes(item.state)).length;
    pending=waiting>0;
    activity.hidden=false;
    queueStatus.textContent=!rows.length?'No recent record requests for this company.':
      waiting ? waiting+' waiting for Web Connector. This list refreshes automatically.' : 'Latest results from this company.';
    // Update the badge in place. Keep any open search, item editor or policy draft intact.
    for(const row of results.querySelectorAll('[data-pending-id]')){
      const current=rows.find(item=>item.kind===kind.value && (item.queue_local||item.local)===row.dataset.pendingId);
      if(!current)continue;
      row.dataset.state=current.state;
      row.querySelector('.qbd-badge').textContent=showState(current.state);
      row.querySelector('small').textContent=current.detail || '';
    }
  }
  function visible(){
    return scope && master.isConnected && master.getClientRects().length;
  }
  function scheduleRefresh(){
    clearTimeout(refreshTimer);
    if(visible())refreshTimer=setTimeout(refreshHistory,pending?6000:30000);
  }
  async function refreshHistory(){
    if(!visible())return;
    if(document.hidden){scheduleRefresh();return;}
    const id=++historyVersion;
    try{
      const data=await fetchJSON(base+'masters?'+new URLSearchParams({kind:kind.value,history_only:true}));
      if(id!==historyVersion || !visible())return;
      ensureCompany(data);presentHistory(data);
    }catch(error){
      if(id===historyVersion && visible()){
        activity.hidden=false;queueStatus.textContent='Status unavailable. '+error.message;
      }
    }finally{if(id===historyVersion)scheduleRefresh();}
  }
  $(master,'refresh').onclick=refreshHistory;
  let wasVisible=false;
  const observer=new ResizeObserver(()=>{
    const open=Boolean(visible());
    if(open&&!wasVisible)refreshHistory();
    wasVisible=open;
  });
  observer.observe(master);
  function applyPolicyFields() {
    const parts=autoEnabled.checked && kind.value==='parts';
    const inventory=parts && autoType.value==='inventory';
    $(master,'auto-parts').hidden=!parts;
    autoIncome.required=autoExpense.required=parts;
    $(master,'auto-asset-label').hidden=!inventory; autoAsset.required=inventory;
    $(master,'auto-expense-label').textContent=inventory ? 'Default cost of goods sold account' : 'Default purchase expense account';
    $(master,'auto-help').textContent=policy?.enabled && !autoEnabled.checked
      ? 'Turning this off stops automatic requests the connector has yet to send.'
      : inventory ? 'Enter opening quantities and inventory values in QuickBooks Desktop.' : '';
  }
  async function loadPolicy(notice='') {
    const id=++policyVersion;
    policy=null; policyForm.hidden=true; autoMessage.textContent='';
    if (!auto.open || !scope) return;
    autoMessage.textContent='Loading automatic sync settings…';
    try {
      const data=await fetchJSON(base+'masters?'+new URLSearchParams({kind:kind.value,history_only:true}));
      if (id!==policyVersion || !master.isConnected) return;
      ensureCompany(data);
      policy=data.policy || {};
      policyForm.reset();
      autoEnabled.checked=policy.enabled===true;
      autoType.value=inventoryPolicy ? 'inventory' : 'non_inventory';
      if(kind.value==='parts')fillAccounts(inventoryPolicy?'ItemInventory':'ItemNonInventory',true);
      const plurals={customers:'customers',suppliers:'purchasing suppliers',vendors:'service vendors',parts:'parts and services'};
      $(master,'auto-label').textContent='Automatically add new '+plurals[kind.value];
      applyPolicyFields(); policyForm.hidden=false; autoMessage.textContent=notice;
    } catch(error) { if(id===policyVersion) autoMessage.textContent=error.message; }
  }
  auto.ontoggle=()=>loadPolicy();
  autoEnabled.onchange=applyPolicyFields;
  autoType.onchange=()=>{fillAccounts(autoType.value==='inventory'?'ItemInventory':'ItemNonInventory',true);applyPolicyFields();};
  policyForm.onsubmit=async e=>{
    e.preventDefault();
    if (!policy || !scope) return;
    const id=++policyVersion;
    const parts=kind.value==='parts' && autoEnabled.checked;
    const inventory=parts && autoType.value==='inventory';
    const payload={kind:kind.value,enabled:autoEnabled.checked,inventory,
      income_account:parts ? autoIncome.value.trim() : '', expense_account:parts ? autoExpense.value.trim() : '',
      asset_account:inventory ? autoAsset.value.trim() : '',confirm:true,previous:policy.revision || ''};
    policyForm.hidden=true; policy=null; autoMessage.textContent='Saving settings…';
    try {
      await post('master-policy',payload);
      if(id===policyVersion) await loadPolicy(payload.enabled ? 'Automatic sync is on.' : 'Automatic sync is off.');
    } catch(error) {
      if(id===policyVersion) await loadPolicy(error.message);
    }
  };
  function resetEditor() {
    selected=null; editor.reset(); editor.hidden=true;
  }
  function clear() {
    ++version; trackingId=null; resetEditor(); results.replaceChildren(); message.textContent='';
  }
  const partType=$(master,'part-type'), asset=$(master,'asset');
  function setAccountFields() {
    const item=kind.value==='parts' && selected;
    const service=item?.item_type==='service';
    const inventory=Boolean(item && !service && item.item_type!=='quote' && partType.value==='inventory');
    fillAccounts(!item?'':service?'ItemService':inventory?'ItemInventory':'ItemNonInventory');
    income.required=Boolean(item);
    expense.required=Boolean(item && !service);
    asset.disabled=!inventory; asset.required=inventory;
    if (!inventory) asset.value='';
    $(master,'asset-label').hidden=!inventory;
    $(master,'inventory-choice').hidden=!item || service || item.item_type==='quote';
    $(master,'part-fields').hidden=$(master,'rates').hidden=!item;
    $(master,'price').value=item?.price ?? '';
    $(master,'cost').value=item?.cost ?? '';
    $(master,'expense-label').textContent=service
      ? 'Purchase expense account (optional)'
      : inventory ? 'Cost of goods sold account' : 'Purchase expense or cost of goods sold account';
    let note='The connector checks the QuickBooks name before adding this record.';
    if (item) note='Use the full income and purchase account names from QuickBooks.';
    if (inventory) note='Use the income, cost of goods sold and inventory asset account names or numbers. Enter any opening quantity and value in QuickBooks Desktop.';
    if (item?.item_type==='quote') note='This supplier quote stays in Doorks. QuickBooks will receive a Non-inventory Part.';
    if (service) note='For a service performed by PDS staff, leave the expense account blank for sales only. Enter a purchase expense account if you also buy this service from a vendor.';
    $(master,'note').textContent=note;
  }
  partType.onchange=()=>{
    expense.value=''; setAccountFields();
  };
  function recordRow(item, history) {
    const state = history ? item.state : (item.status || item.state);
    const row=element('div','', 'qbd-row');
    const info=element('div');
    row.dataset.state=state;
    if(!history && ['queued','issued'].includes(state))row.dataset.pendingId=item.id;
    info.append(element('strong',item.name),element('small',item.detail || ''));
    if(history){
      const stamp=item.received_at || item.issued_at || item.queued_at;
      const time=stamp && new Date(stamp);
      const when=time && Number.isFinite(time.getTime())?time.toLocaleString(undefined,{month:'short',day:'numeric',hour:'numeric',minute:'2-digit'}):'';
      const timing=item.received_at?'Received':item.issued_at?'Sent':'Queued';
      const ref=item.list_id && ['created','linked'].includes(state)?'QuickBooks ID '+item.list_id:'';
      info.append(element('small',[kinds[item.kind],when && timing+' '+when,ref].filter(Boolean).join(' · ')));
    }
    row.append(info,element('span',showState(state),'qbd-badge'));
    if (!history && canQueue.has(state) && /^[a-f0-9]{64}$/i.test(item.revision || '')) {
      const review = element('button','Review','btn'); review.type='button';
      review.onclick=()=> {
        if (approving) return;
        selected=item; editor.reset(); editor.hidden=false;
        const part=kind.value==='parts';
        name.maxLength=part?31:41; name.value=item.name;
        partType.value=inventoryPolicy && item.item_type==='part'?'inventory':'non_inventory';
        $(master,'selected').textContent=kinds[kind.value]+' · '+item.name;
        $(master,'prior-detail').textContent=item.detail || '';
        setAccountFields();
        name.focus();
      };
      row.append(review);
    }
    if (!history && kind.value==='parts' && item.detail==='Read the Desktop item list first.') {
      const read=element('button','Read QuickBooks items','btn');read.type='button';
      read.onclick=async()=>{
        read.disabled=true;
        try { await post('items/read',{confirm:true}); info.append(element('small','Queued. Run Update Selected in Web Connector, then find this part again.')); }
        catch(error){info.append(element('small',error.message));read.disabled=false;}
      };
      row.append(read);
    } else if (!history && kind.value==='parts') {
      const match=element('button','Match existing item','btn');match.type='button';
      match.onclick=()=>{
        match.disabled=true;
        const form=element('form'),input=element('input'),list=element('div');
        input.value=item.name;input.type='search';input.className='input';input.setAttribute('aria-label','QuickBooks item search');
        const find=element('button','Find QuickBooks item','btn');find.type='submit';form.append(input,find,list);row.append(form);
        let serial=0;
        form.onsubmit=async event=>{
          event.preventDefault();const current=++serial;list.replaceChildren();
          try{
            const data=await fetchJSON(base+'parts/'+encodeURIComponent(item.id)+'/match?term='+encodeURIComponent(input.value));
            if(current!==serial || !row.isConnected)return;
            for(const remote of data.items){
              const choose=element('button',remote.name,'btn');choose.type='button';choose.disabled=remote.id===data.previous;
              choose.onclick=async()=>{
                if(!confirm('Link '+item.name+' to '+remote.name+' in QuickBooks?'))return;
                choose.disabled=true;
                try{await post('parts/link',{local:item.id,run:data.run,remote:remote.id,previous:data.previous,revision:data.revision});await search('Saved QuickBooks link.');}
                catch(error){message.textContent=error.message;choose.disabled=false;}
              };
              list.append(choose);
            }
            if(!data.items.length)list.textContent='No matching QuickBooks items.';
          }catch(error){list.textContent=error.message;}
        };
        form.requestSubmit();
      };
      row.append(match);
    }
    return row;
  }
  async function search(done='', followId=null) {
    const n=++version;trackingId=followId;
    resetEditor(); results.replaceChildren(); message.textContent='Finding records…';
    try {
      const response=await fetchJSON(base+'masters?'+new URLSearchParams({kind:kind.value,term:term.value.trim()}));
      if (n!==version || !master.isConnected) return;
      ensureCompany(response);
      const list=response.items || [];
      results.replaceChildren(...list.map(item=>recordRow(item,false)));
      message.textContent=done || (list.length ? '' : 'No matching Doorks records.');
      ++historyVersion;presentHistory(response);scheduleRefresh();
    } catch (error) { if(n===version) message.textContent=done ? done+' '+error.message : error.message; }
  }
  kind.onchange=()=>{
    term.value='';clear();defaults={};inventoryPolicy=false;
    ++historyVersion;$(master,'auto-state').textContent='';loadPolicy();refreshHistory();
  };
  term.oninput=clear;
  $(master,'search').onsubmit=e=>{ e.preventDefault(); if(scope&&!approving) search(); };
  $(master,'cancel').onclick=()=>{ resetEditor(); term.focus(); };
  editor.onsubmit=async e=>{
    e.preventDefault();
    if (!selected || !scope || approving) return;
    if (name.value.trim().length>name.maxLength) {
      $(master,'prior-detail').textContent='Use a QuickBooks name of '+name.maxLength+' characters or fewer.';
      name.focus(); return;
    }
    const token=version;
    const title=name.value.trim();
    approving=true; $(master,'approve').disabled=true;
    try {
      const saved=await post('masters', {kind:kind.value, local:selected.id, revision:selected.revision, name:title,
        income_account:income.value.trim(),expense_account:expense.value.trim(),inventory:!asset.disabled,asset_account:asset.value.trim(),confirm:true});
      if (token===version) {
        const status=saved?.state || saved?.status;
        const result=[title,status && showState(status),saved?.detail].filter(Boolean).join(' · ');
        await search(status || saved?.detail ? result : 'Request saved for '+title+'. See recent record syncs for the result.',selected.id);
      }
    } catch (error) { if(token===version) { $(master,'prior-detail').textContent=error.message; $(master,'prior-detail').scrollIntoView({block:'nearest'}); } }
    finally { approving=false; $(master,'approve').disabled=false; }
  };
  invoice.oninput=event=>{
    if(event.target !== $(payment,'bill-check')) $(payment,'bill-check').checked=false;
    payMessage.textContent='';
  };
  invoice.onsubmit=async e=>{
    e.preventDefault();
    if(!scope || saving) return;
    const company=scope, number=$(payment,'number').value.trim().toUpperCase(), url=$(payment,'url').value.trim();
    saving=true; $(payment,'bill-save').disabled=true;
    try {
      await post('portal-invoice',{number,pay_url:url,confirm:true});
      if(scope===company) {
        invoice.reset();
        payMessage.textContent=number+(url?' · Invoice payment link saved.':' · Balance tracking saved.')
          +' The next Web Connector update checks the invoice balance.';
      }
    } catch(error) { if(scope===company) payMessage.textContent=error.message; }
    finally { saving=false; $(payment,'bill-save').disabled=false; }
  };
  return {
    update(state) {
      const ready=Boolean(state?.verified_at && !state.setup_issue);
      const next=ready ? JSON.stringify([state.company_scope,state.company,state.file]) : '';
      company=ready?state.company_scope:'';
      examples=ready?(state.item_catalog?.account_examples || []):[];
      if(next!==scope) {
        ++historyVersion; clearTimeout(refreshTimer);
        defaults={};inventoryPolicy=false;lastHistory='';recent.replaceChildren();activity.hidden=true;
        $(master,'auto-state').textContent='';wasVisible=false;
        scope=next; clear(); auto.open=false; loadPolicy(); term.value=''; invoice.reset(); payMessage.textContent='';
      }
      master.hidden=payment.hidden=!ready;
      if(visible()&&!wasVisible){wasVisible=true;refreshHistory();}
    }
  };
};
