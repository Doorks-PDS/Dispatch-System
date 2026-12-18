window.PdsPurchaseLines = (() => {
  function lookup(input, search, browse, choose) {
    const results = document.createElement('div');
    results.className = 'pds-po-matches';
    results.hidden = true;
    browse(input, part => { reset(); choose(part); }, true);
    input.closest('.doc-part-field').after(results);
    let revision = 0, timer;
    function reset() {
      ++revision;
      clearTimeout(timer);
      if(results.hidden && !results.childElementCount)return;
      results.hidden = true;
      if(results.childNodes.length)results.replaceChildren();
    }
    input.addEventListener('input', () => {
      reset();
      const term = input.value.trim(), current = revision;
      if (term.length < 2) return;
      timer = setTimeout(async () => {
        try {
          const parts = await search({q:term, limit:12});
          if (revision !== current || !input.isConnected) return;
          for (const part of parts) {
            const option = document.createElement('button');
            option.type = 'button';
            option.textContent = [part.Item || part.part_number, part.Description || part.description].filter(Boolean).join(' — ');
            option.onmousedown = event => event.preventDefault();
            option.onclick = () => { reset(); choose(part); };
            results.append(option);
          }
          if (!parts.length) results.textContent = 'No matches';
        } catch {
          if (revision !== current) return;
          results.textContent = 'Catalog search unavailable';
        }
        results.hidden = false;
      }, 160);
    });
    input.addEventListener('keydown', event => {
      if (event.key === 'Escape' && !results.hidden) { event.stopPropagation(); reset(); }
      if (event.key === 'Enter') { event.preventDefault(); results.querySelector('button')?.click(); }
    });
    const host = results.parentElement;
    host.addEventListener('focusout', event => { if (!host.contains(event.relatedTarget)) reset(); });
    return reset;
  }

  function estimatePicker(form, fetchEstimates, insert, hasLine, acceptCustomer) {
    const input = form.querySelector('#upoEstimateSearch');
    const results = form.querySelector('#upoEstimateResults');
    const button = form.querySelector('#upoUseEstimate');
    const status = form.querySelector('#upoEstimateStatus');
    const selected = form.querySelector('#upoEstimateSelected');
    const vendors = form.querySelector('#upoEstimateVendor');
    let estimates = [], chosen = null, revision = 0, activeJob = '', limit = 12;
    const scope=document.createElement('select');
    scope.className='input po-estimate-scope';scope.setAttribute('aria-label','Estimate list');
    scope.add(new Option('All','all'));
    scope.add(new Option('Approved','approved'));
    scope.hidden=true;
    input.after(scope);
    scope.onchange=()=>{select(null);limit=12;input.focus();matches()};
    const key = (estimate, line) => JSON.stringify(estimate.source === 'sales'
      ? ['sales', activeJob, estimate.number, line.index]
      : [estimate.job_id || activeJob, estimate.number, line.index]);
    const vendor = line => line.supplier_id || line.supplier || '__unknown';
    const picked = () => chosen?.lines.filter(line => vendors.hidden || vendor(line) === vendors.value) || [];
    const caption = e => [e.number, e.customer, e.address, e.lines.length + (e.lines.length === 1 ? ' part line' : ' part lines'),
      activeJob && e.source === 'job' ? 'This job' : '', e.approved ? 'Approved' : ''].filter(Boolean).join(' · ');
    function update() {
      button.hidden = !chosen||!!chosen.blocked;
      button.disabled = !chosen || !picked().some(line => !hasLine(key(chosen,line)));
    }
    function select(estimate) {
      chosen = estimate;
      selected.textContent = estimate ? caption(estimate) : '';
      if(estimate && !activeJob){
        const note=document.createElement('div');note.className='po-estimate-note';
        note.textContent=estimate.blocked||(estimate.approved?'':'Not approved. Copying parts leaves estimate approval unchanged.');
        if(note.textContent)selected.append(note);
      }
      results.hidden = true;
      vendors.replaceChildren();
      vendors.hidden = true;
      if (estimate) {
        const names = new Map(estimate.lines.map(line => [vendor(line), line.supplier || line.supplier_id || 'Supplier unspecified']));
        if ([...names.keys()].filter(id=>id!=='__unknown').length > 1) {
          vendors.hidden = false;
          vendors.add(new Option('Choose supplier…',''));
          for (const [id,name] of names) vendors.add(new Option(name,id));
        }
      }
      update();
    }
    function matches() {
      const words = input.value.trim().toLowerCase().replace(/#/g,'').split(/\s+/);
      const found = estimates.filter(e => {
        if(!activeJob && scope.value==='approved' && !e.approved)return false;
        const text = [e.number,e.customer,e.address,e.job_number,e.reference,e.customer_po].join(' ').toLowerCase();
        return words.every(w => text.includes(w));
      });
      results.replaceChildren();
      for (const estimate of found.slice(0,limit)) {
        const option = document.createElement('button');
        option.type = 'button'; option.textContent = caption(estimate);
        if(!activeJob){
          const summary = [estimate.blocked || (!estimate.approved ? 'Not approved' : ''),
            estimate.job_number && 'Ticket '+estimate.job_number,estimate.reference,estimate.date].filter(Boolean).join(' · ');
          if(summary){
            const info=document.createElement('small');info.textContent=' '+summary;
            option.append(info);
          }
        }
        option.onmousedown=e=>e.preventDefault();
        option.onclick = () => { input.value = estimate.number; select(estimate); if(!button.hidden)button.focus(); };
        results.append(option);
      }
      if (found.length > limit) {
        const more=document.createElement('button');
        more.type='button';more.textContent='More estimates';
        more.onclick=()=>{const next=limit;limit+=12;matches();results.children[next]?.focus();};
        results.append(more);
      }
      if (!found.length) results.textContent = activeJob?'No matching estimates with parts':'No matching estimates';
      results.hidden = false;
    }
    input.onfocus = () => { if(!input.disabled)matches(); };
    input.oninput = () => {select(null);limit=12;matches();};
    input.onkeydown = event => {
      if (event.key === 'ArrowDown' || event.key === 'Enter') {
        event.preventDefault();matches();results.querySelector('button')?.focus();
      }
    };
    const searchBox=input.parentElement;
    searchBox.addEventListener('keydown',event=>{
      if(event.key==='Escape'&&!results.hidden){event.stopPropagation();input.focus();results.hidden=true;}
    });
    searchBox.addEventListener('focusout',e=>{if(!searchBox.contains(e.relatedTarget))results.hidden=true;});
    vendors.onchange = update;
    button.onclick = () => {
      if (!chosen || button.disabled || activeJob !== (form.dataset.linkedJobId || '')) return;
      if (!acceptCustomer(chosen)) return;
      const number=chosen.number;
      let added=0;
      for (const line of picked()) {
        const source=key(chosen,line);
        if (!hasLine(source)) {insert(line,source);added++;}
      }
      status.textContent=added+' '+(added===1?'line':'lines')+' added from '+number;
      if(activeJob !== form.dataset.linkedJobId)refresh(form.dataset.linkedJobId,number);
      else update();
    };
    async function refresh(jobId, keepNumber = '', offer = false) {
      const current=++revision;
      scope.hidden=!!jobId;scope.value='all';scope.disabled=true;
      activeJob=jobId||'';estimates=[];input.value='';input.disabled=true;select(null);
      if(!keepNumber)status.replaceChildren();
      try {
        const data=await fetchEstimates(activeJob);
        if(current!==revision || !form.isConnected)return;
        estimates=data.estimates;input.disabled=false;scope.disabled=false;
        const linked=estimates.filter(e=>activeJob && e.source==='job');
        const approved=linked.filter(e=>e.approved);
        const candidate=estimates.find(e=>e.number===keepNumber) || (approved.length===1 ? approved[0] : linked.length===1 ? linked[0] : null);
        select(candidate||null);
        if(offer && linked.length && form.isConnected){
          window.PdsDocumentWorkspace.offerSource(form,approved.length?approved:linked,'purchase_order',estimate=>{
            select(estimate);
            if(vendors.hidden || vendors.value)button.click();
            else {status.textContent='Choose the supplier for this purchase order.';requestAnimationFrame(()=>vendors.focus());}
          },()=>{select(null);status.textContent='';});
        }
        if(linked.length>1)input.placeholder='Search '+linked.length+' linked estimates or find another…';
        else input.placeholder='Estimate #, name or address';
      } catch {
        if(current!==revision || !form.isConnected)return;
        const retry=document.createElement('button');retry.type='button';retry.className='btn';
        retry.textContent='Retry estimate lookup';retry.onclick=()=>refresh(jobId);
        status.replaceChildren(retry);
      }
    }
    return {refresh,update};
  }

  // Both the job drawer and the standalone editor use the same PDS form. Keep
  // inputs mounted so changing width never resets a selection or a draft.
  function arrangeEditor(editor, form) {
    const header = editor.firstElementChild;
    header.classList.add('upo-toolbar');
    const fields = form.querySelector('#upoFields');
    const card = fields.parentElement;
    card.classList.add('upo-order');
    card.querySelector('h3').textContent = 'Order details';
    for (const label of fields.querySelectorAll(':scope > label:not([hidden])')) {
      const caption = document.createElement('span');
      caption.textContent = label.firstChild.textContent;
      label.firstChild.replaceWith(caption);
      // Name the search field independently from the adjacent add/save button.
      const field = label.querySelector('input,select');
      if (!field.hasAttribute('aria-label')) field.setAttribute('aria-label',caption.textContent);
    }
    const job = form.elements.work_order_number;
    job.placeholder = 'Optional';
    fields.querySelector('.upo-supplier-choice').after(job.closest('label'));
    const tools = form.querySelector('#upoCatalogTools');
    const heading = tools.previousElementSibling;
    heading.classList.add('upo-items-title');
    tools.prepend(tools.querySelector('.pds-po-estimates'));
    const searchLabel = document.createElement('label');
    searchLabel.htmlFor = 'upoPartLookup';
    searchLabel.textContent = 'Find parts or services';
    tools.querySelector('#upoPartLookup').placeholder = 'Part # or description';
    tools.querySelector('.pds-po-search').prepend(searchLabel);
    const disclosures = document.createElement('div');
    disclosures.className = 'upo-options';
    disclosures.append(...card.querySelectorAll('details'));
    const totals = form.querySelector('#upoTax').parentElement.parentElement;
    totals.before(disclosures);
    totals.classList.add('upo-totals');
    totals.nextElementSibling.classList.add('upo-actions');
    form.querySelector('#upoTax').setAttribute('aria-label','Tax');
    form.querySelector('#upoShipping').setAttribute('aria-label','Shipping');

    // Browsers without field-sizing need a height pass on edits, catalog fills,
    // saved-order restores and width changes (including the catalog toggle).
    if (!CSS.supports('field-sizing','content')) {
      const lines = form.querySelector('#upoLines');
      let pending;
      function resize() {
        cancelAnimationFrame(pending);
        pending = requestAnimationFrame(() => {
          if (editor.hidden || !editor.isConnected) return;
          const inputs = lines.querySelectorAll('textarea');
          inputs.forEach(input => input.style.height = 'auto');
          const heights = Array.from(inputs, input => input.scrollHeight + 2);
          inputs.forEach((input,i) => input.style.height = heights[i] + 'px');
        });
      }
      lines.addEventListener('input', resize);
      new MutationObserver(resize).observe(lines, {
        childList:true, subtree:true, attributeFilter:['data-part-id','data-estimate-source']
      });
      let width;
      new ResizeObserver(([entry]) => {
        if (width !== entry.contentRect.width) { width = entry.contentRect.width; resize(); }
      }).observe(form);
    }
  }

  function catalogPanel(form, search, add, create) {
    const editor=form.closest('#upoEditor');
    const frame=editor.closest('.drawer') || editor;
    arrangeEditor(editor, form);
    const workspace=document.createElement('div');workspace.className='pds-po-workspace';
    const aside=document.createElement('aside');aside.className='pds-po-catalog';aside.setAttribute('aria-label','Parts catalog');
    aside.innerHTML='<header><strong>Parts catalog</strong><button type="button" class="btn" aria-label="Collapse parts catalog">‹</button></header><input class="input" type="search" aria-label="Search parts catalog" placeholder="Part # or description…"><div class="pds-po-catalog-tools"><button type="button" class="btn">+ New item</button></div><div class="pds-po-catalog-list"></div><footer><button type="button" class="btn">Previous</button><button type="button" class="btn">Next</button></footer><small role="status"></small>';
    const [collapse,newItem,prev,next]=aside.querySelectorAll('button');
    const input=aside.querySelector('input'),list=aside.querySelector('.pds-po-catalog-list'),status=aside.querySelector('small');
    const toggle=document.createElement('button');toggle.type='button';toggle.className='btn';
    toggle.setAttribute('aria-label','Parts catalog');
    toggle.innerHTML='Parts<span class="upo-catalog-word"> catalog</span>';
    editor.firstElementChild.insertBefore(toggle,editor.firstElementChild.querySelector('button'));
    form.before(workspace);workspace.append(aside,form);
    let page=0,revision=0,timer;
    async function load(){
      const current=++revision, pageSize=12;
      list.replaceChildren();prev.disabled=true;next.disabled=true;status.textContent='Loading parts…';
      try{
        const rows=await search({q:input.value.trim(),offset:page*pageSize,limit:pageSize+1});
        if(current!==revision||editor.hidden||aside.hidden||!form.isConnected)return;
        for(const part of rows.slice(0,pageSize)){
          const row=document.createElement('div'),name=document.createElement('strong'),detail=document.createElement('span');
          name.textContent=part.Item||part.part_number||part.name||'Catalog item';
          detail.textContent=part.Description||part.description||'';
          const pick=document.createElement('button');pick.type='button';pick.className='btn';pick.textContent='Add';
          pick.setAttribute('aria-label','Add '+name.textContent+' to purchase order');
          pick.onclick=()=>{add(part);status.textContent=name.textContent+' added to this order';};
          const text=document.createElement('div');text.append(name,detail);row.append(text,pick);list.append(row);
        }
        status.textContent=rows.length?'':'No matching parts';prev.disabled=!page;next.disabled=rows.length<=pageSize;
      }catch{
        if(current!==revision||!form.isConnected)return;
        const retry=document.createElement('button');retry.type='button';retry.className='btn';retry.textContent='Retry catalog search';retry.onclick=load;
        status.replaceChildren(retry);
      }
    }
    function show(open){
      ++revision;clearTimeout(timer);aside.hidden=!open;frame.classList.toggle('pds-po-with-catalog',open);
      toggle.setAttribute('aria-expanded',String(open));if(open)load();
    }
    input.oninput=()=>{++revision;page=0;list.replaceChildren();next.disabled=prev.disabled=true;clearTimeout(timer);timer=setTimeout(load,150);};
    prev.onclick=()=>{if(page>0){page--;load();}};
    next.onclick=()=>{page++;load();};
    toggle.onclick=()=>show(aside.hidden);collapse.onclick=()=>{show(false);toggle.focus();};
    newItem.onclick=async()=>{await create();if(!aside.hidden && !editor.hidden && form.isConnected)load();};
    return {open(){input.value='';page=0;show(!matchMedia('(max-width:760px)').matches);},close(){show(false);}};
  }
  return {lookup,estimatePicker,catalogPanel};
})();
