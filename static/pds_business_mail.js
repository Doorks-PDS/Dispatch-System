(() => {
  'use strict';
  const api='/pds-business-mail';
  const templates={
    blank:['',''],
    rfq:['Request for quotation','Hello,\n\nCould you please provide a quote for the following items?\n\n\nPlease include pricing, availability and lead time.\n\nThank you,\nPriority Door Systems'],
    availability:['Availability and lead time','Hello,\n\nCould you please confirm availability and lead time for the following items?\n\n\nThank you,\nPriority Door Systems'],
    followup:['Following up','Hello,\n\nI’m following up on our earlier request.\n\n\nThank you,\nPriority Door Systems']
  };
  const states={draft:'Draft',submitted:'Submitted to Resend',needs_review:'Check provider status'};
  const json=(method,data)=>({method,headers:{'Content-Type':'application/json'},body:JSON.stringify(data)});
  const element=(tag,txt,cls='')=>{const n=document.createElement(tag);n.textContent=txt;n.className=cls;return n;};
  const button=(text,click,cls='btn')=>{const b=element('button',text,cls);b.type='button';b.onclick=click;return b;};
  // Render a page of matches at a time. Scrolling and keyboard navigation can reach every entry.
  function searchableList(input, list, {choices, query, choose, edit, hasSelection}) {
    const pageSize=48;
    let matches=[], rendered=0, active=-1;
    list.id='mail-options-'+crypto.randomUUID();
    list.classList.add('mail-options'); list.hidden=true;
    list.setAttribute('role','listbox');
    list.setAttribute('aria-label',input.getAttribute('aria-label')+' suggestions');
    input.setAttribute('role','combobox'); input.setAttribute('aria-autocomplete','list');
    input.setAttribute('aria-controls',list.id); input.setAttribute('aria-expanded','false');
    function close() {
      list.hidden=true; list.replaceChildren(); matches=[]; rendered=0; active=-1;
      input.setAttribute('aria-expanded','false'); input.removeAttribute('aria-activedescendant');
    }
    function pick(index) {
      if (!matches[index]) return;
      choose(matches[index]); close();
      if (hasSelection?.()) input.select();
    }
    function append() {
      const end=Math.min(rendered+pageSize,matches.length);
      const fragment=document.createDocumentFragment();
      while (rendered<end) {
        const index=rendered++, row=matches[index];
        const item=button(row.label,event=>{event.preventDefault();pick(index);},'mail-choice');
        item.id=list.id+'-'+index; item.tabIndex=-1; item.setAttribute('role','option');
        item.setAttribute('aria-selected','false');
        item.onpointerdown=e=>{if(e.button===0)e.preventDefault();};
        fragment.append(item);
      }
      list.append(fragment);
    }
    function open() {
      const fold=value=>String(value||'').normalize('NFD').replace(/[\u0300-\u036f]/g,'').toLowerCase();
      const terms=fold(query()).trim().split(/\s+/).filter(Boolean);
      matches=choices().filter(row=>terms.every(t=>fold(row.label+' '+(row.search||'')).includes(t)));
      rendered=0; active=-1; list.replaceChildren(); list.scrollTop=0;
      input.removeAttribute('aria-activedescendant');
      append();
      if (!matches.length) list.append(element('span','No matches','mail-empty'));
      list.hidden=false; input.setAttribute('aria-expanded','true');
    }
    list.onscroll=()=>{if(!list.hidden && list.scrollTop+list.clientHeight>=list.scrollHeight-12 && rendered<matches.length)append();};
    input.onfocus=()=>{open(); if(hasSelection?.())input.select();};
    input.onclick=()=>{if(list.hidden)open(); if(hasSelection?.())input.select();};
    input.oninput=()=>{edit?.(); open();};
    input.onblur=close;
    input.onkeydown=e=>{
      if(e.key==='Escape' && !list.hidden){e.preventDefault();close();return;}
      if(e.key==='Enter' && !list.hidden && matches.length){e.preventDefault();pick(Math.max(0,active));return;}
      if(!['ArrowDown','ArrowUp'].includes(e.key))return;
      e.preventDefault(); if(list.hidden)open(); if(!matches.length)return;
      list.children[active]?.setAttribute('aria-selected','false');
      active=Math.max(0, Math.min(matches.length-1, active+(e.key==='ArrowDown'?1:-1)));
      if(active>=rendered)append();
      const current=list.children[active];
      current.setAttribute('aria-selected','true'); input.setAttribute('aria-activedescendant',current.id);
      current.scrollIntoView({block:'nearest'});
    };
    return {close,refresh:()=>{if(document.activeElement===input)open();}};
  }
  function mount(host,fetchJSON,back,requestedId,voiceRecording,openAccounting){
    const root=element('div','','pds-mail');
    host.replaceChildren(root);
    root.innerHTML=`<header><h2>Business email</h2><div class="mail-actions"><button type="button" class="btn mail-mobile" data-jump>View activity</button><button type="button" class="btn" data-back>← Business Hub</button></div></header>
      <div class="mail-grid"><section class="card mail-compose">
      <div class="mail-heading"><h3 data-title>Draft email</h3><button class="btn" type="button" data-new>New email</button></div><p data-state hidden></p>
      <p class="hint mail-sender" data-sender></p><p class="hint" data-reminder-note hidden></p>
      <button class="btn" type="button" data-reminder-refresh hidden>Refresh reminder</button>
      <fieldset data-fields>
      <div class="mail-picker"><label>Customer<input class="input" data-customer aria-label="Customer" autocomplete="off" placeholder="Search customers"></label><div data-companies></div></div>
      <p class="hint" data-customer-status role="status"></p>
      <div class="mail-context" data-context hidden>
        <div class="mail-picker"><label>Contact<input class="input" data-contact aria-label="Contact" autocomplete="off" placeholder="Search names or email addresses"></label><div data-contacts></div></div>
        <div class="mail-actions"><button type="button" class="btn" data-contact-to>Add recipient</button><button type="button" class="btn" data-contact-cc>Add CC</button></div>
        <label>Service or billing address<select class="input" data-site></select></label>
        <div class="mail-actions"><button type="button" class="btn" data-site-add>Add address to message</button></div>
      </div>
      <section class="mail-assist" aria-label="Moses draft assistant">
        <label>Draft with Moses<textarea class="input" data-instruction rows="2" maxlength="2000" placeholder="Ask for a loading dock access code before Friday’s repair."></textarea></label>
        <div class="mail-actions" data-voice><button type="button" class="btn" data-mic>Dictate instructions</button><span class="hint" role="status" data-mic-status></span></div>
        <button class="btn" type="button" data-assist>Preview suggestion</button>
        <div data-suggestion class="mail-suggestion" hidden><h4>Suggested email</h4><strong data-suggest-subject></strong><p class="mail-body" data-suggest-body></p>
        <div class="mail-actions"><button type="button" class="btn btn-orange" data-apply>Use in draft</button><button type="button" class="btn" data-discard>Dismiss</button></div></div>
        <p class="hint" data-assist-status role="status"></p>
      </section>
      <label>Start with<select class="input" data-template><option value="blank">Blank message</option><option value="rfq">Supplier quote request</option><option value="availability">Availability &amp; lead time</option><option value="followup">Follow-up</option></select></label>
      <div class="mail-picker"><label>To<input class="input" data-to placeholder="Name or email address" aria-label="To" autocomplete="off"></label><div data-to-list></div></div>
      <div class="mail-picker"><label>CC<input class="input" data-cc placeholder="Optional · separate addresses with semicolons" aria-label="CC" autocomplete="off"></label><div data-cc-list></div></div>
      <label>Subject<input class="input" data-subject maxlength="180"></label>
      <label>Message<textarea class="input" data-body rows="9" maxlength="12000"></textarea></label>
      <div class="mail-attachments"><label class="mail-upload"><span aria-hidden="true">📎</span> Attach files<input data-file type="file" multiple accept=".pdf,.png,.jpg,.jpeg,.webp"></label><div data-files></div></div>
      <footer><button class="btn" type="button" data-save>Save draft</button><button class="btn btn-orange" type="button" data-review>Review email</button></footer>
      </fieldset><div data-preview hidden></div><p class="hint" data-status role="status" aria-live="polite"></p></section>
      <aside class="mail-side"><section class="card">
        <div class="mail-heading"><h3 tabindex="-1" data-activity-title>Email activity</h3><button type="button" class="btn mail-mobile" data-return>Compose</button></div>
        <form data-filters><div class="mail-range"><label>From<input class="input" type="date" required data-start></label><label>Through<input class="input" type="date" required data-end></label></div>
        <label>Search activity<input type="search" class="input" data-find placeholder="Subject, recipient, reference or message"></label>
        <div class="mail-extra-filters">
          <label>Sent by<select class="input" aria-label="Sent by" data-staff><option value="">All senders</option></select></label>
          <label>Delivery status<select class="input" aria-label="Delivery status" data-delivery><option value="">All statuses</option></select></label>
          <label>Email type<select class="input" aria-label="Email type" data-kind><option value="">All types</option></select></label>
        </div><div class="mail-actions"><button type="submit" class="btn">Show activity</button><button type="button" class="btn" data-clear>Reset filters</button></div></form>
        <p data-activity-status class="hint" role="status"></p><div data-activity class="mail-stream"></div>
      </section><section class="card"><h3>My drafts and messages</h3><div data-history></div></section></aside></div>`;
    const q=k=>root.querySelector('[data-'+k+']');
    let id='',version=0,files=[],settings={},dirty=false,busy=false,review=null;
    let suggestion=null,activityRequest=0,reminder=null;
    const voice=voiceRecording?.({button:q('mic'),textarea:q('instruction'),controls:q('voice'),status:q('mic-status'),
      allowWake:false,idleLabel:'Dictate instructions',readyLabel:'Review the instructions, then preview the suggestion.',
      active:()=>root.isConnected && !q('fields').hidden});
    if(!voice)q('voice').hidden=true;
    const status=s=>{q('status').textContent=s;};
    q('jump').onclick=()=>q('activity-title').focus();q('return').onclick=()=>q('new').focus();
    const option=(value,label)=>new Option(label,value);
    let customer=null, contact=null, contacts=[], companyChoices=[];
    function recipientChoices(entries) {
      const choices=new Map();
      for(const person of entries) {
        for(const address of String(person.email||'').split(/[;,]/).map(v=>v.trim()).filter(Boolean)) {
          const label=[person.name, address, person.company].filter(Boolean).join(' · ');
          const key=label.toLowerCase();
          if(!choices.has(key)) choices.set(key,{value:address,label});
        }
      }
      return [...choices.values()].sort((a,b)=>a.label.localeCompare(b.label));
    }
    function clearSuggestion(){
      suggestion=null;q('suggestion').hidden=true;q('assist-status').textContent='';
    }
    function updateContact(person) {
      contact=person;
      q('contact-to').disabled=q('contact-cc').disabled=!person;
    }
    const contactPicker=searchableList(q('contact'),q('contacts'),{
      choices:()=>contacts, hasSelection:()=>Boolean(contact), query:()=>contact?'':q('contact').value,
      choose:row=>{q('contact').value=row.label;updateContact(row);}, edit:()=>updateContact(null)
    });
    function updateCustomer(row) {
      customer=row; contactPicker.close(); q('contact').value=''; updateContact(null);
      q('context').hidden=!row; clearSuggestion();
      contacts=recipientChoices(row?.contacts||[]);
      const sites=row?.addresses||[];
      q('site').replaceChildren(option('',sites.length?'Select an address':'No saved addresses'));
      for(const address of sites)q('site').append(option(address,address));
      q('contact').disabled=!contacts.length;
      q('contact').placeholder=contacts.length?'Search names or email addresses':'No saved email contacts';
      q('site').disabled=!sites.length; q('site-add').disabled=true;
    }
    const customerPicker=searchableList(q('customer'),q('companies'),{
      choices:()=>companyChoices, hasSelection:()=>Boolean(customer), query:()=>customer?'':q('customer').value,
      choose:row=>{q('customer').value=row.record.name; updateCustomer(row.record);},
      edit:()=>{if(customer)updateCustomer(null);}
    });
    q('site').onchange=()=>{q('site-add').disabled=!q('site').value;};
    for(const field of ['to','cc'])q('contact-'+field).onclick=()=>{
      const input=q(field),email=contact?.value;
      if(!email)return;
      const values=input.value.split(/[;,]/).map(s=>s.trim()).filter(Boolean);
      if(email&&!values.some(v=>v.toLowerCase()===email.toLowerCase())){values.push(email);input.value=values.join('; ');dirty=true;}
      status(email+' is in '+(field==='to'?'To':'CC')+'.');
    };
    q('site-add').onclick=()=>{
      const body=q('body'),site=q('site').value;
      if(!site)return;
      body.value+=(body.value.trim()?'\n\n':'')+site;dirty=true;body.focus();
    };
    q('instruction').oninput=clearSuggestion;
    q('discard').onclick=clearSuggestion;
    q('assist').onclick=()=>run(async()=>{
      if(voice?.busy){q('assist-status').textContent='Finish dictating before requesting a draft.';return;}
      clearSuggestion();
      const instruction=q('instruction').value.trim();
      if(!instruction){q('assist-status').textContent='Describe the email you want to write.';return;}
      q('assist-status').textContent='Preparing a suggestion…';
      try{
        const result=await fetchJSON(api+'/compose-assist',json('POST',{instruction,customer_id:customer?.id||''}));
        if(typeof result.subject!=='string'||typeof result.body!=='string'||!result.subject.trim()||!result.body.trim())throw Error('Moses could not prepare this email. Try revising the request.');
        suggestion=result;q('suggest-subject').textContent=result.subject;q('suggest-body').textContent=result.body;
        q('suggestion').hidden=false;q('assist-status').textContent='Review the suggestion before using it in your draft.';
      }catch(e){q('assist-status').textContent=e.message||String(e);}
    });
    q('apply').onclick=()=>{
      if(!suggestion)return;
      if((q('subject').value||q('body').value)&&!window.confirm('Replace the current subject and message with this suggestion?'))return;
      q('subject').value=suggestion.subject;q('body').value=suggestion.body;dirty=true;
      clearSuggestion();q('assist-status').textContent='Suggestion applied. Review the recipients and message.';q('subject').focus();
    };
    function renderFiles(){
      q('files').replaceChildren();
      for(const item of files){
        const wrap=element('span',item.filename,'mail-file');
        if(reminder?.invoice_file!==item.id)wrap.append(button('Remove',()=>{files=files.filter(f=>f.id!==item.id);dirty=true;renderFiles();}));
        q('files').append(wrap);
      }
    }
    function render(row){
      if(!row||id!==row.id){
        voice?.reset();customerPicker.close(); q('customer').value='';q('instruction').value='';updateCustomer(null);
      }
      id=row?.id||crypto.randomUUID().replaceAll('-','');version=row?.version||0;files=row?.attachments||[];
      reminder=row?.invoice_reminder||null;
      q('cc').readOnly=!!reminder;q('contact-cc').hidden=!!reminder;
      q('reminder-refresh').hidden=q('reminder-note').hidden=!reminder||row.status!=='draft';
      q('reminder-note').textContent=reminder?[
        reminder.snapshot?.customer,
        reminder.snapshot?.last_contact==null?'Refresh this older reminder before sending.':'',
        !row.to.length?'Choose a recipient or enter a one-time invoice email.':'',
        'Only this reminder uses your To edits. Office copies are automatic.'
      ].filter(Boolean).join(' · '):'';
      q('to').value=(row?.to||[]).join('; ');q('cc').value=(row?.cc||[]).join('; ');
      q('subject').value=row?.subject||'';q('body').value=row?.body||'';q('template').value=row?.supplier_request?'rfq':'blank';q('file').value='';
      q('to-list').replaceChildren();q('cc-list').replaceChildren();renderFiles();dirty=false;review=null;
      q('sender').textContent='From '+(row?.from||settings.from||'PDS sender not configured')+' · Replies to '+(row?.reply_to||settings.reply_to||'PDS reception');
      if(row&&row.status!=='draft'){status('');showPreview(row,false);return;}
      q('title').textContent='Draft email';q('state').hidden=true;q('fields').hidden=false;q('preview').hidden=true;
      status('');
    }
    function showPreview(row,canSend){
      voice?.reset();review=row;q('fields').hidden=true;const p=q('preview');p.hidden=false;p.replaceChildren();
      q('title').textContent=canSend?'Review email':'Email details';q('state').hidden=canSend;q('state').textContent=states[row.status]||row.status;
      for(const [name,value] of [['To',row.to.join('; ')],['CC',row.cc.join('; ')],['Subject',row.subject],['Attachments',row.attachments.map(f=>f.filename).join(', ')]]){
        if(!value)continue;const line=element('div','','mail-meta');line.append(element('strong',name),element('span',value));p.append(line);
      }
      p.append(element('p',row.body,'mail-body'));
      if(canSend){
        const bar=element('footer','');bar.append(button('Edit message',()=>render(row)),button('Send email',()=>run(async()=>{
          const result=await fetchJSON(api+'/'+id+'/send',json('POST',{version:review.version,approve:true}));
          render(result);status(result.history_warning||'Submitted to Resend.');
          const refresh=await Promise.allSettled([refreshList(),refreshActivity()]);
          if(refresh.some(r=>r.status==='rejected'))status('Submitted to Resend. Refresh to see updated history.');
        }),'btn btn-orange'));p.append(bar);
      }
      if(row.status==='submitted'){
        p.append(button('Draft follow-up',()=>{
          render(null);if(row.supplier_request)q('template').value='rfq';q('to').value=row.to.join('; ');q('cc').value=row.cc.join('; ');
          q('subject').value=(/^Re:/i.test(row.subject)?row.subject:'Re: '+row.subject).slice(0,180);
          q('body').value='Hello,\n\nI’m following up on '+row.subject+'. Could you send us an update?\n\nThank you,\nPriority Door Systems';
          dirty=true;q('body').focus();
        }));
      }
      if(row.status==='needs_review')status('Check the submission in Resend before attempting another send.');
    }
    async function run(work){
      if(busy)return;busy=true;root.setAttribute('aria-busy','true');q('fields').disabled=true;
      root.inert=true;
      try{await work();}catch(e){status(e.message||String(e));}finally{busy=false;root.inert=false;q('fields').disabled=false;root.removeAttribute('aria-busy');}
    }
    async function save(){
      const row=await fetchJSON(api+'/'+id,json('PUT',{version,supplier_request:q('template').value==='rfq',to:q('to').value,cc:q('cc').value,subject:q('subject').value,body:q('body').value,attachment_ids:files.map(f=>f.id)}));
      render(row);return row;
    }
    async function refreshList(){
      const data=await fetchJSON(api);settings=data.settings;const list=q('history');list.replaceChildren();
      if(!data.items.length)list.append(element('p','Your saved drafts and sent emails appear here.','hint'));
      for(const row of data.items){
        const b=button('',()=>run(async()=>{if(!leave())return;render(await fetchJSON(api+'/'+row.id));}),'mail-recent');
        b.append(element('strong',row.subject||'Untitled draft'),element('span',row.to.join('; ')||'No recipient'),element('small',states[row.status]));list.append(b);
      }
    }
    const businessZone='America/Los_Angeles';
    function businessDate(date){
      const fields=new Intl.DateTimeFormat('en-US',{timeZone:businessZone,year:'numeric',month:'2-digit',day:'2-digit'}).formatToParts(date);
      const part=type=>fields.find(f=>f.type===type).value;
      return [part('year'),part('month'),part('day')].join('-');
    }
    const today=businessDate(new Date());
    q('start').value=today.slice(0,7)+'-01';q('end').value=today;
    const titleCase=value=>String(value||'').replace(/[_-]+/g,' ').replace(/^./,c=>c.toUpperCase());
    function activityTime(raw){
      if(!raw)return 'Date unavailable';
      // SQLite stores its default timestamp in UTC without an offset.
      const value=/^\d{4}-\d\d-\d\d[ T]\d\d:\d\d:\d\d$/.test(raw)?raw.replace(' ','T')+'Z':raw;
      const date=new Date(value);
      return Number.isNaN(date.getTime())?raw:new Intl.DateTimeFormat('en-US',{timeZone:businessZone,month:'short',day:'numeric',year:'numeric',hour:'numeric',minute:'2-digit',timeZoneName:'short'}).format(date);
    }
    function addTicket(row){
      const ticket=element('details','','mail-ticket'),summary=element('summary','');
      const top=element('div','','mail-ticket-top');
      const badge=element('span',titleCase(row.status)||'Unknown','mail-badge');
      if(/deliver(?:ed|y confirmed)|opened|clicked/i.test(row.status))badge.dataset.tone='good';
      if(/bounc|fail|uncertain|review|error|complain/i.test(row.status))badge.dataset.tone='attention';
      top.append(element('small',titleCase(row.kind)||'Email'),badge);
      summary.append(top,element('strong',row.subject||row.reference||'Email activity'),element('span',row.to||'Recipient unavailable','mail-ticket-to'),element('time',activityTime(row.at)));
      const detail=element('div','','mail-ticket-detail');
      for(const [label,value] of [['Sent by',row.staff_name || 'Sender not recorded'],['From',row.sender],['To',row.to],['CC',row.cc],['Reference',row.reference],['Accounting',row.accounting_review],['Provider ID',row.provider_id]]){
        if(!value)continue;
        const line=element('div','','mail-meta');line.append(element('strong',label),element('span',value));detail.append(line);
      }
      if(openAccounting && row.accounting_review && row.accounting_number){
        detail.append(button('Open QuickBooks review',()=>openAccounting(row.kind,row.accounting_number)));
      }
      detail.append(element('p',row.body||'Message text was not recorded.','mail-body'));
      if(openAccounting && row.kind==='Invoice' && /^JS\d{5,}$/.test(row.doorks_invoice||row.accounting_number||row.reference||'')){
        const number=row.doorks_invoice||row.accounting_number||row.reference;
        const controls=element('div','','pds-reminder-controls');detail.prepend(controls);
        ticket.ontoggle=async()=>{
          if(!ticket.open)return;
          try{
            const r=await fetchJSON('/pds-quickbooks/desktop/reminder-invoices/'+encodeURIComponent(number));
            controls.replaceChildren();window.pdsInvoiceReminderControls(controls,fetchJSON,r);
          }catch(err){controls.textContent=err.message;}
        };
      }
      ticket.append(summary,detail);q('activity').append(ticket);
    }
    let periodRows = [], visibleCount = 40, periodLoaded = false;
    const senderKey = row => row.staff_id || '__unrecorded__';
    const deliveryGroup = row => /^delivered(?: to recipient server)?$/i.test(row.status) ? 'Delivered' : row.status;
    function updateChoices(key, label, values) {
      const select = q(key), selected = select.value, previousLabel = select.selectedOptions[0]?.textContent;
      const choices = new Map(values);
      if (selected && !choices.has(selected)) choices.set(selected,previousLabel);
      select.replaceChildren(option('',label));
      for (const [value,name] of [...choices].sort((a,b) => a[1].localeCompare(b[1]))) select.append(option(value,name));
      select.value = selected;
    }
    function displayActivity() {
      if (!periodLoaded) return;
      const terms = q('find').value.trim().toLowerCase().split(/\s+/).filter(Boolean);
      const selected = periodRows.filter(row => {
        if ((q('staff').value && senderKey(row) !== q('staff').value)
          || (q('kind').value && row.kind !== q('kind').value)
          || (q('delivery').value && deliveryGroup(row) !== q('delivery').value)) return false;
        const text = [row.subject,row.body,row.to,row.cc,row.reference,row.provider_id,row.staff_name,row.sender,row.kind,row.status].join(' ').toLowerCase();
        return terms.every(term => text.includes(term));
      });
      const feed = q('activity');
      feed.replaceChildren();
      for (const row of selected.slice(0,visibleCount)) addTicket(row);
      if (selected.length > visibleCount) {
        feed.append(button('Show more messages',() => {visibleCount += 40; displayActivity();}));
      }
      q('activity-status').textContent = selected.length ? selected.length+' '+(selected.length===1?'message':'messages')
        : periodRows.length ? 'No messages match these filters.' : 'No email activity in this period.';
    }
    function filterActivity() { visibleCount = 40; displayActivity(); }
    q('find').oninput = filterActivity;
    for (const key of ['staff','delivery','kind']) q(key).onchange = filterActivity;
    q('clear').onclick = () => {
      for (const key of ['find','staff','delivery','kind']) q(key).value = '';
      q('start').value=today.slice(0,7)+'-01'; q('end').value=today;
      void refreshActivity();
    };
    async function refreshActivity(){
      const sequence=++activityRequest,start=q('start').value,end=q('end').value;
      const note=q('activity-status'),feed=q('activity');
      periodLoaded=false; periodRows=[]; visibleCount=40;
      feed.replaceChildren();feed.removeAttribute('aria-busy');
      if(!start||!end||end<start){note.textContent='Choose an end date on or after the start date.';return;}
      note.textContent='Loading email activity…';feed.setAttribute('aria-busy','true');
      try{
        const rows=(await fetchJSON(api+'/activity?'+new URLSearchParams({start,end}))).items;
        if(sequence!==activityRequest)return;
        periodRows=rows;
        updateChoices('staff','All senders',rows.map(row=>[senderKey(row),row.staff_name || 'Sender not recorded']));
        updateChoices('delivery','All statuses',[...['Accepted by provider','Delivered'].map(v=>[v,v]),...rows.map(row=>[deliveryGroup(row),deliveryGroup(row)])]);
        updateChoices('kind','All types',rows.map(row=>[row.kind,row.kind]));
        periodLoaded=true; displayActivity();
      }catch(e){if(sequence===activityRequest)note.textContent=e.message||String(e);}
      finally{if(sequence===activityRequest)feed.removeAttribute('aria-busy');}
    }
    q('filters').onsubmit=e=>{e.preventDefault();void refreshActivity();};
    const leave=()=>!dirty||window.confirm('Leave without saving these edits?');
    let generalChoices=[];
    for (const field of ['to','cc']) {
      const input=q(field);
      function token() {
        const value=input.value, caret=input.selectionStart ?? value.length;
        const start=Math.max(value.lastIndexOf(';',caret-1),value.lastIndexOf(',',caret-1))+1;
        const next=value.slice(caret).search(/[;,]/);
        return {start,end:next<0?value.length:caret+next};
      }
      searchableList(input,q(field+'-list'),{
        choices:()=>input.readOnly?[]:customer?contacts:generalChoices,
        query:()=>{const {start,end}=token(); return input.value.slice(start,end);},
        choose:row=>{
          const {start,end}=token();
          const entries=(input.value.slice(0,start)+row.value+input.value.slice(end)).split(/[;,]/).map(v=>v.trim()).filter(Boolean);
          const seen=new Set();
          input.value=entries.filter(address=>{const key=address.toLowerCase();if(seen.has(key))return false;seen.add(key);return true;}).join('; ')+'; ';
          input.setSelectionRange(input.value.length,input.value.length);dirty=true;
        }
      });
    }
    for(const name of ['to','cc','subject','body'])q(name).addEventListener('input',()=>dirty=true);
    q('template').onchange=()=>{
      const old=[q('subject').value,q('body').value];
      if(old.some(Boolean)&&!window.confirm('Replace the subject and message with this template?')){q('template').value='blank';return;}
      [q('subject').value,q('body').value]=templates[q('template').value];dirty=true;q('body').focus();
    };
    q('file').onchange=()=>run(async()=>{
      const selected=Array.from(q('file').files);q('file').value='';
      if(files.length+selected.length>8)throw Error('Attach up to eight files.');
      for(const file of selected){
        if(file.size>4*1024*1024)throw Error('Choose a file up to 4 MB.');
        const form=new FormData();form.set('file',file);
        files.push(await fetchJSON(api+'/'+id+'/file',{method:'POST',body:form}));dirty=true;renderFiles();
      }
    });
    q('reminder-refresh').onclick=()=>run(async()=>{
      if(!reminder||!leave())return;
      const path='/pds-quickbooks/desktop/tracker/'+encodeURIComponent(reminder.number)+'/reminder-draft';
      try{
        const fresh=await fetchJSON(path,{method:'POST'});
        render(await fetchJSON(api+'/'+fresh.id));
        status('Fresh reminder ready for review. Your previous saved draft is in history.');
        await refreshList().catch(()=>{});
      }catch(err){
        q('reminder-note').textContent=err.message||'Check this invoice in Accounts Receivable.';
      }
    });
    q('save').onclick=()=>run(async()=>{await save();status('Draft saved.');await refreshList();});
    q('review').onclick=()=>run(async()=>{
      if(reminder&&reminder.snapshot?.last_contact==null){
        q('reminder-refresh').scrollIntoView({block:'center'});
        throw Error('Use Refresh reminder to check the latest invoice before sending.');
      }
      if(!q('to').value.trim()||!q('subject').value.trim()||!q('body').value.trim())throw Error('Add a recipient, subject and message to review this email.');
      const row=await save();showPreview(row,true);await refreshList();
    });
    q('new').onclick=()=>{if(leave())render(null);};q('back').onclick=()=>{if(leave())back();};
    render(null);
    void refreshActivity();
    void run(async()=>{
      const [,,customersReady]=await Promise.allSettled([
        refreshList().then(async()=>render(requestedId?await fetchJSON(api+'/'+requestedId):null)).catch(e=>status(e.message||String(e))),
        fetchJSON(api+'/directory').then(data=>{generalChoices=recipientChoices(data.items);}).catch(()=>{q('to').placeholder='Email address';}),
        fetchJSON(api+'/customers').then(data=>{
          const entries=data.items;
          const names=new Map();
          for(const row of entries)names.set(row.name,(names.get(row.name)||0)+1);
          companyChoices=entries.map(row=>({
            label:names.get(row.name)>1 ? [row.name,row.addresses?.[0] || row.id].join(' · ') : row.name,
            search:(row.addresses||[]).join(' '),record:row
          })).sort((a,b)=>a.label.localeCompare(b.label));
        })
      ]);
      if(customersReady.status==='rejected')q('customer-status').textContent='Customer directory unavailable. You can still enter an email address.';
    });
  }
  window.PdsBusinessMail={mount,searchableList};
})();
