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
  // Unconfirmed estimate mail is reviewed in Email batch, outside the drafting queue.
  const heldEstimate=r=>r.kind==='estimate' && r.delivery_hold;
  let previewId=0;
  function measureScope(text){
    if(!text.clientHeight || text.parentElement.classList.contains('is-expanded'))return;
    text.nextElementSibling.hidden=text.scrollHeight<=text.clientHeight+1;
  }
  const scopeSizes=typeof ResizeObserver==='function'
    ? new ResizeObserver(entries=>entries.forEach(entry=>measureScope(entry.target))) : null;
  function scopePreview(value){
    // A blank line after the PDS heading should not use up the preview.
    const compact=String(value).trim().replace(/\n\s*\n/g,'\n');
    const box=el('div',null,'billing-scope-preview'),text=el('p',compact);
    text.id='billing-scope-'+(++previewId);
    const toggle=button('Show more',()=>{
      const expanded=box.classList.toggle('is-expanded');
      text.textContent=expanded?value:compact;
      toggle.setAttribute('aria-expanded',String(expanded));
      toggle.textContent=expanded?'Show less':'Show more';
      if(!expanded){
        measureScope(text);
        if(text.getBoundingClientRect().top<0)box.scrollIntoView({block:'nearest'});
      }
    },'billing-scope-toggle');
    toggle.setAttribute('aria-expanded','false');
    toggle.setAttribute('aria-controls',text.id);
    box.append(text,toggle);
    if(scopeSizes){
      toggle.hidden=true;
      scopeSizes.observe(text);
    }
    return box;
  }
  function draftCount(board,kind){
    if(!board)return null;
    const matches=r=>billable(r)&&(!kind||r.kind===kind);
    return board.rows.filter(r=>matches(r)&&!heldEstimate(r)&&r.bucket!=='Emailed'&&!r.upload_receipt?.uploaded&&(r.draft||r.number)).length+
      (board.other_drafts||[]).filter(matches).length;
  }
  function invoiceChoices(row){
    const approved=new Set(row.approved_estimates||[]);
    return [...new Set(row.estimate_choices||[])].map(number=>({number,approved:approved.has(number)}))
      .sort((a,b)=>Number(b.approved)-Number(a.approved));
  }
  function confirmJobs(kind,rows,section,quoteOnly=false){
    return new Promise(resolve=>{
      const dialog=el('dialog',null,'billing-board billing-confirm');
      const heading=el('h3','Confirm '+(kind==='estimate'?'estimate':'invoice')+' drafts');
      dialog.setAttribute('aria-label',heading.textContent);
      const list=el('div',null,'billing-confirm-list'),choices=[];
      const go=button('Continue',()=>finish(choices.filter(x=>x.box.checked).map(({row,source,quotedWork})=>
        source?{...row,sourceChoice:source.querySelector('input[type=radio]:checked').value,useQuotedWork:quotedWork.checked}:row)),'btn btn-orange');
      const update=()=>{
        go.disabled=!choices.some(x=>x.box.checked)||choices.some(x=>x.box.checked&&x.source&&!x.source.querySelector('input[type=radio]:checked'));
      };
      for(const row of rows){
        const label=el('label'),identity=[row.customer,row.job_number&&'#'+row.job_number].filter(Boolean).join(' · ');
        const box=switchInput('Confirm '+identity,true),site=el('span');
        site.append(el('strong',identity),el('small',row.address||'Jobsite address missing'));
        label.append(box,site);list.append(label);
        let source,quotedWork;
        if(kind==='invoice'&&row.estimate_choices?.length){
          const quotes=invoiceChoices(row);
          source=el('fieldset',null,'billing-source-choice');
          source.setAttribute('aria-label','Invoice source for '+identity);
          const prompt=el('strong',quotes.length===1?'Use estimate '+quotes[0].number+'?':'Which estimate applies?');
          source.append(prompt,el('small',quoteOnly?
            'Use the remaining prices only for work completed as quoted. Review the missing field notes.':
            'Moses uses the remaining quoted charges. The description comes from field notes unless you choose the estimate wording.'));
          quotedWork=el('input');quotedWork.type='checkbox';quotedWork.disabled=true;
          function option(value,title,detail){
            const label=el('label'),radio=el('input'),text=el('span');
            radio.type='radio';radio.name='invoice-source-'+choices.length;radio.value=value;
            radio.onchange=()=>{
              // The office approves a specific scope, never a different quote.
              quotedWork.checked=false;quotedWork.disabled=value==='field';update();
            };
            text.append(el('strong',title));if(detail)text.append(el('small',detail));
            label.append(radio,text);source.append(label);
          }
          for(const {number,approved} of quotes){
            const q=row.estimate_previews?.[number]||{};
            const title=[(approved?'Approved ':'Estimate ')+number,q.total!=null&&'Quoted '+price(q.total)].filter(Boolean).join(' · ');
            option(number,title,[q.scope,q.po&&'PO '+q.po,q.terms].filter(Boolean).join(' · '));
          }
          if(!quoteOnly)option('field','Use field paperwork without an estimate','Independent invoice with the reported parts and labor.');
          const use=el('label',null,'billing-quoted-work');
          use.append(quotedWork,el('span','Use the estimate wording for work completed as quoted'));
          source.append(use);list.append(source);
        }
        box.onchange=()=>{if(source)source.disabled=!box.checked;update();};
        choices.push({row,box,source,quotedWork});
      }
      function finish(selected){dialog.close();dialog.remove();resolve(selected);}
      dialog.oncancel=e=>{e.preventDefault();finish([]);};
      const actions=el('footer');actions.append(button('Cancel',()=>finish([])),go);
      dialog.append(heading,list,actions);section.append(dialog);update();dialog.showModal();
    });
  }
  function draftBody(row){
    const data={revision:row.revision};
    if(row.sourceChoice==='field')data.use_field_notes=true;
    else if(row.sourceChoice){
      data.estimate_number=row.sourceChoice;
      if(row.useQuotedWork)data.use_quoted_work=true;
    }
    return data;
  }
  function switchInput(label,checked){
    const control=el('input',null,'billing-switch');
    control.type='checkbox';control.setAttribute('role','switch');
    control.setAttribute('aria-label',label);control.checked=checked;
    return control;
  }
  async function api(path,body,method='POST'){
    const response=await fetch(path,{credentials:'same-origin',cache:'no-store',method,headers:{'Content-Type':'application/json'},body:JSON.stringify(body)});
    const data=await response.json();
    if(!response.ok){
      const error=Error(typeof data.detail==='string'?data.detail:'Check the ticket and try again.');
      error.requestStatus=response.status;throw error;
    }
    return data;
  }
  const url=(row,suffix='')=>base+'/'+row.kind+'/'+encodeURIComponent(row.job_id)+suffix;
  function invoiceSummary(info,kind){
    const strip=el('dl',null,'billing-invoice-summary');
    const tax=info.tax_rate==null?'Select rate':info.exemption?info.exemption==='tribal'?'Tribal exemption':'Government exemption':
      info.tax_rate+'%'+(info.tax!=null?' · '+price(info.tax):'');
    const due=info.due_date?new Date(info.due_date+'T12:00:00').toLocaleDateString('en-US',{month:'short',day:'numeric',year:'numeric'}):'';
    for(const [label,value,warning] of [
      ['Terms',info.terms||'Choose terms',!info.terms],
      ['Jobsite city',info.city||'Not listed',false],
      ['Sales tax',tax,info.tax_rate==null],
      [kind==='estimate'?'Estimate total':'Invoice total',info.amount==null?'Check charges':price(info.amount),info.amount==null]
    ]){
      const box=el('div');
      box.append(el('dt',label),el('dd',value));
      if(label==='Terms' && due && kind==='invoice')box.append(el('small','Due '+due));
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
  // Opening a portal or downloading a PDF never counts as completing an upload.
  // Only a receipt for this exact document version can change the review status.
  const portalCandidate=r=>r.upload&&!r.delivery_hold&&!r.deferred&&!r.estimate_pending&&!r.issues.length&&
    !r.upload_receipt?.uploaded&&(r.number?r.delivery_lane==='Ready to upload'&&!!r.upload_version:r.can_stage);
  function reviewUploads(section,targets,done){
    const token=window.MosesOffice613?.scopeToken();
    const dialog=el('dialog',null,'billing-board billing-email-review billing-upload-review');
    dialog.setAttribute('aria-label','Review selected uploads');
    const heading=el('div'),list=el('div',null,'billing-emails-list'),footer=el('footer');
    const status=el('p','Checking documents…');status.setAttribute('role','status');
    heading.append(el('h3','Review selected uploads'),status,
      el('small','Check each PDF, upload it in the customer portal, then mark it uploaded after the portal accepts it.'));
    let waiting=false,stopping=false;
    const current=()=>dialog.open&&section.isConnected&&document.body.dataset.platform==='pds'&&
      token===window.MosesOffice613?.scopeToken();
    const path=base+'?saved=true'+(targets[0].personal?'&personal=true':'');
    const entries=targets.map(row=>{
      const card=el('section'),header=el('header'),state=el('small','Checking…'),actions=el('div',null,'billing-email-total');
      header.append(el('strong',[row.customer,row.job_number&&'#'+row.job_number].filter(Boolean).join(' · ')));
      card.append(header,el('small',[row.address,row.customer_po&&'PO '+row.customer_po].filter(Boolean).join(' · ')),state,actions);
      if(row.scope){
        const detail=el('details');detail.append(el('summary','Document scope'),el('p',row.scope));card.append(detail);
      }
      list.append(card);
      return {row,card,state,actions};
    });
    function close(){
      if(waiting){stopping=true;back.disabled=true;back.textContent='Stopping…';return;}
      const same=current();
      dialog.close();dialog.remove();done(same);
    }
    const back=button('Back to drafts',close);
    const refresh=button('Check status',()=>check());
    footer.append(back,refresh);
    dialog.oncancel=e=>{e.preventDefault();close();};
    dialog.onkeydown=e=>{if(e.key==='Escape')e.stopPropagation();};
    dialog.append(heading,list,footer);section.append(dialog);dialog.showModal();
    function report(entry,result,text){
      entry.card.dataset.result=result;entry.state.textContent=text;
      if(result!=='ready')entry.actions.replaceChildren();
    }
    function summary(){
      const count=type=>entries.filter(e=>e.card.dataset.result===type).length;
      status.textContent=count('accepted')+' marked uploaded · '+count('ready')+' pending · '+count('held')+' held';
    }
    function lock(value){
      waiting=value;refresh.disabled=value;list.inert=value;
      if(!value){if(stopping||!current())close();else summary();}
    }
    function display(entry,row,accounts){
      if(entry.issued&&row&&row.customer===entry.row.customer&&portalCandidate(row)){
        entry.row=row;entry.issued=null;
      }
      const {actions}=entry;
      if(!row||row.upload_version!==entry.row.upload_version||!row.upload_version||
         row.customer!==entry.row.customer||row.delivery_hold||row.bucket==='Emailed'){
        report(entry,'held','Document or delivery changed. Refresh the board before uploading.');return;
      }
      if(row.upload_receipt?.uploaded&&row.upload_receipt.method!=='email'){
        report(entry,'accepted',row.number+' · Marked uploaded');return;
      }
      if(!portalCandidate(row)||row.revision!==entry.row.revision){
        report(entry,'held',row.number+' · Review the current job and delivery settings.');return;
      }
      const matches=row.billing_id?accounts.filter(a=>a.id===row.billing_id):
        accounts.filter(a=>a.name.trim().toLowerCase()===String(row.customer).trim().toLowerCase());
      const account=matches[0];
      if(matches.length>1||row.billing_id&&!account||account&&!account[row.kind]){
        report(entry,'held',row.number+' · Verify the customer and portal settings.');return;
      }
      const destination=JSON.stringify([account?.id||'',account?.url||'']);
      if(entry.destination&&entry.destination!==destination){
        report(entry,'held',row.number+' · Portal address changed. Reopen the board to review.');return;
      }
      entry.destination=destination;
      const pdf=el('a',row.number+'.pdf','moses-ticket-link');
      pdf.href='/documents/download/'+encodeURIComponent(row.number+'.pdf')+'?inline=1';
      pdf.target='_blank';pdf.rel='noopener noreferrer';
      actions.replaceChildren(pdf);
      const total=(row.invoice_summary||row.estimate_summary)?.amount;
      if(total!=null)actions.append(el('strong',price(total)));
      actions.append(button('Open portal',()=>openPortal(entry),'btn btn-orange'));
      const host=account?.url?new URL(account.url).hostname:'Set portal address on open';
      report(entry,'ready',(entry.opened?'Awaiting upload confirmation':'Ready for review')+' · '+host);
    }
    function openPortal(entry){
      if(!current()||waiting)return;
      // Reserve one tab within this click. Revalidate the destination and version
      // before opening the portal. A closed handoff simply rechecks the receipts.
      refresh.disabled=true;list.inert=true;status.textContent='Checking portal…';
      fire('pds-billing-deliver',{row:entry.row,mode:'upload',reload:()=>check(),
        beforeUpload:async(doc,account)=>{
          await check();
          if(!current()||entry.card.dataset.result!=='ready')return false;
          if(entry.destination!==JSON.stringify([account?.id||'',account?.url||''])||
            doc.number!==entry.row.number||doc.type!==entry.row.kind||doc.job_id!==entry.row.job_id||
            doc.customer!==entry.row.customer||account&&!account[doc.type]){
            report(entry,'held','Customer or destination changed. Refresh the board.');summary();return false;
          }
          entry.opened=true;return true;
        }});
    }
    async function check(){
      if(!current()||waiting)return;
      lock(true);status.textContent='Checking current documents…';
      try{
        const [board,accounts]=await Promise.all([api(path,undefined,'GET'),api('/crm/document-delivery',undefined,'GET')]);
        if(!current()||stopping)return;
        if(!board.can_prepare)throw Error('Office access required.');
        const byId=new Map(board.rows.map(r=>[key(r),r]));
        for(const entry of entries){
          if(!entry.error)display(entry,byId.get(key(entry.issued||entry.row)),accounts.items);
        }
      }catch(error){
        for(const entry of entries)if(!entry.error)report(entry,'held',error.message||'Unable to check upload status.');
      }finally{lock(false);}
    }
    async function prepare(){
      lock(true);
      for(const entry of entries){
        const row=entry.row;
        if(!current()||stopping)break;
        if(row.number)continue;
        try{
          report(entry,'checking','Saving numbered PDF…');
          const saved=await api(url(row,'/stage'),{revision:row.revision,number:''});
          if(!current()||stopping)break;
          if(!saved.upload||!saved.number||saved.kind!==row.kind||saved.job_id!==row.job_id)
            throw Error('Check the saved document and delivery settings on the board.');
          entry.issued=saved;
        }catch(error){
          entry.error=true;report(entry,'held',error.message||'Check the saved document before trying again.');
          if([401,403].includes(error.requestStatus)){stopping=true;break;}
        }
      }
      lock(false);
      if(current())await check();
    }
    prepare();
  }
  // A card always edits its current unnumbered packet, never a reconstructed
  // list of displayed parts. Identity, source estimate and deposit stay server-side.
  async function quickEdit(card,row,current,startRewrite=false,preparedNow=false,focus){
    const target=url(row,'/quick-edit');
    const {editor,rates,terms,checks,exemption,acknowledged=[]}=await api(target,{revision:row.revision});
    if(!current())return;
    return new Promise(resolve=>{
      const inline=el('section',null,'billing-quick');
      const copy=el('div',null,'billing-quick-copy'),pricing=el('div',null,'billing-quick-pricing');
      const board=card.closest('#pdsMosesWorkQueue,#workspaceMosesPanel')||card.closest('.billing-board');
      const events=new AbortController(),signal=events.signal;
      const observer=new MutationObserver(()=>{if(!inline.isConnected||!current())close();});
      const title='Quick edit '+row.kind;
      inline.setAttribute('aria-label',title);
      const footer=el('footer'),form=el('form'),notice=el('small'),totals=el('strong');
      const items=editor.items,acknowledgments=[];
      const original=row[row.kind+'_summary']?.amount;
      const change=el('span',null,'billing-quick-change');
      const breakdown=el('small');
      const summary=el('div',null,'billing-quick-summary');
      summary.append(totals,change,breakdown);
      const priorRates=new WeakMap();
      // Customer PDFs use nearest cent with ties to even. In binary floating
      // point the only exact positive half-cent ties rounding down end in
      // .125 or .625. Preserve the actual value for near ties like 2.675.
      const rounded=value=>value%0.5===0.125?Math.floor(value*100)/100:Number(value.toFixed(2));
      const undoLine=el('div',null,'billing-quick-undo');
      undoLine.setAttribute('role','status');
      totals.setAttribute('aria-live','polite');
      const progress=el('strong');
      function resetChecks(){
        for(const {box} of acknowledgments)box.checked=false;
      }
      let saving=false,dirty=false,rewriting=false;
      function close(result){
        if(signal.aborted)return;
        clearTimeout(timer);lookup++;events.abort();observer.disconnect();
        inline.remove();card.classList.remove('billing-editing');
        resolve(result);
      }
      function cancel(){
        if(!saving&&(!dirty||confirm('Discard your changes to this draft?')))close();
      }
      // Parent tabs and filters replace or hide the card. Guard local input
      // until an explicit save or discard, without making the board a dialog.
      board.addEventListener('click',event=>{
        if(inline.contains(event.target)||event.target.closest('dialog'))return;
        if(event.target!==board&&!event.target.closest('a,button,label,input,select,summary,.billing-board-ticket'))return;
        event.preventDefault();event.stopImmediatePropagation();
        notice.textContent=saving?'Saving draft…':'Save or cancel this edit before switching tickets.';
        footer.scrollIntoView({block:'nearest'});
      },{capture:true,signal});
      const filters=[...board.querySelectorAll('input[type=search]:not(:disabled),select.moses-queue-picker:not(:disabled)')];
      for(const filter of filters)filter.disabled=true;
      signal.addEventListener('abort',()=>{for(const filter of filters)filter.disabled=false;});
      board.addEventListener('keydown',event=>{
        if(event.key!=='Escape'||event.target.closest('dialog'))return;
        event.preventDefault();event.stopImmediatePropagation();
        if(event.target===catalog&&(catalog.value||matches.childElementCount)){clearSearch();return;}
        cancel();
      },{capture:true,signal});
      window.addEventListener('beforeunload',event=>{
        if(saving||dirty){event.preventDefault();event.returnValue='';}
      },{signal});
      form.onsubmit=e=>e.preventDefault();
      form.oninput=event=>{if(event.target.type!=='search')dirty=true;};
      notice.setAttribute('role','status');
      function field(parent,name,value,type='text'){
        const label=el('label',name),control=el(type==='textarea'?'textarea':'input',null,'input');
        if(type!=='textarea')control.type=type;
        if(type==='number'){control.min='0';control.step='any';control.inputMode='decimal';}
        control.value=value??'';
        control.required=true;label.append(control);parent.append(label);
        return control;
      }
      const work=field(copy,'Customer scope',editor.work,'textarea');
      work.rows=6;work.oninput=update;
      if(preparedNow)copy.prepend(el('small','Draft saved. Cancel keeps this draft without your edits.'));
      if(preparedNow&&row.source_estimate_number)copy.prepend(el('strong','Source estimate '+row.source_estimate_number));
      if(row.source_estimate_number)work.setAttribute('aria-description','Pricing from estimate '+row.source_estimate_number+'. Check the completed work.');
      const wordingHost=el('div');
      copy.append(wordingHost);
      const rewrite=button('Rewrite with Moses',()=>wording.run());
      wordingHost.append(rewrite);
      if(row.form_dates?.length>1){
        const dates=el('details');
        dates.append(el('summary','Field forms from '+row.form_dates.length+' dates'),
          el('small',[...row.form_dates].sort().join(' · ')));
        wordingHost.append(dates);
      }
      // Only live, unnumbered, single-scope drafts can enter Quick edit. Their
      // source is the complete job. Save still rechecks the packet revision.
      const wording=window.PdsWordingReview({
        host:wordingHost,work,current:()=>current()&&inline.isConnected&&!saving,
        source:()=>row.revision,preview:()=>true,
        request:()=>api('/documents/auto-description',{job_id:row.job_id,doc_type:row.kind}),
        busy:value=>{rewriting=value;rewrite.disabled=value;update();},
        applied:()=>{dirty=true;resetChecks();update();}
      });
      const settings=el('div',null,'billing-quick-settings');
      const term=field(settings,'Payment terms',editor.terms),options=el('datalist');
      options.id='billing-terms-'+row.revision;
      for(const t of new Set([...(terms||[]),editor.terms].filter(Boolean)))options.append(new Option(t,t));
      term.setAttribute('list',options.id);term.oninput=update;
      const tax=field(settings,exemption?'Exempt · '+exemption:'Tax rate (%)',editor.tax_rate,'number');
      tax.max='100';tax.readOnly=!!exemption;tax.oninput=update;
      copy.append(settings,options);
      const issues=el('div',null,'billing-quick-checks');
      for(const issue of row.supplier_holds)issues.append(el('p',issue));
      if(row.supplier_holds.length)issues.append(el('small','Resolve supplier pricing in Job Flow before final review.'));
      if(checks.length){
        issues.append(progress);
        for(const note of checks){
          const label=el('label'),box=el('input');box.type='checkbox';
          box.checked=acknowledged.includes(note);
          box.onchange=update;acknowledgments.push({box,note});
          label.append(box,el('span',note));issues.append(label);
        }
      }
      if(issues.childElementCount)copy.append(issues);
      const tools=el('div',null,'billing-quick-tools'),lines=el('div',null,'billing-quick-lines');
      const catalog=el('input',null,'input');
      catalog.type='search';catalog.placeholder='Find a part or service';catalog.setAttribute('aria-label',catalog.placeholder);
      const matches=el('div',null,'billing-quick-matches');
      const searchBar=el('div',null,'billing-quick-search');
      const add=el('div',null,'billing-quick-add');
      searchBar.append(catalog,button('Browse',()=>lookupParts(0)));
      pricing.append(add,searchBar,matches,tools,lines);
      form.append(copy,pricing);
      const search=async(q,offset,limit)=>{
        if(!current())return [];
        const data=await api('/data/parts?'+new URLSearchParams({q,offset,limit}),undefined,'GET');
        return current()&&inline.isConnected?data.items:[];
      };
      let timer,lookup=0,blankPart;
      function insert(item,focus='qty'){
        items.push(item);dirty=true;resetChecks();render();
        lines.lastChild.querySelector('[data-field="'+focus+'"]').focus();
      }
      function choose(part){
        if(!current())return;
        const qty=1,code=part.Item||part.part_number||'',description=part.Description||part.description||code;
        const service=part.item_type==='service';
        const existing=items.findIndex(line=>part.id&&line.catalog_part_id===part.id);
        if(existing>=0&&!confirm('This item is already on the draft. Add a separate line?')){
          lines.children[existing].querySelector('[data-field="qty"]').focus();return;
        }
        clearSearch();
        // A catalog pick can fill the untouched part the user just added.
        // Once any field was edited, keep that line intact.
        if(blankPart&&items.at(-1)===blankPart)items.pop();
        blankPart=null;
        insert({catalog_part_id:part.id,code,description,qty,rate:part.Price??part.price??null,
                kind:service?'service':'part',taxable:!service});
      }
      function clearSearch(){
        clearTimeout(timer);lookup++;matches.replaceChildren();catalog.value='';
      }
      function lookupParts(offset,delay=0){
        clearTimeout(timer);matches.replaceChildren();
        const query=catalog.value.trim(),id=++lookup;
        if(!query&&delay)return;
        timer=setTimeout(async()=>{
          try{
            const parts=await search(query,offset,7);
            if(id!==lookup||!current())return;
            if(!parts.length)matches.append(el('small','No matches. Use Add part for an unlisted item.'));
            for(const p of parts.slice(0,6))matches.append(button([p.Item,p.Description,price(p.Price)].filter(Boolean).join(' · '),()=>choose(p)));
            const nav=el('div',null,'billing-quick-tools');
            if(offset)nav.append(button('Previous',()=>lookupParts(offset-6)));
            if(parts.length>6)nav.append(button('Next',()=>lookupParts(offset+6)));
            nav.append(button('Clear search',clearSearch));matches.append(nav);
          }catch(error){if(id===lookup)matches.textContent='Catalog unavailable. Search again or enter a line manually.';}
        },delay);
      }
      catalog.oninput=()=>lookupParts(0,180);
      for(const [label,code,kind,key] of [
        ['Single tech','LABOR','labor','labor'],['Crew','CREW','labor','crew_labor'],
        ['Trip charge','TRIP','trip','trip'],['Fuel surcharge','FUEL','fuel','fuel']
      ]){
        tools.append(button('+ '+label,()=>insert({code,description:label+(kind==='labor'?' labor':''),
          kind,qty:1,rate:rates[key],taxable:false})));
      }
      const addPart=()=>{
        blankPart={code:'',description:'',kind:'part',qty:1,rate:null,taxable:true};
        insert(blankPart,'code');
      };
      const addLine=()=>insert({code:'',description:'',kind:'other',qty:1,rate:null,taxable:false},'description');
      add.append(el('strong','Parts & labor'),button('Add line',addLine),button('Add part',addPart));
      function remember(index,removed){
        undoLine.replaceChildren(el('span','Removed '+(removed.code||removed.description||'line '+(index+1))),
          button('Undo removal',()=>{
            if(saving)return;
            items.splice(index,0,removed);dirty=true;undoLine.replaceChildren();render();
            lines.children[index].querySelector('[data-field="qty"]').focus();
          }));
      }
      function laborChange(line,item){
        if(item.kind!=='labor'||item.catalog_part_id)return;
        const single=item.code==='LABOR',crew=item.code==='CREW';
        const source=single?'Single tech':'Crew',target=single?'Crew':'Single tech';
        const previous=priorRates.get(item);
        const rate=previous??rates[single?'crew_labor':'labor'];
        const prefix=source+' labor';
        const offer=button((previous==null?'Switch to ':'Restore ')+target.toLowerCase()+' · '+price(rate)+'/hr',()=>{
          if(!current()||saving||!canSwitch())return;
          if(previous!=null)priorRates.delete(item);
          else if(item.rate!=null&&item.rate!==''&&Number(item.rate)>0)priorRates.set(item,item.rate);
          item.rate=Number(rate);
          item.code=single?'CREW':'LABOR';
          item.description=target+' labor'+item.description.slice(prefix.length);
          dirty=true;resetChecks();render();
          lines.children[items.indexOf(item)].querySelector('[data-field="qty"]').focus();
        },'btn billing-quick-rate');
        function canSwitch(){
          return (single||crew)&&item.code===(single?'LABOR':'CREW')&&
            (item.description===prefix||item.description?.startsWith(prefix+' · '))&&
            rate!=null&&rate!==''&&Number.isFinite(Number(rate))&&Number(rate)>0;
        }
        if(canSwitch()){
          line.append(offer);
          line.addEventListener('input',()=>{offer.hidden=!canSwitch();});
        }
      }
      function render(){
        lines.replaceChildren();
        items.forEach((item,index)=>{
          const line=el('div',null,'billing-quick-line');
          if(item===blankPart)line.oninput=()=>{blankPart=null;};
          const code=field(line,'Item',item.code),desc=field(line,'Description',item.description);
          const qty=field(line,item.kind==='labor'?'Hours':'Qty',item.qty,'number'),rate=field(line,'Unit price',item.rate,'number');
          qty.min='0.000001';code.required=false;
          for(const [name,input] of Object.entries({code,description:desc,qty,rate})){
            input.dataset.field=name;
            input.oninput=()=>{
              if(name==='code')delete item.catalog_part_id;
              item[name]=input.type==='number'?(input.value===''?null:Number(input.value)):input.value;
              update();
            };
          }
          const taxable=el('label','Tax'),box=el('input');box.type='checkbox';
          box.checked=item.taxable!==false;box.onchange=()=>{item.taxable=box.checked;update();};
          taxable.append(box);
          const remove=button('×',()=>{
            remember(index,items.splice(index,1)[0]);dirty=true;resetChecks();render();
            lines.children[Math.min(index,items.length-1)]?.querySelector('input')?.focus();
          });
          remove.title='Remove line '+(index+1);remove.setAttribute('aria-label',remove.title);
          line.append(taxable,el('strong'),remove);laborChange(line,item);lines.append(line);
        });
        update();
      }
      const back=button('Cancel',cancel);
      const save=button('Save draft',()=>submit(false));
      const mode=row.upload?'upload':'email';
      const review=button('Save & review '+mode,()=>submit(mode),'btn btn-orange');
      const canReview=!row.archive_only&&!row.supplier_holds.length;
      const checked=()=>acknowledgments.filter(x=>x.box.checked).map(x=>x.note);
      function update(){
        let subtotal=0,basis=0,valid=!!items.length&&!!tax.value&&tax.checkValidity();
        let described=!!work.value.trim()&&!!term.value.trim();
        items.forEach((item,i)=>{
          const value=Number(item.qty)*Number(item.rate);
          const priced=item.qty>0&&item.rate!=null&&item.rate!==''&&item.rate>=0&&Number.isFinite(value);
          if(!String(item.description||'').trim())described=false;
          lines.children[i].querySelector('strong').textContent=priced?price(rounded(value)):'Check price';
          if(!priced)valid=false;
          subtotal+=value;
          if(item.taxable!==false)basis+=value;
        });
        const amount=basis*(Number(tax.value)/100),count=checked().length,ready=count===checks.length;
        const total=subtotal+amount;
        const difference=original==null?0:Math.round((rounded(total)-Number(original))*100)/100;
        totals.textContent=valid?'Total '+price(rounded(total)):'Check charges and tax';
        change.textContent=valid&&difference?(difference>0?'+':'−')+price(Math.abs(difference))+' vs. saved':'';
        breakdown.textContent=valid?'Subtotal '+price(rounded(subtotal))+' · Tax '+price(rounded(amount)):'';
        progress.textContent='Confirm each item after review · '+count+' of '+checks.length;
        save.classList.toggle('btn-orange',!ready||!canReview);
        const hint=row.upload?'Review saves a numbered PDF. Finish the upload in the customer portal.':
          'Review opens a numbered PDF. Sending requires your approval.';
        notice.textContent=ready?(canReview?hint:'Saves an unnumbered draft.'):(count?'Save draft keeps your checks. ':'');
        if(!ready){
          const left=checks.length-count;
          notice.append(button('Review '+left+' remaining '+(left===1?'note':'notes'),()=>{
            const next=acknowledgments.find(x=>!x.box.checked);
            if(next){next.box.focus();next.box.scrollIntoView({block:'center'});}
          },'billing-line-price'));
        }
        if(!described)notice.textContent='Complete the scope, terms and line descriptions.';
        if(!valid)notice.textContent='Check quantities, prices and the jobsite tax rate.';
        else if(!subtotal)notice.textContent='Enter a billable amount.';
        if(rewriting)notice.textContent='Review the suggested wording or keep the current description.';
        review.disabled=saving||rewriting||!ready||!valid||!described||!subtotal;
        save.disabled=saving||rewriting;
      }
      async function submit(next){
        if(saving||rewriting||!current()||!form.reportValidity())return;
        if(!items.length){notice.textContent='Add a charge before saving.';return;}
        if(next&&(!canReview||review.disabled))return;
        const data={revision:row.revision,acknowledged:checked(),editor:{items,
          work:work.value.trim(),terms:term.value.trim(),tax_rate:Number(tax.value)}};
        saving=true;back.disabled=save.disabled=review.disabled=true;form.inert=true;notice.textContent='Saving draft…';
        try{
          const result=await api(target,data,'PUT');
          close({row:result.row,review:next});
        }catch(error){
          saving=false;form.inert=false;back.disabled=false;update();
          notice.textContent=error.message;
        }
      }
      footer.append(undoLine,summary,notice,back,save);if(canReview)footer.append(review);
      inline.append(form,footer);render();
      card.classList.add('billing-editing');
      card.querySelector('.billing-board-detail').append(inline);
      observer.observe(document.body,{childList:true,subtree:true,attributes:true,attributeFilter:['data-platform']});
      card.scrollIntoView({block:'start'});
      form.addEventListener('focusin',event=>{
        if(event.target.getBoundingClientRect().bottom>footer.getBoundingClientRect().top)
          event.target.scrollIntoView({block:'center'});
      });
      if(focus==='line')addLine();
      else if(focus==='part')addPart();
      else if(focus==='terms')term.focus();
      else if(typeof focus==='number')lines.children[focus]?.querySelector('[data-field="qty"]')?.focus();
      else if(startRewrite)work.focus();
      else {inline.tabIndex=-1;inline.focus({preventScroll:true});}
      if(startRewrite)wording.run();
    });
  }
  function section(kind,board,reload,prepared=reload,draftsOnly=false,extras={}){
    const section=el('section',null,'moses-center-group billing-board');section.dataset.mosesTab=kind;
    const mixed=kind==='mail';
    const draftBoard=draftsOnly || extras.draftBoard;
    const rows=board.rows.filter(r=>mixed?billable(r) && (r.delivery_hold || !r.upload && !r.upload_receipt?.uploaded &&
      !r.deferred && (r.delivery_lane==='Ready to email'||!r.number&&r.draft)):r.kind===kind && !(draftBoard && heldEstimate(r)));
    const head=el('div',null,'moses-center-toolbar');
    head.append(el('strong',mixed?'Email batch ('+rows.length+')':(kind==='estimate'?'Estimates':'Invoices')+' ('+(draftsOnly?draftCount(board,kind):rows.length)+')'));section.append(head);
    const selectionKey=r=>[draftsOnly?'draft':'queue',r.bucket,key(r)].join(':');
    const choose=new Map(), msg=el('small',''), feedback=el('div',null,'billing-batch-feedback');
    msg.setAttribute('role','status');feedback.setAttribute('role','status');
    const prepare=button(extras.prepareLabel||'Prepare drafts',()=>run('prepare'),'btn btn-orange');
    const review=button('Save & review',()=>run('stage'));
    review.title='Save numbered documents without emailing';
    const confirmations=new Map();
    const mailCandidate=r=>!r.delivery_hold && !r.upload && !r.deferred && (r.can_stage||r.verify_lines||r.delivery_lane==='Ready to email'||
      r.number&&!r.job_id&&r.bucket==='Saved document'&&r.upload_version&&!r.upload_receipt?.uploaded);
    function startReview(targets){
      if(busy)return;
      if(!targets.length)return;
      busy=true;section.dataset.busy='true';controls();
      reviewEmails(section,targets,async sameScope=>{
        busy=false;delete section.dataset.busy;controls();
        if(sameScope)await reload();
      });
    }
    const emails=button('Review emails',()=>{
      startReview(selection().filter(mailCandidate).map(row=>({row,verified:Boolean(confirmations.get(selectionKey(row))?.checked)})));
    },'btn btn-orange');
    emails.title='Save numbered PDFs and review the selected emails before sending.';
    function startUpload(targets,confirmed=false){
      if(busy||!targets.length)return;
      const drafts=targets.filter(row=>!row.number).length;
      if(drafts&&!confirmed&&!confirm('Save '+drafts+(drafts===1?' portal draft as a numbered PDF':' portal drafts as numbered PDFs')+' for review? No files will be uploaded.'))return;
      busy=true;section.dataset.busy='true';controls();
      reviewUploads(section,targets,async sameScope=>{
        busy=false;delete section.dataset.busy;controls();
        if(sameScope)await reload();
      });
    }
    const uploads=button('Review uploads',()=>startUpload(selection().filter(portalCandidate)),'btn btn-orange');
    const all=switchInput('Select all',false), allLabel=el('label',null,'billing-select-all');
    allLabel.append(all,el('span','Select all'));
    if(board.can_prepare){
      head.append(allLabel);
      if(!draftsOnly)head.append(prepare);
      head.append(emails,uploads);
      if(!mixed)head.append(review);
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
      const selected=selection(),messages=selected.filter(mailCandidate).length,portals=selected.filter(portalCandidate).length;
      uploads.hidden=!rows.some(portalCandidate);
      uploads.disabled=busy||!portals;
      uploads.textContent='Review uploads'+(portals?' ('+portals+')':'');
      emails.hidden=!rows.some(mailCandidate);
      review.hidden=!rows.some(r=>r.can_stage);
      emails.disabled=busy||!messages;
      emails.textContent='Review emails'+(messages?' ('+messages+')':'');
      if(!busy && !msg.dataset.notice)msg.textContent=portals?
        (messages?'Email and portal documents are reviewed separately.':'Review PDFs and confirm each upload in the customer portal.'):
        messages?'Saves selected PDFs. Review recipients before sending.':mixed?'Select invoices and estimates to review together.':'';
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
        for(const [index,row] of targets.entries()){
          if(!section.isConnected || document.body.dataset.platform!=='pds')break;
          msg.textContent=(action==='prepare'?'Preparing ':'Saving ')+(index+1)+' of '+targets.length+' · '+row.customer;
          try{await api(url(row,'/'+action),action==='prepare'?draftBody(row):{revision:row.revision,number:row.number});}
          catch(error){errors.push(row.customer+' · '+error.message);}
        }
        if(errors.length){feedback.replaceChildren();errors.forEach(reason);feedback.append(button('Refresh board',reload));}
        else await (action==='prepare'?prepared:reload)();
      }finally{busy=false;delete section.dataset.busy;controls();}
    }
    const lanes=el('div');
    lanes.style.cssText='display:grid;grid-template-columns:repeat(auto-fit,minmax(min(100%,320px),1fr));gap:12px';
    section.append(lanes);
    for(const bucket of ['Check delivery','Ready to email','Ready to upload','Draft ready','Needs review','To prepare','Needs field notes','Set aside','Saved document','Marked uploaded','Marked emailed','Emailed']){
      const drafts=bucket==='Draft ready';
      if(bucket==='Needs review')continue;
      const group=rows.filter(r=>drafts?['Draft ready','Needs review'].includes(r.delivery_lane||r.bucket):(r.delivery_lane||r.bucket)===bucket);
      if(!group.length)continue;
      const folded=['Saved document','Marked uploaded','Marked emailed','Emailed'].includes(bucket);
      const bin=el(folded?'details':'section',null,'moses-work-bin');
      const label=drafts?(mixed?'Drafts':kind==='invoice'?'Invoice drafts':'Estimate drafts'):bucket==='Saved document'?'Saved documents':bucket;
      bin.append(el(folded?'summary':'h4',bucket.startsWith('Marked ')?label:label+' ('+group.length+')'));(bucket.startsWith('Ready to ')?lanes:section).append(bin);if(folded)bin.addEventListener('toggle',controls);
      for(const row of group)bin.append(ticket(row));
      function ticket(row){
        const kind=row.kind;
        const card=el('article',null,'moses-center-card billing-board-ticket');
        card.dataset.mosesSearch=[row.customer,row.job_number,row.number,row.address,row.scope,...row.issues].join(' ').toLowerCase();
        const title=el('header'),identity=[row.customer,row.job_number&&'#'+row.job_number].filter(Boolean).join(' · ');
        if(row.delivery_hold){
          title.append(el('strong',identity),el('small',row.number));
          card.append(title,el('p',row.issues[0],'billing-board-flag'));
          if(board.can_prepare)card.append(button('Review delivery history',()=>{
            if(!busy&&section.isConnected&&document.body.dataset.platform==='pds')
              fire('pds-billing-deliver',{row,mode:'history',reload});
          }));
          return card;
        }
        if(bucket==='Emailed'){
          const pdf=el('a',row.number,'moses-ticket-link');
          pdf.href='/documents/download/'+encodeURIComponent(row.number+'.pdf')+'?inline=1';
          pdf.target='_blank';pdf.rel='noopener';
          title.append(el('strong',identity),pdf);
          card.append(title,el('small',['Sent via '+row.sent_via,stamp(row.sent_at).replace(/^Updated /,'')].filter(Boolean).join(' · ')));
          return card;
        }
        async function change(action){
          if(action==='remove' && !confirm('Remove this set-aside working draft for '+row.customer+'?'))return;
          try{
            await api(url(row,'/draft/'+action),{revision:row.revision});await reload();
          }catch(error){msg.textContent=error.message;}
        }
        const open=()=>row.deferred?change('resume'):fire('pds-billing-board-open',{row});
        if(board.can_prepare && !row.deferred && (mailCandidate(row) || portalCandidate(row) || row.can_stage || (!draftsOnly && !row.number && !row.draft && !row.multi && row.bucket==='To prepare'))){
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
          const quotes=invoiceChoices(row).map(q=>q.number);
          card.append(el('p','Open invoice to review '+quotes.join(', ')+' or keep the current draft.','billing-board-flag'));
        }
        if(dates.length>1){
          const history=el('details');history.append(el('summary','Field form dates'),el('small',dates.map(dateLabel).join(' · ')));card.append(history);
        }
        const detail=el('div',null,'billing-board-detail');
        detail.append(scopePreview(row.scope || (bucket==='Needs field notes'?'Manual entry needed.':row.draft?'Enter scope in the draft.':'Ready to prepare.')));
        const editable=board.can_prepare&&row.quick_edit;
        const lines=el('div',null,'billing-board-lines');
        const shortcuts=el('div',null,'billing-quick-add');
        if(editable)lines.append(shortcuts);
        let editDraft;
        row.parts.forEach((l,index)=>{
          const t=el('div'),amount=(l.qty??'—')+' × '+price(l.rate);
          const item=row.invoice_summary?[l.code,l.description!==l.code&&l.description].filter(Boolean).join(' · '):l.description||l.code;
          const charge=editable?button(amount,()=>editDraft(false,index),'billing-line-price'):el('strong',amount);
          if(editable)charge.title='Edit line '+(index+1)+' · '+item;
          t.append(el('span',item),charge);lines.append(t);
        });
        if(row.parts.length||editable)detail.append(lines);card.append(detail);
        const totals=row.invoice_summary||row.estimate_summary;
        if(totals){
          const summary=invoiceSummary(totals,kind);
          if(editable){
            const terms=summary.querySelector('dd');
            const link=button(terms.textContent,()=>editDraft(false,'terms'),'billing-line-price');
            link.title='Edit payment terms';terms.replaceChildren(link);
          }
          card.append(summary);
        }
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
        let reviewWording;
        if(editable){
          const edit=button('Quick edit',()=>editDraft(false));
          reviewWording=()=>editDraft(true);
          editDraft=async(rewrite,focus)=>{
            if(busy)return;
            const token=window.MosesOffice613?.scopeToken();
            const current=()=>card.isConnected&&document.body.dataset.platform==='pds'&&token===window.MosesOffice613?.scopeToken();
            if(!current())return;
            const oldKey=selectionKey(row),selected=choose.get(oldKey)?.checked;
            const origin=card.contains(document.activeElement)?document.activeElement:edit;
            busy=true;section.dataset.busy='true';edit.disabled=true;controls();
            let reviewNext=false;
            try{
              const result=await quickEdit(card,row,current,rewrite,false,focus);
              if(!current())return;
              if(!result){
                edit.disabled=false;origin.focus({preventScroll:true});origin.scrollIntoView({block:'nearest'});return;
              }
              const saved=result.row;
              if(!saved||key(saved)!==key(row)){await reload();return;}
              // Both ready and held working copies are in this bin. Replace only
              // this card so unrelated selections, filters and scroll survive.
              choose.delete(oldKey);confirmations.delete(oldKey);
              Object.assign(row,saved);
              const next=ticket(row);card.replaceWith(next);
              if(selected&&choose.has(selectionKey(row))&&!row.verify_lines)choose.get(selectionKey(row)).checked=true;
              const message=el('small','Draft saved.'+(row.issues.length?' Review notes remain.':''),'billing-save-note');
              message.setAttribute('role','status');next.querySelector('header').after(message);
              next.querySelector('.billing-edit')?.focus({preventScroll:true});
              message.scrollIntoView({block:'nearest'});
              if(result.review&&row.can_stage){
                if(result.review==='upload'&&portalCandidate(row))reviewNext='upload';
                if(result.review==='email'&&mailCandidate(row))reviewNext='email';
                if(!reviewNext)message.textContent='Draft saved. Check the delivery settings before continuing.';
              }
            }catch(error){
              if(current())edit.after(el('small',error.message,'billing-board-flag'),button('Refresh board',reload));
            }finally{
              busy=false;delete section.dataset.busy;edit.disabled=false;controls();
            }
            if(reviewNext==='email')startReview([{row,verified:false}]);
            if(reviewNext==='upload')startUpload([row],true);
          };
          edit.classList.add('billing-edit');
          shortcuts.append(edit,button('Add line',()=>editDraft(false,'line')),button('Add part',()=>editDraft(false,'part')));
          card.classList.add('billing-inline-ready');
        }else if(board.can_prepare&&!draftsOnly&&!row.deferred&&!row.draft&&!row.number&&!row.multi&&row.bucket==='To prepare'){
          const draft=button('Draft & review',async()=>{
            if(busy)return;
            const token=window.MosesOffice613?.scopeToken();
            const current=()=>card.isConnected&&document.body.dataset.platform==='pds'&&token===window.MosesOffice613?.scopeToken();
            if(!current())return;
            busy=true;section.dataset.busy='true';draft.disabled=true;controls();
            let created=false,next;
            try{
              // An estimate supplies the agreed charges. Never assume which
              // estimate (or field paperwork) the office intended to invoice.
              const [source]=kind==='invoice'&&row.estimate_choices?.length
                ?await confirmJobs(kind,[row],section):[row];
              if(!source||!current())return;
              draft.textContent='Preparing draft…';
              const packet=await api(url(row,'/prepare'),draftBody(source));
              created=true;
              if(!current())return;
              // Preparing changes the revision. Re-read it and confirm this
              // exact working copy before opening an editable form.
              const fresh=await api(base+'?saved=true'+(row.personal?'&personal=true':''),undefined,'GET');
              if(!current())return;
              const active=fresh.rows.find(r=>key(r)===key(row));
              if(!fresh.can_prepare||!active?.quick_edit||!packet.version||active.packet_version!==packet.version){
                throw Error('The draft changed. Review its current version on the Draft Board.');
              }
              const result=await quickEdit(card,active,current,false,true);
              if(!current()||!result?.review)return;
              const saved=result.row;
              if(saved?.can_stage&&key(saved)===key(active)){
                if(result.review==='email'&&mailCandidate(saved))next=()=>startReview([{row:saved,verified:false}]);
                if(result.review==='upload'&&portalCandidate(saved))next=()=>startUpload([saved],true);
              }
              if(!next)throw Error('Check the review notes and delivery settings before continuing.');
            }catch(error){
              if(current()){
                if(created)alert('Draft saved. '+error.message);
                else draft.after(el('small',error.message,'billing-board-flag'),button('Refresh board',reload));
              }
            }finally{
              busy=false;delete section.dataset.busy;draft.disabled=false;draft.textContent='Draft & review';controls();
              if(created&&current()){
                if(next)next();
                else await prepared();
              }
            }
          },'btn btn-orange');
          draft.title='Prepare an unnumbered draft and open it for review. Nothing is sent.';
          actions.append(draft);
        }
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
            const portal=row.upload || (row.upload_receipt?.uploaded && row.upload_receipt.method!=='email');
            if(row.upload)actions.append(deliver('Upload','upload'));
            else if(!portal || kind!=='invoice')actions.append(deliver('Review email','email'));
            if(portal)actions.append(kind==='invoice'?deliver('Email','invoice-copy'):deliver('Email for PO update','po-update'));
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
        if(board.can_prepare && kind==='invoice' && !row.draft && !row.number && row.estimate_choices?.length && row.bucket==='Needs field notes'){
          const from=button('Draft from estimate',async()=>{
            if(busy)return;
            const token=window.MosesOffice613?.scopeToken();
            const current=()=>card.isConnected&&document.body.dataset.platform==='pds'&&token===window.MosesOffice613?.scopeToken();
            if(!current())return;
            busy=true;section.dataset.busy='true';from.disabled=true;controls();
            try{
              const [source]=await confirmJobs(kind,[row],section,true);
              if(!source||!current())return;
              await api(url(row,'/prepare'),draftBody(source));
              if(current())await prepared();
            }catch(error){if(current())from.after(el('small',error.message,'billing-board-flag'));}
            finally{busy=false;delete section.dataset.busy;from.disabled=false;controls();}
          });
          actions.append(from);
        }
        if(row.job_id)actions.append(button('Moses · Job brief',()=>fire('pds-billing-board-brief',{row})));
        if(board.can_prepare && row.draft && !row.number && !row.deferred){
          if(reviewWording)actions.append(button('Refresh wording',reviewWording));
          actions.append(button('Set aside',()=>change('defer')));
        }
        if(row.issues.some(s=>s.startsWith('Supplier pricing')))actions.append(button('Request supplier quote',()=>fire('moses-open-pds-jobflow-action',{job_id:row.job_id,action:'supplier'})));
        card.addEventListener('click',e=>{if(!editable&&!busy&&!e.target.closest('button,input,label,select,a,summary,details,.billing-scope-preview')&&!window.getSelection()?.toString())open();});
        extras.decorate?.(row,actions);card.append(actions);return card;
      }
    }
    if(mixed&&rows.length){
      const search=el('input',null,'input billing-email-filter');
      search.type='search';search.placeholder='Customer, site, job or document';
      search.setAttribute('aria-label','Find batch documents');
      const matches=el('small','');matches.setAttribute('role','status');
      search.oninput=()=>{
        const cards=Array.from(section.querySelectorAll('article.billing-board-ticket'));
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
  window.PDSBillingBoard={section,api,url,stamp,draftCount,confirmJobs,draftBody,scopePreview};
})();
