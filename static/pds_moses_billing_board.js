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
    return board.rows.filter(r=>matches(r)&&!r.upload_receipt?.uploaded&&(r.draft||r.number)).length+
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
    const data=await response.json();if(!response.ok)throw Error(typeof data.detail==='string'?data.detail:'Check the ticket and try again.');
    return data;
  }
  const url=(row,suffix='')=>base+'/'+row.kind+'/'+encodeURIComponent(row.job_id)+suffix;
  function section(kind,board,reload,prepared=reload,draftsOnly=false,extras={}){
    const section=el('section',null,'moses-center-group billing-board');section.dataset.mosesTab=kind;
    const rows=board.rows.filter(r=>r.kind===kind);
    const head=el('div',null,'moses-center-toolbar');
    head.append(el('strong',(kind==='estimate'?'Estimates':'Invoices')+' ('+(draftsOnly?draftCount(board,kind):rows.length)+')'));section.append(head);
    const selectionKey=r=>[draftsOnly?'draft':'queue',r.bucket,key(r)].join(':');
    const choose=new Map(), msg=el('small',''), feedback=el('div',null,'billing-batch-feedback');
    msg.setAttribute('role','status');feedback.setAttribute('role','status');
    const prepare=button(extras.prepareLabel||'Prepare drafts',()=>run('prepare'),'btn btn-orange');
    const review=button('Save & review emails',()=>run('email-review'));
    const all=switchInput('Select all',false), allLabel=el('label',null,'billing-select-all');
    allLabel.append(all,el('span','Select all'));
    if(board.can_prepare){
      head.append(allLabel);
      if(!draftsOnly)head.append(prepare);
      head.append(review);
    }
    all.onchange=()=>{
      for(const [id,toggle] of choose){if(visible(toggle)){toggle.checked=all.checked;}}
      controls();
    };
    section.append(msg,feedback);
    let busy=false;
    function visible(toggle){return !toggle.closest('details:not([open]),article[hidden]');}
    function selection(){return rows.filter(r=>{const box=choose.get(selectionKey(r));return box?.checked && visible(box);});}
    function controls(){
      const count=[...choose.values()].filter(visible).length;
      all.checked=count>0 && selection().length===count;
      all.indeterminate=selection().length>0 && selection().length<count;
      all.disabled=busy||!count;
      for(const toggle of choose.values())toggle.disabled=busy;
      prepare.disabled=busy||!selection().some(r=>!r.number&&!r.draft&&!r.multi&&r.bucket==='To prepare');
      review.disabled=busy||!selection().some(r=>r.email_ready);
    }
    function reason(text){feedback.append(el('p',text));}
    async function run(action){
      if(busy)return;
      let targets=selection().filter(r=>action==='prepare'?(!r.draft&&!r.number&&!r.multi&&r.bucket==='To prepare'):r.email_ready);
      if(!targets.length)return;
      if(action==='prepare'){
        busy=true;section.dataset.busy='true';controls();
        targets=await confirmJobs(kind,targets,section);
        if(!targets.length||!section.isConnected){busy=false;delete section.dataset.busy;controls();return;}
      }
      if(action==='email-review' && targets.some(r=>!r.number) && !confirm('Save selected drafts as numbered documents and review their email recipients?'))return;
      busy=true;section.dataset.busy='true';controls();
      feedback.replaceChildren();
      const previews=[], errors=[], manual=[];
      for(const [index,row] of targets.entries()){
        if(!section.isConnected || document.body.dataset.platform!=='pds')break;
        msg.textContent=(action==='prepare'?'Preparing ':'Reviewing ')+(index+1)+' of '+targets.length+' · '+row.customer;
        try{
          const data=await api(url(row,'/'+action),{revision:row.revision,number:row.number});
          if(data.needs_recipient)manual.push(data);
          else if(action==='email-review')previews.push({...data,customer:row.customer,address:row.address,job_number:row.job_number});
        }catch(error){errors.push(row.customer+' · '+error.message);}
      }
      if(!section.isConnected)return;
      for(const err of errors)reason(err);
      for(const item of manual){
        const row=el('div');row.append(el('span',item.number+' saved · Recipient needed '),
          button('Review recipient for '+item.number,()=>fire('pds-billing-board-recipient',item)));
        feedback.append(row);
      }
      if(action==='prepare' || !previews.length){
        if(errors.length || manual.length){msg.textContent='Review results';feedback.append(button('Refresh board',reload));}
        else await (action==='prepare'?prepared:reload)();
        busy=false;delete section.dataset.busy;controls();return;
      }
      msg.textContent='Review outgoing emails';
      const choices=[];
      for(const item of previews){
        const label=el('label',null,'billing-recipient'), box=switchInput('Send '+item.number,false);
        const text=el('span');text.append(el('strong',item.customer+' · '+item.number),el('small',[item.job_number && '#'+item.job_number,item.address].filter(Boolean).join(' · ')),el('small',item.subject),
          el('small','To · '+item.to.join(', ')),el('small','CC · '+item.cc.join(', ')));
        label.append(box,text);feedback.append(label);choices.push({item,box});
      }
      const cancel=button('Back to board',reload);
      const send=button('Send selected emails',async()=>{
        const batch=choices.filter(c=>c.box.checked);
        if(!batch.length || !confirm('Email '+batch.length+' selected document'+(batch.length===1?'':'s')+' to the displayed recipients?'))return;
        send.disabled=cancel.disabled=true;choices.forEach(c=>c.box.disabled=true);
        for(const {item} of batch){
          if(document.body.dataset.platform!=='pds' || !section.isConnected)break;
          try{
            const result=await api(url(item,'/send'),{number:item.number,proposal_id:item.id,fingerprint:item.fingerprint});
            reason(item.number+' · '+(result.sent?'Sent':(result.message||result.state||'Check delivery history')));
          }catch(error){reason(item.number+' · '+error.message);}
        }
        msg.textContent='Delivery results';cancel.disabled=false;cancel.textContent='Refresh board';
      },'btn btn-orange');
      send.disabled=true;
      for(const {box} of choices)box.onchange=()=>{send.disabled=!choices.some(c=>c.box.checked);};
      feedback.append(send,cancel);
    }
    for(const bucket of ['Draft ready','Needs review','To prepare','Needs field notes','Set aside','Saved document','Marked uploaded','Marked emailed']){
      const group=rows.filter(r=>r.bucket===bucket);if(!group.length)continue;
      const folded=['Saved document','Marked uploaded','Marked emailed'].includes(bucket);
      const bin=el(folded?'details':'section',null,'moses-work-bin');
      const label=bucket==='Saved document'?'Saved documents':bucket;
      bin.append(el(folded?'summary':'h4',bucket.startsWith('Marked ')?label:label+' ('+group.length+')'));section.append(bin);if(folded)bin.addEventListener('toggle',controls);
      for(const row of group){
        const card=el('article',null,'moses-center-card billing-board-ticket');
        card.dataset.mosesSearch=[row.customer,row.job_number,row.number,row.address,row.scope,...row.issues].join(' ').toLowerCase();
        const title=el('header'),identity=[row.customer,row.job_number&&'#'+row.job_number].filter(Boolean).join(' · ');
        async function change(action){
          if(action==='refresh' && row.scope && !confirm('Replace this draft description with fresh wording from the field forms?'))return;
          if(action==='remove' && !confirm('Remove this set-aside working draft for '+row.customer+'?'))return;
          try{
            await api(url(row,'/draft/'+action),{revision:row.revision});await reload();
          }catch(error){msg.textContent=error.message;}
        }
        const open=()=>row.deferred?change('resume'):fire('pds-billing-board-open',{row});
        if(board.can_prepare && !row.deferred && (row.email_ready || (!draftsOnly && !row.number && !row.draft && !row.multi && row.bucket==='To prepare'))){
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
        title.append(site,el('small',row.number ? (kind==='invoice'?'Invoice ':'Estimate ')+row.number : bucket));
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
        if(dates.length>1){
          const history=el('details');history.append(el('summary','Field form dates'),el('small',dates.map(dateLabel).join(' · ')));card.append(history);
        }
        const detail=el('div',null,'billing-board-detail');
        detail.append(el('p',row.scope || (bucket==='Needs field notes'?'Manual entry needed.':row.draft?'Enter scope in the draft.':'Ready to prepare.')));
        const lines=el('div',null,'billing-board-lines');
        for(const l of row.parts){const t=el('div');t.append(el('span',l.description||l.code),el('strong',(l.qty??'—')+' × '+price(l.rate)));lines.append(t);}
        if(row.parts.length)detail.append(lines);card.append(detail);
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
    if(!rows.length && !(board.other_drafts||[]).some(row=>row.kind===kind))section.append(el('small','No jobs in this queue.'));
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
