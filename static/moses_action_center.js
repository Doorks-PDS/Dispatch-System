/* Moses action center for the existing workspace assistant (not a second chat).
   Every card is sourced from the authenticated, read-only server endpoint. */
(() => {
  'use strict';
  const q = (selector, root = document) => root.querySelector(selector);
  const text = (tag, content, className = '') => {
    const node = document.createElement(tag);
    node.textContent = String(content == null ? '' : content);
    if (className) node.className = className;
    return node;
  };
  const request = async (url) => {
    const response = await fetch(url, { credentials: 'same-origin', headers: { 'Accept': 'application/json' } });
    const body = await response.json().catch(() => ({}));
    if (!response.ok) throw new Error(String(body.detail || `HTTP ${response.status}`));
    return body;
  };
  let lastWorkspace = '';
  let count = 0;
  const canManageDocuments = () => window.MosesOffice613?.canUseOfficePanel?.() === true;
  function install() {
    const panel = document.getElementById('workspaceMosesPanel');
    if (!panel || q('#mosesActionCenterBtn', panel)) return;
    const header = panel.firstElementChild;
    if (!header) return;
    const button = text('button', 'Action Center', 'btn');
    button.type = 'button';
    button.id = 'mosesActionCenterBtn';
    button.setAttribute('aria-controls','mosesActionCenterArea');
    button.setAttribute('aria-expanded','false');
    // Match the clean Moses Job Flow surface without changing the chat or backend.
    if (!document.getElementById('mosesActionCenterStyle')) {
      const stylesheet = document.createElement('style');
      stylesheet.id = 'mosesActionCenterStyle';
      stylesheet.textContent = `
        .moses-chat-shell.moses-action-view:not(.moses-chat-expanded){
          width:min(1060px,calc(100vw - 28px))!important;right:50%!important;transform:translateX(50%)!important;bottom:14px!important;
          height:min(88dvh,880px)!important;max-height:calc(100dvh - 28px)!important;
          border-radius:17px!important
        }
        #mosesActionCenterArea{background:#fff!important;padding:14px 16px 20px!important}
        .moses-center-toolbar{display:flex;justify-content:space-between;gap:8px;align-items:center;flex-wrap:wrap}
        .moses-center-tabs{display:flex;gap:8px;flex-wrap:wrap;padding:4px 0 12px;
          border-bottom:1px solid #e7ebee;position:sticky;top:0;background:#fff;z-index:1}
        .moses-center-tabs button{white-space:nowrap;font-weight:700}
        .moses-center-search{width:100%;min-height:42px;border:1px solid #d9e2e8;border-radius:12px;
          box-sizing:border-box;padding:10px 13px;background:#fff;font:inherit}
        .moses-center-group{display:grid;align-content:start;gap:10px}
        .moses-center-group[hidden]{display:none!important}
        .moses-center-card[hidden]{display:none!important}
        .moses-center-card{display:grid;gap:8px;border:1px solid #dce3e9;border-radius:12px;padding:12px;
          background:#fff;min-width:0}
        .moses-center-card strong{font-size:14px}
        .moses-center-card small{color:#64707d;font-size:12px;overflow-wrap:anywhere}
        .moses-center-actions{display:flex;flex-wrap:wrap;gap:7px;align-items:center}
        .moses-center-secondary{padding-top:5px;border-top:1px solid #f0f2f5}
        .moses-center-secondary .btn{font-size:12px;min-height:32px}
        .moses-center-empty{padding:16px;color:#687683;font-size:13px}
        @media(max-width:640px){.moses-chat-shell.moses-action-view:not(.moses-chat-expanded){
          inset:8px!important;width:auto!important;transform:none!important;height:calc(100dvh - 16px)!important;max-height:none!important;
          border-radius:16px!important}#mosesActionCenterArea{padding:10px 12px 18px!important}}
      `;
      document.head.append(stylesheet);
    }
    const area = document.createElement('section');
    area.id = 'mosesActionCenterArea';
    area.hidden = true;
    area.style.cssText = 'display:none;gap:10px;padding:12px 18px;margin:0;min-height:0;overflow-y:auto;overscroll-behavior:contain;border-top:1px solid #e1e5e9';
    const status = text('small', '');
    status.setAttribute('role', 'status');
    let activeTab = 'estimate';
    let jobVersion='', dispatchVersion='', checking=false;
    const toolbar = document.createElement('div');toolbar.className='moses-center-toolbar';
    const heading = text('strong', 'Action Center');
    const refresh = text('button', 'Refresh', 'btn');refresh.type = 'button';
    toolbar.append(heading,refresh);
    const tabs = document.createElement('nav');tabs.className='moses-center-tabs';
    tabs.setAttribute('aria-label','Moses action queues');
    const search = document.createElement('input');search.className='moses-center-search';
    search.type='search';search.placeholder='Search customer, job # or action';
    search.setAttribute('aria-label','Search Moses actions');
    status.style.cssText='display:block;color:#687683;font-size:12px';
    const contents = document.createElement('div');contents.style.cssText='display:grid;gap:10px';
    const layout=text('div','','moses-queue-layout'),main=text('div','','moses-queue-main');
    contents.className='moses-queue-results';main.append(search,status,contents);layout.append(tabs,main);area.append(toolbar,layout);
    const picker = document.createElement('select');
    picker.className='input moses-queue-picker';
    picker.setAttribute('aria-label','Action Center queue');
    layout.prepend(picker);
    picker.onchange=()=>selectTab(picker.value);
    const sites=new Map();
    const selectTab = (key) => {
      if(activeTab!==key){
        const previous=contents.querySelector('.billing-board[data-moses-tab="'+activeTab+'"]');
        for(const box of previous?.querySelectorAll('header input.billing-switch:checked')||[])box.checked=false;
        previous?.dispatchEvent(new Event('billing-filter'));
      }
      picker.value=key;
      search.hidden=key==='quickbooks';
      if(key==='quickbooks'){
        const summary=contents.querySelector('[data-qb-summary]');
        if(summary){
          summary.textContent='Checking saved handoffs…';
          request('/moses-action-center/pds/quickbooks-handoff').then(counts=>{
            if(summary.isConnected)summary.textContent=counts.invoices+' invoices and '+counts.purchase_orders+' purchase orders ready for review.';
          }).catch(()=>{summary.textContent='Handoff counts unavailable. Open the Hub to retry.';});
        }
      }
      activeTab=key;search.value='';
      for(const card of contents.querySelectorAll('[data-moses-tab="'+key+'"] [data-job-id]')){
        const label=card.querySelector('[data-jobsite]');
        if(!label || label.dataset.loaded)continue;
        label.dataset.loaded='true';
        const apply=address=>{
          if(!card.isConnected)return;
          label.textContent=address||'Jobsite address missing';
          card.dataset.mosesSearch+=' '+String(address||'').toLowerCase();filterCards();
        };
        if(sites.has(card.dataset.jobId))apply(sites.get(card.dataset.jobId));
        else request('/calendar/jobs/'+encodeURIComponent(card.dataset.jobId)).then(result=>{
          const job=result.job||{};
          const address=job.address||job.service_address||job.jobsite_address||'';
          sites.set(card.dataset.jobId,address);apply(address);
        }).catch(()=>{label.textContent='Address unavailable';delete label.dataset.loaded;});
      }
      for(const card of contents.querySelectorAll('.moses-center-card'))card.hidden=false;
      for(const group of contents.children) group.hidden=group.dataset.mosesTab!==activeTab;
      for(const tab of tabs.children){
        const selected=tab.dataset.mosesTab===activeTab;
        tab.className=selected?'btn btn-orange':'btn';
        tab.setAttribute('aria-pressed',String(selected));
      }
    };
    const filterCards=()=>{
      const value=search.value.trim().toLowerCase();
      for(const card of contents.querySelectorAll('.moses-center-card')){
        card.hidden=!!value&&!String(card.dataset.mosesSearch||'').includes(value);
      }
      for(const group of contents.querySelectorAll('details.moses-work-bin')){
        if(value && group.querySelector('.billing-board-ticket:not([hidden])')){
          if(!group.open){group.open=true;group.dataset.searchOpened='true';}
        }else if(group.dataset.searchOpened){group.open=false;delete group.dataset.searchOpened;}
      }
    };
    search.addEventListener('input',()=>{filterCards();contents.querySelector('.billing-board[data-moses-tab="'+activeTab+'"]')?.dispatchEvent(new Event('billing-filter'));});
    const renderCards = (source, title, actionType) => {
      const section = document.createElement('section');section.className='moses-center-group';
      section.dataset.mosesTab=actionType;
      const available = source && source.available === true;
      const total = available ? source.count : null;
      const head=document.createElement('div');head.className='moses-center-toolbar';
      head.append(text('strong', title+' ('+(total == null?'—':total)+')'));
      if(actionType==='work' && canManageDocuments()){
        const all=text('button','Open Full Job Flow','btn btn-orange');all.type='button';
        all.onclick=()=>document.dispatchEvent(new CustomEvent('moses-open-pds-job-flow'));
        head.append(all);
      }
      section.append(head);
      const inside=document.createElement('div');inside.style.cssText='display:grid;gap:10px';section.append(inside);
      if (!available) {
        inside.append(text('small', String(source?.note || 'Unavailable.'), 'moses-center-empty'));
      } else if (!total) {
        inside.append(text('small', 'No items.', 'moses-center-empty'));
      }
      const items=Array.isArray(source?.items)?source.items:[];
      for (const item of (actionType==='draft'?items:items.slice(0,12))) {
        const card = document.createElement('article');
        card.className='moses-center-card';
        card.dataset.mosesSearch=[item.title,item.customer,item.job_number,item.kind,item.status,item.state].filter(Boolean).join(' ').toLowerCase();
        card.append(text('strong', item.customer || item.title || item.kind || 'Saved action'));
        card.append(text('small', [item.job_number && `Job #${item.job_number}`,
          String(item.status || item.state || '').replaceAll('_',' '),item.customer ? item.title : ''].filter(Boolean).join(' · ')));
        if (item.next_step && actionType === 'delivery') card.append(text('small',item.next_step));
        if(item.record_id && (actionType==='work'||actionType==='draft'))linkTicket(card,card.firstElementChild,item.record_id);
        if (actionType === 'draft' && item.draft_id) {
          const review=text('button','Review draft','btn');
          review.type='button';review.dataset.draft=item.draft_id;
          const host=text('div');card.append(review,host);
          review.onclick=async()=>{
            review.disabled=true;
            try{
              if(item.officeDraft){
                host.className='moses-inline-draft';review.hidden=true;
                await window.MosesOffice613.openDraft(item.draft_id,host,load);return;
              }
              const result=await request('/moses-action-center/pds/drafts/'+encodeURIComponent(item.draft_id));
              if(result.draft?.id!==item.draft_id || result.draft.job_id!==item.record_id)throw Error('Draft changed. Refresh the list.');
              window.MosesDraftReview.open(result.draft,host,load,review.dataset.part||'');
              review.hidden=true;
            }catch(e){status.textContent=e.message;review.disabled=false;}
          };
        }
        if (actionType === 'work' && item.record_id && canManageDocuments()) {
          const extras=document.createElement('details');extras.className='moses-row-more';
          const toggle=text('summary','More');toggle.setAttribute('aria-label','More actions for '+(item.customer||item.job_number));extras.append(toggle);
          const secondary=document.createElement('div');extras.append(secondary);secondary.className='moses-center-actions moses-center-secondary';
          const inspect = text('button', 'Inspect', 'btn');
          inspect.type = 'button';
          inspect.onclick = async () => {
            inspect.disabled = true;
            try {
              const result = await request('/moses-action-center/pds/jobs/' + encodeURIComponent(item.record_id) + '/context');
              if (result.workspace !== 'pds' || result.job?.id !== item.record_id) throw new Error('Job identity mismatch');
              const summary = text('small', [
                `${result.job.customer || 'Saved job'} · #${result.job.job_number || '—'} · ${result.job.status || '—'}`,
                `Linked documents: ${result.documents.available ? result.documents.count : 'unavailable'}`,
                `Saved Moses drafts: ${result.moses_drafts.available ? result.moses_drafts.count : 'unavailable'}`,
                ...(result.next_steps || [])
              ].join('\n'));
              summary.style.whiteSpace = 'pre-wrap';
              card.querySelector('[data-moses-job-context]')?.remove();
              summary.dataset.mosesJobContext = '1';
              card.append(summary);
            } catch (err) {
              status.textContent = 'Cannot verify PDS job context: ' + err.message;
            } finally { inspect.disabled = false; }
          };
          secondary.append(inspect);
          const buttons=document.createElement('div');buttons.className='moses-center-actions';
          const statusLabel=String(item.status||'').toLowerCase();
          const isQuote=/quote|to be quoted/.test(statusLabel) || item.kind==='needs_quote';
          const isInvoice=/invoice|complete|done/.test(statusLabel);
          const needsParts=item.kind==='parts_on_order';
          const run=(action,label,primary=false)=>{
            const control=text('button',label,primary?'btn btn-orange':'btn');control.type='button';
            control.onclick=()=>document.dispatchEvent(new CustomEvent('moses-open-pds-jobflow-action',
              {detail:{job_id:item.record_id,action}}));
            (primary ? buttons : secondary).append(control);
          };
          if(isQuote||needsParts)run('supplier','Request Supplier Quote');
          if(isQuote)run('estimate','Estimate',true);
          if(isInvoice)run('invoice','Invoice',true);
          if (isQuote) {
            const split = text('button','Separate estimate scopes','btn');split.type='button';
            split.onclick=async()=>{
              split.disabled=true;
              try {
                const data=await request('/moses-action-center/pds/jobs/'+encodeURIComponent(item.record_id)+'/estimate-scopes');
                const old=card.querySelector('[data-moses-scopes-editor]');if(old)old.remove();
                const editor=document.createElement('section');editor.dataset.mosesScopesEditor='1';
                editor.style.cssText='display:grid;gap:10px;padding:10px;border:1px solid #dbe4ea;border-radius:10px';
                editor.append(text('strong','Review separate estimate scopes'));
                editor.append(text('small','Each scope is an unpriced Moses draft. No estimate will be issued. Select only the recommendations that need separate quotes.'));
                const rows=document.createElement('div');rows.style.cssText='display:grid;gap:10px';
                editor.append(rows);
                const addRow=(source,title='',description='')=>{
                  const section=document.createElement('div');section.style.cssText='display:grid;gap:5px;padding:8px;border-top:1px solid #e3e7eb';
                  section.dataset.sourceIndex=String(source.source_form_index);
                  section.append(text('small','Completion Form #'+source.source_form_number+' · '+(source.door_location||'Location not recorded')));
                  const heading=document.createElement('input');heading.placeholder='Scope title / opening';heading.maxLength=140;
                  heading.value=title;heading.setAttribute('aria-label','Estimate scope title');
                  const body=document.createElement('textarea');body.rows=3;body.maxLength=3000;body.placeholder='Describe exactly which work belongs in this estimate';
                  body.value=description;body.setAttribute('aria-label','Estimate scope description');
                  const remove=text('button','Remove this scope','btn');remove.type='button';remove.onclick=()=>section.remove();
                  const another=text('button','Add another scope from this form','btn');another.type='button';
                  another.onclick=()=>addRow(source,source.door_location||'Separate opening','');
                  section.append(heading,body,remove,another);rows.append(section);
                };
                for(const source of data.proposed_scopes||[]){
                  const details=source.scope||{};
                  addRow(source,source.door_location||('Completion Form #'+source.source_form_number),
                    [details.recommendations,details.additional_recommendations,details.parts_required].filter(Boolean).join('\n'));
                }
                const save=text('button','Save separate Moses review drafts','btn');save.type='button';
                save.onclick=async()=>{
                  const scopes=[...rows.children].map(row=>({source_form_index:Number(row.dataset.sourceIndex),
                    title:row.querySelector('input')?.value.trim()||'',scope:row.querySelector('textarea')?.value.trim()||''}));
                  if(!scopes.length){status.textContent='Select at least one source scope.';return;}
                  if(!window.confirm('Save '+scopes.length+' separate unpriced draft reviews for this job?'))return;
                  save.disabled=true;
                  try{
                    const response=await fetch('/moses-drafts/prepare-job-scopes',{method:'POST',credentials:'same-origin',
                      headers:{'Content-Type':'application/json'},body:JSON.stringify({record_id:item.record_id,scopes})});
                    const result=await response.json().catch(()=>({}));
                    if(!response.ok)throw new Error(result.detail||'Unable to save scopes');
                    status.textContent=result.created+' new scope reviews saved. Open Moses Drafts for separate approvals.';
                    editor.remove();
                  }catch(error){status.textContent='Scope drafts not saved: '+error.message;save.disabled=false;}
                };
                editor.append(save);card.append(editor);
              }catch(error){status.textContent='Cannot load saved completion scopes: '+error.message;}
              finally{split.disabled=false;}
            };secondary.append(split);
          }
          buttons.append(extras);card.append(buttons);
        }
        if (actionType === 'approval') {
          const open = text('button', 'Review existing approvals', 'btn');
          open.type = 'button';
          open.onclick = () => {
            const prior = Array.from(panel.querySelectorAll('button')).find(b => b.textContent.trim() === 'Review pending Moses actions');
            if (prior) {
              prior.click();prior.scrollIntoView({block:'nearest'});
            } else status.textContent = 'Approval interface unavailable. No record changed.';
          };
          card.append(open);
        }
        inside.append(card);
      }
      if(actionType!=='draft' && available && total>12)inside.append(text('small',actionType==='work'?'Showing 12 of '+total+'. Open Full Job Flow for the rest.':'Showing the first 12 of '+total+' records.','moses-center-empty'));
      contents.append(section);
    };
    const sendAction=(name,detail)=>document.dispatchEvent(new CustomEvent(name,{detail}));
    function linkTicket(card, heading, id){
      card.dataset.jobId=id;
      if(card.closest('[data-moses-tab]')?.dataset.mosesTab!=='dispatch' && !card.dataset.hasAddress){
        const site=text('small','');site.dataset.jobsite='';heading.after(site);
      }
      const open=text('button',heading.textContent,'moses-ticket-link');
      open.type='button';open.setAttribute('aria-label','Open ticket for '+heading.textContent);
      open.onclick=()=>sendAction('moses-open-pds-job',{job_id:id});
      heading.replaceChildren(open);
      card.classList.add('moses-linked-ticket');
      card.addEventListener('click',e=>{
        if(!e.target.closest('button,input,select,textarea,label,a,summary,details,.moses-inline-draft,.moses-inline-delivery,.moses-packet-review') && !window.getSelection()?.toString())open.click();
      });
    }
    async function load(){
      const workspace = document.body.dataset.platform || '';
      if(workspace==='pds' && !canManageDocuments())return;
      const sequence = ++count;
      const keepTools=panel.querySelector('#mosesReviewTools');
      if(keepTools){keepTools.hidden=true;panel.append(keepTools);}
      status.textContent = 'Reading saved business records…';
      refresh.disabled = true;
      try {
        const data = await request('/moses-action-center/overview');
        if (sequence !== count || workspace !== (document.body.dataset.platform || '') || data.workspace !== workspace) {
          status.textContent = 'Workspace changed. Refresh to read the active workspace.';
          return;
        }
        lastWorkspace = workspace;
        contents.replaceChildren();
        if (workspace === 'pds') {
          // Separate human-approved SMS decisions. No click can send without a
          // fresh confirmation, server-side session, active consent, and provider gate.
          try {
            const sms = await request('/moses-action-center/pds/sms/proposals');
            const rows = Array.isArray(sms.proposals) ? sms.proposals : [];
            const section = document.createElement('section');section.className='moses-center-group';
            section.dataset.mosesTab='sms';
            section.append(text('strong','PDS text approvals ('+rows.length+')'));
            const inside = document.createElement('div');
            inside.style.cssText='display:grid;gap:10px;padding:12px';
            if (!rows.length) inside.append(text('small','No text messages awaiting approval.'));
            for (const entry of rows) {
              const card = document.createElement('article');
              card.className='moses-center-card';
              card.dataset.mosesSearch=[entry.job_id,entry.status,entry.phone].filter(Boolean).join(' ').toLowerCase();
              card.append(text('strong', 'Job ' + (entry.job_id || '') + ' · ' + (entry.status || '')));
              card.append(text('small', entry.phone || ''));
              const body = text('div', entry.message || '');body.style.whiteSpace='pre-wrap';card.append(body);
              if (entry.status === 'pending') {
                const actions = document.createElement('div');actions.style.cssText='display:flex;gap:8px';
                for (const approved of [true,false]) {
                  const act = text('button',approved?'Approve & send text':'Decline','btn');act.type='button';
                  act.onclick = async () => {
                    if (!window.confirm(approved ? 'Send this exact service text to '+entry.phone+'?' : 'Decline this text request?')) return;
                    act.disabled=true;
                    try {
                      const response=await fetch('/moses-action-center/pds/sms/proposals/'+encodeURIComponent(entry.id)+'/decision',{
                        method:'POST',credentials:'same-origin',headers:{'Content-Type':'application/json'},body:JSON.stringify({approve:approved})});
                      const result=await response.json().catch(()=>({}));
                      if(!response.ok)throw new Error(result.detail||'Request failed');
                      status.textContent=approved?'Text submitted to Twilio; delivery not yet confirmed.':'Text declined.';
                      await load();
                    } catch (error) { status.textContent='SMS decision not confirmed: '+error.message;act.disabled=false; }
                  };actions.append(act);
                }card.append(actions);
              } else {card.append(text('small','Requires provider log reconciliation; no automatic retry.'));}
              inside.append(card);
            }
            section.append(inside);contents.append(section);
          } catch (error) {
            const section=document.createElement('section');section.className='moses-center-group';
            section.dataset.mosesTab='sms';
            section.append(text('small','Text approval inbox unavailable: '+error.message,'moses-center-empty'));
            contents.append(section);
          }
        }
        if (canManageDocuments()) {
          // Only the office can review pending document emails.
          try {
            const review = await request('/moses-pds-email/review-queue');
            const section=document.createElement('section');section.className='moses-center-group';
            section.dataset.mosesTab='review';
            section.append(text('strong','Ready for Review ('+(review.count||0)+')'));
            const inside=document.createElement('div');inside.style.cssText='display:grid;gap:10px';
            for(const doc of (review.items||[])){
              const card=document.createElement('article');card.className='moses-center-card';
              card.dataset.mosesSearch=[doc.ready_label,doc.number,doc.job_number,doc.to].join(' ').toLowerCase();
              card.append(text('strong',(doc.ready_label||'Ready for Review')+' · '+doc.number));
              card.append(text('small',[doc.job_number&&'Job #'+doc.job_number,doc.to&&'To: '+doc.to].filter(Boolean).join(' · ')));
              const open=text('button','Review Document','btn btn-orange');open.type='button';
              open.onclick=()=>document.dispatchEvent(new CustomEvent('moses-open-pds-document-review',{detail:{number:doc.number}}));
              if(doc.job_id)linkTicket(card,card.firstElementChild,doc.job_id);
              card.append(open);inside.append(card);
            }
            if(!review.count)inside.append(text('small','No technician documents awaiting review.','moses-center-empty'));
            section.append(inside);contents.append(section);
          }catch(error){
            // A technician or lead does not have office access. Do not show the tab.
          }
        }
        let office=null, savedBoard=null,poCount;
        const openLibrary=kind=>document.dispatchEvent(new CustomEvent('pds-open-draft-library',{detail:{kind}}));
        const openQueue=tab=>document.dispatchEvent(new CustomEvent('moses-open-pds-job-flow',{detail:{tab}}));
        if(canManageDocuments()){
          try{
            office=await request('/moses-action-center/pds/billing-board');
            if(sequence!==count || document.body.dataset.platform!==workspace)return;
            sites.clear();for(const row of office.rows)if(row.address)sites.set(row.job_id,row.address);
            jobVersion=JSON.stringify(office);
            const dispatch=text('section','','moses-center-group');
            dispatch.dataset.mosesTab='dispatch';
            dispatch.append(text('h3','Ready to schedule'));
            try {
              const pending=await request('/moses-action-center/pds/ready-to-schedule');
              if(sequence!==count || document.body.dataset.platform!==workspace)return;
              dispatchVersion=JSON.stringify(pending.items);
              for(const job of pending.items){
                const row=text('article','','moses-center-card');
                const title=text('strong',job.customer||'Dispatch ticket');
                row.append(title,text('small',[job.job_number,job.address].filter(Boolean).join(' · ')));
                row.dataset.mosesSearch=[job.customer,job.job_number,job.address].join(' ').toLowerCase();
                row.dataset.hasAddress='true';linkTicket(row,title,job.id);dispatch.append(row);
              }
              if(!pending.items.length)dispatch.append(text('p','No dispatch tickets waiting for a crew.'));
            } catch(error){dispatch.append(text('p','Dispatch queue unavailable. Refresh to retry.'));}
            contents.append(dispatch);
            if(window.MosesOffice613?.isAdmin()){
              const books=text('section','','moses-center-group');books.dataset.mosesTab='quickbooks';
              const summary=text('p');summary.dataset.qbSummary='';books.append(text('h3','QuickBooks'),summary);
              for(const [key,label,detail] of [['invoices','Review invoices','Prepare and queue invoices using saved item matches.'],['purchase-orders','Review purchase orders','Match suppliers and queue approved purchase orders.'],['activity','Posting activity','Check Web Connector receipts and returned numbers.']]){
                const row=text('article','','moses-center-card'),open=text('button',label,'btn');
                open.type='button';open.onclick=()=>sendAction('moses-open-quickbooks',key);
                row.append(open,text('small',detail));books.append(row);
              }
              contents.append(books);
            }
            savedBoard=await request('/moses-action-center/pds/billing-board?saved=true');
            if(sequence!==count || document.body.dataset.platform!==workspace)return;
            for(const kind of ['estimate','invoice']){
              const group=window.PDSBillingBoard.section(kind,office,load,()=>openLibrary(kind));
              if(kind==='estimate' && office.can_prepare){
                const pricing=text('button','Supplier Pricing','btn');pricing.type='button';
                pricing.onclick=()=>openQueue('pricing');group.querySelector('.moses-center-toolbar').append(pricing);
              }
              contents.append(group);
            }
            if(office.can_purchase)try{
              const orders=await request('/pds-purchase-orders');
              if(sequence!==count || document.body.dataset.platform!==workspace)return;
              const draftOrders=orders.items.filter(row=>row.status==='Draft');
              const extra=(savedBoard.other_drafts||[]).filter(row=>row.kind==='purchase_order');
              poCount=draftOrders.length+extra.length;
              const group=text('section','','moses-center-group');group.dataset.mosesTab='purchase_orders';
              const open=text('button','Open purchase orders','btn');open.onclick=()=>openQueue('purchase_orders');
              group.append(text('h3','Purchase Orders'),open);
              for(const row of [...draftOrders,...extra]){
                const card=text('article','','moses-center-card'),title=text('button',row.po_number||row.title||'Purchase order','moses-ticket-link');
                title.onclick=()=>row.po_number?document.dispatchEvent(new CustomEvent('pds-open-board-order',{detail:{id:row.id}})):openQueue('purchase_orders');
                const meta=[row.customer,row.vendor||row.supplier_name,row.job_number&&'#'+row.job_number,row.service_address||row.address].filter(Boolean).join(' · ');
                card.append(title,text('small',meta));card.dataset.mosesSearch=(title.textContent+' '+meta).toLowerCase();group.append(card);
              }
              if(!poCount)group.append(text('small','No draft purchase orders.'));
              contents.append(group);
            }catch(error){
              const group=text('section','','moses-center-group');group.dataset.mosesTab='purchase_orders';
              group.append(text('p','Purchase orders unavailable. Refresh to retry.'));contents.append(group);
            }
            const inv=text('section','','moses-center-group');inv.dataset.mosesTab='inventory';inv.append(text('strong','Inventory'));
            const stock=await request('/pds-van-stock').catch(()=>null);
            for(const [name,kind,sub] of [['Van & warehouse stock','stock',stock?'Warehouse reorder alerts · '+Number(stock.alerts?.warehouse||0):'Review stock levels'],['Receiving','receiving','Record parts received against a purchase order']]){
              const item=text('article','','moses-center-card moses-work-row'),info=text('div'),open=text('button','Open','btn');open.onclick=()=>sendAction('moses-pds-inventory',kind);
              info.append(text('strong',name),text('small',sub));item.append(info,open);inv.append(item);
            }contents.append(inv);
          }catch(error){status.textContent=error.message;}
        }
        if(canManageDocuments()){
          try{
            const saved=await request('/moses-drafts');
            if(sequence!==count || document.body.dataset.platform!==workspace)return;
            const items=saved.items.filter(d=>!['cancelled','declined'].includes(d.state)&&!d.linked_estimate_number).map(d=>({record_id:d.job_id,draft_id:d.id,customer:d.customer,job_number:d.job_number,status:d.state,title:d.scope_title || 'Estimate'}));
            if(window.MosesOffice613?.isAdmin()){
              const officeDrafts=await window.MosesOffice613.api('/document-drafts');
              for(const d of officeDrafts.items.filter(d=>['estimate','invoice'].includes(d.document_type)))items.push({record_id:d.job_id,draft_id:d.id,officeDraft:true,customer:d.customer,job_number:d.job_number,status:d.state,title:d.document_type.replace('_',' ')});
            }
            if(sequence!==count || document.body.dataset.platform!==workspace)return;
            data.drafts={available:true,count:items.length,items};
          }catch(error){data.drafts={available:false,note:error.message};}
          if(!office || data.drafts?.count)renderCards(data.drafts,office?'Other saved drafts':'Saved drafts','draft');
          else{const draft=text('section','','moses-center-group');draft.dataset.mosesTab='draft';contents.append(draft);}
          if(office){
            const links=text('div','','moses-center-actions');
            const library=text('button','Draft Board','btn btn-orange');library.type='button';
            library.onclick=()=>document.dispatchEvent(new Event('pds-open-draft-library'));links.append(library);
            for(const [kind,label] of [['invoice','Invoice drafts'],['estimate','Estimate drafts']]){
              const count=window.PDSBillingBoard.draftCount(savedBoard,kind)??0;
              const open=text('button',label+' ('+count+')','btn');
              open.type='button';open.onclick=()=>openLibrary(kind);links.append(open);
            }
            contents.querySelector('[data-moses-tab="draft"]')?.prepend(links);
          }
        }
        renderCards(data.approvals, 'Approvals', 'approval');
        if (workspace === 'pds') renderCards(data.work, 'PDS jobs needing attention', 'work');
        renderCards(data.delivery, 'Delivery issues', 'delivery');
        const tools=panel.querySelector('#mosesReviewTools');
        const approvals=contents.querySelector('[data-moses-tab="approval"]');
        if(tools && approvals && !area.hidden && !panel.hidden){tools.hidden=false;approvals.prepend(tools);}
        const labels={purchase_orders:'Purchase Orders',dispatch:'Ready to schedule',quickbooks:'QuickBooks',estimate:'Estimates',invoice:'Invoices',inventory:'Inventory',work:'Job Flow',review:'Ready for Review',draft:'Drafts',approval:'Approvals',delivery:'Delivery',sms:'Texts'};
        const counts={estimate:office?.rows.filter(r=>r.kind==='estimate').length,invoice:office?.rows.filter(r=>r.kind==='invoice').length,work:data.work?.count,review:contents.querySelector('[data-moses-tab="review"]')?.querySelectorAll('.moses-center-card').length,draft:office?window.PDSBillingBoard.draftCount(savedBoard):data.drafts?.count,purchase_orders:poCount,
          approval:data.approvals?.count,delivery:data.delivery?.count,
          sms:contents.querySelector('[data-moses-tab="sms"]')?.querySelectorAll('.moses-center-card').length||0};
        const ordered=['estimate','invoice','purchase_orders','draft','review','work','dispatch','approval','inventory','quickbooks','delivery','sms'];
        const kinds=ordered.filter(key=>contents.querySelector('[data-moses-tab="'+key+'"]'));
        picker.replaceChildren();
        tabs.replaceChildren();
        for(const kind of kinds){
          const total=counts[kind];const tab=text('button',labels[kind]+((kind==='draft'&&total!=null)||Number(total)>0?' ('+total+')':''),'btn');
          picker.add(new Option(tab.textContent,kind));
          tab.type='button';tab.dataset.mosesTab=kind;tab.onclick=()=>selectTab(kind);tabs.append(tab);
        }
        if(!kinds.includes(activeTab))activeTab=kinds[0];
        selectTab(activeTab);
        status.textContent = '';
      } catch (err) {
        contents.replaceChildren();
        status.textContent = 'Could not verify action center: ' + err.message + '. No records were changed.';
      } finally { refresh.disabled = false; }
    };
    async function sync(){
      if(!canManageDocuments())return;
      if(document.body.hasAttribute('data-pds-action-child')||area.hidden||panel.hidden||!panel.isConnected||document.hidden||document.body.dataset.platform!=='pds'||checking||refresh.disabled)return;
      checking=true;
      try{
        if(contents.querySelector('.billing-board[data-busy],.billing-board header .billing-switch:checked'))return;
        const board=await request('/moses-action-center/pds/billing-board');
        const pending=activeTab==='dispatch' ? await request('/moses-action-center/pds/ready-to-schedule') : null;
        const changed=jobVersion!==JSON.stringify(board) || (pending && dispatchVersion!==JSON.stringify(pending.items));
        if(changed&&!area.hidden&&!panel.hidden){
          const editing=contents.querySelector('.moses-center-group:not([hidden]) :is(.moses-inline-draft,.moses-packet-review)');
          if(editing){
            const card=editing.closest('.moses-center-card');
            if(board.rows.some(r=>r.job_id===card?.dataset.jobId && (r.kind===activeTab || activeTab==='draft')))return;
          }
          const query=search.value,scroll=contents.scrollTop;
          await load();search.value=query;filterCards();contents.scrollTop=scroll;
        }
      }catch(_){/* The existing queue stays available for manual refresh. */}finally{checking=false;}
    }
    const timer=setInterval(()=>{if(panel.isConnected)sync();else{clearInterval(timer);window.removeEventListener('focus',sync);document.removeEventListener('pds-job-work-changed',sync);}},15000);
    window.addEventListener('focus',sync);document.addEventListener('pds-job-work-changed',sync);
    refresh.onclick = load;
    function showAction(open){
      area.hidden=!open;area.style.display=open?'grid':'none';
      panel.classList.toggle('moses-action-view',open);panel.classList.remove('jesus-nav-open');
      button.textContent=open?'Back to chat':'Action Center';button.setAttribute('aria-expanded',String(open));
      if(!open){
        const tools=document.getElementById('mosesReviewTools');
        if(tools){tools.hidden=true;panel.append(tools);}
      }
    }
    button.onclick=async()=>{const open=area.hidden;showAction(open);if(open)await load();};
    const navigation=window.PDSActionNavigation(panel,area,()=>showAction(true),()=>sync());
    function syncAccess(){
      button.hidden=document.body.dataset.platform==='pds' && !canManageDocuments();
      if(button.hidden){
        ++count;
        showAction(false);
        contents.replaceChildren();
        tabs.replaceChildren();
        picker.replaceChildren();
      }
    }
    syncAccess();
    new MutationObserver(syncAccess).observe(document.body,{attributes:true,attributeFilter:['data-platform']});
    new MutationObserver(()=>{
      if(!panel.hidden)syncAccess();
      else if(!navigation.active())showAction(false);
    }).observe(panel,{attributes:true,attributeFilter:['hidden']});
    document.addEventListener('moses-billing-board',async e=>{
      if(!canManageDocuments() || !['invoice','estimate'].includes(e.detail))return;
      if(panel.hidden)document.getElementById('workspaceMosesBubble')?.click();
      activeTab=e.detail;
      if(area.hidden)await button.onclick();else{await load();selectTab(activeTab);}
    });
    document.addEventListener('moses-ready-dispatch',async()=>{
      if(!canManageDocuments())return;
      if(panel.hidden)document.getElementById('workspaceMosesBubble')?.click();
      activeTab='dispatch';
      if(area.hidden)await button.onclick();else await load();
    });
    document.addEventListener('moses-center-drafts',async event=>{
      if(!panel.isConnected||!canManageDocuments())return;
      if(panel.hidden)document.getElementById('workspaceMosesBubble')?.click();
      activeTab='draft';
      if(area.hidden)await button.onclick();else{await load();selectTab('draft');}
      const options=event.detail||{};
      if(options.officeDraft){
        const review=Array.from(contents.querySelectorAll('button[data-draft]')).find(b=>b.dataset.draft===options.officeDraft);
        if(review){review.click();review.scrollIntoView({block:'nearest'});}else status.textContent='This draft has moved out of the queue.';
        return;
      }
      if(!options.jobId)return;
      try{
        let rows=(await request('/moses-drafts')).items.filter(d=>d.job_id===options.jobId);
        if(!rows.length && options.prepareIfMissing){
          const response=await fetch('/moses-drafts/prepare-job',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({record_id:options.jobId})});
          const reply=await response.json();if(!response.ok)throw Error(reply.detail||'Could not prepare a draft');
          rows=[reply.item];await load();
        }
        if(!rows.length){status.textContent='No saved draft for this job.';return;}
        const draft=rows.find(d=>d.state==='pending_review')||rows[0];
        const review=Array.from(contents.querySelectorAll('button[data-draft]')).find(b=>b.dataset.draft===draft.id);
        if(review){review.dataset.part=options.partNumber||'';review.click();review.scrollIntoView({block:'nearest'});}
      }catch(e){status.textContent=e.message;}
    });
    const headerActions=header.querySelector('.moses-header-actions');
    if(headerActions)headerActions.prepend(button);
    else header.append(button);
    header.after(area);
    // Always refresh when reopening after switching business platforms.
    const onClick = (ev) => {
      if (ev.target?.id === 'workspaceMosesBubble' && lastWorkspace !== (document.body.dataset.platform || '')) {
        area.hidden = true; area.style.display = 'none'; panel.classList.remove('moses-action-view');
        const tools=panel.querySelector('#mosesReviewTools');if(tools){tools.hidden=true;panel.append(tools);}
        button.textContent='Action Center';button.setAttribute('aria-expanded','false');contents.replaceChildren();tabs.replaceChildren();
        activeTab=(document.body.dataset.platform||'')==='pds'?'estimate':'approval';
      }
    };
    document.addEventListener('click', onClick);
  }
  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', install, { once: true });
  else install();
  // The existing app creates the Moses panel lazily after login/workspace render.
  const observer = new MutationObserver(() => {
    if (document.getElementById('workspaceMosesPanel') && !document.getElementById('mosesActionCenterBtn')) install();
  });
  observer.observe(document.documentElement, { childList: true, subtree: true });
})();
