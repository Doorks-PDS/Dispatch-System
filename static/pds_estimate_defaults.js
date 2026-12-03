(() => {
  function setTerms(select, value) {
    if (value && ![...select.options].some(o=>o.value===value)) select.add(new Option(value,value));
    select.value=value||'';
  }

  function customerTerms(dom, customers, initialId, preserveTerms) {
    const normalize=s=>String(s||'').trim().toLowerCase();
    let linked=customers.find(c=>initialId && c.id===initialId && normalize(c.company_name)===normalize(dom.customer.value));
    let lastName=dom.customer.value, manual=preserveTerms;
    function resolve(force=false) {
      const name=dom.customer.value;
      if (name!==lastName) { linked=null; manual=false; lastName=name; }
      const hits=customers.filter(c=>normalize(c.company_name)===normalize(name));
      if(!linked) linked=hits.length===1 ? hits[0] : null;
      if(force || !manual) setTerms(dom.terms,linked?.payment_terms);
    }
    dom.terms.addEventListener('change',()=>{manual=true;});
    dom.customer.addEventListener('input',()=>resolve());
    dom.customer.addEventListener('change',()=>resolve());
    resolve();
    return {id:()=>linked?.id||'', select(id){
      const row=customers.find(c=>c.id===id);
      if(!row)return;
      dom.customer.value=row.company_name; lastName=row.company_name; linked=row; manual=false; resolve(true);
    }};
  }

  function addressTax(dom, api, setRate, totals, preserve, hasServiceSite=()=>true) {
    const approved=new Option('CDTFA rate','__cdtfa__');
    dom.taxRateSelect.add(approved);approved.hidden=true;
    const day=()=>new Intl.DateTimeFormat('sv-SE',{timeZone:'America/Los_Angeles'}).format(new Date());
    const key=()=>dom.date.value+'|'+dom.address.value.trim();
    let revision=0, timer, current=key(), manual=preserve, queried=false;
    const manualChoice=()=>{manual=true; revision++;clearTimeout(timer);};
    dom.taxRateSelect.addEventListener('change',manualChoice);
    dom.taxRateCustom.addEventListener('input',manualChoice);
    function update() {
      if(key()!==current) {
        current=key();manual=false;queried=false;revision++;clearTimeout(timer);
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
      const version=++revision, original=current;
      timer=setTimeout(async()=>{
        queried=true;
        dom.taxRateHint.textContent='Checking this jobsite with CDTFA…';
        try {
          const result=await api('/addresses/pds/service-tax',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({address})});
          if(version!==revision || key()!==original || !dom.address.isConnected)return;
          if(typeof result.percent==='number' && Number.isFinite(result.percent) && result.percent>0 && result.percent<100){
            approved.dataset.rate=String(result.percent);approved.textContent=result.percent+'% · '+result.jurisdiction+' (CDTFA)';
            approved.hidden=false;dom.taxRateSelect.value=approved.value;dom.taxRateCustom.style.display='none';
            dom.taxRateHint.textContent='CDTFA · '+result.address;totals();
          } else {
            queried=false; dom.taxRateHint.textContent=result.message||'Review the jobsite or select a rate.';
          }
        } catch {
          if(version===revision){queried=false;dom.taxRateHint.textContent='Tax lookup unavailable. Check the address or select a rate.';}
        }
      },350);
    }
    for(const event of ['input','change','blur','doorks:address-selected'])dom.address.addEventListener(event,update);
    dom.date.addEventListener('change',update);
    update();
    return {retry(){
      manual=false;queried=false;revision++;clearTimeout(timer);update();
    }};
  }
  window.PdsEstimateDefaults={customerTerms,setTerms,addressTax};
})();
