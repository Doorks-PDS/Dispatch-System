/* Moses PDS intake: explicit saved-record identity reconciliation.
   Does not create customers, addresses, jobs, or trust model output as identity. */
(function (root) {
  'use strict';
  const str = x => String(x == null ? '' : x).trim();
  const words = x => str(x).toLowerCase().replace(/&/g, ' and ')
    .replace(/\b(co|co\.|company|corporation|corp|incorporated|inc|llc|ltd)\b\.?/g, ' company ')
    .replace(/\bthe\b/g, ' ').replace(/[^a-z0-9]+/g, ' ').trim().replace(/\s+/g, ' ');
  const normStreet = x => str(x).toLowerCase().replace(/\b(avenue|ave\.?|street|st\.?|drive|dr\.?|road|rd\.?|boulevard|blvd\.?|lane|ln\.?)\b/g, m => ({avenue:'ave',street:'st',drive:'dr',road:'rd',boulevard:'blvd',lane:'ln'}[m.replace(/\.$/,'')] || m.replace(/\.$/,'')) )
    .replace(/[^a-z0-9]+/g, ' ').trim().replace(/\s+/g, ' ');
  function addressParts(x) {
    const v = str(x);
    const zip = (v.match(/\b\d{5}(?:-\d{4})?\b/) || [])[0] || '';
    const front = v.split(',')[0].replace(/\b(?:San Diego|La Jolla|Escondido|Carlsbad|Oceanside|Irvine)\b.*$/i, '').trim();
    return {street: normStreet(front), zip:zip.slice(0,5)};
  }
  // Similar names are suggestions, never an authorization to merge identities.
  // Example: "Irvine Company" can suggest saved "The Irvine Company".
  function companyCandidates(name, records) {
    const key = words(name);
    if (!key) return [];
    const scored = [];
    const seen = new Set();
    const keyTokens = new Set(key.split(' ').filter(Boolean));
    for(const row of (Array.isArray(records)?records:[])) {
      if(!row || typeof row!=='object')continue;
      const label = str(row.company_name||row.name||row.customer_name);
      const canonical = words(label);
      if(!canonical || seen.has(canonical))continue;
      seen.add(canonical);
      const tokens=new Set(canonical.split(' ').filter(Boolean));
      const overlap=[...keyTokens].filter(t=>tokens.has(t)).length;
      const similarity=overlap/Math.max(keyTokens.size,tokens.size,1);
      if(canonical===key || (similarity>=0.65 && overlap>=1))
        scored.push({value:label,label:label+(canonical===key?' · exact match':' · possible match'),score:canonical===key?2:similarity});
    }
    return scored.sort((a,b)=>b.score-a.score||a.label.localeCompare(b.label)).slice(0,12);
  }
  function addressCandidates(address, records, customer) {
    const wanted = addressParts(address);
    if (!wanted.street || !/^\d+\s/.test(wanted.street)) return [];
    const matches = new Map();
    for(const row of (Array.isArray(records)?records:[])) {
      if(!row || typeof row!=='object') continue;
      const value = str(row.address || row.formatted_address || row.job_site_address);
      const parts = addressParts(value);
      if(!value || parts.street !== wanted.street || (wanted.zip && parts.zip && wanted.zip!==parts.zip))continue;
      const owner = str(row.company_name || row.customer || row.customer_name);
      if(customer && owner && words(owner)!==words(customer))continue;
      const key = normStreet(value);
      if(!matches.has(key))matches.set(key,{value,label:value+(owner?' · '+owner:'')});
    }
    return Array.from(matches.values());
  }
  function el(tag, text) { const node=document.createElement(tag); if(text!==undefined)node.textContent=String(text); return node; }
  // pds-searchable-identity-review: one searchable match selection instead of multiple drop-down approvals.
  function mount({host,fields,customers,addresses,customerInput,addressInput,statusBox}) {
    if(!host||!customerInput||!addressInput)return;
    host.querySelector('[data-moses-identity-review]')?.remove();
    const holder=el('section');holder.dataset.mosesIdentityReview='true';
    holder.style.cssText='display:grid;gap:9px;padding:11px;margin-top:9px;border:1px solid #dce4ed;border-radius:10px';
    holder.append(el('strong','Match customer & service location'));
    const rawCustomer=str(fields?.customer),rawAddress=str(fields?.address);
    const customerLine=el('label','Customer' +(rawCustomer?' · document: '+rawCustomer:''));
    customerLine.style.cssText='display:grid;gap:5px;font-size:12px;font-weight:700';
    const customerSearch=el('input');customerSearch.type='search';customerSearch.className='input';
    customerSearch.placeholder='Search saved customer or type a new name';
    const customerList=el('datalist');customerList.id='moses-customers-review';customerSearch.setAttribute('list',customerList.id);
    const suggested=companyCandidates(rawCustomer,customers);
    const all=Array.from(new Set((customers||[]).map(x=>str(x?.company_name||x?.name||x?.customer_name)).filter(Boolean)));
    for(const value of new Set([...suggested.map(x=>x.value),...all])){
      const opt=el('option');opt.value=value;customerList.append(opt);
    }
    customerSearch.value=suggested.length===1&&suggested[0].score===2?suggested[0].value:rawCustomer;
    customerLine.append(customerSearch,customerList);holder.append(customerLine);
    const addressLine=el('label','Service address');addressLine.style.cssText='display:grid;gap:5px;font-size:12px;font-weight:700';
    const addressSearch=el('input');addressSearch.type='search';addressSearch.className='input';
    addressSearch.placeholder='Search existing address or type a new address';
    const addressList=el('datalist');addressList.id='moses-addresses-review';addressSearch.setAttribute('list',addressList.id);
    function refreshAddresses(){
      addressList.replaceChildren();
      const possible=(addresses||[]).concat((customers||[]).map(c=>({address:c.address,customer:c.company_name||c.name})));
      const values=[...addressCandidates(rawAddress,possible,customerSearch.value).map(x=>x.value),...possible.filter(x=>!x.customer||words(x.customer)===words(customerSearch.value)).map(x=>str(x.address))];
      const seen=new Set();for(const value of values){if(!value||seen.has(value.toLowerCase()))continue;seen.add(value.toLowerCase());const o=el('option');o.value=value;addressList.append(o);if(seen.size>1000)break;}
    }
    addressSearch.value=rawAddress;
    customerSearch.addEventListener('input',refreshAddresses);refreshAddresses();
    addressLine.append(addressSearch,addressList);holder.append(addressLine);
    const apply=el('button','Use These Details');apply.type='button';apply.className='btn btn-orange';
    apply.addEventListener('click',()=>{
      const company=str(customerSearch.value),addr=str(addressSearch.value);
      if(!company){statusBox.textContent='Enter or select a customer first.';return;}
      // Show existing prefilled differences to prevent accidental record reassignment.
      if(customerInput.value.trim()&&words(customerInput.value)!==words(company)&&!root.confirm('Replace the customer already entered?'))return;
      if(addr&&addressInput.value.trim()&&normStreet(addressInput.value)!==normStreet(addr)&&!root.confirm('Replace the service address already entered?'))return;
      customerInput.value=company;customerInput.dispatchEvent(new Event('input',{bubbles:true}));customerInput.dispatchEvent(new Event('change',{bubbles:true}));
      if(addr){addressInput.value=addr;addressInput.dispatchEvent(new Event('input',{bubbles:true}));addressInput.dispatchEvent(new Event('change',{bubbles:true}));}
      statusBox.textContent='Customer and service address applied. Review the dispatch and Save once. No customer record created.';
    });
    holder.append(apply);host.append(holder);
    return {customerCount:suggested.length};
  }
  root.MosesIdentityReview={mount,companyCandidates,addressCandidates,words,addressParts};
  if(typeof module==='object' && module.exports)module.exports=root.MosesIdentityReview;
})(typeof window!=='undefined'?window:globalThis);
