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
      if (open && drawer.classList.contains('document-editor-expanded')) drawer.__documentEditorView.setExpanded(false);
      pane.hidden = !open;
      reveal.hidden = open && !compact.matches;
      reveal.setAttribute('aria-expanded', String(open));
      if (focus) (open ? hide : reveal).focus({preventScroll:true});
    }
    const toggle = header.querySelector('.document-editor-view-toggle');
    let beforeExpand;
    toggle.addEventListener('click', () => {
      if (drawer.classList.contains('document-editor-expanded')) {beforeExpand=!pane.hidden;show(false);}
      else show(Boolean(beforeExpand) && !compact.matches);
    });
    header.insertBefore(reveal, toggle);
    head.append(node('strong','Job paperwork'), hide);
    const overview = node('section', '', 'doc-job-overview');
    if (job.job_number) overview.append(node('small','Job #'+job.job_number));
    overview.append(node('h3',job.customer));
    const list = node('dl');
    const detail = (label, value) => {if (value) list.append(node('dt',label),node('dd',String(value)));};
    detail('Jobsite',job.address);
    detail('Contact',[job.contact || job.contact_name || job.caller_name,job.phone || job.contact_phone,job.email || job.contact_email].filter(Boolean).join(' · '));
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
    show(!compact.matches && !drawer.classList.contains('document-editor-expanded'));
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
  async function nextScope(job,forms,api){
    const path='/documents/estimate-tabs/'+encodeURIComponent(job.id);
    const data=await api(path);
    if(!data.progress?.tracked)return null;
    const rows=data.rows,index=rows.findIndex(row=>row.included!==false && !row.moses_review && !data.issued[row.id]);
    if(index<0)return null;
    let revision=data.revision;
    const row=rows[index];
    const sourceIndex=forms.findIndex(f=>f.id && f.id===row.form_id);
    return {rows,index,sourceIndex:sourceIndex<0?null:sourceIndex,persist:async()=>{
      const result=await api(path,{method:'PUT',headers:{'Content-Type':'application/json'},body:JSON.stringify({revision,rows,tracked:true})});
      revision=result.revision;document.dispatchEvent(new Event('pds-estimate-plan-changed'));
    }};
  }
  async function linkedChoices(host,{job,api,linked,current,apply}) {
    const notice=node('small','','hint');
    let options;
    try {options=linked(job,await api({type:'estimate'}));}
    catch {host.append(node('small','Could not load linked estimates.','hint'));return;}
    if (!options.length || !host.isConnected) return;
    const select=node('select','','input');
    select.setAttribute('aria-label','Saved estimate to use for this invoice');
    select.add(new Option('Select an estimate…',''));
    for (const doc of options) select.add(new Option([doc.number,doc.date,doc.completed_by].filter(Boolean).join(' · '),doc.filename));
    const preferred=options.find(doc => doc.number===job.estimate_number && (!/complete\s*\/\s*quote/i.test(job.status) || doc.number!==job.sent_quote_number));
    select.value=current?.filename || preferred?.filename || '';
    const use=action('Use estimate lines',async()=>{
      const doc=options.find(x=>x.filename===select.value);
      if (!doc) return;
      if(!Array.isArray(doc.items)||!doc.items.length){notice.textContent='This estimate has no itemized lines.';return;}
      if(!confirm('Use the completed work and prices from '+doc.number+'? This replaces the current invoice lines and description.'))return;
      use.disabled=true;
      try {await apply(doc);notice.textContent='Using '+doc.number+'.';}
      catch(error){notice.textContent=error.message;}finally{use.disabled=false;}
    });
    const box=node('div');
    box.append(select,use,notice);
    host.append(disclosure(current?'Estimate lines · '+current.number:'Use a linked estimate',box));
  }
  for(const name of ['pds-job-work-changed','pds-estimate-plan-changed']){
    document.addEventListener(name,()=>{
      for(const host of document.querySelectorAll('[data-estimate-progress]'))host.dispatchEvent(new Event('pds-refresh-estimate-progress'));
    });
  }
  window.PdsDocumentWorkspace={reference,estimateDrafts,linkedChoices,nextScope};
})();
