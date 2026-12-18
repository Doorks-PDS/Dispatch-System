(() => {
  function setTerms(select, value) {
    if (value && ![...select.options].some(o=>o.value===value)) select.add(new Option(value,value));
    select.value=value||'';
  }

  function customerTerms(dom, customers, initialId, preserveTerms, fallback='') {
    const normalize=s=>String(s||'').trim().replace(/\s+/g,' ').toLowerCase();
    let linked=customers.find(c=>initialId && c.id===initialId && normalize(c.company_name)===normalize(dom.customer.value));
    let lastName=dom.customer.value, manual=preserveTerms;
    const terms=()=>String(linked?.payment_terms||'').trim() || fallback;
    function resolve(force=false) {
      const name=dom.customer.value;
      if (normalize(name)!==normalize(lastName)) { linked=null; manual=false; lastName=name; }
      const hits=customers.filter(c=>normalize(c.company_name)===normalize(name));
      if(!linked) linked=hits.length===1 ? hits[0] : null;
      if(force || !manual) setTerms(dom.terms,terms());
    }
    dom.terms.addEventListener('change',()=>{manual=true;});
    dom.customer.addEventListener('input',()=>resolve());
    dom.customer.addEventListener('change',()=>resolve());
    resolve();
    return {id:()=>linked?.id||'', terms, select(id){
      const row=customers.find(c=>c.id===id);
      if(!row)return;
      dom.customer.value=row.company_name; lastName=row.company_name; linked=row; manual=false; resolve(true);
    }};
  }

  function addressTax(dom, api, setRate, totals, preserve, hasServiceSite=()=>true, customerId=()=>'') {
    const approved=new Option('CDTFA rate','__cdtfa__');
    dom.taxRateSelect.add(approved);approved.hidden=true;
    const day=()=>new Intl.DateTimeFormat('sv-SE',{timeZone:'America/Los_Angeles'}).format(new Date());
    const key=()=>dom.date.value+'|'+dom.address.value.trim();
    let revision=0, timer, current=key(), manual=preserve, queried=false, payer=customerId(), previous;
    const clearPrevious=()=>{previous?.remove();previous=null;};
    const manualChoice=()=>{manual=true; revision++;clearTimeout(timer);clearPrevious();};
    dom.taxRateSelect.addEventListener('change',manualChoice);
    dom.taxRateCustom.addEventListener('input',manualChoice);
    function update() {
      if(key()!==current || payer!==customerId()) {
        const keep=key()===current && manual && dom.taxRateSelect.value!=='__prior_site__';
        current=key();payer=customerId();manual=keep;queried=false;revision++;clearTimeout(timer);
        clearPrevious();
        Array.from(dom.taxRateSelect.options).find(option=>option.value==='__prior_site__')?.remove();
        if(keep)return;
        approved.hidden=true;
        const recorded=Array.from(dom.taxRateSelect.options).find(option=>option.value==='__recorded__');
        if(recorded) recorded.remove();
        setRate('');totals();
      }
      if(manual || queried)return;
      if(!hasServiceSite() || !dom.address.value.trim()){
        dom.taxRateHint.textContent='Enter or select the service address to look up its sales tax.';return;
      }
      if(dom.date.value!==day()){
        dom.taxRateHint.textContent='Select the rate for the document date. CDTFA provides today’s rate.';return;
      }
      const address=dom.address.value.trim();
      clearTimeout(timer);
      const version=++revision, original=current, customer=payer;
      timer=setTimeout(async()=>{
        queried=true;
        clearPrevious();
        dom.taxRateHint.textContent='Checking this jobsite with CDTFA…';
        try {
          const result=await api('/addresses/pds/service-tax',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({address,customer_id:customer})});
          if(version!==revision || key()!==original || customer!==customerId() || !dom.address.isConnected)return;
          if(dom.date.value!==day()){
            queried=false;dom.taxRateHint.textContent='The date changed. Review the document date and rate.';return;
          }
          if(typeof result.percent==='number' && Number.isFinite(result.percent) && result.percent>0 && result.percent<100){
            approved.dataset.rate=String(result.percent);approved.textContent=result.percent+'% · '+result.jurisdiction+' (CDTFA)';
            approved.hidden=false;dom.taxRateSelect.value=approved.value;dom.taxRateCustom.style.display='none';
            dom.taxRateHint.textContent='CDTFA · '+result.address;totals();
          } else {
            queried=false; dom.taxRateHint.textContent=result.message||'Review the jobsite or select a rate.';
            const prior=result.previous;
            if(customer && Number.isFinite(prior?.percent) && prior.percent>0 && prior.percent<100){
              previous=document.createElement('button');
              previous.type='button';previous.className='btn';
              previous.textContent='Use '+prior.percent+'%';
              dom.taxRateHint.textContent='CDTFA unavailable. Verify the previous rate for this site from '+prior.date+'. ';
              dom.taxRateHint.append(previous);
              previous.onclick=()=>{
                if(version!==revision || key()!==original || customer!==customerId() || !hasServiceSite() || dom.date.value!==day())return;
                const option=new Option(prior.percent+'% · Previous invoice','__prior_site__');
                option.dataset.rate=String(prior.percent);
                dom.taxRateSelect.add(option);dom.taxRateSelect.value=option.value;
                dom.taxRateSelect.dispatchEvent(new Event('change',{bubbles:true}));
                dom.taxRateHint.textContent='Using the previous rate for this site from '+prior.date+'.';
              };
            }
          }
        } catch {
          if(version===revision){queried=false;dom.taxRateHint.textContent='Enter the jobsite tax rate to continue. Automatic lookup is unavailable.';}
        }
      },350);
    }
    for(const event of ['input','change','blur','doorks:address-selected'])dom.address.addEventListener(event,update);
    for(const event of ['input','change'])dom.customer?.addEventListener(event,update);
    dom.date.addEventListener('change',update);
    update();
  }
  window.PdsEstimateDefaults={customerTerms,setTerms,addressTax};
})();
