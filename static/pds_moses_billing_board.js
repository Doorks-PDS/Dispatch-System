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
  const remembered=new Map();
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
  function section(kind,board,reload,prepared=reload){
    const section=el('section',null,'moses-center-group billing-board');section.dataset.mosesTab=kind;
    const rows=board.rows.filter(r=>r.kind===kind);
    const head=el('div',null,'moses-center-toolbar');
    head.append(el('strong',(kind==='estimate'?'Estimates':'Invoices')+' ('+rows.length+')'));section.append(head);
    const choose=new Map(), msg=el('small',''), feedback=el('div',null,'billing-batch-feedback');
    msg.setAttribute('role','status');feedback.setAttribute('role','status');
    const prepare=button('Prepare drafts',()=>run('prepare'),'btn btn-orange');
    const review=button('Save & review emails',()=>run('email-review'));
    const all=switchInput('Select all',true), allLabel=el('label',null,'billing-select-all');
    allLabel.append(all,el('span','Select all'));
    if(board.can_prepare)head.append(allLabel,prepare,review);
    all.onchange=()=>{
      for(const [id,toggle] of choose){toggle.checked=all.checked;remembered.set(id,all.checked);}
      controls();
    };
    section.append(msg,feedback);
    let busy=false;
    function selection(){return rows.filter(r=>choose.get(key(r))?.checked);}
    function controls(){
      all.checked=choose.size>0 && selection().length===choose.size;
      all.disabled=busy||!choose.size;
      for(const toggle of choose.values())toggle.disabled=busy;
      prepare.disabled=busy||!selection().some(r=>!r.number&&!r.draft&&!r.multi&&r.bucket==='To prepare');
      review.disabled=busy||!selection().some(r=>r.email_ready);
    }
    function reason(text){feedback.append(el('p',text));}
    async function run(action){
      if(busy)return;
      const targets=selection().filter(r=>action==='prepare'?(!r.draft&&!r.number&&!r.multi&&r.bucket==='To prepare'):r.email_ready);
      if(!targets.length)return;
      if(action==='email-review' && targets.some(r=>!r.number) && !confirm('Save selected drafts as numbered documents and review their email recipients?'))return;
      busy=true;section.dataset.busy='true';controls();
      feedback.replaceChildren();
      const previews=[], errors=[];
      for(const [index,row] of targets.entries()){
        if(!section.isConnected || document.body.dataset.platform!=='pds')break;
        msg.textContent=(action==='prepare'?'Preparing ':'Reviewing ')+(index+1)+' of '+targets.length+' · '+row.customer;
        try{
          const data=await api(url(row,'/'+action),{revision:row.revision,number:row.number});
          if(action==='email-review')previews.push({...data,customer:row.customer,address:row.address,job_number:row.job_number});
        }catch(error){errors.push(row.customer+' · '+error.message);}
      }
      if(!section.isConnected)return;
      for(const err of errors)reason(err);
      if(action==='prepare' || !previews.length){
        if(errors.length){msg.textContent='Review results';feedback.append(button('Refresh board',reload));}
        else await (action==='prepare'?prepared:reload)();
        busy=false;delete section.dataset.busy;controls();return;
      }
      msg.textContent='Review outgoing emails';
      const choices=[];
      for(const item of previews){
        const label=el('label',null,'billing-recipient'), box=switchInput('Send '+item.number,true);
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
      feedback.append(send,cancel);
    }
    for(const bucket of ['Draft ready','Needs review','Saved document','To prepare','Needs field notes','Set aside']){
      const group=rows.filter(r=>r.bucket===bucket);if(!group.length)continue;
      const bin=el('section',null,'moses-work-bin');bin.append(el('h4',bucket+' ('+group.length+')'));section.append(bin);
      for(const row of group){
        const card=el('article',null,'moses-center-card billing-board-ticket');
        card.dataset.mosesSearch=[row.customer,row.job_number,row.address,row.scope,...row.issues].join(' ').toLowerCase();
        const title=el('header'),identity=[row.customer,row.job_number&&'#'+row.job_number].filter(Boolean).join(' · ');
        async function change(action){
          if(action==='refresh' && row.scope && !confirm('Replace this draft description with fresh wording from the field forms?'))return;
          try{
            await api(url(row,'/draft/'+action),{revision:row.revision});await reload();
          }catch(error){msg.textContent=error.message;}
        }
        const open=()=>row.deferred?change('resume'):fire('pds-billing-board-open',{row});
        if(board.can_prepare && !row.deferred){
          const toggle=switchInput('Include '+identity,remembered.get(key(row))??true);
          toggle.onchange=()=>{remembered.set(key(row),toggle.checked);controls();};
          title.append(toggle);choose.set(key(row),toggle);
        }
        const site=el('div',null,'billing-ticket-site');
        site.append(button(identity,open,'moses-ticket-link'),el('span',row.address || 'Jobsite address missing'));
        title.append(site,el('small',row.number || bucket));
        const qb=button(row.qb?'QB linked':'Link QuickBooks',()=>fire('pds-billing-board-qb',{row}));
        qb.dataset.linked=String(row.qb);qb.classList.add('billing-qb');
        qb.title=row.qb?'Linked QuickBooks customer':'Match QuickBooks customer';
        if(row.job_id && !row.archive_only)title.append(qb);card.append(title);
        const metadata=[row.customer_po && 'Customer PO '+row.customer_po,row.created_by && 'Created by '+row.created_by,
          row.prepared_by && row.prepared_by!==row.created_by && 'Prepared by '+row.prepared_by,
          row.updated_by && row.updated_by!==row.created_by && 'Updated by '+row.updated_by,stamp(row.updated_at)].filter(Boolean);
        if(metadata.length)card.append(el('small',metadata.join(' · '),'hint'));
        const detail=el('div',null,'billing-board-detail');
        detail.append(el('p',row.scope || (bucket==='Needs field notes'?'Manual entry needed.':row.draft?'Enter scope in the draft.':'Ready to prepare.')));
        const lines=el('div',null,'billing-board-lines');
        for(const l of row.parts){const t=el('div');t.append(el('span',l.description||l.code),el('strong',(l.qty??'—')+' × '+price(l.rate)));lines.append(t);}
        if(row.parts.length)detail.append(lines);card.append(detail);
        if(row.previous_scope){
          const previous=el('details'),summary=el('summary','Previous draft wording');
          previous.append(summary,el('p',row.previous_scope));card.append(previous);
        }
        for(const issue of row.issues)card.append(el('small',issue,'billing-board-flag'));
        if(row.paperwork_changed && board.can_prepare)card.append(button('Confirm paperwork reviewed',async()=>{
          if(!confirm('Confirm that '+row.number+' matches the current field paperwork?'))return;
          try{await api(url(row,'/confirm-paperwork'),{number:row.number,revision:row.revision});await reload();}
          catch(error){msg.textContent=error.message;}
        }));
        if(row.upload)card.append(el('small','Customer portal upload','billing-board-flag'));
        const actions=el('div',null,'moses-center-actions');
        actions.append(button(row.deferred?'Resume draft':row.number?'Edit '+row.number:'Open '+kind,open));
        if(row.job_id)actions.append(button('Moses · Job brief',()=>fire('pds-billing-board-brief',{row})));
        if(board.can_prepare && row.draft && !row.number && !row.deferred){
          actions.append(button('Refresh wording',()=>change('refresh')),button('Set aside',()=>change('defer')));
        }
        if(row.issues.some(s=>s.startsWith('Supplier pricing')))actions.append(button('Request supplier quote',()=>fire('moses-open-pds-jobflow-action',{job_id:row.job_id,action:'supplier'})));
        card.addEventListener('click',e=>{if(!e.target.closest('button,input,label,a,summary,details')&&!window.getSelection()?.toString())open();});
        card.append(actions);bin.append(card);
      }
    }
    if(!rows.length && !(board.other_drafts||[]).some(row=>row.kind===kind))section.append(el('small','No jobs in this queue.'));
    controls();return section;
  }
  window.PDSBillingBoard={section,api,url,stamp};
})();
