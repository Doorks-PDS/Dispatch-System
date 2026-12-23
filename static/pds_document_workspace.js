(() => {
  'use strict';
  const node = (tag, text, cls) => {
    const el = document.createElement(tag);
    if (text) el.textContent = text;
    if (cls) el.className = cls;
    return el;
  };
  const action = (text, run) => {
    const button = node('button', text, 'btn');
    button.type = 'button';
    button.onclick = run;
    return button;
  };
  function reference({overlay, job, forms, summary, jobPhotos, formPhotos, kind, formatDate}) {
    if (!job?.id) return;
    const drawer = overlay.querySelector('.drawer');
    const header = drawer.querySelector('.drawer-hd');
    const pane = node('aside', '', 'doc-field-reference');
    pane.id = drawer.id + '-paperwork';
    pane.setAttribute('aria-label', 'Job paperwork');
    const head = node('header'), body = node('div', '', 'doc-reference-scroll');
    const hide = action('‹', () => show(false, true));
    hide.title = 'Collapse job paperwork';
    hide.setAttribute('aria-label', hide.title);
    const reveal = action('Job paperwork', () => show(pane.hidden, true));
    reveal.setAttribute('aria-controls', pane.id);
    const compact = matchMedia('(max-width: 800px)');
    function show(open, focus=false) {
      pane.hidden = !open;
      reveal.hidden = open && !compact.matches;
      reveal.setAttribute('aria-expanded', String(open));
      if (focus) (open ? hide : reveal).focus({preventScroll:true});
    }
    const toggle = header.querySelector('.document-editor-view-toggle');
    header.insertBefore(reveal, toggle);
    head.append(node('strong','Job paperwork'), hide);
    const overview = node('section', '', 'doc-job-overview');
    if (job.job_number) overview.append(node('small','Job #'+job.job_number));
    overview.append(node('h3',job.customer));
    const list = node('dl');
    const detail = (label, value) => {
      if (!value) return;
      const item=node('dd');item.append(value);list.append(node('dt',label),item);
    };
    if(job.address)detail('Jobsite',window.PdsTicketDirectory?.maps(job.address)||job.address);
    detail('Contact',job.contact || job.contact_name || job.caller_name);
    const address=job.email||job.contact_email;
    if(address)detail('Email',window.PdsTicketDirectory?.email(address)||address);
    if(window.PdsMosesCards?.phoneLinks){
      for(const [label,link] of window.PdsMosesCards.phoneLinks(job)){
        const value=node('dd');value.append(link);list.append(node('dt',label),value);
      }
    }else detail('Phone',job.phone || job.contact_phone || job.cell_phone);
    detail('Work requested',job.description || job.job_notes);
    const completed = [...(job.status_history || [])].reverse().find(change=>/^(complete(?:\s*\/\s*quote)?|done)$/i.test(change.to));
    detail('Completed',formatDate(job.completed_at || job.completion_date || completed?.changed_at));
    overview.append(list);
    body.append(overview);
    forms.forEach((form,index) => {
      const entry = node('section', '', 'doc-reference-form');
      entry.dataset.formIndex = index;
      entry.innerHTML = summary(form, kind(form) ? 'Recommendation' : 'Completion');
      const photos = formPhotos(job.id, form);
      if (photos.childElementCount) entry.append(photos);
      body.append(entry);
    });
    const photos = jobPhotos(job);
    if (photos.childElementCount) body.append(node('h4','Job photos'),photos);
    pane.append(head,body);
    overlay.classList.add('doc-split-workspace');
    overlay.insertBefore(pane,drawer);
    show(!compact.matches);
    return index => {
      for (const row of pane.querySelectorAll('[data-form-index]')) {
        const selected = index !== '' && row.dataset.formIndex === String(index);
        row.classList.toggle('doc-reference-selected',selected);
        if (selected && !pane.hidden) body.scrollTop += row.getBoundingClientRect().top-body.getBoundingClientRect().top;
      }
    };
  }
  function disclosure(label, host) {
    const details=node('details','','doc-work-options');
    details.append(node('summary',label),host);
    return details;
  }
  function estimateDrafts(host,{job,forms,source,api,onChoose,activeId,dictate}) {
    const panel=node('div');
    const details=disclosure('Multiple estimates',panel);
    const summary=details.querySelector('summary');
    const suggested=estimateCount(forms);
    const showProgress=()=>api('/documents/estimate-progress/'+encodeURIComponent(job.id)).then(stats=>{
      if(!host.isConnected)return;
      summary.textContent=stats.tracked && stats.required>1 ? 'Multiple estimates · '+stats.sent+' of '+stats.required+' sent'
          : suggested>1 && !stats.tracked ? 'Multiple estimates · '+suggested+' requested in field notes' : 'Multiple estimates';
    }).catch(()=>{});
    showProgress();
    host.append(details);
    host.dataset.estimateProgress=job.id;
    host.addEventListener('pds-refresh-estimate-progress',showProgress);
    let loaded=false;
    details.ontoggle=async()=>{
      if (!details.open || loaded) return;
      loaded=true;
      const scopes=node('section'), note=node('small','','hint');
      const scopeSource=source.cloneNode(true);
      scopeSource.removeAttribute('id');scopeSource.value=source.value;
      scopeSource.setAttribute('aria-label','Source form for this estimate');
      panel.append(scopes);
      if(forms.length)panel.append(scopeSource);
      const read=await window.PdsWork617.scopes(scopes,forms,{id:activeId},scopeSource,job.id,api);
      const scopeText=scopes.querySelector('textarea');
      if(scopeText && dictate){
        dictate(scopeText,'Dictate estimate scope');
        scopeText.addEventListener('input',()=>{
          const total=estimateCount([{tech_notes:scopeText.value}]);
          if(total>1)scopes.querySelector('[aria-label="Number of estimates required"]').value=total;
        });
      }
      const choose=action('Open selected draft',async()=>{
        choose.disabled=true;
        try { const series=await read(); if(series) await onChoose(series);else note.textContent='Enter a scope or choose a saved draft.'; }
        catch(error){note.textContent=error.message;}finally{choose.disabled=false;}
      });
      panel.append(choose,note);
      if(suggested>1){
        const count=scopes.querySelector('[aria-label="Number of estimates required"]');
        if(count && count.value==='1')count.value=suggested;
      }
    };
  }
  function estimateCount(forms){
    const words=['one','two','three','four','five','six','seven','eight','nine','ten'];
    const flags=new Set();
    for(const form of forms){
      const text=[form.tech_notes,form.work_performed,form.recommendations,form.additional_recommendations].filter(Boolean).join(' ');
      for(const match of text.matchAll(/\b(\d{1,2}|one|two|three|four|five|six|seven|eight|nine|ten)\s+(?:(?:different|separate|individual)\s+)?(?:estimates?|quotes?)\b/gi)){
        const n=Number(match[1])||words.indexOf(match[1].toLowerCase())+1;
        if(n>1 && n<=50) flags.add(n);
      }
    }
    return flags.size===1?[...flags][0]:0;
  }
  async function nextScope(job,forms,api,slotId=null){
    const path='/documents/estimate-tabs/'+encodeURIComponent(job.id);
    const data=await api(path);
    if(!data.progress?.tracked&&!slotId)return null;
    const rows=data.rows,index=rows.findIndex(row=>row.included!==false && !row.moses_review && !data.issued[row.id] && (!slotId||row.id===slotId));
    if(index<0)return null;
    let revision=data.revision;
    const row=rows[index];
    const sourceIndex=forms.findIndex(f=>f.id && f.id===row.form_id);
    return {rows,index,sourceIndex:sourceIndex<0?null:sourceIndex,persist:async()=>{
      const result=await api(path,{method:'PUT',headers:{'Content-Type':'application/json'},body:JSON.stringify({revision,rows,tracked:!!data.progress?.tracked})});
      revision=result.revision;document.dispatchEvent(new Event('pds-estimate-plan-changed'));
    }};
  }
  function offerSource(host, choices, kind, apply, blank, keep) {
    if (!choices.length || !host.isConnected) return;
    const dialog=node('dialog','','pds-source-choice');
    const title=kind==='invoice'?'Invoice from an estimate?':'Order parts from an estimate?';
    dialog.setAttribute('aria-label',title);
    dialog.append(node('h3',title));
    const choicesBox=node('div','','pds-source-choices');
    dialog.append(choicesBox);
    for(const entry of choices){
      const button=action('',async()=>{
        for(const b of dialog.querySelectorAll('button'))b.disabled=true;
        try{await apply(entry);dialog.close();}
        catch(e){status.textContent=e.message;for(const b of dialog.querySelectorAll('button'))b.disabled=false;}
      });
      button.classList.add('pds-source-option');
      const lines=entry.items||entry.lines||[];
      const label=kind==='invoice'?'Use estimate ':'Use parts from ';
      button.append(node('strong',label+entry.number),node('small',[entry.approved?'Approved':'Linked to job',entry.customer,lines.length+' '+(kind==='invoice'?'estimate lines':'material lines')].filter(Boolean).join(' · ')));
      choicesBox.append(button);
    }
    const status=node('p','','hint');status.setAttribute('role','status');
    const no=action('No, start blank',()=>{blank();dialog.close();});
    const back=action('Cancel',()=>dialog.close());
    dialog.append(node('p',keep?'Use the quoted prices if the work was completed as quoted. Choosing an estimate replaces the current lines and description. You can review changes before saving.':kind==='invoice'?'Use the quoted prices for work completed as quoted. You can edit the invoice before sending.':'Use the quoted materials and quantities. Review the supplier and purchase costs before saving.'),status);
    if(keep)dialog.append(action('Keep current draft',()=>{keep();dialog.close();}));
    dialog.append(no,back);
    dialog.addEventListener('close',()=>dialog.remove(),{once:true});
    host.append(dialog);dialog.showModal();
  }
  async function linkedChoices(host,{job,api,linked,current,apply,offer,jobApproved,approval,blank,board,keep}) {
    const notice=node('small','','hint');
    let options;
    try {options=linked(job,await api({type:'estimate'}));}
    catch {host.append(node('small','Could not load linked estimates.','hint'));return;}
    if (!host.isConnected) return;
    let reviewButton,detachButton;
    if(board){
      options=options.filter(doc=>board.estimate_choices.includes(doc.number));
      if(!options.length && board.estimate_pending){
        host.append(node('p','The linked estimate changed. Reopen the Draft Board to refresh it.','hint'));
        return;
      }
      if(current && !options.some(doc=>doc.number===current.number)){
        detachButton=action('Keep lines without '+current.number,()=>{
          if(confirm('Remove this unavailable estimate link and keep the current lines for review?')){
            keep();detachButton.remove();
          }
        });
        host.append(detachButton);
        current=null;
      }
    }
    if (!options.length) return;
    const select=node('select','','input');
    select.setAttribute('aria-label','Saved estimate to use for this invoice');
    select.add(new Option('Select an estimate…',''));
    for (const doc of options) select.add(new Option([doc.number,doc.date,doc.completed_by].filter(Boolean).join(' · '),doc.filename));
    const preferred=options.find(doc => doc.number===job.estimate_number && (!/complete\s*\/\s*quote/i.test(job.status) || doc.number!==job.sent_quote_number));
    select.value=current?.filename || preferred?.filename || '';
    const choose=async doc=>{
      await apply(doc);
      reviewButton?.remove();detachButton?.remove();
      select.value=doc.filename;
      picker.querySelector('summary').textContent='Estimate lines · '+doc.number;
    };
    const use=action('Use estimate lines',async()=>{
      const doc=options.find(x=>x.filename===select.value);
      if (!doc) return;
      if(!Array.isArray(doc.items)||!doc.items.length){notice.textContent='This estimate has no itemized lines.';return;}
      if(!confirm('Use the completed work and prices from '+doc.number+'? This replaces the current invoice lines and description.'))return;
      use.disabled=true;
      try {await choose(doc);notice.textContent='Using '+doc.number+'.';}
      catch(error){notice.textContent=error.message;}finally{use.disabled=false;}
    });
    const box=node('div');
    box.append(select,use,notice);
    const picker=disclosure(current?'Estimate lines · '+current.number:'Use a linked estimate',box);
    host.append(picker);
    if(board && !current){
      const candidates=options.map(doc=>({...doc,approved:board.approved_estimates.includes(doc.number)}));
      const approved=candidates.filter(doc=>doc.approved);
      const independent=action=>()=>{action();reviewButton.remove();};
      const ask=()=>offerSource(host,approved.length?approved:candidates,'invoice',choose,independent(blank),independent(keep));
      if(board.estimate_pending){
        reviewButton=action('Review linked estimates',ask);
        host.prepend(reviewButton);
        if(offer())ask();
      }
      return;
    }
    if(offer && !current){
      let approvals;
      try{approvals=(await approval()).approvals?.items||{};}catch{return;}
      if(!host.isConnected || !offer())return;
      const key=value=>String(value||'').trim().toLowerCase();
      const jobRefs=[job.estimate_number,job.sent_quote_number].map(key).filter(Boolean);
      const candidates=options.filter(doc=>doc.items?.length && key(doc.customer)===key(job.customer) &&
        (!doc.platform || doc.platform==='pds') && approvals['estimate:'+doc.number]?.approved!==false &&
        !(/complete\s*\/\s*quote/i.test(job.status||'') && doc.number===job.sent_quote_number && !approvals['estimate:'+doc.number]?.approved))
        .map(doc=>({...doc,approved:approvals['estimate:'+doc.number]?.approved===true || (jobApproved && jobRefs.includes(key(doc.number)))}));
      const approved=candidates.filter(doc=>doc.approved);
      offerSource(host,approved.length?approved:candidates,'invoice',choose,blank,keep);
    }
  }
  for(const name of ['pds-job-work-changed','pds-estimate-plan-changed']){
    document.addEventListener(name,()=>{
      for(const host of document.querySelectorAll('[data-estimate-progress]'))host.dispatchEvent(new Event('pds-refresh-estimate-progress'));
    });
  }
  window.PdsDocumentWorkspace={reference,estimateDrafts,linkedChoices,nextScope,offerSource};
})();
