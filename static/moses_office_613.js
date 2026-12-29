(function () {
  'use strict';
  const endpoint = '/doorks-assistant/pds';
  let bridge = {}, ticket = null, contextRow = null, observedPlatform = '', workspaceEpoch = 0;
  const node = (tag, text, className) => {
    const element = document.createElement(tag);
    if (text !== undefined) element.textContent = String(text);
    if (className) element.className = className;
    return element;
  };
  const button = (label, action, primary = false) => {
    const element = node('button', label, 'btn' + (primary ? ' btn-orange' : ''));
    element.type = 'button';
    element.addEventListener('click', action);
    return element;
  };
  const typeName = value => ({estimate:'Estimate',invoice:'Invoice',purchase_order:'Purchase order'}[value] || 'Draft');
  const isPds = () => document.body.dataset.platform === 'pds';
  const isAdmin = () => isPds() && bridge.role?.() === 'office_admin';
  // Keep the ID last for personal reminders and invalidate open work on a role change.
  const scopeToken = () => [workspaceEpoch,document.body.dataset.platform,bridge.role?.()||'',bridge.userId?.()||''].join(':');
  async function api(path, options) {
    if (!isAdmin()) throw Error('Switch to PDS with office-admin access to review this work.');
    const scope = scopeToken();
    const response = await bridge.fetchJSON(endpoint + path, options);
    if (!isAdmin() || scope !== scopeToken()) throw Error('Workspace changed. Reopen this work in PDS.');
    return response;
  }
  const cleared=new WeakSet();
  function foreground() {
    if(!isPds())return null;
    const visible=el=>el.getClientRects().length && !el.closest('[hidden]');
    const overlays=[...document.querySelectorAll('.overlay')].filter(visible);
    const root=overlays.at(-1)||document;
    const cards=[...root.querySelectorAll('[data-moses-document-job],[data-moses-ticket-id]')].filter(visible);
    if(cards.length!==1 || cleared.has(cards[0]) || cards[0].dataset.mosesScope!==scopeToken())return null;
    return cards[0];
  }
  function taskJobContext() {
    const card=foreground();
    if(!card)return {};
    const id=card.dataset.mosesDocumentJob || card.dataset.mosesTicketId;
    const visit=card.querySelector('.pds-visit-head select')?.value || card.dataset.mosesVisitId;
    if(!id || visit==='new')return {};
    return {job_id:id,visit_id:visit||''};
  }
  function quickJobContext() { return taskJobContext(); }
  function jobContext() {
    const {job_id}=taskJobContext();
    return isAdmin() && job_id ? {job_id} : {};
  }
  function syncContext() {
    if (document.body.dataset.platform !== observedPlatform) {
      observedPlatform = document.body.dataset.platform;
      ticket = null;
    }
    const available = !!taskJobContext().job_id;
    if (contextRow) {
      if (contextRow.hidden !== !available) contextRow.hidden = !available;
      const label = contextRow.querySelector('span');
      const text = available ? 'Working on ' + (foreground()?.dataset.mosesJobLabel||'saved job') : '';
      if (label && label.textContent !== text) label.textContent = text;
    }
    document.querySelectorAll('[data-moses-saved-work]').forEach(element => { if (element.hidden !== !isAdmin()) element.hidden = !isAdmin(); });
  }
  // The PO form is reused. A stock order, an ambiguous job number or a
  // changed link must never inherit a previous ticket's chat context.
  function markPurchase(form,job) {
    if(!isPds() || !['office','office_admin'].includes(bridge.role?.()))return;
    const id=String(job?.id||'');
    if(form.dataset.mosesDocumentJob!==id)cleared.delete(form);
    form.dataset.mosesDocumentJob=id;
    form.dataset.mosesJobLabel=id?['Job #'+job.job_number,job.customer].filter(Boolean).join(' · '):'';
    form.dataset.mosesScope=scopeToken();
    syncContext();
  }
  function markTicket(host, job, visitId) {
    if (!isPds() || !host || !job?.id) return;
    host.dataset.mosesTicketId=String(job.id);
    host.dataset.mosesVisitId=visitId || '';
    observedPlatform = document.body.dataset.platform;
    ticket = {id:String(job.id), label:[job.job_number ? 'Job #' + job.job_number : 'Saved job', job.customer].filter(Boolean).join(' · '), host};
    host.dataset.mosesScope=scopeToken();host.dataset.mosesJobLabel=ticket.label;
    syncContext();
  }
  function attach(options) {
    bridge = {...bridge, ...options};
    const input = document.getElementById('mosesChatMessage');
    if (input && !contextRow) {
      contextRow = node('div', undefined, 'moses-office-context');
      contextRow.hidden = true;
      contextRow.append(node('span'), button('Clear', () => { const card=foreground();if(card)cleared.add(card);ticket=null;syncContext(); }));
      input.before(contextRow);
    }
    const header = document.querySelector('#workspaceMosesPanel .moses-chat-header');
    if (header && !header.querySelector('[data-moses-saved-work]')) {
      const saved = button('Saved work', () => openSavedWork());
      saved.dataset.mosesSavedWork = 'true';
      (header.querySelector('.moses-header-menu') || header).append(saved);
    }
    syncContext();
  }
  function dialog(title) {
    const previous = document.querySelector('.moses-office-overlay');
    previous?.remove();
    const focusBefore = document.activeElement;
    const overlay = node('div', undefined, 'moses-office-overlay');
    const panel = node('section', undefined, 'moses-office-dialog');
    panel.setAttribute('role','dialog'); panel.setAttribute('aria-modal','true'); panel.setAttribute('aria-label',title);
    const head = node('header');
    const content = node('div', undefined, 'moses-office-content');
    function close() { overlay.remove(); if (focusBefore?.isConnected) focusBefore.focus(); }
    head.append(node('h2',title), button('Close',close));
    panel.append(head,content); overlay.append(panel); document.body.append(overlay);
    overlay.addEventListener('keydown', event => {
      if (event.key === 'Escape') { event.preventDefault(); close(); }
      if (event.key === 'Tab') {
        const focusable = [...panel.querySelectorAll('button,a,input,textarea,select')].filter(el => !el.disabled && !el.hidden);
        const first = focusable[0], last = focusable.at(-1);
        if (event.shiftKey && document.activeElement === first) { event.preventDefault(); last?.focus(); }
        else if (!event.shiftKey && document.activeElement === last) { event.preventDefault(); first?.focus(); }
      }
    });
    head.querySelector('button').focus();
    return {content, close};
  }
  function status(host, message, error = false) {
    const text = node('p', message, error ? 'moses-office-error' : 'moses-office-note');
    text.setAttribute('role','status'); host.append(text); return text;
  }
  function appendDraftCard(host, draft) {
    if (!draft?.id || !isAdmin()) return;
    host.querySelectorAll('[data-moses-draft-id]').forEach(old => { if (old.dataset.mosesDraftId === draft.id) old.remove(); });
    const card = node('article', undefined, 'moses-office-card'); card.dataset.mosesDraftId = draft.id;
    card.append(node('strong', typeName(draft.document_type) + ' · Saved draft'));
    card.append(node('small', [draft.job_number ? 'Job #' + draft.job_number : '', draft.customer].filter(Boolean).join(' · ')));
    if (draft.summary) card.append(node('p', draft.summary));
    const missing = Array.isArray(draft.missing_fields) ? draft.missing_fields : [];
    card.append(node('small', missing.length ? missing.length + ' details to review' : 'Ready for your document review'));
    const actions = node('div', undefined, 'moses-office-actions');
    actions.append(button('Review draft', () => document.dispatchEvent(new CustomEvent('moses-center-drafts',{detail:{officeDraft:draft.id}})), true));
    card.append(actions); host.append(card);
  }
  function amount(value) { return value === null || value === undefined || value === '' ? 'Needs review' : Number(value).toLocaleString('en-US',{style:'currency',currency:'USD'}); }
  async function openDraft(id, host=null, refresh=null) {
    const view = host ? {content:host,close:()=>host.replaceChildren()} : dialog('Moses · Document draft');
    const loading = status(view.content, 'Loading saved draft…');
    try {
      const result = await api('/document-drafts/' + encodeURIComponent(id));
      if (!view.content.isConnected) return;
      loading.remove();
      const draft = result.draft;
      if (!draft?.id || draft.state !== 'draft') throw Error('This working draft is no longer active.');
      const editor = draft.editor || {};
      view.content.append(node('h3',typeName(draft.document_type)), node('p',[draft.job_number ? 'Job #' + draft.job_number : '', draft.customer].filter(Boolean).join(' · ')));
      status(view.content, 'Saved working draft · No document number assigned · Nothing sent');
      const work = node('div', editor.work || editor.work_description || editor.description || draft.summary || '', 'moses-office-scope');
      view.content.append(work);
      const rows = Array.isArray(editor.items) ? editor.items : (Array.isArray(editor.line_items) ? editor.line_items : []);
      if (rows.length) {
        const scroll = node('div', undefined, 'moses-office-table-scroll'), table = node('table');
        const header = node('tr'); ['Item','Quantity','Rate'].forEach(text => header.append(node('th',text)));
        const thead = node('thead'); thead.append(header); table.append(thead);
        const body = node('tbody');
        for (const line of rows) {
          const row = node('tr');
          row.append(node('td',[line.code || line.item || '', line.description || ''].filter(Boolean).join(' · ')), node('td',line.qty ?? line.quantity ?? 'Needs review'), node('td',amount(line.rate)));
          body.append(row);
        }
        table.append(body); scroll.append(table); view.content.append(scroll);
      }
      if (draft.missing_fields?.length) {
        const section = node('section',undefined,'moses-office-review'); section.append(node('strong','Still needed'));
        const list = node('ul'); draft.missing_fields.forEach(item => list.append(node('li',item))); section.append(list); view.content.append(section);
      }
      for (const suggestion of draft.recommendations || []) {
        status(view.content, (suggestion.suggested_value ? 'Suggested ' + suggestion.field.replaceAll('_',' ') + ': ' + suggestion.suggested_value + '. ' : '') + suggestion.reason);
      }
      const actions = node('div',undefined,'moses-office-actions');
      if(host && ['estimate','invoice'].includes(draft.document_type)){
        const key=draft.document_type==='invoice'?'completed_work':'scope';
        const label=node('label',key==='scope'?'Proposed work':'Completed work'), input=node('textarea');input.className='input';
        input.value=draft.details?.[key] || '';input.placeholder='Enter revised wording';label.append(input);work.after(label);
        actions.append(button('Save scope',async event=>{
          const save=event.currentTarget;save.disabled=true;
          try{
            await api('/document-drafts/'+encodeURIComponent(id),{method:'PATCH',headers:{'Content-Type':'application/json'},body:JSON.stringify({version:draft.version,details:{[key]:input.value}})});
            host.replaceChildren();await openDraft(id,host,refresh);status(host,'Scope saved.');
          }catch(e){status(host,e.message,true);save.disabled=false;}
        }));
      }
      actions.append(button('Open generator',async event => {
          const control = event.currentTarget; control.disabled = true;
          try {
            const packet = await api('/document-drafts/' + encodeURIComponent(id) + '/handoff');
            if (!packet.verified || packet.draft_id !== id) throw Error('Draft handoff could not be verified.');
            if (packet.document_type === 'purchase_order') await bridge.openPO(packet);
            else await bridge.openDocument(packet);
            view.close();
          } catch (error) { status(view.content,error.message,true); control.disabled = false; }
        },true), button('Archive draft',async event => {
          if (!confirm('Archive this working draft? Existing jobs, estimates, invoices and purchase orders are retained.')) return;
          const control=event.currentTarget; control.disabled=true;
          try { await api('/document-drafts/' + encodeURIComponent(id) + '/archive',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({version:draft.version})}); view.close(); if(refresh)await refresh();else openSavedWork(); }
          catch(error) { status(view.content,error.message,true); control.disabled=false; }
        }));
      if(host)actions.append(button('Close review',refresh));
      view.content.append(actions);
    } catch (error) { loading.remove(); status(view.content,error.message,true); }
  }
  async function openSavedWork() {
    const view = dialog('Moses · Saved work');
    status(view.content,'Drafts and work plans stay available after you close Moses.');
    const loading=status(view.content,'Loading…');
    try {
      const result=await api('/document-drafts');
      if (!view.content.isConnected) return;
      loading.remove();
      const host=node('div',undefined,'moses-office-list'); view.content.append(node('h3','Document drafts'),host);
      for (const draft of result.items || []) appendDraftCard(host,draft);
      if (!result.items?.length) status(host,'No active document drafts. Tell Moses which job and what you need prepared.');
      if (result.count > result.items.length) status(host,'Showing the most recent ' + result.items.length + ' of ' + result.count + ' active drafts.');
      const sections = await Promise.allSettled([api('/work-plans'),api('/job-proposals')]);
      if (!view.content.isConnected) return;
      view.content.append(node('h3','Work plans'));
      if (sections[0].status === 'fulfilled') {
        const plans = sections[0].value.items || [];
        if (!plans.length) status(view.content,'No saved work plans. Ask Moses to organize a multi-step office task.');
        plans.forEach(plan => appendWorkPlan(view.content,plan));
      } else status(view.content,'Work plans could not be loaded: ' + sections[0].reason.message,true);
      view.content.append(node('h3','Job changes awaiting review'));
      if (sections[1].status === 'fulfilled') {
        const proposals=sections[1].value.proposals || [];
        if (!proposals.length) status(view.content,'No pending job changes.');
        proposals.forEach(proposal => appendJobProposal(view.content,proposal));
      } else status(view.content,'Job change reviews could not be loaded: ' + sections[1].reason.message,true);
    } catch(error) { loading.remove(); status(view.content,error.message,true); }
  }
  function appendWorkPlan(host,plan) {
    if (!plan?.id || !isAdmin()) return;
    host.querySelectorAll('[data-moses-plan-id]').forEach(old => { if (old.dataset.mosesPlanId === plan.id) old.remove(); });
    const card=node('article',undefined,'moses-office-card'); card.dataset.mosesPlanId=plan.id;
    card.append(node('strong',plan.title || 'Saved office work plan'));
    card.append(node('small',(plan.steps?.length || 0) + ' steps · Progress follows saved records and approval receipts'));
    const actions=node('div',undefined,'moses-office-actions');
    actions.append(button('Review plan',()=>openPlan(plan.id)));
    card.append(actions); host.append(card);
  }
  async function openPlan(id) {
    const view=dialog('Moses · Office work plan'), loading=status(view.content,'Loading saved progress…');
    try {
      const result=await api('/work-plans/'+encodeURIComponent(id));
      if (!view.content.isConnected) return;
      loading.remove(); const plan=result.plan;
      if (!plan?.id) throw Error('Saved plan could not be verified.');
      view.content.append(node('h3',plan.title));
      for (const [index,step] of (plan.steps||[]).entries()) {
        const row=node('article',undefined,'moses-office-card');
        row.append(node('strong',(index+1)+'. '+step.title),node('small',String(step.status||'needs_review').replaceAll('_',' ')));
        if (step.result?.note) row.append(node('p',step.result.note));
        if (step.result?.kind==='document_draft' && step.result.state!=='filed' && step.result.verified) row.append(button('Review linked draft',()=>openDraft(step.result.id)));
        if (step.result?.kind==='job_update' && step.result.verified) row.append(button('Review job change',()=>openJobProposal(step.result.id)));
        view.content.append(row);
      }
      status(view.content,'This plan keeps your progress. It does not start an unattended background job or send reminders automatically.');

    } catch(error) { loading.remove();status(view.content,error.message,true); }
  }
  function appendJobProposal(host,proposal) {
    if (!proposal?.id || !isAdmin()) return;
    host.querySelectorAll('[data-moses-job-proposal-id]').forEach(old=>{if(old.dataset.mosesJobProposalId===proposal.id)old.remove();});
    const card=node('article',undefined,'moses-office-card');card.dataset.mosesJobProposalId=proposal.id;
    card.append(node('strong','Job change · '+(proposal.state==='pending'?'Awaiting approval':String(proposal.state||'Needs review').replaceAll('_',' '))),node('small',[proposal.job_number?'Job #'+proposal.job_number:'',proposal.customer].filter(Boolean).join(' · ')));
    card.append(button('Review changes',()=>openJobProposal(proposal.id),true));host.append(card);
  }
  function changeValue(value,proposal) {
    const names=new Map((proposal.staff||[]).map(person=>[person.id,person.name]));
    if (Array.isArray(value)) return value.map(item=>names.get(item)||String(item)).join(', ')||'None';
    if (value===null || value===undefined || value==='') return 'Not set';
    if (typeof value==='boolean') return value?'Yes':'No';
    return names.get(value)||String(value);
  }
  async function openJobProposal(id) {
    const view=dialog('Moses · Review job changes'),loading=status(view.content,'Reading the saved proposal…');
    try {
      const result=await api('/job-proposals/'+encodeURIComponent(id));
      if (!view.content.isConnected) return;
      loading.remove(); const proposal=result.proposal;
      if (!proposal?.id) throw Error('Job proposal could not be verified.');
      view.content.append(node('h3',[proposal.job_number?'Job #'+proposal.job_number:'Saved job',proposal.customer].filter(Boolean).join(' · ')));
      status(view.content,proposal.state==='pending'?'Review the exact changes below. Approving applies them to the saved ticket.':'Saved action status: '+String(proposal.state).replaceAll('_',' '));
      const scroll=node('div',undefined,'moses-office-table-scroll'),table=node('table',undefined,'moses-office-change-table'),head=node('tr');
      ['Field','Current at preparation','Proposed'].forEach(text=>head.append(node('th',text)));const thead=node('thead');thead.append(head);table.append(thead);
      const body=node('tbody');
      const labels={date:'Calendar date',scheduled_date:'Scheduled date',scheduled_time:'Time (Pacific)',assigned_employee_ids:'Assigned staff',assigned_lead_id:'Lead technician',assignment_tentative:'Tentative assignment',job_notes:'Job notes',office_notes:'Office notes',status:'Job status'};
      for(const change of proposal.diff||[]){const row=node('tr');row.append(node('td',labels[change.field]||change.field.replaceAll('_',' ')),node('td',changeValue(change.before,proposal)),node('td',changeValue(change.after,proposal)));body.append(row);}
      table.append(body);scroll.append(table);view.content.append(scroll);
      for(const effect of proposal.side_effects||[])status(view.content,typeof effect==='string'?effect:JSON.stringify(effect));
      status(view.content,'Customer notifications are a separate review and send step.');
      if(proposal.state==='pending'){
        const actions=node('div',undefined,'moses-office-actions');
        const decide=async approve=>{
          [...actions.querySelectorAll('button')].forEach(control=>{control.disabled=true;});
          try{
            const receipt=await api('/job-proposals/'+encodeURIComponent(id)+'/decide',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({version:proposal.version,approve})});
            if(approve && receipt.executed!==true)throw Error('The job update was not confirmed. Refresh its saved status.');
            if(!approve && receipt.state!=='rejected')throw Error('The decision was not confirmed. Refresh its saved status.');
            actions.replaceChildren(button('Close',view.close));
            status(view.content,approve?'Saved job changes confirmed. No customer notification was sent.':'Proposal rejected. The job was not changed.');
          }catch(error){status(view.content,error.message+' Review the saved status before trying again.',true);actions.replaceChildren(button('Refresh saved status',()=>openJobProposal(id)));}
        };
        actions.append(button('Reject',()=>decide(false)),button('Approve these changes',()=>decide(true),true));view.content.append(actions);
      }
    }catch(error){loading.remove();status(view.content,error.message,true);}
  }
  let scheduled=false;
  new MutationObserver(records => {
    if(records.some(record=>record.type==='attributes' && record.target===document.body && record.attributeName==='data-platform' && record.oldValue!==document.body.dataset.platform)){
      workspaceEpoch+=1;ticket=null;document.querySelector('.moses-office-overlay')?.remove();
    }
    if (scheduled) return; scheduled=true; requestAnimationFrame(() => { scheduled=false; syncContext(); });
  }).observe(document.body,{childList:true,subtree:true,attributes:true,attributeOldValue:true,attributeFilter:['data-platform','hidden']});
  window.MosesOffice613={attach,markTicket,markPurchase,jobContext,taskJobContext,quickJobContext,scopeToken,canUseOfficePanel:()=>isPds()&&['office','office_admin'].includes(bridge.role?.()),appendDraftCard,appendWorkPlan,appendJobProposal,openDraft,openPlan,openJobProposal,openSavedWork,isAdmin,api,node,button,status,dialog};
}());
