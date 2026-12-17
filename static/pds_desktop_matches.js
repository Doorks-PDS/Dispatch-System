/* Office tools for the verified Desktop company. */
window.pdsDesktopMatches = function (host, fetchJSON, refresh, inline=false, onLinked=null) {
  const base = '/pds-quickbooks/desktop/';
  function node(tag, text, className) {
    const el = document.createElement(tag);
    if (text !== undefined) el.textContent = text;
    if (className) el.className = className;
    return el;
  }
  function post(path, data) {
    return fetchJSON(base + path, {method:'POST', headers:{'Content-Type':'application/json'}, body:JSON.stringify(data)});
  }
  function button(text, fn) {
    const el = node('button', text, 'btn');
    el.type = 'button';
    el.onclick = async () => {
      el.disabled = true;
      try { await fn(); }
      catch (error) { message.textContent = error.message; }
      finally { el.disabled = false; }
    };
    return el;
  }
  function search(label) {
    const el = node('input', undefined, 'input');
    el.type = 'search';
    el.placeholder = label;
    el.setAttribute('aria-label', label);
    el.maxLength = 160;
    return el;
  }
  const kind = node('select', undefined, 'input');
  kind.setAttribute('aria-label', 'Doorks record type');
  for (const [value, title] of Object.entries({customers:'Customers', suppliers:'PO suppliers', vendors:'Service vendors'})) {
    const opt = node('option', title); opt.value = value; kind.append(opt);
  }
  const local = search('Find a Doorks account');
  const remote = search('Find a QuickBooks name');
  const message = node('p', '', 'qbh-muted'); message.setAttribute('role', 'status');
  const results = node('div', undefined, 'qbh-invoices');
  const counterparts = node('div', undefined, 'qbh-invoices');
  const localForm = node('div', undefined, 'qbh-toolbar');
  localForm.append(kind, local, button('Find account', findLocal));
  const remoteForm = node('div', undefined, 'qbh-toolbar');
  remoteForm.append(remote, button('Find QuickBooks name', findRemote));
  const searchBox = node('div');
  const selectedLabel = node('strong');
  searchBox.append(localForm, results, selectedLabel, remoteForm, counterparts);
  let localId = '', serial = 0, catalog = '', company = '';
  let localTimer, remoteTimer;
  async function findLocal() {
    clearTimeout(localTimer);
    const id = ++serial;
    localId = '';
    selectedLabel.textContent = '';
    remoteForm.hidden = true; counterparts.replaceChildren(); results.replaceChildren();
    const data = await fetchJSON(base+'directory/'+kind.value+'?term='+encodeURIComponent(local.value));
    if (id !== serial || !host.isConnected) return;
    for (const item of data.items) {
      results.append(button([item.name, item.address].filter(Boolean).join(' · '), async () => {
        localId = item.id; remote.value = ''; results.replaceChildren();
        selectedLabel.textContent = 'Doorks · '+item.name;
        remoteForm.hidden = false;
        await findRemote();
      }));
    }
    message.textContent = data.more ? 'Narrow the search to see more accounts.' : data.items.length ? '' : 'No matching Doorks accounts.';
  }
  async function findRemote() {
    clearTimeout(remoteTimer);
    if (!localId) return;
    const id = ++serial;
    counterparts.replaceChildren();
    const path = 'directory/'+kind.value;
    const data = await fetchJSON(base+path+'?'+new URLSearchParams({local:localId, term:remote.value}));
    if (id !== serial || !host.isConnected) return;
    selectedLabel.textContent='Doorks · '+data.local_name;
    message.textContent = data.items.length ? (data.more ? 'Narrow the QuickBooks search to see more results.' : '') : 'No matching QuickBooks names.';
    if(!data.linked_id && kind.value==='customers' && !remote.value.trim()){
      const customer=localId;
      let requestedHere=false;
      const holder=node('div',undefined,'qbh-account-add');
      counterparts.append(holder);
      const lookup=async()=>{
        const records=await fetchJSON(base+'masters?'+new URLSearchParams({kind:'customers',term:data.local_name}));
        if(id!==serial || !holder.isConnected || customer!==localId)return;
        const row=records.items.find(r=>r.id===customer);
        if(!row)return;
        holder.replaceChildren();
        if(row.status==='available'){
          const edit=node('input',undefined,'input');
          edit.setAttribute('aria-label','New QuickBooks customer name');
          edit.maxLength=41;edit.value=row.name;
          const queue=button('Create customer in QuickBooks',async()=>{
            if(!edit.value.trim()||edit.value.trim().length>41){message.textContent='Use a customer name of 41 characters or fewer.';return;}
            const result=await post('masters',{kind:'customers',local:customer,name:edit.value.trim(),revision:row.revision,confirm:true});
            if(id!==serial)return;
            requestedHere=true;
            holder.replaceChildren(node('strong','Customer saved in Doorks · Waiting for Web Connector'));
            message.textContent='QuickBooks will check for duplicates and link the verified customer automatically.';
            setTimeout(check,7000);
          });
          holder.append(edit,queue);
        }else if(row.status==='linked'){
          holder.append(node('strong','Linked · '+row.detail));
          if(requestedHere && onLinked)await onLinked();
          else if(inline)await refresh(false);
        }else{
          holder.append(node('strong',row.detail||row.status));
          if(['queued','issued'].includes(row.status))setTimeout(check,10000);
        }
      };
      let attempts=0;
      function check(){
        if(id===serial && holder.isConnected && ++attempts<=60)lookup().catch(()=>{message.textContent='Refresh to see the latest customer status.';});
      }
      check();
    }
    for (const item of data.items) {
      const card = node('div', undefined, 'qbh-invoice');
      const isLinked = data.linked_id === item.id;
      card.append(node('strong', item.name), node('small', [item.company !== item.name && item.company, item.address, item.phone, item.email].filter(Boolean).join(' · '), 'qbh-muted'));
      const target = {local:localId, run:data.run, remote:item.id};
      const shared = kind.value==='customers' && !isLinked && item.billing_links>0;
      if(item.billing_links>1 || shared) card.append(node('small',item.billing_links+' Doorks customer record(s) use this payer.','qbh-muted'));
      if (!isLinked) {
        const withBilling = node('input');
        withBilling.type='checkbox';
        if (kind.value==='customers' && (item.email || item.cc)) {
          withBilling.checked=!shared;
          const label=node('label');
          label.append(withBilling,document.createTextNode(' Fill empty invoice billing fields'),node('small',[item.email && ' To: '+item.email,item.cc && ' CC: '+item.cc].filter(Boolean).join(' · '),'qbh-muted'));
          card.append(label);
        }
        card.append(button(shared ? 'Use shared billing account' : data.linked_id ? 'Change link to this account' : 'Link this account', async () => {
          if (shared && !window.confirm('Bill '+data.local_name+' to '+item.name+' alongside its other Doorks customers?')) return;
          if (data.linked_id && !window.confirm('Replace the QuickBooks account link for '+data.local_name+'?')) return;
          const result=await post(path+'/link', {...target, name:data.local_name, previous:data.linked_id,shared_billing:shared,copy_billing:withBilling.checked});
          if (id === serial) {
            if(onLinked)await onLinked();
            else {await findRemote(); await refresh(false);}
            if(result.billing==='Review change' || result.billing==='Check email format') message.textContent='Customer linked. Review billing differences under Invoice billing recipients.';
          }
        }));
      } else {
        card.prepend(node('small', 'Linked QuickBooks account', 'qbh-muted'));
        if(kind.value==='customers') card.append(button('Remove billing link',async()=>{
          if(!window.confirm('Remove the billing link for '+data.local_name+'? Previously posted transactions stay in QuickBooks.')) return;
          await post(path+'/unlink',target); await findRemote(); await refresh(false);
        }));
        const fields = node('details'), previous = {};
        fields.append(node('summary', 'Review contact details'));
        const labels = {email:kind.value==='customers'?'General contact email':'Email', phone:'Phone', address:kind.value === 'customers' ? 'Billing address' : 'Address', contact:'Contact'};
        for (const [k, old] of Object.entries(data.fields)) {
          if (!item[k] || item[k] === old) continue;
          const box = node('input'); box.type = 'checkbox';
          box.onchange = () => { if (box.checked) previous[k] = old; else delete previous[k]; save.disabled = !Object.keys(previous).length; };
          const line = node('label'); line.style.display = 'block';
          line.append(box, document.createTextNode(' '+labels[k]+' · '+(old || '(empty)')+' → '+item[k]));
          fields.append(line);
        }
        const save = button('Update selected Doorks fields', async () => {
          await post(path+'/contacts', {...target, previous});
          if (id === serial) { await findRemote(); message.textContent='Contact details updated.'; }
        });
        if (fields.childElementCount > 1) {save.disabled=true; fields.append(save); card.append(fields);}
      }
      counterparts.append(card);
    }
  }
  function clearSelection() {
    clearTimeout(localTimer); clearTimeout(remoteTimer);
    ++serial; localId = ''; remote.value = ''; selectedLabel.textContent = '';
    results.replaceChildren(); counterparts.replaceChildren(); remoteForm.hidden = true;
  }
  kind.onchange = () => {clearSelection(); local.value = ''; message.textContent = '';};
  local.oninput = () => {
    clearSelection();
    if(local.value.trim()) localTimer=setTimeout(()=>{if(host.isConnected)findLocal().catch(err=>{message.textContent=err.message;});},240);
  };
  remote.oninput = () => {
    ++serial; counterparts.replaceChildren();clearTimeout(remoteTimer);
    remoteTimer=setTimeout(()=>{if(host.isConnected && localId)findRemote().catch(err=>{message.textContent=err.message;});},240);
  };
  function enter(input, fn) {
    input.onkeydown = e => {if(e.key === 'Enter') { e.preventDefault(); fn().catch(err=>{message.textContent=err.message;}); }};
  }
  enter(local, findLocal); enter(remote, findRemote);
  const stats = node('p', '', 'qbh-muted');
  const read = button('Read customer and vendor lists', async () => {
    await post('directory/read', {confirm:true}); await refresh(false);
  });
  const itemStatus = node('p', '', 'qbh-muted');
  const readItems = button('Read QuickBooks items', async () => {
    await post('items/read', {confirm:true}); await refresh(false);
  });
  if(inline){
    host.classList.add('qbh-inline-match');
    host.append(searchBox,message,read);
    localForm.hidden=true;
  }else{
    host.append(node('h4','Customer and vendor matches'),searchBox,message,stats,read,
      node('h4','Parts, labor and charges'),itemStatus,readItems);
  }
  function updated(value) {
    const time=Date.parse(value);
    return Number.isFinite(time) ? ' · '+new Date(time).toLocaleString() : '';
  }
  return {
    update(state) {
      const directory = state?.directory || {};
      host.hidden = !state?.verified_at || Boolean(state.setup_issue);
      const scope = state?.company+'|'+state?.file;
      if (catalog !== directory.run || company !== scope || host.hidden) {
        clearSelection(); local.value=''; catalog = directory.run; company = scope; message.textContent='';
      }
      read.disabled = !!directory.requested;
      if(inline)read.hidden=Boolean(catalog);
      const items = state?.item_catalog || {};
      readItems.disabled = Boolean(items.requested);
      itemStatus.textContent = items.requested ? 'Item list queued for the next Web Connector run.' :
        items.run ? (items.count||0)+' active QuickBooks items'+updated(items.updated_at) :
        'Read the QuickBooks item list to select parts and charges during posting review.';
      searchBox.hidden = !catalog;
      const counts = directory.counts || {};
      stats.textContent = [catalog && ((counts.Customer||0)+(counts.Customer===1?' customer · ':' customers · ')+(counts.Vendor||0)+(counts.Vendor===1?' vendor':' vendors')+updated(directory.updated_at)),
        directory.requested && 'Queued. On the server choose Doorks → Update Selected, then click Check result here.'].filter(Boolean).join(' · ');
    },
    async open(kindValue, name, accountId='') {
      clearSelection(); kind.value=kindValue; local.value=name;
      if(inline && catalog){
        if(!accountId){message.textContent='Select the Doorks account on the source document, then refresh.';return;}
        localId=accountId;remoteForm.hidden=false;remote.focus();
        try{await findRemote();}catch(err){message.textContent=err.message;}
        return;
      }
      if(!inline)host.scrollIntoView({block:'center'});
      if (catalog) {try { await findLocal(); } catch (err) { message.textContent=err.message; }}
      else {read.focus(); message.textContent='Read the QuickBooks lists to find a match.';}
    },
    postingControls(card, row, kind, receipt, prepare=null, afterAction=()=>refresh(false), savedCompany='') {
      const area = node('div', undefined, 'qbh-desktop-post');
      const info = node('p', receipt?.message || '', 'qbh-muted');
      info.setAttribute('role', 'status');
      const url = 'posting/'+kind+'/'+encodeURIComponent(row.number);
      const title = kind === 'invoice' ? 'invoice' : 'purchase order';
      function action(text, fn) {
        return button(text, async () => {
          try { await fn(); }
          catch (err) { info.textContent = err.message; }
        });
      }
      if (receipt?.state === 'created') {
        area.append(action('Confirm '+receipt.reference, async () => {
          await post('numbers/'+kind+'/'+encodeURIComponent(row.number)+'/confirm',{check_id:receipt.id});
          await afterAction();
        }));
      }
      if (receipt?.state === 'blocked' && receipt.message?.includes('Possible existing transaction')) {
        area.append(action('Find existing '+title+' in QuickBooks',async()=>{
          await post('numbers/'+kind+'/'+encodeURIComponent(row.number)+'/check',{reference:''});
          await afterAction();
        }));
      }
      if(kind==='invoice' && receipt?.can_review_duplicate){
        const match=receipt.duplicate_candidate;
        area.append(action(match?'Different job · queue this invoice':'Identify matching invoice',async()=>{
          if(match && !window.confirm('Is QuickBooks invoice #'+match.reference+' ($'+match.total+') for a different job than '+row.number+'? The next sync will check again before creating this invoice.'))return;
          await post(url+'/other-invoice',{post_id:receipt.id,txn:match?.txn||''});
          await afterAction();
        }));
      }
      if (receipt?.retry_check_id && row.matched_account) {
        area.append(action('Retry corrected '+(kind === 'invoice' ? 'invoice' : 'PO'), async () => {
          const question = 'Did QuickBooks report an XML parsing error for '+row.number+'?'+
            '\n\nQueue this '+title+' for '+row.matched_account+' ($'+row.total+
            ') using the same item mappings? The next Web Connector run will check for duplicates before creating it.\n\nClick Cancel if the earlier result was different.';
          if (!window.confirm(question)) return;
          await post(url+'/retry', {post_id:receipt.id, check_id:receipt.retry_check_id, confirmed_parse_rejection:true});
          await afterAction();
        }));
      }
      if (receipt?.state === 'queued') {
        area.append(action('Cancel queued request', async () => {
          await post(url+'/cancel', {check_id:receipt.id});
          await afterAction();
        }));
      }
      if (row.matched_account && (!receipt || ['blocked','cancelled'].includes(receipt.state))) {
        let working=false;
        async function open(quick){
          if(working)return;
          working=true;review.disabled=true;fast.disabled=true;
          try {
          if(prepare)await prepare();
          const data = await fetchJSON(base+url);
          const saved=data.saved_settings;
          const defaults=saved || data.learned_settings;
          const choices=data.item_catalog?.account_examples||[];
          const accounts={...data.account_defaults};
          if(!accounts.ItemNonInventory && choices.length===1 && choices[0].count>=2)accounts.ItemNonInventory=choices[0];
          const current=data.document_version===row.fingerprint && Number(data.total)===Number(row.total) && data.party_name===row.matched_account && data.party===row.matched_list_id;
          if(!area.isConnected)return;
          if(savedCompany && data.company_scope!==savedCompany){
            info.textContent='The connected QuickBooks company changed. Reopen this document.';return;
          }
          if(quick && !receipt && saved && current){
            await post(url,{confirm:true,use_saved_matches:true,save_returned_number:true,token:data.token,
              items:data.lines.map(l=>l.match.name),item_ids:data.lines.map(l=>l.match.id),
              item_run:data.item_catalog.run,...saved});
            await afterAction();return;
          }
          info.textContent=quick?'Review the current document and its item and tax choices below.':'';
          const form = node('form', undefined, 'qbh-post-review');
          form.append(node('strong', 'Create '+title+' in '+data.company), node('p',
            row.number+' · '+data.party_name+' · $'+data.total+' · Job '+data.job));
          function field(label, value, limit) {
            const input = node('input', undefined, 'input');
            input.value = value || ''; input.required = true; input.maxLength = limit;
            const group = node('label', label);
            group.append(input); form.append(group); return input;
          }
          let watching=false;
          function watchConnector(){
            if(watching)return;
            watching=true;
            let attempts=0;
            async function check(){
              if(!form.isConnected || ++attempts>120)return;
              try{
                const latest=await fetchJSON(base+url);
                if(latest.item_catalog?.run!==data.item_catalog?.run || latest.lines.some((line,i)=>
                  line.master_status!==data.lines[i]?.master_status || line.match?.id!==data.lines[i]?.match?.id)){
                  if(!form.isConnected)return;
                  if(latest.token!==data.token||latest.company_scope!==data.company_scope||latest.item_catalog?.run!==data.item_catalog?.run){
                    info.textContent='Document or catalog refreshed. Reload matches before queueing.';
                    watching=false;return;
                  }
                  for(const [i,line] of latest.lines.entries()){
                    if(!items[i].dataset.requestId || line.master_request!==items[i].dataset.requestId)continue;
                    const state=items[i].parentElement.nextElementSibling;
                    if(line.match?.id && ['linked','created'].includes(line.master_status)){
                      items[i].value=line.match.name;items[i].dataset.itemId=line.match.id;
                      delete items[i].dataset.requestId;
                      state.textContent='Confirmed in QuickBooks · '+line.match.name+' · Saved in Doorks';
                      data.lines[i]=line;
                    }else if(line.master_status==='blocked'||line.master_status==='rejected'||line.master_status==='review'){
                      state.textContent=line.master_detail+' Reload matches to review.';
                      items[i].dataset.blocked='true';
                    }else if(line.master_detail)state.textContent=line.master_detail;
                  }
                  if(!items.some(input=>input.dataset.requestId)){watching=false;return;}
                }
              }catch{ /* Keep the open review available during a temporary disconnect. */ }
              setTimeout(check,5000);
            }
            setTimeout(check,5000);
          }
          const catalog = data.item_catalog || {};
          if(catalog.requested)watchConnector();
          {
            const notice = node('small', catalog.requested ? 'Item list queued for the next Web Connector run.' :
              catalog.run ? 'Refresh after adding an item directly in Desktop.' : 'Read your QuickBooks item list to choose from active parts and charges.', 'qbh-muted');
            form.append(notice, action('Reload matches from Doorks',async()=>{form.remove();review.hidden=false;await open(false);}));
            if (!catalog.requested) form.append(action(catalog.run ? 'Refresh QuickBooks items' : 'Read QuickBooks items', async () => {
              await post('items/read', {confirm:true});
              notice.textContent='Queued. Run Update Selected for Doorks in Web Connector.';watchConnector();
            }));
          }
          function picker(label, initial, category, limit, suggestion='', ambiguous=false) {
            const input = field(label, initial?.name || '', limit);
            input.dataset.itemId = initial?.id || '';
            input.autocomplete = 'off';
            const note = node('small', initial?.reason || (ambiguous?'Multiple QuickBooks items match. Choose the one you use.':''), 'qbh-muted');
            form.append(note);
            if (!catalog.run) {
              input.oninput = () => {input.dataset.itemId=''; note.textContent='';};
              return input;
            }
            window.pdsDesktopItemPicker(input, note, term => {
              const params = new URLSearchParams({term, run:catalog.run, category});
              return fetchJSON(base+'items?'+params);
            }, suggestion);
            return input;
          }
          const items = data.lines.map(line => picker(
            'QuickBooks item for '+(line.description || line.code || line.suggested)+' ('+line.quantity+' × $'+line.rate+')',
            line.match || (!catalog.run && line.suggested ? {name:line.suggested} : null), 'line', 159, line.code || line.suggested || line.description, line.ambiguous));
          const pendingLinks=new Set();
          const editors=[];
          const queueOnMatch=Boolean(savedCompany && !receipt && current);
          function updateQueueLabel(){
            const adding=editors.filter(e=>e?.active()).length;
            const pending=items.some(i=>i.dataset.requestId);
            submit.textContent=adding?'Create '+adding+' item'+(adding===1?'':'s')+' & queue '+title:
              pending?'Queue '+title+' after item sync':'Queue '+title+' for QuickBooks';
          }
          const trusted=match=>Boolean(match && (match.verified_code || ['Previously used','Approved catalog link','Saved charge match'].includes(match.reason)));
          items.forEach((input,index)=>{
            const line=data.lines[index], group=input.parentElement;
            const summary=node('div',undefined,'qbh-saved-line');
            const name=node('span');
            const edit=action('✎',async()=>{summary.hidden=true;group.hidden=false;input.focus();});
            edit.setAttribute('aria-label','Change match for '+(line.code||line.description));
            function showMatch(text){
              name.textContent=(line.code||line.description)+' → '+text;
              group.hidden=true;summary.hidden=false;
            }
            summary.append(name,edit);group.before(summary);summary.hidden=true;
            if(trusted(line.match))showMatch(line.match.name);
            let clearHint=()=>{};
            if(!trusted(line.match) && line.can_remember){
              const state=node('small',line.match_detail||line.master_detail||'','qbh-muted');
              state.setAttribute('role','status');group.after(state);
              function waiting(requestId,itemName){
                input.value=itemName;input.dataset.itemId='';input.dataset.requestId=requestId;
                input.disabled=true;input.required=false;
                state.textContent='Saved in Doorks · Waiting for QuickBooks to confirm '+itemName;
                watchConnector();
              }
              if(['queued','issued'].includes(line.master_status) && line.master_request){
                waiting(line.master_request,line.master_name);
              }else if(!line.ambiguous && !['created','linked','uncertain','review'].includes(line.master_status)){
                const setup=node('div',undefined,'qbd-edit');setup.hidden=true;
                const choose=action('Create item in QuickBooks',async()=>{
                  setup.hidden=!setup.hidden;
                  input.required=setup.hidden;input.disabled=!setup.hidden;
                  choose.textContent=setup.hidden?'Create item in QuickBooks':'Use an existing item';
                  if(!setup.hidden){fillDefaults(false);qbName.focus();}
                  updateQueueLabel();
                });
                if(line.suggest_create)choose.title=line.match_detail;
                function entry(label,control){const field=node('label',label);field.append(control);setup.append(field);return control;}
                const type=entry('Doorks item type',node('select',undefined,'input'));
                for(const [value,label] of [['part','Part'],['service','Service'],['quote','Quoted item']])type.add(new Option(label,value));
                type.value=line.source_type||'part';type.disabled=Boolean(line.source_type);
                const tracking=entry('QuickBooks item type',node('select',undefined,'input'));
                tracking.add(new Option('Non-inventory part','non_inventory'));tracking.add(new Option('Inventory part','inventory'));
                tracking.value=data.inventory_default?'inventory':'non_inventory';
                const qbName=entry('QuickBooks item name',node('input',undefined,'input'));
                qbName.value=line.code||line.description||'';qbName.maxLength=31;
                const accountList=entry('Accounts from QuickBooks',node('select',undefined,'input'));
                accountList.add(new Option('Choose a pair or enter below',''));
                choices.forEach((v,i)=>accountList.add(new Option(v.income+' / '+v.expense,String(i))));
                const income=entry('Sales income account',node('input',undefined,'input'));
                const expense=entry('Purchase expense account',node('input',undefined,'input'));
                const asset=entry('Inventory asset account',node('input',undefined,'input'));
                for(const field of [income,expense,asset]){field.placeholder='Account name or number';field.maxLength=159;}
                const hint=node('small');setup.append(hint);
                function inventory(){return type.value==='part' && tracking.value==='inventory';}
                function entity(){return type.value==='service'?'ItemService':inventory()?'ItemInventory':'ItemNonInventory';}
                function fillDefaults(reset){
                  tracking.parentElement.hidden=type.value!=='part';asset.parentElement.hidden=!inventory();
                  accountList.parentElement.hidden=!choices.length||entity()!=='ItemNonInventory';
                  const preset=accounts[entity()]||{};
                  for(const [key,field] of [['income',income],['expense',expense],['asset',asset]]){
                    if(reset || !field.value)field.value=preset[key]||'';
                  }
                  hint.textContent=type.value==='quote'?'QuickBooks type · Non-inventory Part':
                    preset.income?'Check these accounts before queueing.':'Enter the accounts once. Doorks remembers confirmed choices.';
                }
                accountList.onchange=()=>{
                  const pair=choices[accountList.value];
                  if(pair){income.value=pair.income;expense.value=pair.expense;}
                };
                type.onchange=tracking.onchange=()=>{accountList.value='';fillDefaults(true);};fillDefaults(true);
                function validate(){
                  if(!qbName.value.trim()||qbName.value.trim().length>31||qbName.value.includes(':')){
                    qbName.focus();throw Error('Enter a QuickBooks item name of 1–31 characters without a colon.');
                  }
                  if((inventory()&&!asset.value.trim()) || !income.value.trim() || ((type.value!=='service'||kind==='supplier_po') && !expense.value.trim())){
                    state.textContent='Enter the applicable QuickBooks accounts.';throw Error(state.textContent);
                  }
                }
                async function create(){
                  validate();
                  const payload={confirm:true,include_receipt:true,token:data.token,item_run:catalog.run,index,item_type:type.value,inventory:inventory(),
                    asset_account:inventory()?asset.value.trim():'',name:qbName.value.trim(),income_account:income.value.trim(),expense_account:expense.value.trim()};
                  pendingLinks.add(index);queue.disabled=choose.disabled=true;
                  try{
                    const receipt=await post(url+'/create-item',payload);
                    if(!receipt.request_id)throw Error('Reload matches to verify the item request.');
                    accounts[entity()]={income:payload.income_account,expense:payload.expense_account,asset:payload.asset_account};
                    setup.hidden=true;choose.hidden=true;waiting(receipt.request_id,receipt.name);
                    updateQueueLabel();
                  }catch(error){state.textContent=error.message;throw error;}
                  finally{pendingLinks.delete(index);queue.disabled=choose.disabled=false;}
                }
                editors[index]={active:()=>!setup.hidden,validate,create};
                const queue=action('Approve item for next sync',create);
                queue.title='Save this item separately. The document will stay open for review.';
                setup.append(queue);state.after(choose,setup);
                clearHint=()=>{state.textContent='';choose.hidden=true;setup.hidden=true;};
              }
            }
            if(!line.can_remember)return;
            input.addEventListener('pds-item-selected',async e=>{
              if(pendingLinks.has(index))return;
              pendingLinks.add(index);input.disabled=true;
              let linked=false;
              try{
                const saved=await post(url+'/line-match',{index,token:data.token,item_run:catalog.run,item_id:e.detail.id,previous:line.stored_match_id||''});
                line.stored_match_id=saved.id;line.match={...saved,reason:'Previously used'};
                clearHint();
                showMatch(saved.name);info.textContent=line.document_line_key?'Match saved for this document line.':'Match saved for future documents.';
                linked=true;
              }catch(error){input.dataset.itemId='';input.value='';info.textContent=error.message;}
              finally{input.disabled=false;pendingLinks.delete(index);}
              if(linked && queueOnMatch)await finishMatch();
            });
          });
          if(catalog.run)form.append(node('small','Selected matches save automatically. New items sync before the document.','qbh-muted'));
          const taxable = kind === 'invoice' && data.lines.some(line => line.taxable);
          const exempt = kind === 'invoice' && data.lines.some(line => !line.taxable);
          const taxItem = taxable && picker('QuickBooks sales tax item at '+data.tax_rate+'%', defaults?.tax_item?{name:defaults.tax_item,id:defaults.tax_item_id,reason:'Previously used'}:data.preferred_tax, 'tax', 31);
          const taxCode = taxable && field('Taxable sales tax code', defaults?.taxable_code || 'Tax', 3);
          const exemptCode = exempt && field('Non-taxable sales tax code', defaults?.exempt_code || 'Non', 3);
          const terms = data.terms && field('QuickBooks terms matching '+data.terms, defaults?.terms || data.terms, 31);
          const unchanged=[taxItem,taxCode,exemptCode,terms].filter(Boolean).map(field=>{
            const value=field.value,id=field.dataset.itemId;
            return ()=>field.value===value && field.dataset.itemId===id;
          });
          async function finishMatch(){
            // Keep manual choices in place if the user is still editing another field.
            if(!form.isConnected || pendingLinks.size || submit.disabled ||
              editors.some(e=>e?.active()) || !unchanged.every(check=>check()) ||
              items.some((input,i)=>input.dataset.blocked || (!input.dataset.requestId &&
                (!input.dataset.itemId || !input.parentElement.hidden || !trusted(data.lines[i].match)))))return;
            submit.disabled=true;form.inert=true;
            try{
              const status=await post(url+'/queue-ready',{company_scope:savedCompany,fingerprint:row.fingerprint});
              if(status.state==='needs_review')info.textContent='Match saved. '+status.message;
              else await afterAction();
            }catch(error){info.textContent='Match saved. Check QuickBooks Activity before retrying. '+error.message;}
            finally{form.inert=false;submit.disabled=false;}
          }
          if(queueOnMatch)form.prepend(node('small','Choosing the final item queues this document when all saved settings are verified.','qbh-muted'));
          form.append(node('p','Use the item names from your QuickBooks Item List. The next Web Connector run creates this document and saves its assigned number in Doorks.'));
          const submit = node('button','Queue '+title+' for QuickBooks','btn btn-orange');
          submit.type = 'submit';updateQueueLabel();
          form.append(submit, action('Cancel',async () => {form.remove(); review.hidden=false;fast.hidden=Boolean(receipt);if(prepare)await afterAction();}));
          form.onsubmit = async event => {
            event.preventDefault();
            if(submit.disabled || pendingLinks.size) return;
            if(items.some(input=>input.dataset.blocked)){info.textContent='An item needs review. Reload matches to correct it.';return;}
            submit.disabled = true;
            try {
              const adding=editors.filter(e=>e?.active());
              for(const editor of adding)editor.validate();
              for(const editor of adding)await editor.create();
              if(items.some(input=>input.disabled && !input.dataset.itemId && !input.dataset.requestId))throw Error('Check pending item links.');
              await post(url,{confirm:true,save_returned_number:true,token:data.token,items:items.map(input=>input.value.trim()),
                master_requests:items.map(input=>input.dataset.requestId||''),
                item_ids:items.map(input=>input.dataset.itemId),item_run:catalog.run || '',tax_item_id:taxItem?.dataset?.itemId || '',
                terms:terms?.value || '',tax_item:taxItem?.value || '',taxable_code:taxCode?.value || '',exempt_code:exemptCode?.value || ''});
              await afterAction();
            } catch(err) {info.textContent=err.message; submit.disabled=false;}
          };
          review.hidden=true;fast.hidden=true;area.insertBefore(form,info);items.find(input=>!input.parentElement.hidden)?.focus();
          }finally{working=false;review.disabled=false;fast.disabled=false;}
        }
        const review=action('Review for QuickBooks',()=>open(false));
        const fast=action('Queue with saved matches',()=>open(true));
        fast.hidden=Boolean(receipt);
        fast.title='Queue this '+title+' for '+row.matched_account+' ($'+row.total+') if the saved choices fit. Otherwise open review.';
        area.append(fast,review);
        if(savedCompany)queueMicrotask(()=>open(false).catch(error=>{info.textContent=error.message;}));
      }
      area.append(info); card.append(area);
    },
    numberControls(card, row, kind, check, afterAction=()=>refresh(false)) {
      const box = node('details');
      box.append(node('summary', 'Find assigned QuickBooks number'));
      const label = kind==='invoice' ? 'QuickBooks invoice number' : 'QuickBooks PO number';
      const input = search(label+' (optional)'); input.maxLength=11; input.value=check?.reference || '';
      const info = node('small', check?.message || '', 'qbh-muted'); info.setAttribute('role','status');
      const url = 'numbers/'+kind+'/'+encodeURIComponent(row.number);
      const action = (text, fn) => button(text, async () => {
        try {await fn(); await afterAction();} catch (err) {info.textContent=err.message;}
      });
      box.append(input, action('Check in QuickBooks', async () => {
        await post(url+'/check', {reference:input.value.trim()});
      }), info);
      if (check?.state === 'matched') {
        box.append(action('Confirm '+check.reference, async () => {
          await post(url+'/confirm', {check_id:check.id});
        }));
      }
      if (check) box.open=true;
      card.append(box);
    }
  };
};
