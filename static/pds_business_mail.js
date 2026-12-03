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
  function mount(host,fetchJSON,back,requestedId){
    const root=element('div','','pds-mail');
    host.replaceChildren(root);
    root.innerHTML=`<header><h2>Business email</h2><div class="mail-actions"><button type="button" class="btn mail-mobile" data-jump>View activity</button><button type="button" class="btn" data-back>← Business Hub</button></div></header>
      <div class="mail-grid"><section class="card mail-compose">
      <div class="mail-heading"><h3 data-title>Draft email</h3><button class="btn" type="button" data-new>New email</button></div><p data-state hidden></p>
      <p class="hint mail-sender" data-sender></p>
      <fieldset data-fields>
      <label>Customer<select class="input" data-customer><option value="">Choose a customer (optional)</option></select></label>
      <p class="hint" data-customer-status role="status"></p>
      <div class="mail-context" data-context hidden>
        <label>Contact<select class="input" data-contact></select></label>
        <div class="mail-actions"><button type="button" class="btn" data-contact-to>Add recipient</button><button type="button" class="btn" data-contact-cc>Add CC</button></div>
        <label>Service or billing address<select class="input" data-site></select></label>
        <div class="mail-actions"><button type="button" class="btn" data-site-add>Add address to message</button></div>
      </div>
      <section class="mail-assist" aria-label="Moses draft assistant">
        <label>Draft with Moses<textarea class="input" data-instruction rows="2" maxlength="2000" placeholder="Ask for a loading dock access code before Friday’s repair."></textarea></label>
        <button class="btn" type="button" data-assist>Preview suggestion</button>
        <div data-suggestion class="mail-suggestion" hidden><h4>Suggested email</h4><strong data-suggest-subject></strong><p class="mail-body" data-suggest-body></p>
        <div class="mail-actions"><button type="button" class="btn btn-orange" data-apply>Use in draft</button><button type="button" class="btn" data-discard>Dismiss</button></div></div>
        <p class="hint" data-assist-status role="status"></p>
      </section>
      <label>Start with<select class="input" data-template><option value="blank">Blank message</option><option value="rfq">Supplier quote request</option><option value="availability">Availability &amp; lead time</option><option value="followup">Follow-up</option></select></label>
      <label>To<input class="input" data-to placeholder="Name or email address" autocomplete="off"></label><div data-to-list></div>
      <label>CC<input class="input" data-cc placeholder="Optional · separate addresses with semicolons" autocomplete="off"></label><div data-cc-list></div>
      <label>Subject<input class="input" data-subject maxlength="180"></label>
      <label>Message<textarea class="input" data-body rows="9" maxlength="12000"></textarea></label>
      <div class="mail-attachments"><label class="mail-upload"><span aria-hidden="true">📎</span> Attach files<input data-file type="file" multiple accept=".pdf,.png,.jpg,.jpeg,.webp"></label><div data-files></div></div>
      <footer><button class="btn" type="button" data-save>Save draft</button><button class="btn btn-orange" type="button" data-review>Review email</button></footer>
      </fieldset><div data-preview hidden></div><p class="hint" data-status role="status" aria-live="polite"></p></section>
      <aside class="mail-side"><section class="card">
        <div class="mail-heading"><h3 tabindex="-1" data-activity-title>Email activity</h3><button type="button" class="btn mail-mobile" data-return>Compose</button></div>
        <form data-filters><div class="mail-range"><label>From<input class="input" type="date" required data-start></label><label>Through<input class="input" type="date" required data-end></label></div>
        <div class="mail-actions"><button type="submit" class="btn">Show activity</button></div></form>
        <p data-activity-status class="hint" role="status"></p><div data-activity class="mail-stream"></div>
      </section><section class="card"><h3>My drafts and messages</h3><div data-history></div></section></aside></div>`;
    const q=k=>root.querySelector('[data-'+k+']');
    let id='',version=0,files=[],directory=[],settings={},dirty=false,busy=false,review=null;
    let customers=[],suggestion=null,activityRequest=0;
    const status=s=>{q('status').textContent=s;};
    q('jump').onclick=()=>q('activity-title').focus();q('return').onclick=()=>q('new').focus();
    const option=(value,label)=>new Option(label,value);
    const selectedCustomer=()=>customers.find(row=>row.id===q('customer').value);
    function clearSuggestion(){
      suggestion=null;q('suggestion').hidden=true;q('assist-status').textContent='';
    }
    function updateCustomer(){
      const customer=selectedCustomer();q('context').hidden=!customer;clearSuggestion();
      if(!customer)return;
      const contacts=customer.contacts||[],sites=customer.addresses||[];
      q('contact').replaceChildren(option('',contacts.length?'Select a contact':'No saved email contacts'));
      for(const contact of contacts)q('contact').append(option(contact.email,[contact.name,contact.email].filter(Boolean).join(' · ')));
      q('site').replaceChildren(option('',sites.length?'Select an address':'No saved addresses'));
      for(const address of sites)q('site').append(option(address,address));
      q('contact').disabled=!contacts.length;q('site').disabled=!sites.length;
      q('contact-to').disabled=true;q('contact-cc').disabled=true;q('site-add').disabled=true;
    }
    q('customer').onchange=updateCustomer;
    q('contact').onchange=()=>{q('contact-to').disabled=q('contact-cc').disabled=!q('contact').value;};
    q('site').onchange=()=>{q('site-add').disabled=!q('site').value;};
    for(const field of ['to','cc'])q('contact-'+field).onclick=()=>{
      const input=q(field),email=q('contact').value;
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
      clearSuggestion();
      const instruction=q('instruction').value.trim();
      if(!instruction){q('assist-status').textContent='Describe the email you want to write.';return;}
      q('assist-status').textContent='Preparing a suggestion…';
      try{
        const result=await fetchJSON(api+'/compose-assist',json('POST',{instruction,customer_id:q('customer').value}));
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
        wrap.append(button('Remove',()=>{files=files.filter(f=>f.id!==item.id);dirty=true;renderFiles();}));
        q('files').append(wrap);
      }
    }
    function render(row){
      if(!row||id!==row.id){
        q('customer').value='';q('instruction').value='';updateCustomer();
      }
      id=row?.id||crypto.randomUUID().replaceAll('-','');version=row?.version||0;files=row?.attachments||[];
      q('to').value=(row?.to||[]).join('; ');q('cc').value=(row?.cc||[]).join('; ');
      q('subject').value=row?.subject||'';q('body').value=row?.body||'';q('template').value='blank';q('file').value='';
      q('to-list').replaceChildren();q('cc-list').replaceChildren();renderFiles();dirty=false;review=null;
      q('sender').textContent='From '+(row?.from||settings.from||'PDS sender not configured')+' · Replies to '+(row?.reply_to||settings.reply_to||'PDS reception');
      if(row&&row.status!=='draft'){status('');showPreview(row,false);return;}
      q('title').textContent='Draft email';q('state').hidden=true;q('fields').hidden=false;q('preview').hidden=true;
      status('');
    }
    function showPreview(row,canSend){
      review=row;q('fields').hidden=true;const p=q('preview');p.hidden=false;p.replaceChildren();
      q('title').textContent=canSend?'Review email':'Email details';q('state').hidden=canSend;q('state').textContent=states[row.status]||row.status;
      for(const [name,value] of [['To',row.to.join('; ')],['CC',row.cc.join('; ')],['Subject',row.subject],['Attachments',row.attachments.map(f=>f.filename).join(', ')]]){
        if(!value)continue;const line=element('div','','mail-meta');line.append(element('strong',name),element('span',value));p.append(line);
      }
      p.append(element('p',row.body,'mail-body'));
      if(canSend){
        const bar=element('footer','');bar.append(button('Edit message',()=>render(row)),button('Send email',()=>run(async()=>{
          const result=await fetchJSON(api+'/'+id+'/send',json('POST',{version:review.version,approve:true}));
          render(result);status('Submitted to Resend.');await Promise.all([refreshList(),refreshActivity()]);
        }),'btn btn-orange'));p.append(bar);
      }
      if(row.status==='submitted'){
        p.append(button('Draft follow-up',()=>{
          render(null);q('to').value=row.to.join('; ');q('cc').value=row.cc.join('; ');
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
      const row=await fetchJSON(api+'/'+id,json('PUT',{version,to:q('to').value,cc:q('cc').value,subject:q('subject').value,body:q('body').value,attachment_ids:files.map(f=>f.id)}));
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
      for(const [label,value] of [['To',row.to],['CC',row.cc],['Reference',row.reference],['Provider ID',row.provider_id]]){
        if(!value)continue;
        const line=element('div','','mail-meta');line.append(element('strong',label),element('span',value));detail.append(line);
      }
      detail.append(element('p',row.body||'Message text was not recorded.','mail-body'));
      ticket.append(summary,detail);q('activity').append(ticket);
    }
    async function refreshActivity(){
      const sequence=++activityRequest,start=q('start').value,end=q('end').value;
      const note=q('activity-status'),feed=q('activity');
      feed.replaceChildren();feed.removeAttribute('aria-busy');
      if(!start||!end||end<start){note.textContent='Choose an end date on or after the start date.';return;}
      note.textContent='Loading email activity…';feed.setAttribute('aria-busy','true');
      try{
        const rows=(await fetchJSON(api+'/activity?'+new URLSearchParams({start,end}))).items;
        if(sequence!==activityRequest)return;
        for(const row of rows)addTicket(row);
        note.textContent=rows.length?rows.length+' '+(rows.length===1?'message':'messages'):'No email activity in this period.';
      }catch(e){if(sequence===activityRequest)note.textContent=e.message||String(e);}
      finally{if(sequence===activityRequest)feed.removeAttribute('aria-busy');}
    }
    q('filters').onsubmit=e=>{e.preventDefault();void refreshActivity();};
    const leave=()=>!dirty||window.confirm('Leave without saving these edits?');
    for(const field of ['to','cc']){
      const input=q(field),list=q(field+'-list');
      function suggest(){
        const tokens=input.value.split(/[;,]/);const term=tokens.pop().trim().toLowerCase();list.replaceChildren();
        if(!term)return;
        const rows=directory.filter(r=>[r.name,r.email,r.company].some(v=>String(v||'').toLowerCase().includes(term))).slice(0,8);
        for(const r of rows){
          const b=button(r.name+' · '+r.kind+' · '+r.email,()=>{
            input.value=[...tokens.map(s=>s.trim()).filter(Boolean),r.email].join('; ')+'; ';dirty=true;list.replaceChildren();input.focus();
          },'mail-choice');list.append(b);
        }
      }
      input.oninput=suggest;input.onfocus=suggest;
      input.onkeydown=e=>{if(e.key==='Escape')list.replaceChildren();if(e.key==='ArrowDown'&&list.firstChild){e.preventDefault();list.firstChild.focus();}};
      list.onfocusout=e=>{if(!list.contains(e.relatedTarget)&&e.relatedTarget!==input)list.replaceChildren();};
      input.onblur=e=>{if(!list.contains(e.relatedTarget))list.replaceChildren();};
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
    q('save').onclick=()=>run(async()=>{await save();status('Draft saved.');await refreshList();});
    q('review').onclick=()=>run(async()=>{
      if(!q('to').value.trim()||!q('subject').value.trim()||!q('body').value.trim())throw Error('Add a recipient, subject and message to review this email.');
      const row=await save();showPreview(row,true);await refreshList();
    });
    q('new').onclick=()=>{if(leave())render(null);};q('back').onclick=()=>{if(leave())back();};
    render(null);
    void refreshActivity();
    void run(async()=>{
      const [,,customersReady]=await Promise.allSettled([
        refreshList().then(async()=>render(requestedId?await fetchJSON(api+'/'+requestedId):null)).catch(e=>status(e.message||String(e))),
        fetchJSON(api+'/directory').then(data=>{directory=data.items;}).catch(()=>{q('to').placeholder='Email address';}),
        fetchJSON(api+'/customers').then(data=>{
          customers=data.items;
          for(const row of customers)q('customer').append(option(row.id,row.name));
        })
      ]);
      if(customersReady.status==='rejected')q('customer-status').textContent='Customer directory unavailable. You can still enter an email address.';
    });
  }
  window.PdsBusinessMail={mount};
})();
