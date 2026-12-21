/* Moses PDS intake: explicit saved-record identity reconciliation.
   Search suggestions never create, merge, or rename customer records. */
(function (root) {
  'use strict';
  const str = x => String(x == null ? '' : x).trim();
  // Keep this strict key for ownership and replacement checks. Legal-suffix
  // normalization belongs to search only, not to customer/address identity.
  const words = x => str(x).normalize('NFKD').replace(/[\u0300-\u036f]/g, '').toLowerCase()
    .replace(/\b(?:[a-z]\s*\.\s*)+[a-z]\b\.?/g, value => value.replace(/[.\s]/g, '')+' ')
    .replace(/[’']/g, '').replace(/&/g, ' and ')
    .replace(/[^a-z0-9]+/g, ' ').trim().replace(/\s+/g, ' ');
  function companyKey(value) {
    let key = words(value).replace(/^the\s+/, '');
    // Only trailing legal endings are removed. Preserve meaningful middle words
    // such as "Company" in "Irvine Company Management" and all location numbers.
    const ending = /(?:^|\s)(?:limited liability company|limited liability partnership|l l c|p l l c|l l p|l p|llc|pllc|llp|lp|incorporated|inc|corporation|corp|limited|ltd|company|co)$/;
    let previous;
    do { previous = key; key = key.replace(ending, '').trim(); } while (key !== previous);
    return key;
  }
  const generic = new Set(['and','of','for','at','the','service','services','management','property','properties','group','holdings','real','estate','systems','system','construction','solutions','building','buildings','company']);
  function withinEdits(a, b, limit) {
    if (Math.abs(a.length - b.length) > limit) return false;
    let previous = Array.from({length:b.length+1}, (_, i) => i);
    for(let i=1;i<=a.length;i++) {
      const current=[i]; let low=i;
      for(let j=1;j<=b.length;j++) {
        current[j]=Math.min(current[j-1]+1, previous[j]+1, previous[j-1]+(a[i-1]===b[j-1]?0:1));
        low=Math.min(low,current[j]);
      }
      if(low>limit)return false;
      previous=current;
    }
    return previous[b.length]<=limit;
  }
  const normStreet = x => str(x).toLowerCase().replace(/\b(avenue|ave\.?|street|st\.?|drive|dr\.?|road|rd\.?|boulevard|blvd\.?|lane|ln\.?)\b/g, m => ({avenue:'ave',street:'st',drive:'dr',road:'rd',boulevard:'blvd',lane:'ln'}[m.replace(/\.$/,'')] || m.replace(/\.$/,'')) )
    .replace(/[^a-z0-9]+/g, ' ').trim().replace(/\s+/g, ' ');
  function addressParts(x) {
    const v = str(x);
    const zip = (v.match(/\b\d{5}(?:-\d{4})?\b/) || [])[0] || '';
    const front = v.split(',')[0].replace(/\b(?:San Diego|La Jolla|Escondido|Carlsbad|Oceanside|Irvine)\b.*$/i, '').trim();
    return {street: normStreet(front), zip:zip.slice(0,5)};
  }
  const customerName = row => str(row?.company_name || row?.name || row?.customer_name);
  const addressOwner = row => str(row?.company_name || row?.customer || row?.customer_name);
  const addressValue = row => str(row?.address || row?.formatted_address || row?.job_site_address);
  // Rankings are search suggestions, never proof that two companies are the same.
  function companyCandidates(name, records) {
    const exact = words(name), key = companyKey(name);
    if (!key || key.length>500) return [];
    const scored = [], seen = new Set();
    const keyTokens = new Set(key.split(' ').filter(Boolean));
    const keyNumbers = (key.match(/\d+/g)||[]).join(' ');
    for(const row of (Array.isArray(records)?records:[])) {
      if(!row || typeof row!=='object')continue;
      const value = customerName(row), canonical = words(value), candidate = companyKey(value);
      // Do not collapse distinct LLC/Inc records merely because their search keys match.
      const identity = str(row.id) ? str(row.id)+'\n'+canonical : canonical;
      if(!candidate || candidate.length>500 || seen.has(identity))continue;
      seen.add(identity);
      const numbers = (candidate.match(/\d+/g)||[]).join(' ');
      const tokens = new Set(candidate.split(' ').filter(Boolean));
      const shared=[...keyTokens].filter(t=>tokens.has(t));
      const distinctive=shared.some(t=>!generic.has(t)&&t.length>=3);
      let score=0, kind='', reason='';
      if(canonical===exact) { score=3; kind='exact'; reason='Saved name'; }
      else if(candidate===key) { score=2; kind='normalized'; reason='Company name match'; }
      // Different explicit store/site numbers must never become a fuzzy match.
      else if(keyNumbers && numbers && keyNumbers!==numbers)continue;
      else if(key.length>=3 && candidate.startsWith(key) && !generic.has(key)) {
        score=1.6; kind='partial'; reason='Name starts with your search';
      } else if(distinctive && (shared.length===keyTokens.size || shared.length===tokens.size)) {
        score=1.4+shared.length/Math.max(keyTokens.size,tokens.size)*0.1;
        kind='partial'; reason='Related name — confirm company';
      } else if(distinctive && shared.length/Math.max(keyTokens.size,tokens.size)>=0.65) {
        score=1.2; kind='similar'; reason='Similar name — confirm company';
      } else if(key.length>=6 && candidate.length>=6 &&
          [...keyTokens].some(t=>!generic.has(t)) && [...tokens].some(t=>!generic.has(t)) &&
          withinEdits(key,candidate,Math.min(3,Math.floor(Math.max(key.length,candidate.length)*0.13)))) {
        score=0.9; kind='spelling'; reason='Similar spelling — confirm company';
      }
      if(score)scored.push({value,label:value+' · '+reason,score,kind,reason,
        id:str(row.id),context:addressValue(row)});
    }
    return scored.sort((a,b)=>b.score-a.score||a.value.localeCompare(b.value)||a.id.localeCompare(b.id)).slice(0,12);
  }
  function addressCandidates(address, records, customer) {
    const wanted = addressParts(address);
    if (!wanted.street || !/^\d+\s/.test(wanted.street)) return [];
    const matches = new Map();
    for(const row of (Array.isArray(records)?records:[])) {
      if(!row || typeof row!=='object') continue;
      const value = addressValue(row), parts = addressParts(value);
      if(!value || parts.street !== wanted.street || (wanted.zip && parts.zip && wanted.zip!==parts.zip))continue;
      const owner = addressOwner(row);
      if(customer && owner && words(owner)!==words(customer))continue;
      const key = normStreet(value);
      if(!matches.has(key))matches.set(key,{value,label:value+(owner?' · '+owner:'')});
    }
    return Array.from(matches.values());
  }
  function el(tag, text) { const node=document.createElement(tag); if(text!==undefined)node.textContent=String(text); return node; }
  let mountSequence=0;
  // pds-searchable-identity-review: all mutations remain behind explicit Apply.
  function mount({host,fields,customers,addresses,customerInput,addressInput,statusBox}) {
    if(!host||!customerInput||!addressInput)return;
    host.querySelector('[data-moses-identity-review]')?.remove();
    const id='moses-identity-'+(++mountSequence);
    const holder=el('section');holder.dataset.mosesIdentityReview='true';
    holder.style.cssText='display:grid;gap:9px;padding:11px;margin-top:9px;border:1px solid #dce4ed;border-radius:10px';
    holder.append(el('strong','Match customer & service location'));
    const rawCustomer=str(fields?.customer),rawAddress=str(fields?.address);
    const customerLine=el('label','Customer' +(rawCustomer?' · document: '+rawCustomer:''));
    customerLine.style.cssText='display:grid;gap:5px;font-size:12px;font-weight:700';
    const customerSearch=el('input');customerSearch.type='search';customerSearch.className='input';
    customerSearch.placeholder='Search saved customer or type a new name';
    customerSearch.setAttribute('autocomplete','off');
    const customerList=el('datalist');customerList.id=id+'-customers';customerSearch.setAttribute('list',customerList.id);
    const records=Array.isArray(customers)?customers:[];
    const suggested=companyCandidates(rawCustomer,records);
    const all=Array.from(new Set(records.map(customerName).filter(Boolean)));
    for(const value of new Set([...suggested.map(x=>x.value),...all])){
      const opt=el('option');opt.value=value;customerList.append(opt);
    }
    const top=suggested.filter(x=>x.score===suggested[0]?.score);
    customerSearch.value=top.length===1&&top[0].score>=2?top[0].value:rawCustomer;
    customerLine.append(customerSearch,customerList);holder.append(customerLine);
    const matchNote=el('div');matchNote.className='hint';matchNote.id=id+'-matches-note';
    matchNote.style.cssText='font-size:12px;margin:0';matchNote.setAttribute('role','status');matchNote.setAttribute('aria-live','polite');
    customerSearch.setAttribute('aria-describedby',matchNote.id);
    const matchList=el('div');matchList.dataset.mosesCustomerMatches='true';
    matchList.style.cssText='display:grid;gap:5px';
    holder.append(matchNote,matchList);
    const addressLine=el('label','Service address');addressLine.style.cssText='display:grid;gap:5px;font-size:12px;font-weight:700';
    const addressSearch=el('input');addressSearch.type='search';addressSearch.className='input';
    addressSearch.placeholder='Search existing address or type a new address';
    const addressList=el('datalist');addressList.id=id+'-addresses';addressSearch.setAttribute('list',addressList.id);
    function refreshAddresses(){
      addressList.replaceChildren();
      const possible=(Array.isArray(addresses)?addresses:[]).concat(records.map(c=>({address:addressValue(c),customer:customerName(c)})));
      const selected=words(customerSearch.value);
      const values=[...addressCandidates(rawAddress,possible,customerSearch.value).map(x=>x.value),
        ...possible.filter(x=>selected&&addressOwner(x)&&words(addressOwner(x))===selected).map(addressValue)];
      const seen=new Set();for(const value of values){if(!value||seen.has(value.toLowerCase()))continue;seen.add(value.toLowerCase());const o=el('option');o.value=value;addressList.append(o);if(seen.size>=1000)break;}
    }
    function refreshMatches(){
      matchList.replaceChildren();
      const query=str(customerSearch.value),matches=companyCandidates(query,records);
      const strong=matches.filter(x=>x.score>=2), exact=matches.filter(x=>x.score===3);
      if(!query)matchNote.textContent='Type a company name to search saved customers.';
      else if(!matches.length)matchNote.textContent='No saved match. Edit the search or use the entered name.';
      else if(exact.length===1)matchNote.textContent='Saved customer selected. Review the service address, then use these details.';
      else if(strong.length>1)matchNote.textContent='More than one saved customer matches. Choose the correct company below.';
      else matchNote.textContent='Choose a saved customer below. LLC, Inc. and other company endings are ignored for search.';
      for(const match of matches.slice(0,6)){
        const choice=el('button');choice.type='button';choice.className='btn';
        choice.dataset.mosesCustomerChoice='true';choice.dataset.matchKind=match.kind;
        choice.style.cssText='display:grid;gap:3px;width:100%;text-align:left;padding:8px 10px;border-radius:9px;min-height:40px;white-space:normal';
        choice.setAttribute('aria-pressed',String(words(match.value)===words(query)));
        const title=el('span',match.value);title.style.cssText='font-size:13px;font-weight:700;overflow-wrap:anywhere';
        const detail=el('span',[match.reason,match.context].filter(Boolean).join(' · '));detail.style.cssText='font-size:11px;font-weight:400;color:#64748b;overflow-wrap:anywhere';
        choice.append(title,detail);
        choice.addEventListener('click',()=>{customerSearch.value=match.value;refreshMatches();refreshAddresses();customerSearch.focus?.();});
        matchList.append(choice);
      }
      if(matches.length>6){const note=el('div','More matches available. Keep typing to narrow the search.');note.className='hint';note.style.fontSize='12px';matchList.append(note);}
    }
    addressSearch.value=rawAddress;
    customerSearch.addEventListener('input',()=>{refreshMatches();refreshAddresses();});
    refreshMatches();refreshAddresses();
    addressLine.append(addressSearch,addressList);holder.append(addressLine);
    const apply=el('button','Use These Details');apply.type='button';apply.className='btn btn-orange';apply.dataset.mosesIdentityApply='true';
    apply.addEventListener('click',()=>{
      const company=str(customerSearch.value),addr=str(addressSearch.value);
      if(!company){statusBox.textContent='Enter or select a customer first.';return;}
      const matches=companyCandidates(company,records);
      if(!matches.some(x=>x.score===3) && matches.some(x=>x.score>=2)){
        statusBox.textContent='Choose the saved customer above before applying these details.';return;
      }
      // Check both replacements before changing either field.
      if(customerInput.value.trim()&&words(customerInput.value)!==words(company)&&!root.confirm('Replace the customer already entered?'))return;
      if(addr&&addressInput.value.trim()&&normStreet(addressInput.value)!==normStreet(addr)&&!root.confirm('Replace the service address already entered?'))return;
      customerInput.value=company;customerInput.dispatchEvent(new Event('input',{bubbles:true}));customerInput.dispatchEvent(new Event('change',{bubbles:true}));
      if(addr){addressInput.value=addr;addressInput.dispatchEvent(new Event('input',{bubbles:true}));addressInput.dispatchEvent(new Event('change',{bubbles:true}));}
      statusBox.textContent='Customer and service address applied. Review the dispatch and Save once. No customer record created.';
    });
    holder.append(apply);host.append(holder);
    return {customerCount:suggested.length};
  }
  // Resolve the account before firing any contact listeners. A name alone must
  // never pull in another company's phone, address or contact list.
  const active=row=>row && !row.deleted_at && !row.deleted && !row.archived_at && row.active!==false &&
    !['inactive','disabled','archived','deleted'].includes(words(row.status));
  function belongs(row,account,name) {
    if(!active(row))return false;
    if(row.customer_id)return !!account && str(row.customer_id)===str(account.id);
    return !!name && !!account && words(row.company_name||row.customer)===words(name);
  }
  const watched=new WeakSet();
  function watchIdentity(card){
    if(watched.has(card))return;
    watched.add(card);
    card.addEventListener('input',event=>{
      const input=event.target;
      const customer=input.id==='nj_customer',contact=input.id==='nj_contact';
      // Clear only unchanged values copied by this reader. Preserve office corrections.
      if((customer||contact)&&input.dataset.mosesChoice&&input.dataset.mosesChoice!==input.value){
        const keys=['phone','cell_phone','email'];
        if(customer)keys.push('address','contact','caller');
        for(const name of keys){
          const field=card.querySelector('#nj_'+name);
          if(field?.dataset.mosesValue && field.value===field.dataset.mosesValue)field.value='';
          if(field){delete field.dataset.mosesValue;delete field.dataset.mosesChoice;}
        }
        card.querySelector('[data-moses-identity-review]')?.remove();
        const status=card.querySelector('#nj_ai_status');
        if(status)status.textContent=customer?'Customer changed. Check the contact and site.':'Contact changed. Check the phone and email.';
      }
      delete input.dataset.mosesValue;delete input.dataset.mosesChoice;
    },true);
  }
  function fillDispatch({host,fields,directory,customers,contacts,addresses,customerInput,addressInput,statusBox}){
    host.querySelector('[data-moses-identity-review]')?.remove();
    const card=host.closest('.pds-office-intake');
    if(!card)return;
    watchIdentity(card);
    const records=(customers||[]).filter(active),people=(contacts||[]).filter(active);
    const get=key=>card.querySelector('#nj_'+key);
    const site=get('contact'),phone=get('phone'),cell=get('cell_phone'),email=get('email');
    const raw=str(fields.customer),rawSite=str(fields.address),caller=str(fields.caller_name);
    const person=str(fields.contact)||caller;
    const shownName=str(directory?.extracted_customer)||raw;
    const original=[shownName,person,rawSite].filter(Boolean);
    const box=el('section');box.dataset.mosesIdentityReview='true';
    const accountArea=el('div'),siteArea=el('div'),personArea=el('div');
    if(original.length)box.append(el('small','From source · '+original.join(' · ')));
    box.append(accountArea,siteArea,personArea);host.append(box);
    const report=text=>{statusBox.textContent=text+' Review before saving.';};
    function set(input,value){
      if(!input||!str(value)||str(input.value))return;
      input.value=str(value);
      for(const type of ['input','change'])input.dispatchEvent(new Event(type,{bubbles:true}));
      input.dataset.mosesValue=input.value;
    }
    function choice(parent,title,hint,run){
      const b=el('button');b.type='button';b.className='btn';
      b.append(el('strong',title));
      if(hint)b.append(el('small',hint));
      b.onclick=run;parent.append(b);
      return b;
    }
    function showChoices(parent,label,items,initial,apply,free){
      parent.replaceChildren(el('strong',label));
      const results=el('div'),search=el('input');
      search.type='search';search.placeholder='Filter by name or address';search.className='input';
      search.setAttribute('aria-label',label);
      function draw(){
        const query=words(search.value);
        const found=items.filter(v=>!query||words(v.name+' '+v.hint).includes(query));
        results.replaceChildren();
        for(const row of found.slice(0,8))choice(results,row.name,row.hint,()=>apply(row));
        if(!found.length)results.append(el('small','No saved matches.'));
        if(free&&str(search.value||initial)){
          const value=str(search.value||initial);
          choice(results,'Use '+value,'As entered',()=>apply({name:value}));
        }
      }
      search.oninput=draw;
      if(items.length>8||free)parent.append(search);
      parent.append(results);draw();
    }
    function resolve(account,name){
      // Ignore a stale choice if the office edited the ticket while reviewing.
      if(!box.isConnected)return;
      const typed=str(customerInput.value);
      if(typed&&words(typed)!==words(name)){
        accountArea.replaceChildren(el('strong','Kept '+typed));
        report('Customer differs from the source. Check the site and contact.');
        return;
      }
      set(customerInput,name);customerInput.dataset.mosesChoice=customerInput.value;
      const current=()=>box.isConnected && words(customerInput.value)===words(name);
      const same=records.filter(r=>words(customerName(r))===words(name));
      if(same.length>1){
        accountArea.replaceChildren(el('strong','Duplicate saved name · check the customer in the directory.'));
        report('No contact was selected.');return;
      }
      const owner=account||same[0];
      accountArea.replaceChildren(el('strong',(owner?'Customer · ':'New customer · ')+name));
      const options=people.filter(p=>belongs(p,owner,name));
      const sites=(addresses||[]).filter(r=>belongs(r,owner,name));
      const matches=rawSite?addressCandidates(rawSite,sites,name).map(m=>m.value):sites.map(addressValue).filter(Boolean);
      const unique=[...new Set(matches)];
      if(!str(addressInput.value)){
        if(unique.length>1)showChoices(siteArea,'Which service address?',unique.map(name=>({name,hint:''})),rawSite,
          opt=>{if(current()&&!str(addressInput.value)){set(addressInput,opt.name);siteArea.replaceChildren();}},!!rawSite);
        else set(addressInput,rawSite||unique[0]);
      }
      function selectContact(row,fromSource=false){
        if(!current())return;
        if(str(site.value)&&words(site.value)!==words(row.name)){
          personArea.replaceChildren(el('strong','Kept your on-site contact.'));return;
        }
        // Copy only the chosen person's channels. Values the office typed win.
        const pick=key=>fromSource&&str(fields[key])||row[key];
        set(phone,pick('phone')||row.phone_number);set(cell,pick('cell_phone'));set(email,pick('email'));
        set(site,row.name);site.dataset.mosesChoice=site.value;
        personArea.replaceChildren(el('strong',(row.id?'Contact · ':'New contact · ')+row.name));
        if(caller&&words(caller)!==words(site.value)&&get('different_caller')&&!str(get('caller').value)){
          const toggle=get('different_caller');toggle.checked=true;toggle.dispatchEvent(new Event('change'));set(get('caller'),caller);
        }
        report('Customer and contact ready.');
      }
      const typedPerson=str(site.value);
      if(typedPerson&&words(typedPerson)!==words(person)){
        personArea.append(el('strong','Kept your on-site contact.'));report('Check the contact details.');return;
      }
      const byName=options.filter(r=>person&&words(r.name)===words(person));
      const verified=directory?.contact_id?options.find(p=>p.id===directory.contact_id):null;
      const other=people.some(p=>person&&words(p.name)===words(person)&&!belongs(p,owner,name));
      const exact=verified||(!directory&&byName.length===1?byName[0]:null);
      if(exact){selectContact(exact,true);return;}
      if(person&&!byName.length&&(!owner||!other)){
        selectContact({name:person},true);return;
      }
      if(options.length){
        showChoices(personArea,'Choose a contact at '+name,options.map(p=>({...p,hint:[p.email,p.phone_number,p.cell_phone].filter(Boolean).join(' · ')})),
          '',p=>selectContact(p),false);
        report('Choose an on-site contact or enter a new one below.');
      }else{
        if(!person){set(phone,fields.phone);set(cell,fields.cell_phone);set(email,fields.email);}
        report(other?'Check the on-site contact.':'Check the ticket details.');
      }
    }
    const suggested=companyCandidates(raw,records);
    const strong=suggested.filter(s=>s.score>=2);
    const owners=records.filter(account=>person&&people.some(c=>words(c.name)===words(person)&&belongs(c,account,customerName(account))));
    const typed=str(customerInput.value);
    const matching=records.find(c=>directory?.customer_id&&c.id===directory.customer_id);
    if(directory?.status==='matched'||directory?.status==='new'){
      resolve(matching,raw);return;
    }
    if(typed){
      const one=(directory?.choices||[]).find(c=>words(customerName(c))===words(typed));
      resolve(one,one||!raw?typed:raw);return;
    }
    if(!directory){
      if(strong.length===1){resolve(null,strong[0].value);return;}
      if(!raw&&owners.length===1){resolve(owners[0],customerName(owners[0]));return;}
      if(raw&&!suggested.length){resolve(null,raw);return;}
    }
    const found=directory?.choices?.length?directory.choices:suggested.length?
      suggested.map(c=>({id:c.id,company_name:c.value,address:c.context,reason:c.reason})):owners;
    const options=found.map(row=>({name:customerName(row),account:row,hint:[addressValue(row),row.reason].filter(Boolean).join(' · ')}));
    if(!options.length&&!raw){
      set(addressInput,rawSite);
      if(person&&!owners.length)site.value=person;
      report('Enter a customer below.');return;
    }
    showChoices(accountArea,'Which customer is this for?',options,shownName,o=>resolve(o.account,o.name),true);
    report('Choose the customer to see its contacts.');
  }

  root.MosesIdentityReview={handlesContacts:true,belongs,fillDispatch,mount,companyCandidates,addressCandidates,words,companyKey,addressParts};
  if(typeof module==='object' && module.exports)module.exports=root.MosesIdentityReview;
})(typeof window!=='undefined'?window:globalThis);
