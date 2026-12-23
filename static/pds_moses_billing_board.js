(() => {
  'use strict';
  const base='/moses-action-center/pds/billing-board';
  const el=(tag,value,cls)=>{const n=document.createElement(tag);if(value!=null)n.textContent=value;if(cls)n.className=cls;return n;};
  const button=(label,run,cls='btn')=>{const b=el('button',label,cls);b.type='button';b.onclick=run;return b;};
  const fire=(type,detail)=>document.dispatchEvent(new CustomEvent(type,{detail}));
  const price=value=>value==null || value===''?'Unpriced':Number(value).toLocaleString('en-US',{style:'currency',currency:'USD'});
  const key=row=>[row.kind,row.job_id,row.number].join('/');
  function stamp(value){
    if(!value)return '';
    const date=new Date(value);
    return Number.isNaN(date.valueOf())?'':'Updated '+date.toLocaleString('en-US',{dateStyle:'medium',timeStyle:'short'});
  }
  const billable=row=>['estimate','invoice'].includes(row.kind);
  function draftCount(board,kind){
    if(!board)return null;
    const matches=r=>billable(r)&&(!kind||r.kind===kind);
    return board.rows.filter(r=>matches(r)&&r.bucket!=='Emailed'&&!r.upload_receipt?.uploaded&&(r.draft||r.number)).length+
      (board.other_drafts||[]).filter(matches).length;
  }
  function confirmJobs(kind,rows,section){
    return new Promise(resolve=>{
      const dialog=el('dialog',null,'billing-board billing-confirm');
      const heading=el('h3','Confirm '+(kind==='estimate'?'estimate':'invoice')+' drafts');
      dialog.setAttribute('aria-label',heading.textContent);
      const list=el('div',null,'billing-confirm-list'),choices=[];
      const go=button('Continue',()=>finish(choices.filter(x=>x.box.checked).map(x=>x.row)),'btn btn-orange');
      const update=()=>{go.disabled=!choices.some(x=>x.box.checked);};
      for(const row of rows){
        const label=el('label'),identity=[row.customer,row.job_number&&'#'+row.job_number].filter(Boolean).join(' · ');
        const box=switchInput('Confirm '+identity,true),site=el('span');
        site.append(el('strong',identity),el('small',row.address||'Jobsite address missing'));
        box.onchange=update;label.append(box,site);list.append(label);choices.push({row,box});
      }
      function finish(selected){dialog.close();dialog.remove();resolve(selected);}
      dialog.oncancel=e=>{e.preventDefault();finish([]);};
      const actions=el('footer');actions.append(button('Cancel',()=>finish([])),go);
      dialog.append(heading,list,actions);section.append(dialog);dialog.showModal();
    });
  }
  function switchInput(label,checked){
    const control=el('input',null,'billing-switch');
    control.type='checkbox';control.setAttribute('role','switch');
    control.setAttribute('aria-label',label);control.checked=checked;
    return control;
  }
  async function api(path,body,method='POST'){
    const response=await fetch(path,{credentials:'same-origin',method,headers:{'Content-Type':'application/json'},body:JSON.stringify(body)});
    const data=await response.json();
    if(!response.ok){
      const error=Error(typeof data.detail==='string'?data.detail:'Check the ticket and try again.');
      error.requestStatus=response.status;throw error;
    }
    return data;
  }
  const url=(row,suffix='')=>base+'/'+row.kind+'/'+encodeURIComponent(row.job_id)+suffix;
  function invoiceSummary(info){
    const strip=el('dl',null,'billing-invoice-summary');
    const tax=info.tax_rate==null?'Select rate':info.exemption?info.exemption==='tribal'?'Tribal exemption':'Government exemption':
      info.tax_rate+'%'+(info.tax!=null?' · '+price(info.tax):'');
    const due=info.due_date?new Date(info.due_date+'T12:00:00').toLocaleDateString('en-US',{month:'short',day:'numeric',year:'numeric'}):'';
    for(const [label,value,warning] of [
      ['Terms',info.terms||'Choose terms',!info.terms],
      ['Jobsite city',info.city||'Not listed',false],
      ['Sales tax',tax,info.tax_rate==null],
      ['Invoice total',info.amount==null?'Check charges':price(info.amount),info.amount==null]
    ]){
      const box=el('div');
      box.append(el('dt',label),el('dd',value));
      if(label==='Terms' && due)box.append(el('small','Due '+due));
      if(warning)box.classList.add('check');
      strip.append(box);
    }
    return strip;
  }
  // The board holds the selection. Each send uses one current server review and its own PDF.
  function reviewEmails(section,targets,done){
    const token=window.MosesOffice613?.scopeToken();
    const dialog=el('dialog',null,'billing-board billing-email-review');
    dialog.setAttribute('aria-label','Review selected emails');
    const status=el('p'),hint=el('small','Numbered PDFs are saved. Only checked emails will be sent, each separately.');
    status.setAttribute('role','status');
    const list=el('div',null,'billing-emails-list'), footer=el('footer');
    let checking=true,sending=false,finished=false,stop=false,index=0;
    const entries=targets.map(({row,verified})=>{
      const card=el('section'), title=el('strong',[row.customer,row.job_number && '#'+row.job_number].filter(Boolean).join(' · '));
      const head=el('header'), state=el('small','Waiting for review');
      head.append(title);card.append(head,el('small',[row.kind==='invoice'?'Invoice':'Estimate',row.address].filter(Boolean).join(' · ')),state);
      list.append(card);
      return {row,verified,card,head,state};
    });
    const selected=()=>entries.filter(e=>e.box?.checked);
    function current(){
      return section.isConnected && dialog.isConnected && document.body.dataset.platform==='pds'
        && token===window.MosesOffice613?.scopeToken();
    }
    function close(){
      stop=true;
      if(checking || sending){
        cancel.disabled=true;
        cancel.textContent='Stopping…';
        return;
      }
      const sameScope=current();
      dialog.close();dialog.remove();done(sameScope);
    }
    function update(){
      const count=selected().length;
      const held=entries.filter(e=>!e.box).length;
      status.textContent=count+' selected'+(held?' · '+held+(held===1?' needs attention':' need attention'):'');
      send.disabled=!count || sending || checking || finished;
      send.textContent='Send '+count+' email'+(count===1?'':'s');
    }
    function report(entry,text,state){
      entry.state.textContent=text;entry.card.dataset.result=state;
    }
    function show(entry,preview){
      entry.preview=preview;
      entry.box=switchInput('Send '+preview.number+' to '+preview.to.join(', '),true);
      entry.box.onchange=()=>{if(!checking)update();};
      entry.head.prepend(entry.box);
      const {card}=entry,summary=preview.totals;
      const pdf=el('a',preview.filename,'moses-ticket-link');
      pdf.href='/documents/download/'+encodeURIComponent(preview.filename)+'?inline=1';pdf.target='_blank';pdf.rel='noopener';
      const cost=el('div',null,'billing-email-total');
      cost.append(pdf,el('strong',price(summary.amount)),el('span',[summary.terms,'Tax '+summary.tax_rate+'%',preview.reference&&'QB #'+preview.reference].filter(Boolean).join(' · ')));
      card.append(cost,el('div','To  '+preview.to.join(', '),'billing-email-to'));
      if(preview.cc.length)card.append(el('small','CC  '+preview.cc.join(', ')));
      const copy=el('details');
      copy.append(el('summary',preview.subject),el('p',preview.text),el('strong','Document scope'),el('p',preview.scope));
      card.append(copy);
      if(preview.warning)card.append(el('small',preview.warning));
      report(entry,'Ready','ready');
    }
    async function checkNext(){
      while(index<entries.length && !stop && current()){
        const entry=entries[index++],row=entry.row;
        report(entry,'Preparing preview…','checking');
        try{
          const preview=await api(base+'/email/review',{
            kind:row.kind,job_id:row.job_id,number:row.number,revision:row.revision||row.upload_version,
            verified_lines:entry.verified
          });
          if(!current() || stop)return;
          show(entry,preview);
        }catch(e){report(entry,e.message||'Review this document individually.','held');}
        const checked=entries.filter(x=>['ready','held'].includes(x.card.dataset.result)).length;
        status.textContent='Checked '+checked+' of '+entries.length;
      }
    }
    async function submit(){
      if(checking||sending||finished||!current())return;
      const approved=selected();
      if(!approved.length)return;
      sending=true;send.disabled=true;cancel.textContent='Stop remaining';
      for(const e of entries)if(e.box){
        e.box.disabled=true;
        if(!e.box.checked)report(e,'Skipped','skipped');
      }
      let sent=0,uncertain=0;
      for(const [position,e] of approved.entries()){
        if(stop||!current()){report(e,'Stopped before submission','skipped');continue;}
        const {kind,job_id,number,revision}=e.preview;
        status.textContent='Sending '+(position+1)+' of '+approved.length;
        report(e,'Sending…','sending');
        try{
          const result=await api(base+'/email/send',{kind,job_id,number,revision,approve:true});
          if(result.sent){
            sent++;
            report(e,result.status_sync==='needs_review'?'Accepted · review job status':'Accepted by email provider','accepted');
          }else if(result.state==='uncertain'){
            uncertain++;report(e,'Check delivery history before retrying.','held');
          }else report(e,result.message||'Review this document before retrying.','held');
        }catch(error){
          if(!error.requestStatus || error.requestStatus>=500){
            uncertain++;report(e,'Delivery unconfirmed. Check history before retrying.','held');
          }else report(e,error.message,'held');
          if(error.requestStatus===401 || error.requestStatus===403)stop=true;
        }
      }
      sending=false;finished=true;send.hidden=true;cancel.disabled=false;cancel.textContent='Done';
      const held=entries.filter(e=>e.card.dataset.result==='held');
      status.textContent=sent+' accepted'+(held.length?' · '+held.length+(held.length===1?' needs attention':' need attention'):'')+
        (entries.length-sent-held.length?' · '+(entries.length-sent-held.length)+' skipped':'');
      hint.textContent=uncertain?'Check delivery history for any unconfirmed emails.':'Each accepted email has a separate history entry.';
      for(const e of held.reverse())list.prepend(e.card);
      list.scrollTop=0;
    }
    const cancel=button('Back to drafts',close);
    const send=button('Send checked',submit,'btn btn-orange');
    send.disabled=true;
    dialog.oncancel=e=>{e.preventDefault();if(!sending)close();};
    const heading=el('div');
    heading.append(el('h3','Review selected emails'),status,hint);
    footer.append(cancel,send);dialog.append(heading,list,footer);
    section.append(dialog);dialog.showModal();status.textContent='Checking '+entries.length+' documents…';
    // Never send concurrently. Read at most two previews at once.
    Promise.all([checkNext(),checkNext()]).then(()=>{
      checking=false;
      if(stop||!current()){close();return;}
      update();
    });
  }
  function section(kind,board,reload,prepared=reload,draftsOnly=false,extras={}){
    const section=el('section',null,'moses-center-group billing-board');section.dataset.mosesTab=kind;
    const mixed=kind==='mail';
    const rows=board.rows.filter(r=>mixed?billable(r) && !r.upload && !r.upload_receipt?.uploaded &&
      !r.deferred && (r.delivery_lane==='Ready to email'||!r.number&&r.draft):r.kind===kind);
    const head=el('div',null,'moses-center-toolbar');
    head.append(el('strong',mixed?'Email batch ('+rows.length+')':(kind==='estimate'?'Estimates':'Invoices')+' ('+(draftsOnly?draftCount(board,kind):rows.length)+')'));section.append(head);
    const selectionKey=r=>[draftsOnly?'draft':'queue',r.bucket,key(r)].join(':');
    const choose=new Map(), msg=el('small',''), feedback=el('div',null,'billing-batch-feedback');
    msg.setAttribute('role','status');feedback.setAttribute('role','status');
    const prepare=button(extras.prepareLabel||'Prepare drafts',()=>run('prepare'),'btn btn-orange');
    const review=button('Save & review',()=>run('stage'));
    review.title='Save numbered documents without emailing';
    const confirmations=new Map();
    const mailCandidate=r=>!r.upload && !r.deferred && (r.can_stage||r.verify_lines||r.delivery_lane==='Ready to email'||
      r.number&&!r.job_id&&r.bucket==='Saved document'&&r.upload_version&&!r.upload_receipt?.uploaded);
    const emails=button('Review emails',()=>{
      if(busy)return;
      const targets=selection().filter(mailCandidate).map(row=>({row,verified:Boolean(confirmations.get(selectionKey(row))?.checked)}));
      if(!targets.length)return;
      busy=true;section.dataset.busy='true';controls();
      reviewEmails(section,targets,async sameScope=>{
        busy=false;delete section.dataset.busy;controls();
        if(sameScope)await reload();
      });
    },'btn btn-orange');
    emails.title='Save numbered PDFs and review the selected emails before sending.';
    const all=switchInput('Select all',false), allLabel=el('label',null,'billing-select-all');
    allLabel.append(all,el('span','Select all'));
    if(board.can_prepare){
      head.append(allLabel);
      if(!draftsOnly)head.append(prepare);
      if(rows.some(mailCandidate))head.append(emails);
      if(!mixed && rows.some(r=>r.can_stage))head.append(review);
    }
    all.onchange=()=>{
      for(const [id,toggle] of choose){if(!toggle.disabled&&visible(toggle)){toggle.checked=all.checked;}}
      controls();
    };
    section.append(msg,feedback);
    let busy=false;
    function visible(toggle){return !toggle.closest('details:not([open]),article[hidden]');}
    function selection(){return rows.filter(r=>{const box=choose.get(selectionKey(r));return box?.checked && !box.disabled && visible(box);});}
    function controls(){
      for(const [id,toggle] of choose){
        toggle.disabled=busy||!!(confirmations.has(id)&&!confirmations.get(id).checked);
        if(confirmations.has(id))confirmations.get(id).disabled=busy;
      }
      const count=[...choose.values()].filter(t=>!t.disabled&&visible(t)).length;
      const messages=selection().filter(mailCandidate).length;
      emails.disabled=busy||!messages;
      emails.textContent='Review emails'+(messages?' ('+messages+')':'');
      if(!busy && !msg.dataset.notice)msg.textContent=messages?'Saves selected PDFs. Review recipients before sending.':mixed?'Select invoices and estimates to review together.':'';
      all.checked=count>0 && selection().length===count;
      all.indeterminate=selection().length>0 && selection().length<count;
      all.disabled=busy||!count;

      prepare.disabled=busy||!selection().some(r=>!r.number&&!r.draft&&!r.multi&&r.bucket==='To prepare');
      review.disabled=busy||!selection().some(r=>r.can_stage);
    }
    function reason(text){feedback.append(el('p',text));}
    async function run(action){
      if(busy)return;
      let targets=selection().filter(r=>action==='prepare'?(!r.draft&&!r.number&&!r.multi&&r.bucket==='To prepare'):r.can_stage);
      if(!targets.length)return;
      if(action==='prepare'){
        busy=true;section.dataset.busy='true';controls();
        targets=await confirmJobs(kind,targets,section);
        if(!targets.length||!section.isConnected){busy=false;delete section.dataset.busy;controls();return;}
      }
      if(action==='stage' && !confirm('Save the selected drafts as numbered documents for email or portal upload?'))return;
      busy=true;section.dataset.busy='true';controls();
      const errors=[];
      try{
        for(const row of targets){
          if(!section.isConnected || document.body.dataset.platform!=='pds')break;
          msg.textContent=(action==='prepare'?'Preparing ':'Saving ')+row.customer;
          try{await api(url(row,'/'+action),{revision:row.revision,number:row.number});}
          catch(error){errors.push(row.customer+' · '+error.message);}
        }
        if(errors.length){feedback.replaceChildren();errors.forEach(reason);feedback.append(button('Refresh board',reload));}
        else await (action==='prepare'?prepared:reload)();
      }finally{busy=false;delete section.dataset.busy;controls();}
    }
    const lanes=el('div');
    lanes.style.cssText='display:grid;grid-template-columns:repeat(auto-fit,minmax(min(100%,320px),1fr));gap:12px';
    section.append(lanes);
    for(const bucket of ['Ready to email','Ready to upload','Draft ready','Needs review','To prepare','Needs field notes','Set aside','Saved document','Marked uploaded','Marked emailed','Emailed']){
      const drafts=bucket==='Draft ready';
      if(bucket==='Needs review')continue;
      const group=rows.filter(r=>drafts?['Draft ready','Needs review'].includes(r.delivery_lane||r.bucket):(r.delivery_lane||r.bucket)===bucket);
      if(!group.length)continue;
      const folded=['Saved document','Marked uploaded','Marked emailed','Emailed'].includes(bucket);
      const bin=el(folded?'details':'section',null,'moses-work-bin');
      const label=drafts?(mixed?'Drafts':kind==='invoice'?'Invoice drafts':'Estimate drafts'):bucket==='Saved document'?'Saved documents':bucket;
      bin.append(el(folded?'summary':'h4',bucket.startsWith('Marked ')?label:label+' ('+group.length+')'));(bucket.startsWith('Ready to ')?lanes:section).append(bin);if(folded)bin.addEventListener('toggle',controls);
      for(const row of group){
        const kind=row.kind;
        const card=el('article',null,'moses-center-card billing-board-ticket');
        card.dataset.mosesSearch=[row.customer,row.job_number,row.number,row.address,row.scope,...row.issues].join(' ').toLowerCase();
        const title=el('header'),identity=[row.customer,row.job_number&&'#'+row.job_number].filter(Boolean).join(' · ');
        if(bucket==='Emailed'){
          const pdf=el('a',row.number,'moses-ticket-link');
          pdf.href='/documents/download/'+encodeURIComponent(row.number+'.pdf')+'?inline=1';
          pdf.target='_blank';pdf.rel='noopener';
          title.append(el('strong',identity),pdf);
          card.append(title,el('small',['Sent via '+row.sent_via,stamp(row.sent_at).replace(/^Updated /,'')].filter(Boolean).join(' · ')));
          bin.append(card);continue;
        }
        async function change(action){
          if(action==='refresh' && row.scope && !confirm('Replace this draft description with fresh wording from the field forms?'))return;
          if(action==='remove' && !confirm('Remove this set-aside working draft for '+row.customer+'?'))return;
          try{
            await api(url(row,'/draft/'+action),{revision:row.revision});await reload();
          }catch(error){msg.textContent=error.message;}
        }
        const open=()=>row.deferred?change('resume'):fire('pds-billing-board-open',{row});
        if(board.can_prepare && !row.deferred && (mailCandidate(row) || row.can_stage || (!draftsOnly && !row.number && !row.draft && !row.multi && row.bucket==='To prepare'))){
          const toggle=switchInput('Include '+identity,false);
          toggle.onchange=controls;
          title.append(toggle);choose.set(selectionKey(row),toggle);
        }else if(board.can_prepare && !row.upload_receipt){
          const toggle=switchInput('Include '+identity,false);toggle.disabled=true;
          toggle.title=row.deferred?'Resume this draft to select it.':row.issues[0]||'Review this ticket individually.';
          title.append(toggle);
        }
        const site=el('div',null,'billing-ticket-site');
        site.append(button(identity,open,'moses-ticket-link'),el('span',row.address || 'Jobsite address missing'));
        title.append(site,el('small',row.number ? (kind==='invoice'?'Invoice ':'Estimate ')+row.number : drafts?(mixed?(kind==='invoice'?'Invoice':'Estimate')+' · ':'')+row.bucket:bucket));
        const qb=button(row.qb?'QB linked':'Link QuickBooks',()=>fire('pds-billing-board-qb',{row}));
        qb.dataset.linked=String(row.qb);qb.classList.add('billing-qb');
        qb.title=row.qb?'Linked QuickBooks customer':'Match QuickBooks customer';
        if(row.job_id && !row.archive_only)title.append(qb);card.append(title);
        const dates=row.form_dates||[];
        const dateLabel=value=>new Date(value+'T12:00:00').toLocaleDateString('en-US',{month:'short',day:'numeric',year:'numeric'});
        const metadata=[dates.length && 'Latest field form '+dateLabel(dates[0]),row.customer_po && 'Customer PO '+row.customer_po,row.source_estimate_number && 'Source estimate '+row.source_estimate_number,row.created_by && 'Created by '+row.created_by,
          row.prepared_by && row.prepared_by!==row.created_by && 'Prepared by '+row.prepared_by,
          row.updated_by && row.updated_by!==row.created_by && 'Updated by '+row.updated_by,stamp(row.updated_at)].filter(Boolean);
        if(metadata.length)card.append(el('small',metadata.join(' · '),'hint'));
        if(row.estimate_pending && !row.deferred){
          const quotes=row.approved_estimates.length?row.approved_estimates:row.estimate_choices;
          card.append(el('p','Open invoice to review '+quotes.join(', ')+' or keep the current draft.','billing-board-flag'));
        }
        if(dates.length>1){
          const history=el('details');history.append(el('summary','Field form dates'),el('small',dates.map(dateLabel).join(' · ')));card.append(history);
        }
        const detail=el('div',null,'billing-board-detail');
        detail.append(el('p',row.scope || (bucket==='Needs field notes'?'Manual entry needed.':row.draft?'Enter scope in the draft.':'Ready to prepare.')));
        const lines=el('div',null,'billing-board-lines');
        for(const l of row.parts){const t=el('div');t.append(el('span',row.invoice_summary?[l.code,l.description!==l.code&&l.description].filter(Boolean).join(' · '):l.description||l.code),el('strong',(l.qty??'—')+' × '+price(l.rate)));lines.append(t);}
        if(row.parts.length)detail.append(lines);card.append(detail);
        if(row.invoice_summary)card.append(invoiceSummary(row.invoice_summary));
        if(row.followups?.length){
          const box=el('details',null,'billing-material-review');box.append(el('summary','Possible follow-up work ('+row.followups.length+')'));
          for(const note of row.followups){
            box.append(el('p',note));
            if(board.can_prepare)box.append(button('Draft follow-up estimate',()=>fire('pds-billing-followup',{jobId:row.job_id,note})));
          }
          card.append(box);
        }
        if(row.previous_scope){
          const previous=el('details'),summary=el('summary','Previous draft wording');
          previous.append(summary,el('p',row.previous_scope));card.append(previous);
        }
        function reviewNote(issue, label=issue){
          const item=el('li');
          const material=issue.match(/(?:Confirm recommended material · |Confirm proposed material · |Review material mentioned in field notes · |Confirm reported part and quantity · |Confirm part and quantity: |Confirm part mentioned in notes: )(.+)/i);
          const labor=/recorded hours differ|reported hours differ/i.test(issue);
          if((material||labor)&&board.can_prepare&&row.draft&&!row.deferred&&!row.number){
            const focus=material?{kind:'material',query:material[1]}:{kind:'labor',day:issue.match(/\b\d{4}-\d{2}-\d{2}\b/)?.[0]||''};
            item.append(button(label,()=>fire('pds-billing-board-open',{row,focus:{...focus,note:issue}}),'billing-review-link'));
          }else item.textContent=label;
          return item;
        }
        const materialIssues=row.issues.filter(i=>i.startsWith('Confirm recommended material · '));
        if(materialIssues.length){
          const materials=el('details',null,'billing-material-review');
          materials.append(el('summary','Review proposed materials ('+materialIssues.length+')'));
          const list=el('ul');for(const i of materialIssues)list.append(reviewNote(i,i.split(' · ').slice(1).join(' · ')));
          materials.append(list);card.append(materials);
        }
        const flags=row.issues.filter(issue=>!materialIssues.includes(issue));
        if(flags.length){
          const box=el('details',null,'billing-material-review');
          if(row.invoice_summary && !row.deferred)box.open=true;
          box.append(el('summary','Review notes ('+flags.length+')'));
          const list=el('ul');for(const issue of flags)list.append(reviewNote(issue));box.append(list);card.append(box);
        }
        if(row.paperwork_changed && board.can_prepare)card.append(button('Confirm paperwork reviewed',async()=>{
          if(!confirm('Confirm that '+row.number+' matches the current field paperwork?'))return;
          try{await api(url(row,'/confirm-paperwork'),{number:row.number,revision:row.revision});await reload();}
          catch(error){msg.textContent=error.message;}
        }));
        if(row.upload)card.append(el('small','Customer portal upload','billing-board-flag'));
        const actions=el('div',null,'moses-center-actions');
        actions.append(button(row.deferred?'Resume draft':row.number?'Edit '+row.number:'Open '+kind,open));
        const draftEmail=!row.number && !row.upload && (row.can_stage||row.verify_lines);
        if(board.can_prepare && (row.number||row.can_stage||draftEmail)){
          const direct=el('div',null,'billing-invoice-compose'),notice=el('small');
          notice.setAttribute('role','status');
          let verified;
          if(draftEmail && row.verify_lines){
            const verify=el('label');
            verified=el('input');verified.type='checkbox';
            verify.append(verified,el('span','I verified these parts, quantities and prices.'));
            direct.append(verify);
          }
          const deliver=(label,mode)=>button(label,async e=>{
            const control=e.currentTarget;
            if(busy||!section.isConnected||document.body.dataset.platform!=='pds')return;
            if(verified && !verified.checked)return;
            const compose=draftEmail && mode==='email';
            if(!row.number && !compose && !confirm('Save this draft as a numbered '+kind+' before continuing?'))return;
            const user=window.MosesOffice613?.scopeToken();
            control.disabled=true;
            if(compose){busy=true;controls();notice.textContent='Saving '+kind+'…';}
            try{
              const saved=row.number?row:await api(url(row,'/stage'),{revision:row.revision,number:'',...(verified?{verified_lines:true}:{})});
              if(!section.isConnected||document.body.dataset.platform!=='pds'||user!==window.MosesOffice613?.scopeToken())return;
              if(compose)notice.textContent='Saved '+saved.number+'. Opening email…';
              fire('pds-billing-deliver',{row:{...row,...saved},mode,reload});
            }catch(err){
              if(compose)notice.replaceChildren(el('span',err.message),button('Refresh board',reload));
              else msg.textContent=err.message;
            }finally{
              control.disabled=!!verified&&!verified.checked;
              if(compose){busy=false;controls();}
            }
          });
          if(draftEmail){
            const compose=deliver('Save & review email','email');
            compose.classList.add('btn-orange');
            notice.textContent='Creates a numbered '+kind+'. You choose when to send.';
            if(verified){
              const id=selectionKey(row);confirmations.set(id,verified);
              compose.disabled=true;verified.onchange=()=>{
                compose.disabled=busy||!verified.checked;
                if(!verified.checked&&choose.has(id))choose.get(id).checked=false;
                controls();
              };
            }
            direct.append(compose,notice);card.append(direct);
          }else if(kind!=='invoice'||!row.issues.length){
            actions.append(deliver(row.upload?'Upload':'Review email',row.upload?'upload':'email'));
            if(row.upload)actions.append(deliver('Email for PO update','po-update'));
          }
          if(row.number||row.can_stage)actions.append(deliver('Print PDF','print'));
        }
        const receipt=row.upload_receipt, recorded=Boolean(receipt?.uploaded);
        const method=recorded?(receipt.method||'upload'):(row.upload?'upload':'email');
        const past=method==='upload'?'uploaded':'emailed';
        if(receipt?.by)card.append(el('small','Marked '+past+' by '+receipt.by+' · '+stamp(receipt.at).replace(/^Updated /,''),'hint'));
        if(board.can_prepare && row.number && row.upload_version){
          actions.append(button(recorded?'Return to saved documents':'Mark already '+past,async()=>{
            const question=recorded?'Return '+row.number+' to saved documents?':'Confirm '+row.number+' was already '+past+' to the customer'+(method==='upload'?' portal':'')+'?';
            if(!confirm(question))return;
            try{await api(base+'/'+kind+'/documents/'+encodeURIComponent(row.number)+'/upload-status',
              {version:row.upload_version,uploaded:!recorded,method});await reload();}
            catch(error){msg.textContent=error.message;}
          }));
        }
        if(board.can_prepare && row.deferred && !row.number)actions.append(button('Remove',()=>change('remove'),'btn billing-remove'));
        if(board.can_prepare && kind==='invoice' && !row.draft && !row.number && row.estimate_choices?.length){
          const choices=row.estimate_choices;
          const select=el('select',null,'input billing-source');select.setAttribute('aria-label','Source estimate');
          if(choices.length>1)select.add(new Option('Choose estimate',''));
          for(const number of choices)select.add(new Option(number,number));
          const from=button('Draft from estimate',async()=>{
            if(!select.value||!confirm('Was the work in '+select.value+' completed as quoted? Prepare an invoice draft using its remaining lines and prices?'))return;
            from.disabled=true;
            try{await api(url(row,'/prepare'),{revision:row.revision,estimate_number:select.value});await prepared();}
            catch(error){msg.textContent=error.message;from.disabled=false;}
          });
          from.disabled=!select.value;select.onchange=()=>{from.disabled=!select.value;};
          actions.append(select,from);
        }
        if(row.job_id)actions.append(button('Moses · Job brief',()=>fire('pds-billing-board-brief',{row})));
        if(board.can_prepare && row.draft && !row.number && !row.deferred){
          actions.append(button('Refresh wording',()=>change('refresh')),button('Set aside',()=>change('defer')));
        }
        if(row.issues.some(s=>s.startsWith('Supplier pricing')))actions.append(button('Request supplier quote',()=>fire('moses-open-pds-jobflow-action',{job_id:row.job_id,action:'supplier'})));
        card.addEventListener('click',e=>{if(!e.target.closest('button,input,label,a,summary,details')&&!window.getSelection()?.toString())open();});
        extras.decorate?.(row,actions);card.append(actions);bin.append(card);
      }
    }
    if(mixed&&rows.length){
      const search=el('input',null,'input billing-email-filter');
      search.type='search';search.placeholder='Customer, site, job or document';
      search.setAttribute('aria-label','Find batch documents');
      const matches=el('small','');matches.setAttribute('role','status');
      const cards=Array.from(section.querySelectorAll('article.billing-board-ticket'));
      search.oninput=()=>{
        const query=search.value.trim().toLowerCase();
        for(const card of cards)card.hidden=!!query&&!card.dataset.mosesSearch.includes(query);
        for(const bin of section.querySelectorAll('.moses-work-bin'))bin.hidden=!bin.querySelector('article:not([hidden])');
        const found=cards.filter(card=>!card.hidden).length;
        matches.textContent=query?(found?'Showing '+found+' of '+cards.length:'No matching documents'):'';
        controls();
      };
      head.after(search,matches);
    }
    if(!rows.length && !(board.other_drafts||[]).some(row=>row.kind===kind)){
      section.append(el('small',mixed?'No drafts or numbered emails waiting.':'No jobs in this queue.'));
    }
    section.addEventListener('billing-filter',controls);
    controls();return section;
  }
  document.getElementById('pdsWorkShortcuts')?.addEventListener('click',event=>{
    const action=event.target.closest('button')?.dataset.workShortcut;
    if(action==='schedule')fire('moses-ready-dispatch');
    if(action==='drafts')fire('pds-open-draft-library',{kind:'estimate',personal:!!document.querySelector('#workspaceBody .pds649-todo')});
  });
  window.PDSBillingBoard={section,api,url,stamp,draftCount,confirmJobs};
})();
