// Presentation only. Routing, replies and document intake use the untouched message.
const pdsMailView=(()=>{
  const tokens=value=>String(value||'').replace(/\[(?:cid:[^\]\r\n]*|thread::[^\]\r\n]*::)\]/gi,'');
  const subject=row=>clean(row.subject).replace(/\s+/g,' ').trim()||'(No subject)';
  function promotional(url){
    return /(^|\.)(?:linkedin|facebook|instagram|youtube|twitter|tiktok|pinterest|x)\.com$/i.test(url.hostname)
      || /^(?:aka\.ms|go\.microsoft\.com)$/i.test(url.hostname) && /(?:outlook|o0ukef|aab9ysg)/i.test(url.pathname)
      || /(?:unsubscribe|email-preferences|manage-subscriptions|view-in-browser)/i.test(url.pathname+url.search);
  }
  const webLink=/<?(https?:\/\/[^\s<>"\]]+)>?/gi;
  function clean(value,preview=false){
    return tokens(value)
      .replace(/^[ \t]*(?:get outlook for (?:ios|android)|sent from my (?:iphone|ipad|android))\b[ \t]*(?:<?https?:\/\/[^\s<>]+>?|<>?)?/gim,'')
      .replace(webLink,(match,address)=>{
        if(preview)return '';
        try{if(promotional(new URL(address)))return '';}catch{}
        return match;
      })
      .replace(/^[ \t]*(?:_{4,}|-{5,}|<>|unsubscribe|view in browser|manage (?:email )?preferences)[ \t]*$/gim,'')
      .replace(/\n{3,}/g,'\n\n').trim();
  }
  function message(row){
    const raw=row.body||'';
    let body=raw.replace(/\r\n?/g,'\n').trim(),cover='';
    const marker=/^[ \t>]*(?:-+\s*(?:forwarded|original) message\s*-+|begin forwarded message:)[ \t]*$/im;
    const header=/^[ \t>]*From:[^\n]+/im;
    const divider=marker.exec(body),sender=header.exec(body);
    // A forward's first envelope introduces the customer's request. A reply's
    // original-message separator introduces history, even with a blank reply.
    const forward=!/^\s*re\s*:/i.test(row.subject||'') && (row.forwarded_by || /^\s*fwd?\s*:/i.test(row.subject||'')
      || (divider && /forwarded/i.test(divider[0])) || (sender && !clean(body.slice(0,sender.index))));
    if(forward && (sender||divider)){
      const start=sender && (!divider || sender.index<divider.index) ? sender : divider||sender;
      cover=clean(body.slice(0,start.index));
      body=body.slice(start.index+(start===divider?start[0].length:0)).trim();
      if(/^>\s*From:/i.test(body))body=body.replace(/^[ \t]*>[ \t]?/gm,'');
      body=body.replace(/^From:[^\n]*\n(?:(?:Sent|Date|To|Cc|Bcc|Subject|Reply-To|Message-ID):[^\n]*\n)*/i,'').trim();
    }
    const quote=/^[ \t]*(?:-{2,}\s*(?:original|forwarded) message\s*-{2,}|begin forwarded message:|On [^\n]+ wrote:|From:[^\n]*(?:@|(?=\n(?:Sent|Date|To|Subject):))|>)/im.exec(body);
    const latest=quote?body.slice(0,quote.index).trim():body;
    const text=clean(latest),quoted=quote?body.slice(quote.index):'';
    return {cover,text,quoted,showOriginal:subject(row)!==row.subject||body!==raw.trim()||text!==latest};
  }
  function excerpt(row,preferred,limit){
    // Older excerpts already stripped the URL, leaving stray angle brackets.
    let value=clean(preferred,true).replace(/[ <]+$/,'');
    if(row.channel!=='Phone' && (!value || /^\s*(?:get outlook for|sent from my )/i.test(preferred)
        || /^(?:from:|_{4,}|-{4,}|>|(?:fyi|please see below)[.! ]*$)/i.test(value)
        || (row.forwarded_by && value===subject(row)))){
      const {text,cover}=message(row);
      value=clean(text||cover,true);
    }
    value=value.replace(/\s+/g,' ').trim();
    if(value.toLowerCase()===subject(row).toLowerCase())return '';
    return value.length>limit?value.slice(0,limit-1).trimEnd()+'…':value;
  }
  return {subject,message,excerpt,promotional};
})();

// Keep the site and the work on the same card as the action on every ticket picker.
window.PdsTicketMatch=function(job,{open,label,select}={}){
  const el=(name,cls,text='')=>Object.assign(document.createElement(name),{className:cls,textContent:text});
  const card=el('article','moses-match'),lead=job.kind==='sales_lead';
  const type=lead?'Sales lead':'Job',title=type+' '+job.job_number;
  const address=job.address||'Jobsite missing';
  card.setAttribute('aria-label',title+' · '+address);
  const header=el('div','moses-match-heading');
  header.append(el('span',lead?'is-lead':'is-job',title));
  if(job.status&&job.status.toLowerCase()!==type.toLowerCase())header.append(el('span','',job.status));
  card.append(header,el('strong','moses-match-address',address));
  const line=(cls,values)=>{const text=values.filter(Boolean).join(' · ');if(text)card.append(el('div',cls,text))};
  line('moses-match-customer',[job.customer,job.contact!==job.customer&&job.contact]);
  if(job.description)card.append(el('div','moses-match-scope',job.description));
  const date=(value,local)=>{
    if(!value)return '';
    const d=new Date(local?value:value+'T12:00:00Z');
    return Number.isFinite(d.getTime())?d.toLocaleDateString('en-US',{month:'short',day:'numeric',year:'numeric',timeZone:'America/Los_Angeles'}):'';
  };
  const next=date(job.scheduled_date,false),created=date(job.created_at,true);
  const quotes=[...new Set([job.matched_estimate_number,job.sent_quote_number,job.estimate_number].filter(Boolean))];
  line('moses-match-meta',[next?'Next visit '+next:created&&'Created '+created,
    ...quotes.map(n=>'Estimate '+n),job.po_number&&'PO '+job.po_number,job.invoice_number&&'Invoice '+job.invoice_number]);
  if(job.reason)line('moses-match-reason',['Match · '+job.reason]);
  if(job.completed_reference)card.append(el('div','moses-acceptance-flag','Possibly already handled'));
  const actions=el('div','moses-match-actions');
  function action(text,fn,primary=false){
    const button=el('button',primary?'btn btn-orange':'btn',text);
    button.type='button';button.onclick=fn;
    button.setAttribute('aria-label',[text,job.job_number,job.customer,address].filter(Boolean).join(' · '));
    actions.append(button);
  }
  if(open)action('View ticket',()=>open(job.id));
  if(label&&select)action(label,select,true);
  if(actions.childElementCount)card.append(actions);
  return card;
};

window.pdsMosesCenter=async function(host,fetchJSON,tools){
  const base='/pds-moses-center', kinds=['Financial statement','Estimate approval','Estimate correspondence','Invoice correspondence','Invoice receipt confirmation','Purchase order correspondence','Customer purchase order','Service request','Estimate request','Question','Document request','Schedule inquiry','Job status inquiry','Work order correspondence','Large-scale bid','Signed agreement','Expense receipt','Supplier bill','Shipment','Order confirmation','Will-call pickup','Service concern','Payment inquiry','Spam'].sort((a,b)=>a.localeCompare(b));
  const el=(tag,text,cls)=>{const n=document.createElement(tag);if(text)n.textContent=text;if(cls)n.className=cls;return n;};
  const button=(label,fn,primary=false)=>{const b=el('button',label,primary?'btn btn-orange':'btn');b.type='button';b.onclick=fn;return b;};
  const post=(url,data)=>fetchJSON(url,{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(data)});
  const root=el('section','','card moses-intake'),nav=el('nav'),list=el('div'),msg=el('p','','hint');
  if(!tools.linkedJob)document.querySelector('#pdsMorningReview .morning-dismiss')?.click();
  root.dataset.mosesInbox='true';
  msg.setAttribute('role','status');host.replaceChildren(root);root.append(nav,msg,list);
  let receiptsOnly=false,channel='All sources';
  let rows=[],owners=[],myIds=new Set(),reviewGroups={},tab=(!tools.initialTab||tools.initialTab==='Inquiries')?'Inbox':tools.initialTab;
  const search=el('input');search.type='search';search.className='input';
  search.placeholder='Find mail, jobs or POs';
  search.setAttribute('aria-label','Search this queue');
  root.insertBefore(search,list);search.oninput=draw;
  function searchable(select,label,wrap){
    const routing=['Assigned to','Message type','Message type / destination','Destination'].includes(label);
    let picker,search,results,chosen,offset=0,term='';
    function update(){
      if(!routing && select.options.length<=6 && !picker)return;
      if(!picker){
        picker=el('div','','moses-search-picker');
        const caption=el('label',label);
        search=el('input');search.type='search';search.className='input';search.placeholder='Type to find '+label.toLowerCase();
        chosen=el('small');chosen.setAttribute('role','status');results=el('div','','moses-case-actions');
        caption.append(search);picker.append(caption,chosen,results);wrap.after(picker);wrap.hidden=true;
        search.oninput=()=>{term=search.value.trim().toLowerCase();offset=0;draw();};
        search.onfocus=draw;
        picker.addEventListener('focusout',()=>setTimeout(()=>{if(!picker.contains(document.activeElement))results.replaceChildren();},0));
        if(routing)picker.classList.add('moses-routing-picker');
        search.onkeydown=e=>{if(e.key==='Escape'){results.replaceChildren();search.blur();}};
        select.addEventListener('change',sync);
      }
      sync();
    }
    function sync(){
      search.disabled=select.disabled;
      chosen.textContent=select.selectedOptions[0]?.textContent||'';
      if(!select.disabled && picker.contains(document.activeElement))draw();else results.replaceChildren();
    }
    function draw(){
      results.replaceChildren();if(select.disabled)return;
      const items=[...select.options].filter(o=>!o.disabled && o.textContent.toLowerCase().includes(term));
      const page=routing?items:items.slice(offset,offset+5);
      for(const option of page)results.append(button(option.textContent,()=>{
        select.value=option.value;search.value=term='';offset=0;select.dispatchEvent(new Event('change',{bubbles:true}));
        results.replaceChildren();
      }));
      if(!items.length)results.append(el('small','No matches.'));
      if(offset)results.append(button('Previous',()=>{offset=Math.max(0,offset-5);draw();}));
      if(!routing && offset+5<items.length)results.append(button('More results',()=>{offset+=5;draw();}));
    }
    new MutationObserver(update).observe(select,{childList:true,attributes:true,attributeFilter:['disabled']});
    queueMicrotask(update);
  }
  function field(form,label,value='',type='text',choices=[]){
    const wrap=el('label',label),n=el(choices.length?'select':type==='area'?'textarea':'input');
    if(choices.length)for(const c of choices)n.append(new Option(c,c));
    else if(type!=='area')n.type=type;
    n.setAttribute('aria-label',label);n.className='input';n.value=value||(choices.length?choices[0]:'');wrap.append(n);form.append(wrap);if(choices.length)searchable(n,label,wrap);return n;
  }
  function ownerField(form,value){
    const select=field(form,'Assigned to',value||'Unassigned','',['Unassigned',...new Set([...owners,...(value?[value]:[])].sort((a,b)=>a.localeCompare(b)))]);
    select.options[0].value='';
    if(!value)select.value='';
    return select;
  }
  function groupFields(parent,title){
    const group=el('fieldset','','moses-field-group');group.append(el('legend',title));parent.append(group);return group;
  }
  const officeLanes=['Estimates','Invoices','Purchase orders','Parts & shipping','Large-scale bids','Agreements'];
  const officeName=name=>officeLanes.includes(name)?'Office · '+name:name;
  const panel=(title,fn)=>window.PDSOfficePanels(title,fn);
  let request=0;
  async function reload(){
    const current=++request;
    let data;
    try{data=await fetchJSON(base+'/cases');}
    catch(error){if(current===request)throw error;return;}
    if(current!==request || !root.isConnected || document.body.dataset.platform!=='pds')return;
    rows=data.items;owners=data.owners||[];myIds=new Set(data.assigned_ids||[]);
    reviewGroups=data.review_brief?.assignments||{};
    msg.textContent=data.configured?'':'Receiving setup pending.';draw();
  }
  const shipping=kind=>['Shipment','Order confirmation','Will-call pickup'].includes(kind);
  const docBin=kind=>({'Signed agreement':'Agreements','Large-scale bid':'Large-scale bids','Estimate request':'Estimates','Estimate approval':'Estimates','Estimate correspondence':'Estimates','Invoice correspondence':'Invoices','Invoice receipt confirmation':'Invoices','Purchase order correspondence':'Purchase orders'})[kind];
  const suggestedBin=kind=>docBin(kind)||(shipping(kind)?'Parts & shipping':['Financial statement','Expense receipt','Supplier bill','Payment inquiry'].includes(kind)?'Accounting':kind==='Spam'?'Spam':'Reception');
  const awaitingPO=r=>r.waiting_for_po||r.shipment_review?.status==='waiting';
  const statusLabel=r=>r.inbox_folder==='Reviewed'&&r.state==='Review'?'Reviewed':r.routing_pending&&r.state==='Review'?'Needs review':r.state;
  const identifiedKind=r=>r.routing_pending && r.suggested_kind || r.kind;
  const poLabel=value=>value&&(/^PO(?=[ #\d-])/i.test(value)?value:'PO '+value);
  const from=r=>r.forwarded_by?(r.original_sender||'Original sender unavailable'):r.sender;
  const forwarded=r=>(r.office_forward?'Forwarded by office · ':'Forwarded by ')+r.forwarded_by+
    (r.pds_forward&&!r.office_forward?' · Priority Door Systems':'');
  const target=kind=>kind==='Customer purchase order'?'Purchase orders':suggestedBin(kind);
  const destination=r=>r.routing_pending?target(identifiedKind(r)):docBin(r.kind)||(shipping(r.kind)?'Parts & shipping':r.kind==='Spam'?'Spam':r.lane);
  async function fileMail(row, folder, messages=[row]) {
    const related_versions=Object.fromEntries(messages.filter(item=>item.id!==row.id).map(item=>[item.id,item.version]));
    const saved=await post(base+'/cases/'+encodeURIComponent(row.id)+'/filing',{version:row.version,folder,related_versions});
    try{await reload();}
    catch(error){
      // The POST succeeded. Do not let a stale card submit a second filing.
      rows=rows.filter(r=>!messages.some(m=>m.id===r.id));draw();
      CenterReview.retry(msg,error,reload,'Moved to '+folder+'. Refresh for updated totals.');
      tools.onChange?.();return saved;
    }
    tools.onChange?.();
    msg.replaceChildren(document.createTextNode('Moved to '+folder+'. '),button('Open '+folder,()=>{
      tab=folder;channel='All sources';receiptsOnly=false;search.value='';draw();
    }));
    return rows.find(item=>item.id===row.id) || saved;
  }
  async function setReviewState(row, reviewed) {
    if(row.channel!=='Phone' && (reviewed || row.inbox_folder || row.state!=='Resolved')){
      return fileMail(row,reviewed?'Reviewed':'Inbox');
    }
    await post(base+'/cases/'+row.id,{...row,action:reviewed?'Resolve':'Reopen'});
    await reload();tools.onChange?.();
    const queue=reviewed?'Reviewed':'Inbox';
    msg.replaceChildren(document.createTextNode(pdsMailView.subject(row)+' · '+(reviewed?'Marked reviewed. ':'Reopened. ')),
      button('Open '+queue,()=>{tab=queue;search.value='';channel='All sources';receiptsOnly=false;draw();}));
  }
  const replyTopic=r=>r.contextual_reply?.topic;
  const canDraft=r=>Boolean(replyTopic(r) && r.channel!=='Phone' && r.state==='Review' &&
    !r.reply_id && !r.my_reply && !r.reply_status && !['Trash','Reviewed'].includes(r.inbox_folder));
  const finder=CenterReview.search(search,r=>[
    r.subject,r.sender,r.original_sender,r.job_reference,identifiedKind(r),r.customer,r.contact,r.site_contact,r.address,r.job_number,
    poLabel(r.po_number),r.bill_number,r.review_flag,r.payment_confirmation?.reference,r.payment_confirmation?.invoice_number,
    r.payment_confirmation?.party,r.vendor_order_number,r.work_order_reference,r.tracking,r.kind,r.owner,r.ready_work?.title,
    r.ready_work?.address,r.shipment_review?.quickbooks_number,r.billing_review?.summary,r.contextual_reply?.summary,
    r.forwarded_by,r.carrier,r.request_excerpt,r.scope,r.next_step,r.vendor,r.estimate_number,r.invoice_number,
    ...(r.files||[]).filter(f=>!f.signature_image).map(f=>f.name)
  ],draw);
  const replyLabel=r=>r.my_reply?.status==='submitted'?'View sent reply':r.my_reply?.status==='needs_review'?'Check delivery':'Resume reply';
  const calendar=host.classList.contains('day-moses') && window.CalendarCenters.compact({
    root,nav,list,msg,search,reload,openCenter:tools.openCenter,canDraft,quickReply,setReviewState,
    setTab:value=>{tab=value;draw();},review,compose,job:tools.job,subject:pdsMailView.subject,from,kind:identifiedKind
  });
  function draw(){
    if(!calendar){nav.replaceChildren();list.replaceChildren();}
    const action=tab.startsWith('Review · ')?tab.slice('Review · '.length):'';
    const reviewingReplies=['Draft replies','Deliveries to verify'].includes(action);
    const needsReply=r=>r.channel!=='Phone' && !r.routing_pending && !['Trash','Denied'].includes(r.state) && (
      ['draft','needs_review'].includes(r.reply_status) ||
      r.state==='Approved' && !r.reply_id && ['Estimate request','Service request'].includes(r.kind));
    const group=r=>r.inbox_folder || (r.state==='Trash'?'Trash':r.state==='Resolved'?'Reviewed':r.state!=='Review'&&!needsReply(r)?'History':r.routing_pending?'Inquiries':destination(r));
    const pending=r=>!['Reviewed','Trash'].includes(group(r)) && r.my_reply&&['draft','needs_review'].includes(r.my_reply.status);
    const replies=rows.filter(pending);
    const inBin=(r,name)=>{
      const folder=group(r);
      if(name==='Flagged')return Boolean(r.review_flag);
      if(name==='Handled by Moses')return folder!=='Trash'&&['Approved','Resolved'].includes(r.state)&&
        (r.auto_open_work||r.auto_visit&&r.visit_delivery?.receipt||r.auto_notice||r.auto_shipment||(r.auto_filing&&!r.auto_filing.approved_by));
      if(name==='Inbox')return !['Reviewed','History','Spam','Trash'].includes(folder);
      if(name==='Ready for review')return !!r.ready_work && inBin(r,'Inbox');
      if(folder===name)return true;
      if(['Reviewed','History','Trash','Spam'].includes(folder))return false;
      const lane=destination(r);
      return name==='Office'?officeLanes.includes(lane):lane===name;
    };
    const selectedRows=action?rows.filter(r=>action==='New inquiries'?!r.review_flag && r.routing_pending && r.state==='Review' && reviewGroups[r.id]:reviewGroups[r.id]===action)
      :tab==='Assigned to me'?rows.filter(r=>myIds.has(r.id)):tab==='My replies'?replies:rows.filter(r=>inBin(r,tab));
    const filtered=selectedRows.filter(r=>(channel==='All sources'||(r.channel||'Email')===channel) &&
      (tab!=='Invoices'||!receiptsOnly||r.kind==='Invoice receipt confirmation'));
    const results=finder.filter(rows,filtered,r=>group(r)==='Trash',!!calendar);
    const visible=results.rows;
    const threadKey=r=>results.across||tab==='Flagged'?r.id:r.thread_key||r.id;
    const threads=new Map();
    for(const row of visible){
      const key=threadKey(row);
      if(!threads.has(key))threads.set(key,[]);
      threads.get(key).push(row);
    }
    const readyCount=rows.filter(r=>inBin(r,'Ready for review')).length;
    if(calendar){
      const queues=['Inbox','Flagged','My replies','Assigned to me','Ready for review','Reviewed','Handled by Moses','History'];
      if(!queues.includes(tab))queues.push(tab);
      const counts=queues.map(name=>{
        const matches=name==='My replies'?replies:rows.filter(r=>name==='Assigned to me'?myIds.has(r.id):inBin(r,name));
        return [name,name==='Flagged'?matches.length:new Set(matches.map(r=>r.thread_key||r.id)).size];
      });
      return calendar({tab,threads,counts,pending});
    }
    const tiles=el('div','','moses-queue-tiles'),utilities=el('div','','moses-inbox-tools');
    nav.setAttribute('aria-label','Moses Center queues');nav.append(tiles,utilities,CenterReview.delivery(fetchJSON,'pds'));
    const icons={Inbox:'✉',Flagged:'⚑',Inquiries:'✉','My replies':'↩',Reception:'☎',Office:'💼',Accounting:'🧾',Spam:'⊘',Reviewed:'✓',History:'◷','Handled by Moses':'✓',Trash:'⌫'};
    const filters=el('details','','moses-inbox-filters');
    const filterTitle=el('summary','Filter');
    filterTitle.append(el('span',' by destination','moses-destination-label'));
    filterTitle.setAttribute('aria-label','Filter by destination');
    filters.append(filterTitle);nav.append(filters);
    for(const [name,glyph] of Object.entries(icons)){
      const count=name==='My replies'?replies.length:name==='Inbox'?new Set(rows.filter(r=>inBin(r,name)).map(r=>r.thread_key||r.id)).size:rows.filter(r=>inBin(r,name)).length;
      const label=name+' ('+count+')',tile=button('',()=>{tab=name;receiptsOnly=false;channel='All sources';finder.reset();draw();});
      tile.className='moses-queue-tile';tile.dataset.queue=name;
      const selected=action?(reviewingReplies?'My replies':'Inbox'):tab;
      tile.setAttribute('aria-label',label);tile.setAttribute('aria-pressed',String(!results.across&&(selected===name||name==='Office'&&officeLanes.includes(tab))));
      const icon=el('span',glyph,'moses-queue-icon');icon.setAttribute('aria-hidden','true');
      tile.append(icon,el('strong',name),el('span',String(count),'moses-queue-count'));(['Inbox','Flagged','My replies','Reviewed'].includes(name)?tiles:filters).append(tile);
      if(tab===name && tile.parentNode===filters)filters.open=true;
    }
    utilities.append(button('Reply examples',()=>panel('Office reply examples',async box=>{
      const note=el('p','Checking verified office forwards…');box.append(note);
      try{
        const data=await fetchJSON(base+'/reply-style');
        note.textContent=data.examples+(data.examples===1?' distinct office reply found · ':' distinct office replies found · ')+data.short+' under 70 words';
        const choices=[data.greeting,data.thanks,data.request].filter(Boolean);
        box.append(el('p',choices.length?'Draft preferences · '+choices.join(' · '):'Moses keeps the usual wording until three replies agree and form a majority.'),
          el('p','To share a past thread, put “Reply example” above the forwarded conversation. Keep the From lines. For a verified forward with no original sender, open the email and choose “Use my reply as an example” if you wrote it.'),
          el('p','Moses uses common greetings, thanks and request wording in drafts. Customer details stay in the original conversation. Moving a forward to Trash removes its contribution.','hint'));
      }catch(e){note.textContent=e.message;}
    })));
    utilities.append(button('Morning update',()=>window.pdsMorningReview.preview(fetchJSON,async(filter,id)=>{
      if(!root.isConnected)return;
      tab=filter;receiptsOnly=false;search.value='';channel='All sources';
      try{
        await reload();
        if(!root.isConnected || !id)return;
        const selected=rows.find(r=>r.id===id);
        if(selected)review(selected);
        else msg.textContent='That record is no longer available.';
      }catch(error){msg.textContent=error.message;}
    })),button('Refresh inbox',async event=>{
      const control=event.currentTarget;control.disabled=true;
      try{await reload();}catch(error){msg.textContent=error.message;}finally{control.disabled=false;}
    }),button('Enter email manually',manual),button('Log phone call',logCall));
    window.PDSOperations?.apply(utilities,'Moses Center tools','pds',[...utilities.children].map(b=>({label:b.textContent})));
    const heading=el('div','','moses-result-heading');
    heading.append(el('h3',results.across?'All except Trash':officeName(tab),'moses-queue-title'));
    const filtersActive=channel!=='All sources'||(tab==='Invoices'&&receiptsOnly);
    finder.controls(results,heading,tab,filtersActive?()=>{channel='All sources';receiptsOnly=false;}:null);
    list.append(heading);
    if(!results.across&&(tab==='Office'||officeLanes.includes(tab))){
      const filters=el('div','','moses-invoice-filters');filters.setAttribute('aria-label','Office queues');
      for(const lane of ['Office',...officeLanes]){
        const label=lane==='Office'?'All office':lane;
        const choice=button(label+' ('+rows.filter(r=>inBin(r,lane)).length+')',()=>{tab=lane;receiptsOnly=false;draw();});
        choice.setAttribute('aria-pressed',String(tab===lane));filters.append(choice);
      }
      list.append(filters);
    }
    if(!results.across&&tab==='Invoices'){
      const filters=el('div','','moses-invoice-filters');
      const count=rows.filter(r=>inBin(r,'Invoices')&&r.kind==='Invoice receipt confirmation').length;
      for(const [name,value] of [['All invoices',false],['Receipt confirmations ('+count+')',true]]){
        const choice=button(name,()=>{receiptsOnly=value;draw();});
        choice.setAttribute('aria-pressed',String(value===receiptsOnly));filters.append(choice);
      }
      list.append(filters);
    }
    if(tab==='Reception')list.append(button('Phone intake',tools.phone));
    if(tab==='Accounting')list.append(button('Accounts receivable',tools.ar),button('Accounts payable',tools.ap));
    const sources=el('div','','moses-invoice-filters');
    for(const label of ['All sources','Email','Phone']){
      const item=button(label,()=>{channel=label;draw();});
      item.setAttribute('aria-pressed',String(channel===label));sources.append(item);
    }
    if(readyCount||tab==='Ready for review'){
      const ready=button('Ready for review ('+readyCount+')',()=>{
        tab=tab==='Ready for review'?'Inbox':'Ready for review';channel='All sources';search.value='';draw();
      });
      ready.setAttribute('aria-pressed',String(tab==='Ready for review'));sources.append(ready);
    }
    if(!results.across)list.append(sources);
    if(myIds.size || tab==='Assigned to me')sources.append(button('Assigned to me ('+myIds.size+')',()=>{tab='Assigned to me';channel='All sources';draw();}));
    if(!visible.length)list.append(el('p',search.value.trim()||filtersActive?'No matching messages in this queue.':'No messages in this queue.','hint'));
    const containers=new Map(),mailGroups=new Map();
    // A filter or a filing changes the list, not the history available for review.
    for(const item of rows){
      if(item.channel==='Phone'||['Trash','Spam'].includes(group(item)))continue;
      const key=item.thread_key||item.id;
      if(!mailGroups.has(key))mailGroups.set(key,[]);
      mailGroups.get(key).push(item);
    }
    for(const r of visible){
      const b=button(pdsMailView.subject(r),()=>!results.across&&(tab==='My replies'||reviewingReplies)?compose(r):review(r));b.className='moses-case';
      const tags=el('div','','moses-ticket-tags');
      const waiting=awaitingPO(r);
      const delivery=r.reply_status==='needs_review';
      const ready={dispatch:'Dispatch draft',sales_lead:'Sales lead draft',approvals:'Approval to review'}[r.ready_work?.bucket];
      const badge=visitStatus(r)||(waiting?'Awaiting PO sync':r.auto_open_work?'Job prepared':ready||statusLabel(r));
      tags.append(el('span',identifiedKind(r),'moses-kind-tag'),el('span',badge));
      if(ready||r.auto_open_work)tags.lastChild.className='moses-ready-tag';
      if(r.review_flag)tags.append(el('strong','⚑ Flagged','moses-flag-tag'));
      if(r.channel==='Phone')tags.append(el('span','☎ Phone','moses-kind-tag'));
      if(r.triage?.level && r.triage.level!=='Routine')tags.append(el('strong',r.triage.level,'moses-limit-review'));
      if(delivery)tags.append(el('strong','Check delivery','moses-flag-tag'));
      if(results.across && ![badge,'Inquiries'].includes(group(r)))tags.append(el('span',group(r),'moses-kind-tag'));
      const sender=el('span','','moses-ticket-sender');sender.append(el('small',from(r)));
      CenterReview.timestamp(sender,r.created);
      b.append(sender,tags);
      const summary=r.routing_pending && pdsMailView.excerpt(r,r.request_excerpt||r.scope,170);
      if(summary)b.append(el('small',summary,'moses-request-excerpt'));
      if(r.estimate_review==='supplier_reprice')b.append(el('small','Updated supplier pricing and written approval needed','moses-next-step'));
      if(r.estimate_review==='after_service' && r.routing_pending)b.append(el('small','Service visit with a follow-up estimate','moses-next-step'));
      if(r.estimate_review==='site_visit' && r.routing_pending)b.append(el('small','Estimating visit requested','moses-next-step'));
      const nextStep=r.review_flag||r.visit_note||r.visit_watch?.note||(!r.visit_watch&&(r.contextual_reply?.summary||r.next_step));
      if(nextStep)b.append(el('small',nextStep,'moses-next-step'));
      if(r.kind==='Invoice receipt confirmation' && r.bill_number)b.append(el('small','Invoice '+r.bill_number));
      if(r.owner)b.append(el('small','Assigned to '+r.owner));
      if(r.forwarded_by)b.append(el('small',forwarded(r)));
      if(r.moses_cc)b.append(el('small','Moses was CC’d'));
      if(r.address||r.po_number)b.append(el('small',[r.address,poLabel(r.po_number)].filter(Boolean).join(' · ')));
      if(identifiedKind(r)==='Will-call pickup')b.append(el('small',r.pickup_pending?'Will call · Awaiting availability':'Ready for pickup'));
      else if(identifiedKind(r)==='Shipment')b.append(el('small',[r.carrier,r.tracking||'Tracking not provided'].filter(Boolean).join(' · ')));
      if(r.work_order_reference)b.append(el('small','Customer work order '+r.work_order_reference));
      if(r.work_order_review?.nte)b.append(el('small','Source NTE · $'+r.work_order_review.nte));
      if(r.work_order_review?.nte && r.visit_review?.needs_review)b.append(el('small',r.visit_review.comparison,'moses-next-step'));
      if(r.vendor_onboarding?.items?.length)b.append(el('small','Vendor paperwork · '+r.vendor_onboarding.items.length+' items'+(r.vendor_onboarding.due?' · Due '+r.vendor_onboarding.due:''),'moses-next-step'));
      else if(r.requested_documents?.length)b.append(el('small','Requested · '+r.requested_documents.join(' and '),'moses-next-step'));
      if(r.acceptance)b.append(el('strong','Check work order acceptance','moses-acceptance-flag'));
      const key=threadKey(r),thread=threads.get(key);
      if(tab==='Inbox' && thread.length>1 && thread[0]!==r)continue;
      if(tab!=='Inbox' && thread.length>1&&!containers.has(key)){
        const folder=el('details','','moses-thread-group');
        folder.append(el('summary',pdsMailView.subject(r)+' · '+thread.length+' messages'));list.append(folder);containers.set(key,folder);
      }
      const ticket=el('article');ticket.append(b);(containers.get(key)||list).append(ticket);
      if(r.channel!=='Phone' && !['Trash','Spam'].includes(group(r))){
        const related=mailGroups.get(r.thread_key||r.id)||[r];
        const photos=photosIn(tab==='Inbox' && !results.across?[r,...related]:[r]);
        const strip=photoStrip(photos,true);
        if(strip)ticket.append(strip);
        if(related.length>1||r.reply_status||photos.length||pdsMailView.message(r).quoted){
          const history=button('Read conversation',()=>review(r,'Conversation'));
          history.className='moses-read-thread';
          (strip||ticket).append(history);
        }
        if(r.reply_status==='submitted')tags.append(el('span','Replied','moses-replied'));
        else if(r.reply_status==='draft')tags.append(el('span','Draft','moses-unsent'));
        if(related[0]!==r && r.my_reply?.status==='draft')b.append(el('small','Check newer messages before sending.','moses-next-step'));
        if(related[0]===r && related.slice(1).some(item=>item.reply_status==='draft'))
          b.append(el('small','Earlier reply still in drafts','moses-next-step'));
      }
      if(tab==='Inbox' && thread.length>1){
        const earlier=el('details');earlier.append(el('summary',thread.length+' open messages'+(thread.slice(1).some(x=>x.review_flag)?' · ⚑ Flagged':'')));
        for(const message of thread.slice(1)){
          const excerpt=pdsMailView.excerpt(message,pdsMailView.message(message).text,90);
          const previous=button((message.review_flag?'⚑ ':'')+(excerpt||pdsMailView.subject(message)),()=>review(message));
          previous.classList.add('moses-earlier');CenterReview.timestamp(previous,message.received_at||message.created);
          earlier.append(previous);
        }
        ticket.append(earlier);
      }
      ticket.className='moses-inquiry-ticket';ticket.dataset.queue=destination(r);
      ticket.dataset.attention=delivery||r.review_flag||r.triage?.level==='Immediate review'?'flag':waiting?'waiting':ready?'ready':'';
      const actions=el('div','','moses-ticket-actions');ticket.append(actions);
      function quick(label,icon,run,primary=false){
        const btn=button(label,async()=>{
          actions.inert=true;msg.textContent='';
          try{await run();}catch(err){msg.textContent=err.message;}finally{actions.inert=false;}
        },primary);
        const mark=el('span',icon,'moses-action-icon');mark.setAttribute('aria-hidden','true');
        btn.prepend(mark);actions.append(btn);return btn;
      }
      const folder=group(r);
      if((r.auto_open_work || r.auto_visit || r.visit_watch) && r.job_id && folder!=='Trash')quick('Open job '+(r.job_number||''),'↗',()=>tools.job(r.job_id),true);
      if(r.inbox_folder && ['Reviewed','Trash'].includes(folder)){
        quick(folder==='Trash'?'Restore':'Return to inbox','↶',()=>fileMail(r,'Inbox'));
        if(folder==='Reviewed'&&r.my_reply)quick(replyLabel(r),'✉',()=>compose(r));
        if(folder==='Reviewed')quick('Trash','⌫',()=>confirm('Move this email to Trash?') && fileMail(r,'Trash'));
        continue;
      }
      if(r.my_reply && r.state!=='Trash'){
        quick(replyLabel(r),'✉',()=>compose(r),pending(r));
      }else if(r.reply_status==='draft'){
        b.append(el('small','Reply in progress with another reviewer'));
      }else if(r.state==='Approved' && needsReply(r)){
        quick('Draft reply','✉',async()=>{const row=await post(base+'/cases/'+r.id,{...r,action:'Draft reply'});await reload();compose(row);},true);
      }
      if(r.state==='Review'){
        const kind=identifiedKind(r),next=kind==='Estimate request' && r.estimate_review==='site_visit'?'estimating visit':({
          'Estimate request':'estimate','Service request':'dispatch','Customer purchase order':'customer PO',
          'Expense receipt':'expense','Supplier bill':'supplier bill','Shipment':'shipment','Order confirmation':'order','Will-call pickup':'pickup & PO','Service concern':'service concern',
          'Large-scale bid':'bid documents','Signed agreement':'signed documents','Estimate approval':'customer approval',
          'Payment inquiry':'payment inquiry','Financial statement':'statement','Document request':'paperwork','Work order correspondence':'work order change',
          'Estimate correspondence':'estimate correspondence','Invoice correspondence':'invoice correspondence',
          'Purchase order correspondence':'PO correspondence'
        })[kind];
        if(canDraft(r)){
          const draft=quick('Draft reply','✉',()=>quickReply(r),true);
          draft.title=r.contextual_reply.label;
        }
        if(waiting)quick('View status','◷',()=>review(r));
        else if(r.payment_confirmation)quick('Review payment','➜',()=>review(r),true);
        else if(r.billing_review)quick('Review billing details','➜',()=>review(r),true);
        else if(ready){
          quick(r.ready_work.bucket==='approvals'?'Review approval':'Review '+ready.toLowerCase(),'➜',()=>review(r),true);
          if(kind==='Estimate request' && r.estimate_review!=='site_visit')quick('Draft estimate','✎',()=>startWork(r,kind));
        }
        else if(next && !replyTopic(r) && !r.reply_action && !(r.bill_id || r.expense_id || r.job_id && ['Estimate request','Service request','Customer purchase order'].includes(kind))){
          const label={'estimate':'Draft estimate','estimating visit':'Schedule estimating visit','dispatch':'Prepare dispatch',
            'supplier bill':'Review bill & PO','expense':'Review expense receipt','shipment':'Review tracking'};
          quick(label[next]||'Review '+next,'➜',()=>startWork(r,kind),true);
        }
        if(kind==='Estimate request' && r.estimate_review==='site_visit' && !r.job_id)
          quick('Draft estimate','✎',async()=>{
            if(r.routing_pending){
              const routed=await post(base+'/cases/'+r.id,{...r,kind,action:'Approve routing'});
              await reload();return openPrepared(rows.find(item=>item.id===r.id)||routed);
            }
            return openPrepared(r);
          });
        if(kind==='Service request' && !r.job_id && !r.acceptance && !r.reply_action)
          quick('Schedule service','▦',()=>startWork(r,kind,'Schedule visit'));
        if((kind==='Schedule inquiry'||replyTopic(r)==='schedule'||r.reply_action==='Review requested installation dates') && !r.job_id)
          quick('Find job to schedule','▦',()=>scheduleMatch(r),!replyTopic(r));
        if(r.job_id && (kind==='Schedule inquiry'||kind==='Service request'||replyTopic(r)==='schedule'||r.reply_action==='Review requested installation dates'))
          quick('Open job schedule','▦',()=>tools.job(r.job_id),true);
        if(kind==='Invoice receipt confirmation')quick('Mark reviewed','✓',()=>setReviewState(r,true),true);
        if(!replyTopic(r) && r.reply_action==='Review requested installation dates' && !r.reply_id)
          quick('Draft scheduling reply','✉',()=>quickReply(r),true);
        if(!replyTopic(r) && !r.reply_action && r.channel!=='Phone' && (r.estimate_review==='site_visit' || ['Question','Document request','Job status inquiry','Schedule inquiry'].includes(identifiedKind(r))) && !r.reply_id)
          quick('Quick reply','✉',()=>quickReply(r),true);
        const more=el('details','','moses-ticket-more');
        more.append(el('summary','More actions'));actions.append(more);
        if(kind==='Question' && !r.job_id){
          const lead=quick('Review as sales lead','➜',async()=>{
            const routed=await post(base+'/cases/'+r.id,{...r,kind:'Estimate request',action:'Approve routing'});
            await reload();tools.onChange?.();review(rows.find(item=>item.id===r.id)||routed);
          });
          if(replyTopic(r))more.append(lead);
        }
        const edit=quick(r.routing_pending?'Edit / assign':'Routing and owner','✎',()=>editRouting(r));
        more.append(edit);
        if(r.routing_pending && !r.owner)more.append(quick('Assign to me','＋',async()=>{
          await post(base+'/cases/'+r.id,{...r,action:'Save review',assign_to_me:true});
          await reload();tools.onChange?.();
        }));
        if(kind!=='Invoice receipt confirmation')quick('Mark reviewed','✓',()=>setReviewState(r,true),r.reply_action==='Schedule acknowledged');
        more.append(quick('Trash','⌫',async()=>{
          if(confirm('Move this inquiry to Trash? You can restore it later.')){
            if(r.channel!=='Phone')return fileMail(r,'Trash');
            await post(base+'/cases/'+r.id+'/trash',{version:r.version});await reload();tools.onChange?.();
          }
        }));
        if(more.children.length===1)more.remove();
      }else if(!['Trash','Resolved'].includes(r.state) && r.channel!=='Phone'){
        quick('Mark reviewed','✓',()=>fileMail(r,'Reviewed'));
        quick('Trash','⌫',()=>confirm('Move this email to Trash?') && fileMail(r,'Trash'));
      }else if(r.state==='Resolved'){
        quick('Return to inbox','↶',()=>setReviewState(r,false));
      }else if(r.state==='Trash'){
        quick('Restore','↶',async()=>{await post(base+'/cases/'+r.id+'/trash',{version:r.version,restore:true});await reload();tools.onChange?.();});
      }
      if(tab==='Inbox' && thread.length>1 && thread.every(item=>item.channel!=='Phone')){
        quick('Mark thread reviewed ('+thread.length+')','✓',()=>fileMail(r,'Reviewed',thread));
      }
    }
  }
  async function startWork(row,kind,firstAction=''){
    if(row.routing_pending){
      const routed=await post(base+'/cases/'+row.id,{...row,kind,action:'Approve routing'});
      await reload();tools.onChange?.();row=rows.find(r=>r.id===row.id)||routed;
    }
    if(kind==='Estimate request' && row.estimate_review!=='site_visit')return openPrepared(row);
    return review(row,firstAction||(kind==='Estimate request'?'Schedule visit':kind));
  }
  async function scheduleMatch(row){
    const {items}=await fetchJSON(base+'/cases/'+encodeURIComponent(row.id)+'/related-jobs');
    if(items.length===1 && items[0].specific_match)return tools.job(items[0].id);
    panel('Find job to schedule',box=>{
      box.append(el('h3',pdsMailView.subject(row)));
      if(!items.length)box.append(el('p','No matching job found. Confirm the site or job number with the customer.'));
      for(const j of items)box.append(window.PdsTicketMatch(j,{open:tools.job}));
      if(!row.reply_id)box.append(button('Draft scheduling reply',()=>quickReply(row)));
    });
  }
  async function openEstimateDraft(row,onSaved=filename=>replyWithEstimate(row,filename)){
    const details=await post(base+'/cases/'+encodeURIComponent(row.id)+'/estimate-draft?version='+encodeURIComponent(row.version),{});
    const prepared={...row,prepared_estimate:{...row.prepared_estimate,...details}};
    return tools.estimate('',prepared,onSaved);
  }
  function openPrepared(row){
    if(row.prepared_estimate?.scope_question && row.customer?.trim()){
      return panel('Estimate scope',box=>{
        const scope=field(box,row.prepared_estimate.scope_question,row.scope||'','area');
        const status=el('p');status.setAttribute('role','status');
        const open=button('Use scope in estimate',async()=>{
          if(!scope.value.trim())return scope.focus();
          open.disabled=true;
          try{
            const saved=await post(base+'/cases/'+row.id,{...row,scope:scope.value.trim(),action:'Save review'});
            await reload();
            await openEstimateDraft(saved);
          }catch(error){status.textContent=error.message;}finally{open.disabled=false;}
        },true);
        box.append(open,status);
      });
    }
    if(!row.prepared_estimate?.proposal || !row.customer?.trim())return review(row);
    return openEstimateDraft(row);
  }
  async function quickReply(row){
    async function draft(job,picker){
      const result=await post(base+'/cases/'+row.id,{...row,action:'Draft reply',reply_job_id:job?.id||'',ticket_stamp:job?.stamp});
      await reload();
      picker?.closest('.drawer')?.querySelector('.drawer-close')?.click();
      const current=rows.find(item=>item.id===row.id)||result;
      window.PdsTicketMail?.refresh();
      compose(current,'',!replyTopic(row));
    }
    if(['keys','schedule','question','billing','document'].includes(replyTopic(row)) || row.kind==='Document request' || row.estimate_review==='site_visit')return draft(null);
    const {items}=await fetchJSON(base+'/cases/'+encodeURIComponent(row.id)+'/related-jobs');
    if(!items.length)return draft(null);
    if(items.length===1 && items[0].reference_match && !row.ticket_override && !row.ticket_detached)return draft(items[0]);
    panel('Choose ticket for reply',box=>{
      box.classList.add('moses-match-picker');
      box.append(el('h3',pdsMailView.subject(row)),el('p','Check the site and work. Linking saves the email on the ticket and opens a draft. Nothing is sent.'));
      const feedback=el('p');feedback.setAttribute('role','status');
      const choose=job=>async()=>{
        box.inert=true;
        try{await draft(job,box);}catch(error){feedback.textContent=error.message;feedback.scrollIntoView({block:'nearest'});}finally{box.inert=false;}
      };
      box.append(button('Reply without ticket details',choose(null)),feedback);
      for(const job of items)box.append(window.PdsTicketMatch(job,{open:tools.job,label:'Link & draft',select:choose(job)}));
    });
  }
  function editRouting(row){panel('Edit inquiry routing',box=>{
    box.classList.add('moses-intake');
    box.append(el('h3',pdsMailView.subject(row)));
    const form=el('div','','moses-review-fields');box.append(form);
    const lane=field(form,'Destination',target(identifiedKind(row)),'',[...new Set(kinds.map(target))].sort());
    const kind=field(form,'Message type',identifiedKind(row),'',kinds);
    const owner=ownerField(form,row.owner);
    const feedback=el('p');feedback.setAttribute('role','status');
    const save=button('Approve routing',async()=>{
      form.inert=save.disabled=true;
      try{
        await post(base+'/cases/'+row.id,{...row,action:'Approve routing',kind:kind.value,owner:owner.value.trim()});
        if(tab!=='Inbox')tab=lane.value;await reload();tools.onChange?.();box.closest('.drawer')?.querySelector('.drawer-close')?.click();
      }catch(err){feedback.textContent=err.message;}finally{form.inert=save.disabled=false;}
    },true);
    function choices(){
      const allowed=kinds.filter(value=>target(value)===lane.value);
      kind.replaceChildren(...allowed.map(value=>new Option(value,value)));
      if(allowed.includes(identifiedKind(row)))kind.value=identifiedKind(row);
      else if(allowed.length>1){kind.prepend(new Option('Choose a message type',''));kind.value='';}
      save.textContent='Approve to '+lane.value;save.disabled=!kind.value;
    }
    lane.onchange=choices;kind.onchange=()=>{save.disabled=!kind.value;};choices();box.append(save,feedback);
  });}
  // Use saved attachments only. Never load email HTML, remote pixels or tracking URLs.
  const fileUrl=f=>base+'/files/'+encodeURIComponent(f.id);
  function photosIn(messages){
    const photos=[],seen=new Set();
    for(const m of messages){
      for(const f of m.files||[]){
        if(!f.id || seen.has(f.id) || f.signature_image)continue;
        if(!f.photo_type && !(f.photo_type===undefined && /\.(?:jpe?g|png|gif|webp)$/i.test(f.name)))continue;
        seen.add(f.id);photos.push({file:f,message:m});
      }
    }
    return photos;
  }
  function showPhoto(anchor,photos,index){
    const viewer=el('dialog','','moses-photo-viewer');
    viewer.setAttribute('aria-label','Email photo viewer');
    const header=el('div'),caption=el('div'),stage=el('div','','moses-photo-stage'),controls=el('div');
    const close=button('Close',()=>viewer.close());
    header.append(caption,close);viewer.append(header,stage,controls);
    const count=el('strong');count.setAttribute('aria-live','polite');
    const zoom=button('Zoom in',()=>{
      const enlarged=stage.classList.toggle('magnified');
      zoom.textContent=enlarged?'Fit photo':'Zoom in';
    });
    const download=el('a','Download','btn');download.download='';
    const prev=button('Previous',()=>display(index-1)),next=button('Next',()=>display(index+1));
    if(photos.length>1)controls.append(prev,count,next);
    controls.append(zoom,download);
    function display(i){
      index=(i+photos.length)%photos.length;
      const {file,message}=photos[index];
      caption.replaceChildren(el('strong',file.name),el('small',from(message)));
      CenterReview.timestamp(caption,message.date||message.received_at||message.created);
      count.textContent=(index+1)+' of '+photos.length;
      download.href=fileUrl(file);zoom.disabled=true;zoom.textContent='Zoom in';
      const image=el('img');image.alt=file.name;
      const hint=el('p','Loading photo…');
      stage.classList.remove('magnified');stage.replaceChildren(hint,image);stage.scrollTo(0,0);
      image.onload=()=>{if(stage.contains(image)){hint.remove();zoom.disabled=false;}};
      image.onerror=()=>{
        if(!stage.contains(image))return;
        image.remove();hint.textContent='Preview unavailable. Download the original or try again.';
        hint.append(button('Try again',()=>display(index)));
      };
      image.src=fileUrl(file)+'?preview=true';
    }
    viewer.addEventListener('keydown',event=>{
      if(event.key==='Escape')event.stopPropagation();
      if(!stage.classList.contains('magnified') && photos.length>1 && ['ArrowLeft','ArrowRight'].includes(event.key)){
        event.preventDefault();display(index+(event.key==='ArrowLeft'?-1:1));
      }
    });
    viewer.onclose=()=>{viewer.remove();if(anchor.isConnected)anchor.focus({preventScroll:true});};
    anchor.closest('.moses-intake').append(viewer);viewer.showModal();display(index);
  }
  function photoStrip(photos,compact=false){
    if(!photos.length)return null;
    const strip=el('section','',compact?'moses-photo-strip compact':'moses-photo-strip moses-photos');
    strip.setAttribute('aria-label',compact?'Photo previews':'Attached photos');
    const count=photos.length;
    const more=button(count+(count===1?' photo':' photos'),()=>showPhoto(more,photos,0));
    for(const [i,{file}] of photos.slice(0,compact?2:4).entries()){
      const open=button('',()=>showPhoto(open,photos,i));
      open.className='moses-photo-tile';open.setAttribute('aria-label','View photo '+(i+1)+' of '+count+' · '+file.name);
      const photo=el('img');photo.alt=compact?'':file.name;photo.loading='lazy';photo.decoding='async';
      photo.onerror=()=>open.replaceChildren(el('small','Photo '+(i+1)));
      photo.src=fileUrl(file)+'?thumbnail=true';open.append(photo);strip.append(open);
    }
    strip.append(more);return strip;
  }
  function conversation(row,draftCue=null,expandQuotes=false){
    const section=el('section','','moses-thread'),list=el('div');
    section.setAttribute('aria-label','Email conversation');
    const title=el('h4','Conversation'),notice=el('div');
    section.photos=el('div','','moses-thread-photos');
    section.append(title,notice,list);
    function render(messages){
      list.replaceChildren();notice.replaceChildren();
      const currentMessage=messages.find(m=>m.case_id===row.id);
      const others=messages.filter(m=>m!==currentMessage && !['Trash','Spam'].includes(m.folder)).reverse();
      const photos=photosIn(currentMessage?[currentMessage,...others]:others);
      title.textContent='Conversation · '+messages.length+(messages.length===1?' message':' messages');
      const gallery=photoStrip(photos);
      section.photos.replaceChildren();
      if(gallery){
        section.photos.append(gallery);
        if(photos.some(item=>item.message!==currentMessage)){
          section.photos.append(el('small','Includes photos from other messages in this conversation.','hint'));
        }
      }
      if(draftCue){
        const current=messages.findIndex(m=>m.case_id===row.id);
        const later=current<0?null:messages.slice(current+1).at(-1);
        const sent=current>0?messages.slice(0,current).reverse().find(m=>m.direction==='Sent'):null;
        draftCue.replaceChildren();
        if(later){
          const warning=el('p',later.direction==='Sent'?'A reply was already sent after this message.':'A newer email arrived in this conversation.','moses-date-flag');
          warning.setAttribute('role','status');
          draftCue.append(warning,button('Read latest message',()=>{
            const wrapper=section.parentElement;
            if(wrapper?.tagName==='DETAILS')wrapper.open=true;
            const latest=list.lastElementChild;
            if(latest){latest.open=true;latest.querySelector('summary')?.focus();}
          }));
        }else if(sent){
          const excerpt=pdsMailView.excerpt(sent,pdsMailView.message(sent).text,190);
          if(excerpt)draftCue.append(el('small','Last sent · '+excerpt,'hint'));
        }
      }
      for(const [index,m] of messages.entries()){
        const card=el('details','','moses-mail');
        card.open=index===messages.length-1;
        const head=el('summary'),who=el('span','','moses-mail-who');
        const name=from(m)||(m.direction==='Sent'?'Priority Door Systems':'Sender unavailable');
        who.append(el('strong',name),el('small',m.direction));
        const selected=m.case_id===row.id,latest=index===messages.length-1;
        const badges=[m.direction,selected?(draftCue?'Replying here':'Selected'):'',latest?'Latest':'',
          m.folder==='Trash'?'Trash':'',m.files?.some(f=>!f.signature_image)?'Attachments':''];
        who.lastChild.textContent=badges.filter(Boolean).join(' · ');
        card.dataset.direction=m.direction;
        if(selected)card.dataset.selected='true';
        head.append(who);CenterReview.timestamp(head,m.date);
        if(head.lastElementChild.tagName==='TIME')head.lastElementChild.title='Pacific time';
        card.append(head);
        const content=el('div','','moses-mail-content');
        if(m.forwarded_by)content.append(el('small',forwarded(m)));
        if(m.moses_cc)content.append(el('small','Moses was CC’d'));
        if(m.to?.length)content.append(el('small','To '+[].concat(m.to).join(', ')));
        if(m.cc?.length)content.append(el('small','CC '+[].concat(m.cc).join(', ')));
        if(m.subject)content.append(el('strong',pdsMailView.subject(m)));
        const view=pdsMailView.message(m);
        const short=pdsMailView.excerpt(m,view.text||view.cover,110);
        if(short)who.dataset.preview=short;
        if(view.cover)content.append(el('small','Forwarding note'),el('p',view.cover,'moses-message'),el('small','Forwarded message'));
        if(view.text)content.append(el('p',view.text,'moses-message'));
        if(view.quoted){
          const quoted=el('details');quoted.open=expandQuotes&&messages.length===1;quoted.append(el('summary','Quoted message'),el('p',view.quoted,'moses-message'));content.append(quoted);
        }
        if(view.showOriginal){
          const raw=el('details');
          raw.append(el('summary','Full original text'),el('strong',m.subject),el('p',m.body,'moses-message'));
          content.append(raw);
        }
        if(m.files?.length){
          const files=el('div','','moses-mail-files');
          for(const f of m.files){
            const index=photos.findIndex(item=>item.file.id===f.id);
            if(index>=0){
              const view=button(f.name,()=>showPhoto(view,photos,index));files.append(view);
            }else{
              const chip=el(f.id?'a':'span',f.name);
              if(f.id)chip.href=fileUrl(f);
              files.append(chip);
            }
          }
          content.append(files);
        }
        card.append(content);list.append(card);
      }
    }
    render([{...row,case_id:row.id,direction:'Received',date:row.received_at||row.created,to:row.mail_to,cc:row.mail_cc}]);
    const read=()=>fetchJSON(base+'/cases/'+encodeURIComponent(row.id)+'/conversation');
    const stamp=messages=>JSON.stringify(messages.map(m=>[m.case_id,m.direction,m.date]));
    let seen='';
    async function load(){
      const {messages}=await read();
      seen=stamp(messages);render(messages);
    }
    const initial=load().catch(error=>{
      CenterReview.retry(notice,error,load,'Showing this email only.');
    });
    section.checkLatest=async()=>{
      await initial;
      const before=seen;
      await load();
      return Boolean(before && before===seen);
    };
    return section;
  }
  async function replyWithEstimate(row,filename,refreshCase){
    await reload();
    let current=rows.find(item=>item.id===row.id);
    if(!current)throw Error('The source inquiry is unavailable.');
    if(current.reply_id && !current.my_reply){refreshCase?.(current);return;}
    if(!current.reply_id)await post(base+'/cases/'+current.id,{...current,action:'Draft reply'});
    await reload();current=rows.find(item=>item.id===row.id);
    if(!current)throw Error('Reopen the request to review its saved estimate.');
    refreshCase?.(current);compose(current,filename);
  }
  function documentReview(box){
    if(!tools.reviewDocument)return;
    return args=>tools.reviewDocument({...args,leave:()=>{
      if(!args.leave())return false;
      box.closest('.drawer')?.querySelector('.drawer-close')?.click();
      return !box.isConnected;
    }});
  }
  function compose(row,selectedFile='',fresh=false,confirmation=''){panel('Review Moses reply',async box=>{
    const loading='Loading reply and checking attachments…';
    box.classList.add('moses-intake');const feedback=el('p',loading);feedback.setAttribute('role','status');box.append(feedback);
    try{
      const url='/pds-business-mail/'+encodeURIComponent(row.reply_id);
      let draft=await fetchJSON(url);
      let answer=draft.customer_answer;
      const source=el('div','','moses-answer-source');
      function showSource(){
        source.hidden=!answer;
        source.replaceChildren();
        if(!answer)return;
        if(answer.filename){
          const link=el('a','View '+answer.document);
          link.href=base+'/cases/'+row.id+'/reply-pdf?revision='+encodeURIComponent(answer.revision);
          link.target='_blank';link.rel='noopener';
          source.append(link);
        }else source.append(el('strong','General policy only'));
        for(const note of answer.review||[])source.append(el('small',note));
      }
      showSource();box.append(source);
      const draftCue=draft.status==='draft'?el('div'):null;
      let history=conversation(row,draftCue);const heading=el('h4',draft.status==='submitted'?'Sent reply':'Reply draft');
      if(replyTopic(row) && draft.status==='draft'){
        const context=el('section','','moses-reply-context');
        const title={document:'Document question',billing:'Billing correction',schedule:'Scheduling request',parts:'Parts update',keys:'Key request',status:'Job update',question:'Customer question'}[replyTopic(row)];
        context.append(el('strong',title||'Customer request'),el('span',row.contextual_reply.summary));
        const thread=el('details');thread.append(el('summary','View email thread'),history);
        box.prepend(context,thread);
      }else box.prepend(history);
      if(draftCue){
        const origin=el('div','','moses-reply-origin');
        origin.append(el('strong','Replying to '+(from(row)||row.contact||'selected message')));
        CenterReview.timestamp(origin,row.received_at||row.created);
        box.prepend(origin,draftCue,history.photos);
      }else box.prepend(history.photos);
      box.append(button('Open request',()=>review(rows.find(item=>item.id===row.id)||row)),heading,el('p','From '+(draft.from||'Sender setup required')+' · Replies to '+draft.reply_to));
      const reference=el('div');
      reference.dataset.replyReference=row.id;box.append(reference);
      function showTicket(){
        reference.replaceChildren();
        const jump=row.ticket_override||(!row.ticket_detached&&row.reply_job_id);
        if(jump)reference.append(button('Open matched job',()=>tools.job(jump)));
        if(row.ticket_reference_changed&&draft.status==='draft')reference.append(el('p','Ticket link changed. Review the saved reply carefully before sending.','moses-date-flag'));
        reference.hidden=!reference.childElementCount;
      }
      reference.addEventListener('reference-changed',({detail})=>{
        const {version,ticket_override,ticket_detached,ticket_reference_changed}=detail;
        const fields={version,ticket_override,ticket_detached,ticket_reference_changed};
        Object.assign(row,fields);Object.assign(rows.find(r=>r.id===row.id)||{},fields);
        showTicket();
      });
      showTicket();
      const form=el('div','','moses-review-fields');
      // Don't accept edits until the initial attachment and saved recipients are loaded.
      // An inert field can still look editable on a slow connection.
      form.style.display='none';form.inert=true;box.append(form);
      const to=field(form,'To',draft.to.join('; ')),cc=field(form,'CC',draft.cc.join('; ')),subject=field(form,'Subject',draft.subject),body=field(form,'Reply',draft.body,'area');
      body.closest('label').classList.add('moses-reply-body');
      if(['schedule','status','parts'].includes(replyTopic(row))||['Schedule inquiry','Job status inquiry'].includes(row.kind)){
        const flag=el('small','Check availability before promising a date. Sending a reply does not schedule a visit.','moses-date-flag');
        body.after(flag);
        const check=()=>{flag.hidden=!/\b(?:today|tomorrow|this afternoon|this morning|next week|Monday|Tuesday|Wednesday|Thursday|Friday|Saturday|Sunday|(?:Jan(?:uary)?|Feb(?:ruary)?|Mar(?:ch)?|Apr(?:il)?|May|Jun(?:e)?|Jul(?:y)?|Aug(?:ust)?|Sep(?:tember)?|Oct(?:ober)?|Nov(?:ember)?|Dec(?:ember)?)\s+\d{1,2}|\d{1,2}\/\d{1,2})\b/i.test(body.value.split(/\n(?:Thanks|Thank you|Moses|Regards)[,.]?\s*\n/i)[0]);};
        body.addEventListener('input',check);check();
      }
      const files=el('p');form.append(files);
      const paperwork=row.kind==='Document request'&&!answer?.copy;
      const filePicker=el('input');filePicker.type='file';filePicker.accept='.pdf';filePicker.multiple=true;
      if(paperwork){
        const label=el('label','Choose current office PDFs');label.append(filePicker);form.append(label);
      }
      const docs=paperwork||answer?.copy?[]:(await fetchJSON(base+'/cases/'+row.id+'/estimates')).items;
      if(!box.isConnected||document.body.dataset.platform!=='pds')return;
      const select=field(form,'Saved estimate','','',['Select an estimate',...docs.map(d=>d.filename)]);
      const preview=el('a','View selected PDF','btn');preview.target='_blank';preview.rel='noopener';form.append(preview);
      const controls=el('div','','moses-case-actions'),approval=el('div','','moses-reply-origin');
      controls.style.display='none';controls.inert=true;
      approval.hidden=true;approval.setAttribute('role','status');box.append(approval,controls);
      let reviewed=false;
      if(draft.status==='draft'){
        const use=text=>{
          if(!confirmation && body.value!==text && !confirm('Use this confirmation in place of the current reply?'))return;
          body.value=text;body.dispatchEvent(new Event('input',{bubbles:true}));reviewed=false;
          feedback.textContent='Confirmation ready. Review recipients and save your draft before sending.';
        };
        if(confirmation)use(confirmation);
        window.OfficePreferences?.correction(form,'pds',row,fetchJSON,use,documentReview(box));
      }
      const uploaded=new Map(),removed=new Set();
      const save=async()=>{
        const ids=draft.attachments.filter(f=>!removed.has(f.id)).map(f=>f.id);
        for(const file of filePicker.files||[]){
          if(!uploaded.has(file)){
            const fd=new FormData();fd.append('file',file);
            const attachment=await fetchJSON(url+'/file',{method:'POST',body:fd});uploaded.set(file,attachment.id);
          }
          ids.push(uploaded.get(file));
        }
        draft=await fetchJSON(url,{method:'PUT',headers:{'Content-Type':'application/json'},body:JSON.stringify({
          version:draft.version,to:to.value,cc:cc.value,subject:subject.value,body:body.value,answer_revision:answer?.revision||'',attachment_ids:ids})});
        filePicker.value='';uploaded.clear();removed.clear();
      };
      const act=(label,fn)=>{const b=button(label,async()=>{
        if(!box.isConnected||controls.inert||document.body.dataset.platform!=='pds')return;
        controls.inert=form.inert=true;
        try{await fn();await reload();}catch(err){
          feedback.textContent=err.message;reviewed=false;
          if(box.isConnected)feedback.scrollIntoView({block:'nearest'});
        }
        finally{controls.inert=form.inert=false;update();}});controls.append(b);return b;};
      const reset=act('Use original thread recipients',async()=>{
        const defaults=await fetchJSON(base+'/cases/'+row.id+'/reply-defaults');
        to.value=defaults.to;cc.value=defaults.cc.join('; ');
        if(!draft.estimate_file || /^(?:re\s*:\s*)?(?:fw|fwd)\s*:/i.test(subject.value))subject.value=defaults.subject;
        reviewed=false;feedback.textContent='Thread recipients restored for review. Save to keep these changes.';
      });
      let acknowledgment;
      if(!replyTopic(row) && draft.status==='draft' && ['Estimate correspondence','Estimate approval','Work order correspondence'].includes(row.kind)){
        const original=await fetchJSON(base+'/cases/'+row.id+'/reply-defaults');
        if(original.approval_reply && body.value!==original.approval_reply){
          acknowledgment=act('Use approval acknowledgment in draft',async()=>{
            if(draft.status!=='draft')return;
            body.value=original.approval_reply;reviewed=false;
            feedback.textContent='Draft only. Nothing sent. Review the reply and save it for approval.';
          });
        }
      }
      const direct=docs.filter(doc=>doc.from_request);
      if(!selectedFile && draft.status==='draft' && !draft.estimate_file && direct.length===1 && row.kind==='Estimate request')selectedFile=direct[0].filename;
      let pendingFile=selectedFile;
      async function attachPending(){
        if(!pendingFile)return;
        draft=await post(base+'/cases/'+row.id+'/estimate-attachment',{version:draft.version,filename:pendingFile});
        body.value=draft.body;subject.value=draft.subject;cc.value=draft.cc.join('; ');
        pendingFile='';reviewed=false;
      }
      async function writeReply(explicit){
        if(draft.status!=='draft')return;
        const before=body.value,version=draft.version;
        if(explicit && before && !confirm('Generate new wording for this reply?'))return;
        const copy=await post(base+'/cases/'+encodeURIComponent(row.id)+'/reply-wording',{});
        if(!body.isConnected||body.value!==before||draft.version!==version)return;
        if(copy.generated){
          if(copy.customer_answer){answer=copy.customer_answer;showSource();}
          body.value=copy.body;body.dispatchEvent(new Event('input',{bubbles:true}));
          reviewed=false;
        }
        else if(explicit)feedback.textContent='AI wording is unavailable. You can edit the current draft.';
      }
      let rewrite;
      if(draft.status==='draft'){
        rewrite=act('Rewrite with Moses',()=>writeReply(true));
        if(fresh&&!answer)writeReply(false).catch(()=>{});
      }
      const dirty=()=>draft.status==='draft' && (answer?.revision!==draft.customer_answer?.revision||body.value!==draft.body||to.value!==draft.to.join('; ')||
        cc.value!==draft.cc.join('; ')||subject.value!==draft.subject||removed.size||filePicker.files?.length||pendingFile);
      const overlay=box.closest('.overlay');
      if(overlay && !overlay.editorGuard)overlay.editorGuard={leave(close){
        if(!dirty()||confirm('Discard unsaved edits to this reply?'))close();
      }};
      const saveButton=act('Save for approval',async()=>{
        await save();await attachPending();
        to.value=draft.to.join('; ');cc.value=draft.cc.join('; ');body.value=draft.body;subject.value=draft.subject;
        reviewed=true;feedback.textContent='Saved. Check the recipients, message and attachment before approving.';
      });
      const ready=()=>Boolean(reviewed && draft.status==='draft' && !dirty() &&
        draft.to.length && draft.subject.trim() && draft.body.trim() &&
        (select.selectedIndex<=0||draft.estimate_file===select.value));
      const send=act('Approve and send',async()=>{
        if(!ready()){reviewed=false;feedback.textContent='Review the latest changes and save again.';return;}
        // Recheck before submitting, including when the office leaves a draft open overnight.
        if(!await history.checkLatest()){
          reviewed=false;
          feedback.textContent='Nothing sent. Review the refreshed conversation and save for approval again.';
          if(history.parentElement.tagName==='DETAILS')history.parentElement.open=true;
          feedback.scrollIntoView({block:'nearest'});return;
        }
        if(!box.isConnected||document.body.dataset.platform!=='pds')return;
        if(!ready()){reviewed=false;feedback.textContent='The reply changed. Save it again before sending.';return;}
        try{draft=await post(url+'/send',{version:draft.version,approve:true});}
        catch(error){
          // A response can be lost after acceptance. Reload only the existing receipt.
          const checked=await fetchJSON(url).catch(()=>null);
          if(checked?.status==='draft')throw error;
          draft=checked||{...draft,status:'needs_review'};
        }
        if(draft.status==='submitted'){
          draftCue?.remove();box.querySelector('.moses-reply-origin')?.remove();
          heading.textContent='Sent reply';document.dispatchEvent(new Event('pds-job-work-changed'));
          const refreshed=conversation(row);
          history.photos.replaceWith(refreshed.photos);history.replaceWith(refreshed);history=refreshed;
          if(history.parentElement.tagName==='DETAILS')history.parentElement.open=true;
        }
        feedback.scrollIntoView({block:'nearest'});
      });
      function update(){
        const editable=draft.status==='draft';
        if(acknowledgment)acknowledgment.hidden=!editable;
        reset.hidden=!editable;if(rewrite)rewrite.hidden=!editable;
        for(const f of [to,cc,subject,body,select])f.disabled=!editable;
        const names=answer?.copy?[answer.copy.filename]:draft.attachments.map(f=>f.filename);
        files.textContent=names.length?'Attached: '+names.join(', '):'No attachment';
        if(answer?.copy)select.closest('label').hidden=true;
        if(paperwork){
          filePicker.disabled=!editable;
          const kept=draft.attachments.filter(f=>!removed.has(f.id));
          files.textContent=kept.length?'Attached: '+kept.map(f=>f.filename).join(', '):'No attachment';
          if(editable)for(const file of kept)files.append(button('Remove '+file.filename,()=>{
            removed.add(file.id);reviewed=false;update();
          }));
        }
        // An estimate linked by the server must stay attached or be replaced by a linked PDF.
        select.options[0].disabled=Boolean(draft.estimate_file);
        preview.hidden=select.selectedIndex<=0;preview.href=select.selectedIndex>0?'/documents/download/'+encodeURIComponent(select.value)+'?inline=1':'';
        saveButton.disabled=!editable;send.disabled=!ready();
        send.classList.toggle('btn-orange',!send.disabled);
        saveButton.classList.toggle('btn-orange',editable&&send.disabled);
        approval.hidden=!reviewed||!editable;
        if(!approval.hidden && send.disabled){
          approval.textContent='Check the recipient, subject and reply. Save again before sending.';
        }else if(!approval.hidden){
          approval.replaceChildren(el('strong','Ready for '+draft.to.join(', ')),el('small','Subject · '+draft.subject));
          if(draft.cc.length)approval.append(el('small','CC '+draft.cc.join(', ')));
          approval.append(el('small',names.length?'Files · '+names.join(', '):'No files to send'));
        }
        if(!editable)feedback.replaceChildren(el('span',draft.status==='submitted'?'Accepted by the email provider.':'Check provider delivery before taking further action.'));
        if(draft.status==='submitted')feedback.append(' ',CenterReview.delivery(fetchJSON,'pds',row.id));
      }
      form.oninput=()=>{if(reviewed)feedback.textContent='Unsaved changes';reviewed=false;update();};select.onchange=()=>{pendingFile=select.selectedIndex?select.value:'';reviewed=false;feedback.textContent=pendingFile?'Save for approval to use this PDF.':'';update();};
      if(selectedFile||draft.estimate_file)select.value=selectedFile||draft.estimate_file;
      if(selectedFile && draft.status==='draft'){
        form.inert=controls.inert=true;send.disabled=true;
        try{await attachPending();feedback.textContent='Estimate PDF attached. Review the reply and save for approval.';}
        catch(err){feedback.textContent=err.message+' Save for approval to retry attaching the PDF.';}
        finally{form.inert=controls.inert=false;}
      }
      if(!docs.length)select.closest('label').hidden=true;
      form.inert=controls.inert=false;update();
      if(feedback.textContent===loading)feedback.textContent='';
      form.style.removeProperty('display');controls.style.removeProperty('display');
    }catch(err){feedback.textContent=err.message;}
  });}
  const orderPath='/pds-purchase-orders?payables=true&case_link=true';
  const orderCode=value=>String(value||'').trim().toUpperCase().replace(/^PO[-# ]*(?=\d)/,'').replace(/^0+(?=\d)/,'');
  const orderText=value=>String(value||'').trim().toLowerCase().replace(/[^\p{L}\p{N}]+/gu,'');
  const orderRefs=o=>[o.po_number,o.desktop_order?.po_number,o.quickbooks_number,o.quickbooks_returned_number];
  const orderNames=o=>{
    const qb=o.desktop_order?.po_number||o.quickbooks_number||o.quickbooks_returned_number;
    return [!String(o.id||'').startsWith('qbpo-')&&poLabel(o.po_number),qb&&'QuickBooks #'+qb].filter(Boolean).join(' · ')||poLabel(o.po_number);
  };
  function matchOrders(orders,reference){
    const wanted=orderCode(reference);
    return wanted?orders.filter(order=>orderRefs(order).some(n=>orderCode(n)===wanted)):[];
  }
  function orderSource(area,row){
    const info=el('section','','moses-order-source'),body=pdsMailView.message(row);
    const title=pdsMailView.subject(row),excerpt=pdsMailView.excerpt(row,body.text||row.request_excerpt||row.scope,176);
    info.append(el('strong',title),el('small',from(row)||row.customer||'Sender unavailable'));
    const facts=[poLabel(row.po_number),row.vendor_order_number&&'Order '+row.vendor_order_number,
      row.bill_number&&'Bill '+row.bill_number,row.tracking&&[row.carrier||'Tracking',row.tracking].join(' '),
      row.shipment_eta&&'ETA '+row.shipment_eta].filter(Boolean);
    if(facts.length)info.append(el('b',facts.join(' · ')));
    if(excerpt)info.append(el('span',excerpt));
    const files=(row.files||[]).filter(f=>!f.signature_image);
    if(row.body||files.length){
      const full=el('details');
      full.append(el('summary',files.length?'Original email · '+files.length+' file'+(files.length===1?'':'s'):'Original email'));
      if(row.body)full.append(el('div',row.body,'moses-message'));
      for(const f of files){
        const a=el('a',f.name);a.href=base+'/files/'+encodeURIComponent(f.id)+(/\.(pdf|png|jpe?g)$/i.test(f.name)?'?preview=true':'');
        a.target='_blank';a.rel='noopener';full.append(a);
      }
      info.append(full);
    }
    area.append(info);
  }
  function orderCandidate(order,row,exact,message){
    const remote=order.desktop_order||{},extra=order.link_review||{};
    const prefs=order.shipping_updates||[];
    const tracking=[order.tracking_number,...Object.keys(order.shipment_notices||{}),...prefs.map(p=>p.tracking)];
    const refs=[order.vendor_order_number,order.sro_number,...prefs.map(p=>p.vendor_order_number)];
    const job=extra.job_number||order.work_order_number||order.work_order;
    const client=extra.customer||order.customer;
    const site=extra.site||order.service_address||order.ship_to||remote.ship_to;
    const supplier=order.vendor||order.supplier||remote.supplier;
    const status=remote.status||order.received_status||order.status;
    const shipment=row.tracking&&tracking.some(t=>orderText(t)===orderText(row.tracking));
    const vendorRef=row.vendor_order_number&&refs.some(r=>orderText(r)===orderText(row.vendor_order_number));
    const vendor=row.customer && orderText(supplier) && orderText(row.customer)===orderText(supplier);
    const atSite=row.address && orderText(site) && orderText(row.address)===orderText(site);
    const hint=[exact&&'PO number',shipment&&'Tracking',vendorRef&&'Supplier order',atSite&&'Site',vendor&&'Supplier'].filter(Boolean);
    let raw=order.line_items;
    if(typeof raw==='string')try{raw=JSON.parse(raw);}catch{raw=[];}
    const lines=[...(Array.isArray(raw)?raw:[]),...(Array.isArray(remote.lines)?remote.lines:[])].filter(Boolean);
    const parts=[...new Set(lines.map(line=>{
      const name=line.part_number||line.sku||line.item,qty=line.quantity||line.qty;
      return [qty&&qty+'×',name,line.description!==name&&line.description].filter(Boolean).join(' ');
    }).filter(Boolean))];
    // Soft matches rank suggestions only. Never select an order by a text resemblance.
    const mentioned=value=>{const key=orderText(value);return key.length>=5&&message.includes(key);};
    const part=lines.find(line=>mentioned(line.part_number||line.sku||line.item)||mentioned(line.description));
    if(part)hint.push('Part');
    const context=[order.description,job,site,client,supplier].some(mentioned);
    if(context&&!atSite&&!vendor)hint.push('Email text');
    const score=(exact?64:0)+(shipment?32:0)+(vendorRef?16:0)+(atSite?8:0)+(part?4:0)+(vendor?2:0)+(context?1:0);
    const title=orderNames(order),meta=[supplier,order.date||remote.po_date,status].filter(Boolean).join(' · ');
    const place=[job&&'Job '+job,client,site].filter(Boolean).join(' · ');
    const notes=[order.description,order.notes,remote.memo].filter(Boolean);
    const index=[title,...orderRefs(order),meta,place,...notes,...tracking,...refs,...parts,order.ship_to,remote.ship_to,remote.supplier].map(orderText).join(' ');
    const references=[...new Set([...refs.filter(Boolean).map(v=>'Order '+v),...tracking.filter(Boolean).map(v=>'Tracking '+v)])];
    return {order,title,meta,place,index,parts,notes,references,score,hint,blocked:extra.blocked,day:String(order.date||remote.po_date||'')};
  }
  function orderPicker(parent,row,orders){
    const picker=el('section','','moses-order-picker'),intro=el('div','','moses-order-reason'),matches=matchOrders(orders,row.po_number);
    const select=el('select'),search=el('input',null,'input'),count=el('small'),list=el('div','','moses-order-list');
    select.setAttribute('aria-label','Purchase order');select.hidden=true;
    select.append(new Option('Choose a purchase order',''));
    search.type='search';search.placeholder='Supplier, part, job, address or PO';
    search.setAttribute('aria-label','Search purchase orders');count.setAttribute('role','status');
    picker.append(intro,search,count,list,select);parent.append(picker);
    const message=orderText((row.subject||'')+' '+(pdsMailView.message(row).text||row.scope||'').slice(0,2400));
    const entries=orders.map(o=>orderCandidate(o,row,matches.includes(o),message)).sort((a,b)=>
      Number(Boolean(a.blocked))-Number(Boolean(b.blocked))||b.score-a.score||b.day.localeCompare(a.day));
    const detail=row.shipment_review;
    const conflict=row.bill_conflicts?.includes('po_number')||matches.length>1;
    const suggested=!conflict&&detail?.status==='linked'?orders.find(o=>o.id===detail.order_id):
      !detail&&!conflict&&matches.length===1?matches[0]:null;
    intro.textContent=conflict?'Conflicting PO references. Check the supplier and site.':detail?.summary||
      (matches.length?'Check the order against the email.':row.po_number?'Moses couldn’t find '+poLabel(row.po_number)+'.':'Moses couldn’t identify one PO.');
    if(detail?.status==='waiting')intro.append(el('small','Moses will check again after Web Connector runs.'));
    for(const item of entries){
      const option=new Option(item.title,item.order.id);option.disabled=Boolean(item.blocked);select.append(option);
    }
    if(suggested && !suggested.link_review?.blocked)select.value=suggested.id;
    let limit=4;
    function choose(id){
      list.scrollTop=0;select.value=id;
      select.dispatchEvent(new Event('change',{bubbles:true}));
    }
    function draw(){
      const tokens=search.value.split(/\s+/).map(orderText).filter(Boolean);
      const visible=entries.filter(item=>select.value?item.order.id===select.value:tokens.every(t=>item.index.includes(t)));
      count.textContent=select.value?'Selected PO':tokens.length?visible.length+' found':entries[0]?.score?'Possible matches first':'Recent purchase orders';
      list.replaceChildren();
      if(!visible.length){
        list.append(el('span',tokens.length?'No PO matches this search.':'No POs are available. Check Web Connector or leave this email for review.'));
        if(tokens.length)list.append(button('Clear search',()=>{search.value='';draw();search.focus();}));
      }
      for(const item of visible.slice(0,limit)){
        const selected=select.value===item.order.id;
        const b=button('',()=>choose(selected?'':item.order.id));b.className='moses-order-choice';
        b.setAttribute('aria-pressed',String(selected));b.disabled=Boolean(item.blocked);
        b.append(el('strong',item.title),el('span',item.meta));
        if(item.place)b.append(el('span',item.place));
        const reference=item.references.find(v=>tokens.some(t=>orderText(v).includes(t)));
        if(reference)b.append(el('span',reference));
        const parts=[...item.parts,...item.notes];
        const matching=parts.find(p=>tokens.some(t=>orderText(p).includes(t)))||
          parts.find(p=>orderText(p).length>=5&&message.includes(orderText(p)));
        const shown=matching?[matching,...parts.filter(p=>p!==matching)]:parts;
        if(shown.length)b.append(el('small',shown.slice(0,2).map(s=>s.length>120?s.slice(0,119)+'…':s).join(' · ')+(shown.length>2?' · +'+(shown.length-2)+' more':'')));
        const hint=item.hint.length?'Matches '+item.hint.join(' · '):'';
        b.append(el('b',item.blocked||(selected?'✓ Selected · Change PO':hint||'Select PO')));
        list.append(b);
      }
      if(visible.length>limit)list.append(button('Show more ('+(visible.length-limit)+')',()=>{limit+=8;draw();}));
    }
    search.oninput=()=>{limit=4;list.scrollTop=0;if(select.value)choose('');else draw();};
    select.addEventListener('change',draw);draw();
    return select;
  }
  async function readSource(file){
    const resp=await fetch(base+'/files/'+encodeURIComponent(file.id),{credentials:'same-origin'});
    if(!resp.ok)throw Error('The original attachment could not be opened.');
    return new File([await resp.blob()],file.name);
  }
  function logCall(){panel('Log phone call',box=>{
    box.classList.add('moses-intake');
    const form=groupFields(box,'Caller and request');
    const caller=field(form,'Caller name'),phone=field(form,'Callback number','','tel'),company=field(form,'Company'),address=field(form,'Service address');
    const message=field(form,'What did the caller request?','','area'),feedback=el('p');
    const key=crypto.randomUUID();
    box.append(feedback,button('Add call for review',async e=>{
      const btn=e.currentTarget;btn.disabled=true;
      try{
        const result=await post(base+'/phone-note',{request_id:key,caller:caller.value,callback:phone.value,company:company.value,address:address.value,message:message.value});
        tab='Inbox';channel='All sources';await reload();
        box.closest('.drawer').querySelector('.drawer-close').click();review(rows.find(r=>r.id===result.id));
      }catch(error){feedback.textContent=error.message;btn.disabled=false;}
    },true));
  });}
  function manual(){panel('Enter email manually',box=>{
    box.classList.add('moses-intake');
    const manualFields=groupFields(box,'Message details');
    const lane=field(manualFields,'Inbox',tab==='Accounting'?'Accounting':'Reception','',['Reception','Accounting']);
    const sender=field(manualFields,'From'),title=field(manualFields,'Subject'),body=field(manualFields,'Original email','','area');
    const file=field(manualFields,'Photos or documents','','file');file.multiple=true;
    const status=el('p');status.setAttribute('role','status');
    box.append(el('small','Moses files verified purchases and receipts. Replies stay with you.'),status,button('Add for review',async e=>{
      const b=e.currentTarget;b.disabled=true;
      try{
        const fd=new FormData();for(const [key,v] of Object.entries({lane:lane.value,sender:sender.value,subject:title.value,body:body.value}))fd.append(key,v);
        for(const f of file.files)fd.append('files',f);
        const result=await fetchJSON(base+'/manual',{method:'POST',body:fd});tab='Inbox';
        status.textContent=result.filing_warning||'Saved. Loading the result…';
        try{await reload();}catch{status.textContent='Saved. Reopen Moses Center to see the result.';return;}
        const item=rows.find(r=>r.id===result.id);
        if(!item){status.textContent='Saved. Check History for the original.';return;}
        box.closest('.drawer')?.querySelector('.drawer-close')?.click();
        review(item);
      }catch(err){b.disabled=false;status.textContent=err.message;}
    },true));
  });}
  function reviewFacts(section,pairs){
    const facts=el('dl');
    for(const [label,value] of pairs){
      if(value)facts.append(el('dt',label),el('dd',value));
    }
    if(facts.children.length)section.append(facts);
  }
  function billingReview(review){
    const section=el('section','','moses-order-review');
    section.append(el('h4',review.summary));
    reviewFacts(section,[['Invoice email',review.emails.join('\n')],['Terms mentioned',review.terms.join(' · ')],['Proposed Bill To',review.bill_to]]);
    const status=el('small','');status.setAttribute('role','status');
    const copy=(label,text)=>button(label,async()=>{
      try{await navigator.clipboard.writeText(text);status.textContent='Copied.';}
      catch{status.textContent='Select the text above to copy it.';}
    });
    const actions=el('div','','moses-case-actions');
    if(!review.ambiguous){
      if(review.emails.length===1)actions.append(copy('Copy invoice email',review.emails[0]));
      if(review.terms.length===1)actions.append(copy('Copy terms',review.terms[0]));
      if(review.bill_to)actions.append(copy('Copy Bill To',review.bill_to));
    }
    const note=review.ambiguous?'Check the original message for old or conflicting details.':'Verify the request before changing customer billing.';
    section.append(el('p',note+' No changes saved.','hint'),actions,status);
    return section;
  }
  function supplyReview(row,kind){
    const bill=kind==='Supplier bill',shipment=kind==='Shipment';
    const section=el('section','','moses-order-review moses-supply-review');
    const names={'Supplier bill':'Bill details','Will-call pickup':'Ready for pickup','Order confirmation':'Order acknowledged','Shipment':'Shipment details'};
    section.append(el('h4',row.pickup_pending?'Will call · Awaiting availability':names[kind]));
    reviewFacts(section,[['Supplier',row.customer],['Purchase order',row.po_number],['Supplier order',row.vendor_order_number],
      ['Invoice',bill&&row.bill_number],['Bill total',bill&&row.amount&&'$'+row.amount],['Due',bill&&row.due_date],
      ['Carrier',shipment&&row.carrier],['Tracking',shipment&&row.tracking],['Expected delivery',shipment&&row.tracking&&row.shipment_eta]]);
    if(row.state==='Review'){
      const steps={'Supplier bill':'Confirm the invoice and total before recording the bill.','Shipment':'Check the tracking against the purchase order.',
        'Order confirmation':'Match the supplier’s acknowledgment to the purchase order.','Will-call pickup':'Match the notice to the purchase order and coordinate collection.'};
      const missing=!row.po_number?' Choose the matching PO.':'';
      if(row.packing_source)steps[kind]='Review the original slip against the order. Confirm quantities separately when goods arrive.';
      if(row.pickup_pending)steps[kind]='Confirm availability with the supplier before pickup.';
      const match=shipping(kind) && row.shipment_review;
      if(match){
        section.append(el('strong',match.summary));
        if(match.status==='waiting')section.append(el('p','Moses will check again after Web Connector refreshes purchasing.','hint'));
        if(match.status==='review')section.append(el('p','Confirm the supplier and the open order before linking this notice.','hint'));
      }else section.append(el('p',steps[kind]+missing,'hint'));
    }
    return section;
  }
  function providerActions(order,continueIntake){
    const actions=el('div','','moses-provider-actions'),links=order.links||{};
    const shared=links.accept && links.accept===links.decline;
    const choices=shared?[['review',links.accept]]:[['accept',links.accept],['decline',links.decline]];
    if(links.review && !choices.some(([,url])=>url===links.review))choices.push(['review',links.review]);
    if(links.portal && !choices.some(([,url])=>url===links.portal))choices.push(['portal',links.portal]);
    const labels={review:'Review and respond',portal:'Open provider portal',accept:'Accept',decline:'Decline'};
    for(const [key,url] of choices){
      if(!url)continue;
      const action=button(labels[key],()=>{
        if((key==='accept'||key==='decline') && !confirm('Opening this button may '+key+' the order with the provider. Continue?'))return;
        if(key==='review' && !confirm('Continue to the provider’s response page? The provider controls how the response is recorded.'))return;
        window.open(url,'_blank','noopener,noreferrer');
        if(key==='accept' || key==='review')continueIntake?.();
      });
      action.classList.add('moses-provider-button','moses-provider-'+key);actions.append(action);
    }
    return actions;
  }
  function visitStatus(r){
    if(r.auto_visit)return r.confirmation==='accepted'?'Visit scheduled · Confirmation sent':'Visit scheduled · Check confirmation';
    const plan=r.visit_watch;
    if(!plan)return r.visit_note?'Visit needs review':'';
    return {watching:'Waiting for visit approval',paused:'Visit watch paused',off:'Automatic scheduling off',review:'Visit needs review',
      booked:'Visit scheduled · Check confirmation',confirmed:'Visit scheduled · Confirmation sent',check:'Visit scheduled · Check confirmation'}[plan.state]||'';
  }
  function visitPanel(r,changed){
    const plan=r.visit_watch||r.visit_option;
    const area=el('section','','moses-order-review moses-visit-watch');
    area.append(el('h4',visitStatus(r)||'One estimating visit'));
    const notice=el('p','','hint');notice.setAttribute('role','status');
    async function setWatch(e,payload){
      e.currentTarget.disabled=true;
      try{
        await post(base+'/cases/'+encodeURIComponent(r.id)+'/visit-watch',{version:r.version,...payload});
        await reload();changed(rows.find(item=>item.id===r.id));
      }catch(err){notice.textContent=err.message;area.querySelectorAll('button').forEach(b=>b.disabled=false);}
    }
    if(r.visit_option){
      const options=el('details');options.append(el('summary','Set up one automatic confirmation'));
      const dates=groupFields(options,'Allowed visit dates · Pacific time');
      const start=field(dates,'From date',plan.start,'date'),end=field(dates,'Through date',plan.end,'date');
      const last=el('label','Last day ends at noon'),half=el('input');
      half.type='checkbox';half.checked=true;last.prepend(half);options.append(last);
      options.append(el('p','Only a direct approval with a jobsite, named contact and exact time can book a free estimator. Weekdays, 8 AM–3 PM, at least 48 hours ahead. Last start on a half day is 11 AM.'),
        el('p','Moses will confirm the assessment date, time, site and contact once with '+[plan.target,...plan.cc].join(', ')+'. Repairs and vendor terms stay with the office.'),
        button('Enable one visit and reply',e=>setWatch(e,{enable:true,confirm:true,start:start.value,end:end.value,half_day:half.checked}),true));
      area.append(options);
    }else if(plan?.state==='watching'){
      area.append(el('p',plan.start+' – '+plan.end+(plan.half_day?' · Last day ends at noon':'')+' · Pacific time'),
        el('p','One confirmation to '+[plan.target,...plan.cc].join(', ')+'. '+(plan.parent?'Watching the exact sent email.':'Only an authenticated reply quoting the sent message qualifies.')),
        button('Stop automatic scheduling',e=>setWatch(e,{enable:false})));
    }else{
      area.append(el('p',r.visit_note||plan?.note||'Review this visit manually.'));
      if(plan?.state==='check'||r.confirmation==='check')area.append(el('p','Check delivery before resending. The visit is already on the calendar.'));
    }
    area.append(notice);return area;
  }
  function review(initial,firstAction=''){panel(initial.channel==='Phone'?'Review phone call':'Review email',box=>{
    box.classList.add('moses-intake');let r=initial;
    function paint(){
      box.replaceChildren();
      const info=el('section','','moses-review-summary');
      info.append(el('small',r.routing_pending && statusLabel(r)==='Needs review'?'Inquiry · Suggested type':statusLabel(r)),el('strong',identifiedKind(r)),el('h3',pdsMailView.subject(r)));
      info.append(el('p','From · '+(from(r)||'Sender unavailable')));
      if(r.channel==='Phone' && r.phone){
        const call=el('a','Call '+r.phone,'btn');call.href='tel:'+r.phone.replace(/[^0-9+]/g,'');info.append(call);
      }
      if(r.triage)reviewFacts(info,[['Priority',r.triage.level],['Reason',r.triage.reason]]);
      if(r.kind==='Large-scale bid' && r.bid_facts)reviewFacts(info,Object.entries(r.bid_facts));
      if(r.kind==='Expense receipt' && r.expense_review){
        const x=r.expense_review;
        reviewFacts(info,[['Merchant',x.vendor],['Category',x.category],['Amount',x.amount&&'$'+x.amount],['Payment',x.payment_evidence]]);
      }
      if(r.forwarded_by)info.append(el('p',forwarded(r)));
      if(!r.job_id && !r.routing_pending && ['Estimate request','Service request'].includes(r.kind)){
        if(r.ready_work){
          const ready=el('div','','moses-ready-summary');
          ready.append(el('strong',r.ready_work.bucket==='dispatch'?'Dispatch draft':'Sales lead draft'),
            el('span',r.ready_work.title),el('span',r.ready_work.address));
          info.append(ready);
        }else info.append(el('p',r.kind==='Estimate request'?'Save the estimate to attach its PDF to your reply.':'Create the job from this request, or start a reply now.','hint'));
        if(r.owner)info.append(el('small','Office contact · '+r.owner));
      }
      if(r.review_flag)info.append(el('p','⚑ '+r.review_flag,'moses-flag-note'));
      if(r.payment_confirmation){
        const payment=r.payment_confirmation;
        info.append(el('h4',payment.kind||'Payment notice'));
        reviewFacts(info,[['Party',payment.party],['Amount',payment.amount&&'$'+payment.amount],
          ['Invoice',payment.invoice_number],['Reference',payment.reference],['Date',payment.date]]);
        info.append(el('p',r.payment_id?'Matched to a recorded payment.':'Check the ledger before marking anything paid.','hint'));
      }
      if(r.moses_cc)info.append(el('span','Moses was CC’d','moses-copy-label'));
      const refs=[r.job_reference && 'Referenced job or estimate '+r.job_reference,r.bill_number&&((r.kind==='Invoice receipt confirmation'||r.kind==='Invoice correspondence')?'Invoice ':'Bill ')+r.bill_number,
        poLabel(r.po_number),r.due_date&&'Due '+r.due_date,shipping(identifiedKind(r))&&r.tracking&&'Tracking '+r.tracking];
      const summaryKind=identifiedKind(r),supply=summaryKind==='Supplier bill'||shipping(summaryKind);
      if(!supply && refs.some(Boolean))info.append(el('p',refs.filter(Boolean).join(' · ')));
      if(!(identifiedKind(r)==='Customer purchase order' && r.job_reference)){
        const excerpt=r.billing_review?.evidence||pdsMailView.excerpt(r,r.scope?.trim().split(/\n(?:From:|-----Original Message-----)/i)[0]||r.request_excerpt,260);
        if(excerpt)info.append(el('blockquote',excerpt));
      }
      if(r.estimate_review==='supplier_reprice')info.append(el('p','The customer requested updated pricing before giving final approval. Confirm the revised amount and any spending limit.','hint'));
      if(r.estimate_review==='site_visit' && !r.visit_watch)info.append(el('p','The customer asked for an estimating visit. Review the sales lead and confirm a date with the customer.','hint'));
      if(r.estimate_review==='after_service')info.append(el('p','The customer requested service and pricing. Include the estimate follow-up in the technician’s visit notes.','hint'));
      if(r.kind==='Service concern')info.append(el('p','Check the previous visit and technician notes before responding.','hint'));
      if(r.state==='Review' && r.routing_pending && identifiedKind(r)==='Customer purchase order' && !r.job_reference)info.append(el('p','Apply this purchase order to a new or existing job.'));
      box.append(info);
      window.PdsTicketMail?.bind(box,r,fetchJSON,tools,updated=>{
        const current=rows.find(x=>x.id===updated.id);
        if(current)Object.assign(current,updated);
      });
      if(r.visit_option||r.visit_watch||r.visit_note)box.append(visitPanel(r,updated=>{if(updated){r=updated;paint();}}));
      if(supply)box.append(supplyReview(r,summaryKind));
      if(r.billing_review)box.append(billingReview(r.billing_review));
      window.OfficePreferences?.correction(info,'pds',r,fetchJSON,async text=>{
        try{
          if(r.reply_id){if(confirm('Use this confirmation in place of the current reply?'))compose(r,'',false,text);return}
          const result=await post(base+'/cases/'+r.id,{...r,action:'Draft reply'});
          await reload();compose(rows.find(item=>item.id===r.id)||result,'',false,text);
        }catch(err){info.append(el('p',err.message))}
      },documentReview(box));
      if(r.vendor_onboarding?.items?.length){
        const packet=r.vendor_onboarding,reminder=r.vendor_reminder;
        const section=el('section','','moses-order-review');
        section.append(el('h4','Vendor paperwork'));
        reviewFacts(section,[['Customer',r.customer],['Application',packet.initial && 'Initial registration'],
          ['Previous expiry',packet.previous_expiry],['Application due',packet.due || (packet.deadline_days && 'Within '+packet.deadline_days+' days of original notice')],
          ['Stated term',packet.term],['Registration fee',packet.fee]]);
        const list=el('div','','moses-paperwork-items'),status=el('small');
        status.setAttribute('role','status');
        for(const item of packet.items){
          const label=el('label'),check=el('input');check.type='checkbox';
          check.checked=(r.paperwork_complete||[]).includes(item);
          check.disabled=!['Review','Approved'].includes(r.state);
          check.onchange=async()=>{
            list.inert=true;
            try{
              r=await post(base+'/cases/'+r.id+'/paperwork',{version:r.version,item,complete:check.checked});
              await reload();paint();
            }catch(error){check.checked=!check.checked;status.textContent=error.message;}
            finally{list.inert=false;}
          };
          label.append(check,document.createTextNode(item));list.append(label);
        }
        section.append(list,status);
        if(reminder?.task?.done || reminder?.deleted){
          section.append(el('small',reminder.deleted?'Follow-up removed from calendar':'Calendar follow-up completed'));
        }else if(reminder && window.PDSCalendarTasks){
          section.append(button(reminder.task?.id?'Edit calendar follow-up':'Set calendar follow-up',()=>{
            const draft={id:reminder.id,title:('Vendor paperwork · '+(r.customer||r.subject)).slice(0,160),date:packet.due,
              notes:[r.subject,...packet.items,packet.due && 'Application due '+packet.due].filter(Boolean).join('\n')};
            PDSCalendarTasks.edit(reminder.task?.id?reminder.task:null,true,async()=>{
              await reload();r=rows.find(item=>item.id===r.id)||r;paint();
            },draft);
          }));
        }
        info.append(section);
      }
      if(!r.vendor_onboarding?.items?.length && r.requested_documents?.length)info.append(el('p','Requested paperwork · '+r.requested_documents.join(' and ')));
      const order=r.work_order_review||{},visit=r.visit_review;
      if(r.work_order_review||visit?.minimum){
        const decision=el('section','','moses-order-review');
        decision.append(el('h4',r.work_order_review?'Work order details':'Service visit'));
        reviewFacts(decision,[['Account / issued by',order.account],['Provider',order.portal_name],['Customer',order.customer!==order.site&&order.customer],
          ['Service location',order.site],['Jobsite address',order.address],['Priority',order.priority],
          ['Source NTE',order.nte&&'$'+order.nte],['Requested NTE',order.requested_nte&&'$'+order.requested_nte+' · check approval'],
          ['Requested work',order.scope],['Site instructions',order.instructions]]);
        if(visit?.minimum){
          const pricing=el('div','','moses-visit-cost'+(visit.needs_review?' moses-limit-review':''));
          pricing.append(el('strong','PDS single-tech minimum · '+visit.minimum),el('small',visit.breakdown),el('p',visit.comparison));
          if(visit.crew_note)pricing.append(el('p',visit.crew_note));
          decision.append(pricing);
        }
        if(order.nte_conflict)decision.append(el('p','The source lists different NTE amounts. Verify the authorized limit before accepting.'));
        if(order.reported_status)decision.append(el('strong',order.reported_status));
        if(r.office_accepted_at)decision.append(el('strong','Office confirmed provider acceptance'));
        if(order.acceptance_required && !r.office_accepted_at){
          decision.append(el('strong','Provider acceptance required','moses-acceptance-flag'));
          const actions=providerActions(order,()=>{
            if(r.state==='Review' && r.kind==='Service request' && !r.routing_pending){
              editor.open=true;editor.scrollIntoView({block:'start'});
            }
          });
          if(actions.children.length)decision.append(actions);
          else decision.append(el('p','Use the original email or provider app to review and respond.'));
          if(r.state==='Review' && r.kind==='Service request' && !r.routing_pending){
            decision.append(button('I accepted with provider · review job',async event=>{
              event.currentTarget.disabled=true;
              try{await save('Save review',{accepted_by_office:true});box.querySelector('.moses-intake-editor')?.scrollIntoView({block:'start'});}
              catch(error){status.textContent=error.message;event.target.disabled=false;}
            }));
          }
        }
        if(decision.children.length>1)box.append(decision);
      }
      const original=el('details'),fileCount=(r.files||[]).length;
      original.open=['Large-scale bid','Signed agreement'].includes(firstAction);
      if(r.channel==='Phone'){
        original.append(el('summary','Original call notes'),el('p',r.body));
        const photos=photoStrip(photosIn([r]));
        if(photos)info.after(photos);
      }else{
        const history=conversation(r,null,firstAction==='Conversation');
        original.open=original.open||firstAction==='Conversation';
        original.append(el('summary','Original email'+(fileCount?' and attachments ('+fileCount+')':'')),history);
        info.after(history.photos,original);
      }
      if(r.kind==='Work order correspondence')info.append(el('p','Review the current request and any customer confirmation before changing the job.','hint'));
      if(r.signature_review)info.append(el('p','Possible signed estimate return. Check the signed page, estimate number and scope before recording approval.','hint'));
      for(const file of r.files||[]){
        if(!file.excerpt)continue;
        const preview=el('details');preview.append(el('summary',file.name+' · extracted text'),el('p',file.excerpt,'moses-message'));original.append(preview);
      }
      const links=new Set([...(r.source_links||[]),...(r.body||'').match(/https?:\/\/[^\s<>"\]]+/gi)||[]]);
      for(const raw of links){
        try{
          const url=new URL(raw.replace(/[.,;)>]+$/,''));
          if(!['https:','http:'].includes(url.protocol)||url.username||url.password)continue;
          if(pdsMailView.promotional(url))continue;
          if(/(?:accept|decline|unsubscribe|approve|reject|confirm-action|acknowledge)/i.test(url.pathname+url.search))continue;
          const isSource=['Large-scale bid','Signed agreement','Shipment','Order confirmation','Customer purchase order'].includes(r.kind);
          if(!isSource)continue;
          const a=el('a','Open link · '+url.hostname,'btn');a.href=url.href;a.target='_blank';a.rel='noopener noreferrer';original.append(a);
        }catch{}
      }
      const editor=el('details'),form=el('div','','moses-review-fields');
      let edited=false;
      for(const event of ['input','change'])editor.addEventListener(event,()=>{edited=true;});
      editor.append(el('summary',r.state==='Review'?'Edit intake details':'Intake details'),form);
      for(const w of r.warnings){
        if(w.startsWith('Photo attached. Open the image to review its details: ') && photosIn([r]).some(item=>w.endsWith(': '+item.file.name)))continue;
        box.append(el('p',w,'hint'));
      }
      const routing=groupFields(form,'Routing'),people=groupFields(form,'Customer and contact'),work=groupFields(form,'Request details');
      const kind=field(routing,'Message type / destination',identifiedKind(r),'',kinds),owner=ownerField(routing,r.owner);
      const priority=['Service request','Schedule inquiry','Job status inquiry','Service concern','Question'].includes(r.kind)
        ?field(routing,'Office priority',r.office_priority||r.triage?.level||'Routine','',['Routine','Clarify urgency','Priority callback','Immediate review']):null;
      const customer=field(people,'Customer or supplier',r.customer),contact=field(people,'Reply email',r.contact),
        siteContact=field(people,'Site contact',r.site_contact),phone=field(people,'Contact phone',r.phone),address=field(people,'Jobsite',r.address);
      const po=field(work,'PO number',r.po_number),scope=field(work,identifiedKind(r)==='Large-scale bid'?'Bid scope and deadlines':['Job status inquiry','Schedule inquiry','Question'].includes(identifiedKind(r))?'Customer question':'Scope',r.scope,'area'),note=field(work,'Office note',r.note,'area');
      if(['Question','Job status inquiry','Schedule inquiry','Large-scale bid'].includes(kind.value)&&!po.value)po.closest('label').hidden=true;
      const billFields={};
      if(identifiedKind(r)==='Supplier bill'){
        const refs=groupFields(form,'Order and invoice references');
        work.before(refs);refs.append(po.closest('label'));
        for(const [key,label,type] of [['vendor_order_number','Vendor order #','text'],['bill_number','Supplier invoice #','text'],
          ['amount','Bill total','text'],['bill_date','Bill date','date'],['due_date','Due date','date']]){
          billFields[key]=field(refs,label,r[key],type);
        }
        billFields.amount.inputMode='decimal';
        for(const input of [address,siteContact,phone])if(!input.value)input.closest('label').hidden=true;
      }
      const acceptance=groupFields(form,'Work order acceptance');
      const flag=field(acceptance,'Work order acceptance required','','checkbox');flag.checked=r.acceptance;
      if(r.state==='Review' && ['Service request','Estimate request','Customer purchase order'].includes(r.kind)){
        const needed=el('p','','hint');needed.setAttribute('role','status');form.append(needed);
        function ask(){
          const missing=[[customer,'customer name'],[address,'jobsite address'],[scope,'requested work'],[siteContact,'on-site contact name']].filter(([input])=>!input.value.trim());
          needed.textContent=missing.length?'Still needed: '+missing.map(([,name])=>name).join(', ')+'.':'';
        }
        form.addEventListener('input',ask);ask();
      }
      const senderRule=field(acceptance,'Flag future requests from this sender for acceptance','','checkbox');senderRule.checked=!!r.sender_rule;
      const acceptanceVisibility=()=>{acceptance.hidden=!['Service request','Estimate request','Customer purchase order'].includes(kind.value);};
      acceptanceVisibility();kind.addEventListener('change',acceptanceVisibility);
      const actions=el('div','','moses-case-actions'),status=el('p');status.setAttribute('role','status');actions.classList.add('moses-review-actions');box.append(actions,status,editor);if(r.channel==='Phone')box.append(original);
      if(r.auto_reason && !r.review_flag && r.shipment_review?.status!=='waiting')box.insertBefore(el('p',r.auto_reason,'hint'),actions);
      if(r.allow_office_example && r.inbox_folder!=='Trash'){
        const toggle=button(r.office_example?'Remove reply example':'Use my reply as an example',async()=>{
          if(!r.office_example && !confirm('Is the first message your office’s own wording? Only use it if you wrote it or verified the author. This will not file or send anything.'))return;
          toggle.disabled=true;
          try{await post(base+'/cases/'+r.id+'/office-example',{version:r.version});await reload();r=rows.find(i=>i.id===r.id);paint();}
          catch(e){status.textContent=e.message;toggle.disabled=false}
        });
        box.insertBefore(toggle,actions);
      }
      if(r.bill_id && r.state==='Approved' && !r.auto_filing){
        box.insertBefore(el('p',['Supplier bill in Payables',poLabel(r.po_number)].filter(Boolean).join(' · '),'moses-link-receipt'),actions);
      }
      if(r.order_id && !r.auto_notice && !r.auto_shipment && shipping(r.kind) && r.state==='Approved'){
        box.insertBefore(el('p','Linked in Payables · '+(r.order_id.startsWith('qbpo-')?'QuickBooks #'+r.po_number:poLabel(r.po_number)),'moses-link-receipt'),actions);
      }
      if(r.auto_notice){
        box.insertBefore(el('p','Linked by Moses · '+r.po_number+' · '+(r.packing_source?'Packing slip · Quantities unchanged':r.kind),'hint'),actions);
        actions.append(button('Undo PO link',async()=>{
          if(!confirm('Return this notice to the inbox?'))return;
          try{await post(base+'/cases/'+r.id+'/undo-shipment',{version:r.version});await reload();r=rows.find(i=>i.id===r.id);paint();}catch(e){status.textContent=e.message}
        }));
      }
      if(r.auto_shipment){
        const native=r.auto_shipment.desktop_only;
        const label=native?'Linked in Payables · QuickBooks PO #':'Moses updated ';
        box.insertBefore(el('p',label+r.po_number+' · '+r.tracking,'hint'),actions);
        actions.append(button(native?'Remove tracking link':'Undo tracking update',async()=>{
          if(!confirm(native?'Remove this tracking link in Doorks?':'Restore tracking and delivery dates from before this email?'))return;
          try{await post(base+'/cases/'+r.id+'/undo-shipment',{version:r.version});await reload();r=rows.find(i=>i.id===r.id);paint();}catch(e){status.textContent=e.message}
        }));
      }
      if(r.auto_filing){
        const f=r.auto_filing;
        box.insertBefore(el('p',[(f.approved_by?'Approved in ':f.created?'Filed automatically in ':'Linked existing record in ')+f.collection,f.fields?.payment_method].filter(Boolean).join(' · '),'hint'),actions);
        actions.append(button(f.created?'Retract filing':'Remove ticket link',async()=>{
          if(!confirm(f.created?'Return this filing to review and remove its unmodified accounting entry?':'Return this ticket to review?'))return;
          try{await post(base+'/cases/'+r.id+'/retract-filing',{version:r.version});await reload();r=rows.find(i=>i.id===r.id);paint();}catch(e){status.textContent=e.message}
        }));
        if(f.collection==='bills')actions.append(button('Open accounts payable',()=>tools.ap()));
        if(f.collection==='statements')actions.append(button('Review filed statement',()=>tools.statements(r.statement_id)));
      }
      if(r.kind==='Financial statement' && r.state==='Review'){
        for(const file of (r.files||[]).filter(f=>/\.(xlsx|ods|tsv|csv|pdf|txt|docx|odt|jpeg|jpg|png|webp)$/i.test(f.name))){
          const route=base+'/cases/'+encodeURIComponent(r.id)+'/statement/'+encodeURIComponent(file.id);
          actions.append(button('Review '+file.name,async event=>{
            const trigger=event.currentTarget;
            trigger.disabled=true;
            try{
              const preview=await post(route+'/preview',{});
              panel('Review statement charges',area=>{
                const lines=preview.fields.transactions;
                area.append(el('h3',preview.fields.issuer||file.name),el('p',lines.length+' transactions · '+[preview.fields.period_start,preview.fields.period_end].filter(Boolean).join(' – ')));
                const confirm=button('Approve and file statement',async()=>{
                  confirm.disabled=true;
                  try{
                    const saved=await post(route+'/approve',{version:preview.version,token:preview.token});
                    await reload();tools.statements(saved.record);
                  }catch(error){feedback.textContent=error.message;confirm.disabled=false;}
                },true);
                const feedback=el('p');feedback.setAttribute('role','status');area.append(confirm,feedback);
                for(const line of lines){
                  const entry=el('article','','moses-review-fields');
                  entry.append(el('strong',line.vendor+' · '+Number(line.amount).toLocaleString('en-US',{style:'currency',currency:'USD'})),
                    el('small',[line.date,line.employee,line.card_last4 && 'Card ending '+line.card_last4,line.category,
                      line.exclude_from_expenses?'Excluded from expenses':line.expense_scope].filter(Boolean).join(' · ')));
                  area.append(entry);
                }
              });
            }catch(error){status.textContent=error.message;}
            finally{trigger.disabled=false;}
          }));
        }
        actions.append(button('Open Accounting',()=>tools.statements()));
      }
      if(r.statement_portal?.url){
        const portal=el('a','Open '+r.statement_portal.name,'btn btn-orange');
        portal.href=r.statement_portal.url;portal.target='_blank';portal.rel='noopener noreferrer';portal.style.textDecoration='none';
        actions.append(portal,button('Review statements',()=>tools.statements()));
      }
      if(canDraft(r)){
        actions.append(button('Draft reply',async event=>{
          const trigger=event.currentTarget;trigger.disabled=true;
          try{await quickReply(r);r=rows.find(item=>item.id===r.id)||r;paint();}
          catch(error){status.textContent=error.message;}
          finally{trigger.disabled=false;}
        },true));
      }else if(r.routing_pending && !r.reply_id && (r.estimate_review==='site_visit' || ['Question','Document request','Job status inquiry','Schedule inquiry'].includes(identifiedKind(r)))){
        actions.append(button('Quick reply',async event=>{
          const trigger=event.currentTarget;trigger.disabled=true;
          try{await quickReply(r);}catch(error){status.textContent=error.message;}finally{trigger.disabled=false;}
        },true));
      }
      if(!r.job_id && ['Work order correspondence','Job status inquiry','Schedule inquiry','Service concern','Service request','Estimate correspondence','Invoice correspondence','Payment inquiry','Customer purchase order','Purchase order correspondence'].includes(identifiedKind(r))){
        const related=el('section','','moses-related-jobs');editor.before(related);
        fetchJSON(base+'/cases/'+encodeURIComponent(r.id)+'/related-jobs').then(({items})=>{
          if(!related.isConnected||!items?.length)return;
          related.append(el('h4',items.length===1?'Related ticket':'Matching tickets'));
          for(const job of items){
            const options={open:tools.job};
            if(r.state==='Review' && !r.routing_pending && (r.kind==='Service request' || r.kind==='Work order correspondence' && ['Customer work order','Job number','Purchase order','Document number','Jobsite address'].includes(job.reason))){
              options.label='Link work order';
              options.select=async event=>{
                const control=event.currentTarget;control.disabled=true;
                try{await save('Approve job',{link_work_job_id:job.id,intake_reviewed:true,ticket_stamp:job.stamp});}
                catch(error){status.textContent=error.message;control.disabled=false;}
              };
            }
            related.append(window.PdsTicketMatch(job,options));
          }
        }).catch(()=>{related.textContent='Related tickets could not be loaded.';});
      }
      const workRequest=['Service request','Estimate request'].includes(r.kind);
      editor.classList.add('moses-intake-editor');
      editor.open=(workRequest || r.kind==='Customer purchase order') && r.state==='Review' && !r.routing_pending;
      let prepared=Promise.resolve();
      const reviewed=r.intake_reviewed||r.history?.some(event=>event.action==='Save review');
      if(workRequest && !reviewed && r.state==='Review' && r.files?.length){
        const fields={customer,address,scope,site_contact:siteContact,phone,contact,po_number:po};
        const touched=new Set();form.addEventListener('input',e=>touched.add(e.target));
        async function prefill(){
          let result={fields:{}};
          if(!(r.intake_read_version>=2))result=await fetchJSON(base+'/cases/'+encodeURIComponent(r.id)+'/intake-preview');
          const cover=!scope.value.trim() || /^(?:(?:please )?(?:see|find|review) (?:the )?attach|let me know when you can)/i.test(scope.value);
          if(cover && !result.fields.scope && !r.routing_pending){
            const file=r.files.find(f=>/\.(?:pdf|docx|xlsx|odt|ods|odp|pptx|eml|msg|txt|csv)$/i.test(f.name))||r.files.find(f=>f.photo_type && !f.signature_image);
            if(file){
              status.textContent='Reading '+file.name+'…';
              const data=new FormData();data.append('file',await readSource(file));data.append('email_text',[r.subject,r.body].join('\n').slice(0,29000));
              const ai=await fetchJSON('/dispatch-ai/extract',{method:'POST',body:data}),f=ai.fields||{};
              result={filename:file.name,fields:{scope:f.job_notes,address:address.value||f.address,customer:customer.value||f.customer,
                site_contact:siteContact.value||f.contact,phone:phone.value||f.phone,contact:contact.value||f.email,po_number:po.value||f.po_number}};
            }
          }
          for(const [key,value] of Object.entries(result.fields)){
            const input=fields[key];
            if(value && input && !touched.has(input) && !input.disabled && input.value===String(r[key]||'')){
              input.value=value;input.dispatchEvent(new Event('input',{bubbles:true}));
            }
          }
          if(result.filename && editor.isConnected)status.textContent='Work order reviewed · '+result.filename;
        }
        prepared=prefill().catch(()=>{status.textContent='Open the original work order to verify the intake details.';});
      }
      if(workRequest && r.files?.length && (reviewed || r.state!=='Review') && !(r.intake_read_version>=2)){
        fetchJSON(base+'/cases/'+encodeURIComponent(r.id)+'/intake-preview').then(result=>{
          const source=result.source_fields;
          if(!source || !original.isConnected || !Object.keys(source).some(k=>source[k]!==r[k]))return;
          const note=el('section');note.append(el('strong','Read from '+result.filename));
          if(source.address)note.append(el('p','Jobsite · '+source.address));
          if(source.scope)note.append(el('p',source.scope));
          original.querySelector('summary').after(note);
        }).catch(()=>{});
      }
      let issuedScope,jobDescription;
      if(workRequest && !r.job_id && r.reply_status==='submitted' && r.state==='Review'){
        prepared=prepared.then(async()=>{
          const result=await fetchJSON(base+'/cases/'+encodeURIComponent(r.id)+'/job-scope');
          issuedScope=result.estimate;
          if(issuedScope){
            jobDescription=field(form,'Job description from estimate '+issuedScope.number,issuedScope.description,'area');
            form.prepend(jobDescription.closest('label'));
          }
        });
        // A failed lookup blocks work creation while leaving other review actions available.
        prepared=prepared.catch(error=>{issuedScope={error:error.message};status.textContent=error.message;});
      }
      const add=(name,fn,group=actions)=>{
        const control=button(name,async()=>{
          actions.inert=true;status.textContent='';
          try{await prepared;await fn();}catch(err){editor.open=true;status.textContent=err.message;}finally{actions.inert=false;}
        });
        if(group===actions){
          if(/reply/i.test(name))control.classList.add('moses-action-reply');
          else if(/estimate|bill|purchase|PO|shipment/i.test(name))control.classList.add('moses-action-document');
          else if(/dispatch|job|sales lead|parts on order/i.test(name))control.classList.add('moses-action-job');
        }
        group.append(control);
        return control;
      };
      const save=async (action,extra={})=>{
        if(['Approve job','Approve lead','Approve parts order','Approve schedule'].includes(action) && issuedScope){
          if(issuedScope.error)throw Error(issuedScope.error);
          extra={...extra,estimate_digest:issuedScope.digest,job_description:jobDescription.value};
        }
        const billEdits=Object.fromEntries(Object.entries(billFields).filter(([k,input])=>input.value!==String(r[k]||'')).map(([k,input])=>[k,input.value]));
        r=await post(base+'/cases/'+r.id,{...extra,...billEdits,...(priority && priority.value!==(r.office_priority||r.triage?.level||'Routine')?{office_priority:priority.value}:{}),action,version:r.version,kind:r.suggested_kind && kind.value===r.suggested_kind && action!=='Approve routing'?r.kind:kind.value,customer:customer.value,address:address.value,
          contact:contact.value,scope:scope.value,owner:owner.value,po_number:po.value,site_contact:siteContact.value,phone:phone.value,note:note.value,acceptance:flag.checked,sender_rule:senderRule.checked});
        await reload();r=rows.find(row=>row.id===r.id)||r;tools.onChange?.();paint();return r;
      };
      const resumeReply=filename=>replyWithEstimate(r,filename,current=>{r=current;paint();});
      if(r.state==='Review'){
        const routeLabel=()=>target(kind.value);
        const route=button('',async()=>{
          actions.inert=true;
          try{if(tab!=='Inbox')tab=routeLabel();await save('Approve routing');}catch(err){status.textContent=err.message;}finally{actions.inert=false;}
        },true);
        const updateRoute=()=>{route.textContent='Approve routing to '+routeLabel();route.hidden=!r.routing_pending&&kind.value===r.kind&&r.lane===routeLabel()&&r.kind!=='Spam';};
        kind.onchange=updateRoute;updateRoute();editor.append(route);
        const waiting=awaitingPO(r);
        if(waiting){
          add('Check PO sync',async()=>{
            await reload();
            const latest=rows.find(row=>row.id===r.id);
            if(latest){r=latest;paint();}
          });
        }
        if(r.routing_pending && !r.payment_confirmation && !['Question','Job status inquiry','Schedule inquiry','Spam'].includes(identifiedKind(r))){
          const nextKind=identifiedKind(r);
          const label={'Estimate request':r.estimate_review==='site_visit'?'Schedule estimating visit':'Draft estimate',
            'Service request':'Prepare dispatch','Supplier bill':'Review bill & PO','Expense receipt':'Review expense receipt',
            'Shipment':'Review tracking'}[nextKind]||'Review '+nextKind.toLowerCase();
          add(waiting?'Choose PO manually':label,()=>startWork(r,nextKind),actions);
        }
        if(['Service request','Estimate request','Question'].includes(r.kind)){
          const files=r.files.filter(f=>!f.signature_image && /\.(pdf|png|jpe?g|webp|docx|xlsx|odt|ods|odp|pptx|txt|md|csv|tsv|html?|eml|msg)$/i.test(f.name));
          const alternate=el('details');alternate.append(el('summary','Read a different source'));editor.append(alternate);
          const source=field(alternate,'Prefill from','','',['Email text',...files.map(f=>f.name)]);
          add('Prefill work request',async()=>{
            const fd=new FormData();fd.append('email_text',[r.subject,r.body].join('\n').slice(0,29000));
            if(source.selectedIndex>0)fd.append('file',await readSource(files[source.selectedIndex-1]));
            const result=await fetchJSON('/dispatch-ai/extract',{method:'POST',body:fd});
            const f=result.fields||{};
            for(const [input,value,initial] of [[customer,f.customer,r.customer],[address,f.address,r.address],[scope,f.job_notes,r.scope],[po,f.po_number,r.po_number],[contact,f.email,r.contact],[siteContact,f.contact||f.caller_name,r.site_contact],[phone,f.phone,r.phone]]){
              if(value&&(!input.value||input.value===initial))input.value=value;
            }
            editor.open=true;status.textContent=result.clarification||'Review the suggested fields and choose the work destination.';
          },alternate);
        }
        if(r.kind==='Estimate request' && /\bcloset\b/i.test(r.scope) && /\bdoor\b/i.test(r.scope)){
          const prompt=el('p','Confirm the requested part. The customer wrote “closet.” If they meant “closer,” update the scope before drafting.');form.append(prompt);
        }
        add('Save review',()=>save('Save review',{intake_reviewed:true}),editor);
        if(!r.routing_pending){
        if(r.kind==='Estimate approval'){
          const openApproval=async()=>{
            const url=base+'/cases/'+r.id+'/estimate-approval',plan=await fetchJSON(url);
            panel('Review estimate approval',area=>{
              area.classList.add('moses-intake');
              area.append(el('h3',plan.number+' · '+plan.customer),el('p',[plan.address,plan.job_number&&'Job '+plan.job_number,plan.status].filter(Boolean).join(' · ')),el('p',rowText()));
              if(plan.billing_po)area.append(el('p','Customer billing PO · '+plan.billing_po));
              function rowText(){return r.sender+' · '+pdsMailView.subject(r);}
              const jobScope=field(area,'Job description',plan.description||'','area');
              jobScope.readOnly=!plan.edit_description;
              const email=el('details');email.append(el('summary','Customer reply'),el('p',r.body,'moses-message'));area.append(email);
              const pdf=el('a','View estimate PDF','btn');pdf.href='/documents/download/'+encodeURIComponent(plan.number)+'.pdf?inline=1';pdf.target='_blank';pdf.rel='noopener';area.append(pdf);
              const feedback=el('p');
              const orders=(plan.purchase_orders||[]).map(o=>{
                const group=el('details'),title=el('summary',o.number+' · '+o.vendor+' · $'+o.total);
                group.append(title,el('p',[o.to,o.cc,o.ship_to].filter(Boolean).join(' · ')));
                for(const [part,qty,cost] of o.lines)group.append(el('p',qty+' × '+part+' · $'+cost));
                const label=el('label','Send '+o.number+' to '+o.to+' on approval'),check=el('input');check.type='checkbox';check.checked=true;label.prepend(check);area.append(group,label);return {o,check};
              });
              const approve=button('Approve · '+plan.action,async()=>{approve.disabled=true;
                try{r=await post(url,{version:r.version,fingerprint:plan.fingerprint,send_orders:orders.filter(x=>x.check.checked).map(x=>x.o.record_id),...(plan.edit_description?{description:jobScope.value}:{})});await reload();tools.onChange?.();area.closest('.drawer').querySelector('.drawer-close').click();paint();}
                catch(err){feedback.textContent=err.message;approve.disabled=false;}
              },true);
              area.append(approve,feedback);
            });
          };
          add('Review customer approval',openApproval);
          if(firstAction==='Estimate approval')openApproval().catch(error=>{status.textContent=error.message;});
        }
        if(r.kind==='Customer purchase order'&&!r.job_id){
          const group=el('section','','moses-po-link'),heading=el('h4','Apply customer purchase order');
          const options=el('div','','moses-case-actions'),searchBox=el('div'),matches=el('div','','moses-po-matches');
          box.insertBefore(group,actions);group.append(heading,options,searchBox);
          const search=field(searchBox,'Find existing job');search.placeholder='Job #, customer, address or estimate #';
          const chosen=el('p');searchBox.append(matches,chosen);
          let mode='existing',selected=null,sequence=0;
          const fresh=button('New job',()=>switchMode('new')),existing=button('Existing job',()=>switchMode('existing'));
          const approve=button('',async()=>{
            const target=mode==='existing'?selected:null;
            if(mode==='existing'&&!target)return;
            group.inert=true;actions.inert=true;
            try{
              r=await post(base+'/cases/'+r.id+'/customer-po',{version:r.version,po_number:po.value,job_id:target?.id||'',ticket_stamp:target?.stamp,
                customer:customer.value,address:address.value,scope:scope.value,contact:contact.value,site_contact:siteContact.value,phone:phone.value,note:note.value});
              await reload();tools.onChange?.();paint();
            }catch(err){status.textContent=err.message;}finally{group.inert=false;actions.inert=false;}
          },true);
          options.append(existing,fresh);group.append(approve);
          function update(){
            searchBox.hidden=mode==='new';fresh.setAttribute('aria-pressed',String(mode==='new'));existing.setAttribute('aria-pressed',String(mode==='existing'));
            approve.textContent=mode==='new'?'Approve PO and create job':'Approve PO link'+(selected?' to '+selected.job_number:'');
            approve.disabled=!po.value.trim()||(mode==='existing'&&!selected);
            const same=selected?.po_number && selected.po_number.trim().toLowerCase()===po.value.trim().toLowerCase();
            chosen.textContent=selected?[selected.job_number,selected.customer,selected.address,
              same?'This job already has this PO. Approval links the inquiry and its paperwork.':selected.po_number&&'Current PO '+selected.po_number].filter(Boolean).join(' · '):'';
          }
          function switchMode(next){mode=next;update();if(next==='existing')search.focus();}
          let timer;
          search.oninput=()=>{
            const id=++sequence,q=search.value.trim();clearTimeout(timer);matches.replaceChildren();selected=null;update();
            if(q.length<2)return;
            timer=setTimeout(async()=>{
              try{
                const findJobs=value=>fetchJSON(base+'/po-jobs?q='+encodeURIComponent(value)+'&case_id='+encodeURIComponent(r.id));
                let data=await findJobs(q);
                if(!data.items.length && q===r.job_reference && r.po_number && q!==r.po_number){
                  data=await findJobs(r.po_number);
                  if(id===sequence && data.items.length)matches.append(el('small','Matched by customer PO '+r.po_number));
                }
                if(!data.items.length && (q===r.job_reference || q===r.po_number)){
                  const related=await fetchJSON(base+'/cases/'+encodeURIComponent(r.id)+'/related-jobs');
                  if(id!==sequence||!box.isConnected)return;
                  if(related.items.length){
                    matches.append(el('small','No exact reference match. Check these possible tickets before linking.'));
                    data=related;
                  }
                }
                if(id!==sequence||!box.isConnected)return;
                if(!data.items.length)matches.append(el('p','No matching jobs. Try the customer name, jobsite address or old job number. You can also review a new job.'));
                if(data.direct_match_id){
                  selected=data.items.find(item=>item.id===data.direct_match_id)||null;
                  if(selected){matches.append(el('small','Exact customer and PO match'));update();}
                }
                for(const j of data.items)matches.append(window.PdsTicketMatch(j,{label:'Choose ticket',select:()=>{
                  selected=j;matches.replaceChildren();update();approve.focus();
                }}));
              }catch(err){if(id===sequence)status.textContent=err.message;}
            },180);
          };
          po.addEventListener('input',update);update();
          if(r.job_reference||r.po_number){search.value=r.job_reference||r.po_number;search.oninput();}
        }
        if(r.revision_filename)add('Open estimate revision',()=>tools.revision(r));
        if(['Service request','Estimate request'].includes(r.kind)&&!r.job_id){
          if(r.suggested_work)form.append(el('p','Suggested destination · '+r.suggested_work,'hint'));
          if(r.kind==='Estimate request')add('Review estimate draft',async()=>{
            if(!customer.value.trim()||!scope.value.trim())throw Error('Enter the customer and requested work to draft the estimate.');
            if(/\bcloset\b/i.test(scope.value)&&/\bdoor\b/i.test(scope.value)&&!confirm('Keep “closet” as written in the estimate scope? Cancel to edit it.'))return;
            await save('Save review');await openEstimateDraft(r,resumeReply);
          });
          function createWork(label,action,bucket){
            const control=add(label,async()=>{
              editor.open=true;
              if(!customer.value.trim() || !scope.value.trim())throw Error('Enter the customer and requested work before creating the ticket.');
              await save(action,{intake_reviewed:true});
            });
            if(r.ready_work?.bucket===bucket){
              control.classList.add('moses-ready-action');
              actions.prepend(control);
            }
          }
          createWork('Create dispatch job','Approve job','dispatch');
          createWork('Approve sales lead','Approve lead','sales_lead');
          add('Move to Parts on Order',()=>save('Approve parts order'));
          const day=field(form,'Calendar date','','date');
          if(firstAction==='Schedule visit'){form.prepend(day.closest('label'));requestAnimationFrame(()=>day.focus());}
          add('Approve scheduled job',()=>{if(!day.value)throw Error('Choose the calendar date first.');
            return save('Approve schedule',{schedule_day:day.value});});
        }
        if(r.kind==='Invoice correspondence')add('Open accounts receivable',()=>tools.ar());
        if(r.kind==='Payment inquiry'||r.payment_confirmation && r.kind!=='Invoice correspondence'){add('Open accounts receivable',()=>tools.ar());add('Open accounts payable',()=>tools.ap());}
        if(r.kind==='Expense receipt'&&!r.expense_id&&!r.payment_confirmation)add('Review expense receipt',()=>expense(r));
        if(r.kind==='Large-scale bid')add('Draft bid estimate',()=>tools.estimate('',{...r,scope:Object.values(r.bid_facts||{}).join('\n')||r.scope},resumeReply));
        if(r.kind==='Supplier bill'&&!r.bill_id)add('Review bill & PO',async()=>{if(edited)await save('Save review');await bill(r);});
        if(shipping(r.kind)){
          const pickup=r.kind==='Will-call pickup';
          const openTracking=async()=>{
            if(!await tools.unlock())return;
            const orders=(await fetchJSON(orderPath)).items;
            if(!box.isConnected||r.state!=='Review'||!shipping(r.kind))return;
            const confirmation=r.kind==='Order confirmation';
            panel(pickup?'Review will-call pickup':confirmation?'Review order confirmation':r.packing_source?'Review packing slip':'Review tracking',area=>{
              area.classList.add('moses-intake');orderSource(area,r);
              const select=orderPicker(area,r,orders);
              const track=field(area,'Tracking number (optional)',r.tracking),feedback=el('p');
              const slip=field(area,'File as packing slip','','',['No packing slip']);
              const files=(r.files||[]).filter(f=>!f.signature_image && /\.(pdf|png|jpe?g|webp|heic)$/i.test(f.name));
              for(const f of files)slip.append(new Option(f.name,f.id));
              const named=files.filter(f=>/packing[ _-]*slip/i.test(f.name));if(named.length===1)slip.value=named[0].id;
              if(!files.length)slip.closest('label').hidden=true;
              if(pickup||confirmation)track.closest('label').hidden=true;
              const approval=button('Approve PO link',async()=>{
                const order=orders.find(item=>item.id===select.value);
                if(!order||approval.disabled)return;
                approval.disabled=true;
                const controls=[...area.querySelectorAll('input,button,select')].filter(node=>!node.disabled);
                for(const c of controls)c.disabled=true;
                feedback.textContent='Linking '+orderNames(order)+'…';
                try{
                  r=await post(base+'/cases/'+r.id+'/tracking',{version:r.version,order_id:order.id,order_version:order.link_review?.version,
                    slip_file_id:slip.selectedIndex>0?slip.value:'',tracking:pickup||confirmation?'':track.value});
                }catch(err){
                  for(const c of controls)c.disabled=false;
                  feedback.textContent=err.message;approval.disabled=false;return;
                }
                const receipt=el('section','','moses-link-receipt');receipt.setAttribute('role','status');
                receipt.append(el('strong','Linked to '+orderNames(order)),el('span',pdsMailView.subject(r)),
                  el('small',[order.vendor||order.supplier,r.tracking&&'Tracking '+r.tracking,r.packing_slip_id&&'Packing slip filed'].filter(Boolean).join(' · ')));
                const close=button('Done',()=>area.closest('.drawer')?.querySelector('.drawer-close')?.click(),true);
                area.replaceChildren(receipt,close);close.focus();
                try{paint();await reload();tools.onChange?.();}
                catch{receipt.append(el('span','Link saved. Reopen Moses Center to refresh the list.'));}
              },true);
              const check=()=>{approval.disabled=!select.value;feedback.textContent='';};
              feedback.setAttribute('role','status');select.addEventListener('change',check);check();
              area.append(feedback,approval);
            });
          };
          add(waiting?'Choose PO manually':pickup?'Review pickup & PO':r.kind==='Order confirmation'?'Review confirmation & PO':r.packing_source?'Review packing slip & PO':'Review shipment & PO',async()=>{if(edited)await save('Save review');await openTracking();},actions);
          if(shipping(firstAction))openTracking().catch(error=>{status.textContent=error.message;});
        }

        }
        if(!r.inbox_folder && !r.reply_id && !r.job_id)add('Mark reviewed',()=>save('Resolve'),editor);add('Deny',()=>save('Deny'),editor);
      }else{
        form.querySelectorAll('input,textarea,select').forEach(n=>n.disabled=true);
        if(r.state!=='Trash')add('Reopen',()=>save('Reopen'));
      }
      if(r.channel!=='Phone' && !['Trash','Resolved'].includes(r.state)){
        const move=async folder=>{r=await fileMail(r,folder);paint();};
        if(['Reviewed','Trash'].includes(r.inbox_folder))add('Return to inbox',()=>move('Inbox'));
        else if(r.reply_id || r.job_id || r.state!=='Review' || r.inbox_folder)add('Mark reviewed',()=>move('Reviewed'));
        if(r.inbox_folder!=='Trash')add('Move to Trash',()=>confirm('Move this email to Trash?') && move('Trash'));
      }
      if(r.job_id){add('Open job '+r.job_number,()=>tools.job(r.job_id));if(['Estimate request','Service request'].includes(r.kind))add('Draft estimate',()=>tools.estimate(r.job_id,r,resumeReply));}
      if(r.state==='Approved'&&r.kind==='Estimate approval'&&r.job_id){
        if(tools.purchase)add('Prepare purchase order',()=>tools.purchase(r.job_id));
        for(const o of r.approved_order_sends||[])actions.append(el('small',o.number+' · '+(o.delivery||'Awaiting delivery')));
        if((r.approved_order_sends||[]).some(o=>o.delivery!=='Sent'))add('Check approved PO delivery',async()=>{r=await post(base+'/cases/'+r.id+'/send-approved-orders',{});await reload();paint();});
      }
      if(r.packing_slip_id)add('View packing slip',()=>window.open('/receipts/'+encodeURIComponent(r.packing_slip_id)+'/file?inline=1','_blank','noopener'));
      if(r.expense_id)add('Open Accounting receipts',()=>tools.receipts());
      if((r.channel!=='Phone'||r.contact?.includes('@')) && !r.routing_pending && r.kind!=='Spam' && !['Denied','Trash'].includes(r.state)){
        const replyCase=rows.find(item=>item.id===r.id)||r;
        if(!r.reply_id){
          if(!canDraft(r) && r.kind!=='Invoice receipt confirmation')add('Draft reply',async()=>{const row=await save('Draft reply');compose(row);});
        }
        else if(replyCase.my_reply)add(replyLabel(replyCase),()=>compose(replyCase));
        else actions.append(el('p','Another reviewer owns this reply.'));
      }
      if(r.history.length){const h=el('details');h.append(el('summary','Decision history'));for(const entry of r.history)h.append(el('p',[new Date(entry.at).toLocaleString(),entry.actor,entry.action,entry.owner].filter(Boolean).join(' · ')));box.append(h);}
    }paint();
    if(firstAction==='Expense receipt')expense(r).catch(error=>box.prepend(el('p',error.message)));
    if(firstAction==='Supplier bill')bill(r).catch(error=>{
      const feedback=el('p',error.message);feedback.setAttribute('role','alert');box.prepend(feedback);
    });
    firstAction='';
    async function expense(row){
      if(!await tools.unlock())return;
      const [x,settings]=await Promise.all([fetchJSON(base+'/cases/'+row.id+'/expense-preview'),
        fetchJSON('/receipts/categories').catch(()=>({items:[]}))]);
      const choices=window.PDSReview635.expenseChoices(settings.items||[]);
      panel('Review expense receipt',area=>{
        area.classList.add('moses-intake');
        const group=groupFields(area,'Purchase details'),fields={};
        for(const [key,label,type] of [['vendor','Merchant'],['date','Purchase date','date'],['amount','Amount paid'],['category','Expense category'],
          ['employee','Purchaser'],['card_last4','Card ending'],['receipt_number','Receipt or order number'],['po_number','Related PO'],['job_number','Related job']]){
          fields[key]=field(group,label,x[key]??(key==='po_number'?row.po_number:key==='job_number'&&/^\d{4}-\d+$/.test(row.job_reference||'')?row.job_reference:''),type||'text');
        }
        fields.card_last4.maxLength=4;fields.card_last4.inputMode='numeric';fields.amount.inputMode='decimal';
        if(x.employee_hint)group.append(button('Use suggested purchaser · '+x.employee_hint,()=>{fields.employee.value=x.employee_hint;}));
        const originals=(row.files||[]).filter(f=>!f.signature_image && /\.(?:pdf|png|jpe?g|webp|heic)$/i.test(f.name));
        const source=field(group,'Receipt source','','',['Reviewed email details']);
        for(const f of originals)source.add(new Option(f.name,f.id));
        if(x.file_id!==undefined)source.value=x.file_id||source.options[0].value;
        else if(originals.length===1)source.value=originals[0].id;
        const categories=el('datalist');categories.id='moses-receipt-'+row.id;
        for(const name of choices)categories.append(new Option(name,name));
        fields.category.setAttribute('list',categories.id);
        fields.category.maxLength=100;group.append(categories);
        const linesGroup=groupFields(area,'Receipt items'),items=[],summary=el('small');
        summary.setAttribute('aria-live','polite');linesGroup.append(summary);
        function split(){
          const result=window.PDSReview635.splitLabel({category:fields.category.value,amount:fields.amount.value,
            expense_lines:items.filter(i=>i.line.isConnected).map(i=>({amount:i.amount.value,category:i.category.value}))});
          summary.textContent=result&&!result.includes('NaN')?result:'For mixed receipts, mark just the personal items below.';
        }
        fields.category.addEventListener('input',split);fields.amount.addEventListener('input',split);
        function addItem(item={}){
          const line=el('div','','moses-expense-line');
          const description=field(line,'Item description',item.description),amount=field(line,'Item amount',String(item.amount??''));
          const label=el('label','Item category'),category=el('select',null,'input');
          category.setAttribute('aria-label','Item category');category.append(new Option('Use receipt category',''));
          for(const name of new Set([...choices,item.category]))if(name)category.append(new Option(name,name));
          category.value=item.category||'';label.append(category);line.append(label);
          amount.inputMode='decimal';amount.addEventListener('input',split);category.onchange=split;
          linesGroup.append(line);items.push({line,description,amount,category});
          line.append(button('Remove',()=>{line.remove();split();}));split();
        }
        for(const item of x.lines||[])addItem(item);
        split();
        linesGroup.append(button('Add item',()=>addItem()));
        const note=field(area,'Expense notes',x.notes||'','area'),paid=field(area,'I verified that this expense was paid','','checkbox');
        const feedback=el('p',x.payment_evidence==='Payment shown'?'Payment evidence found. Verify the amount against the source.':'Payment is unconfirmed. Check the receipt or statement before filing.');
        feedback.setAttribute('role','status');area.append(feedback);
        function submit(finalize){
          return async()=>{
            if(finalize && !paid.checked){feedback.textContent='Verify payment before filing.';return;}
            area.inert=true;
            try{
              const values=Object.fromEntries(Object.entries(fields).map(([k,f])=>[k,f.value.trim()]));
              const data={...values,date:values.date||null,version:row.version,notes:note.value,
                lines:items.filter(i=>i.line.isConnected).map(i=>({description:i.description.value,amount:i.amount.value,category:i.category.value})),file_id:source.selectedIndex>0?source.value:''};
              if(finalize)data.payment_confirmed=true;
              await post(base+'/cases/'+row.id+(finalize?'/expense':'/expense-draft'),data);
              await reload();r=rows.find(i=>i.id===row.id);area.closest('.drawer').querySelector('.drawer-close').click();paint();
            }catch(error){feedback.textContent=error.message;}finally{area.inert=false;}
          };
        }
        area.append(button('Save for later',submit(false)),button('File in Accounting receipts',submit(true),true));
      });
    }
    async function bill(row){
      if(row.state!=='Review'||row.bill_id||row.kind!=='Supplier bill'||!await tools.unlock())return;
      const [orders,bills]=await Promise.all([orderPath,'/accounting-ledger/pds/bills'].map(async url=>(await fetchJSON(url)).items));
      if(!row.bill_read_version){
        const evidence=await fetchJSON(base+'/cases/'+encodeURIComponent(row.id)+'/bill-preview');
        row={...row,...evidence.fields,bill_conflicts:evidence.conflicts};
      }
      if(!box.isConnected)return;
      panel('Review supplier bill',area=>{
        area.classList.add('moses-intake');orderSource(area,row);
        async function filed(){
          area.closest('.drawer')?.querySelector('.drawer-close')?.click();
          try{paint();await reload();tools.onChange?.();}
          catch{box.prepend(el('p','Bill linked. Reopen Moses Center to refresh the list.','moses-link-receipt'));}
        }
        const conflicts=new Set(row.bill_conflicts||[]);
        if(conflicts.size)area.append(el('p','Check the originals for conflicting values: '+[...conflicts].map(k=>k.replaceAll('_',' ')).join(', ')+'.','hint'));
        const previous=el('details');
        if(bills.length){
          previous.append(el('summary','Link an existing supplier bill'));
          const existing=field(previous,'Existing supplier bill','','',['Choose a bill']);
          const active=bills.filter(b=>b.status!=='Voided');
          for(const entry of active)existing.append(new Option([entry.supplier,entry.bill_number,poLabel(entry.po_number),entry.amount!=null&&'$'+entry.amount].filter(Boolean).join(' · '),entry.id));
          const feedback=el('p');const link=button('Link selected bill',async()=>{
            link.disabled=true;
            try{r=await post(base+'/cases/'+row.id+'/link-bill',{version:row.version,bill_id:existing.value});await filed();}
            catch(err){feedback.textContent=err.message;link.disabled=false;}
          });
          link.disabled=true;existing.onchange=()=>{link.disabled=existing.selectedIndex===0;};previous.append(link,feedback);
          const ref=value=>String(value??'').trim().toUpperCase();
          const matches=active.filter(b=>row.bill_number && row.po_number && row.amount && b.amount!=null &&
            ref(row.bill_number)===ref(b.bill_number) && ref(row.po_number)===ref(b.po_number) && Number(row.amount)===Number(b.amount));
          if(matches.length===1 && !conflicts.size){
            previous.open=true;existing.value=matches[0].id;link.disabled=false;
            feedback.textContent='An existing bill matches the invoice number, PO and total. Review it before recording another bill.';
            area.append(previous);
          }
        }
        const references=groupFields(area,'Order and invoice references');
        const select=orderPicker(references,row,orders);
        const orderNum=field(references,'Vendor order #',row.vendor_order_number),num=field(references,'Supplier invoice #',row.bill_number),
          amount=field(references,'Bill total',row.amount),day=field(references,'Bill date',row.bill_date,'date'),due=field(references,'Due date',row.due_date,'date');
        amount.inputMode='decimal';
        const touched=new Set();references.addEventListener('input',e=>touched.add(e.target));references.addEventListener('change',e=>touched.add(e.target));
        const difference=el('p','','hint');area.append(difference);
        const compare=()=>{const order=orders.find(o=>o.id===select.value);difference.textContent='';
          if(order&&(order.desktop_order?.total??order.total)!=null&&amount.value&&Number.isFinite(Number(amount.value))){
            const delta=Number(amount.value)-Number(order.desktop_order?.total??order.total);
            difference.textContent='Order total $'+Number(order.desktop_order?.total??order.total).toFixed(2)+(Math.abs(delta)>.005?' · Bill differs by $'+Math.abs(delta).toFixed(2)+'. Review freight and pricing.':' · Matches bill total.');
          }
        };select.onchange=compare;amount.oninput=compare;compare();
        const original=field(area,'Original attachment','','',['No attachment']);
        for(const f of row.files)original.append(new Option(f.name,f.id));const pdfs=row.files.filter(f=>/\.pdf$/i.test(f.name));if(pdfs.length===1)original.value=pdfs[0].id;else if(row.files.length===1)original.selectedIndex=1;
        const status=el('p');
        const read=button('Prefill from attachment',async()=>{
          const file=row.files.find(f=>f.id===original.value);if(!file)return;
          read.disabled=true;
          try{
            const fd=new FormData();fd.append('file',await readSource(file));
            const result=await fetchJSON('/receipts/extract?kind=supplier_bill',{method:'POST',body:fd});
            if(!area.isConnected||original.value!==file.id)return;
            const f=result.fields||{},matches=matchOrders(orders,f.po_number);
            for(const [key,input,value] of [['bill_number',num,f.receipt_number],['amount',amount,f.amount],['bill_date',day,f.date],['due_date',due,f.due_date],['vendor_order_number',orderNum,f.vendor_order_number]]){
              if(!conflicts.has(key)&&!touched.has(input)&&!input.value&&value!=null)input.value=value;
            }
            if(!conflicts.has('po_number')&&!touched.has(select)&&!select.selectedIndex&&matches.length===1&&!matches[0].link_review?.blocked
                &&(!row.po_number||orderCode(row.po_number)===orderCode(f.po_number))){select.value=matches[0].id;select.dispatchEvent(new Event('change'));}
            compare();status.textContent=[f.vendor,poLabel(f.po_number),f.receipt_number&&'Bill '+f.receipt_number,f.amount!=null&&'Total $'+f.amount].filter(Boolean).join(' · ')||result.message||'Review the original bill.';
          }catch(err){status.textContent=err.message;}finally{read.disabled=!original.selectedIndex;}
        });
        original.onchange=()=>{read.disabled=!original.selectedIndex;};original.onchange();
        const record=button('Approve and record bill',async e=>{
          const order=orders.find(item=>item.id===select.value);
          if(!order){status.textContent='Select a purchase order first.';return;}
          const b=e.currentTarget;b.disabled=true;try{
            r=await post(base+'/cases/'+row.id+'/supplier-bill',{version:row.version,order_id:order.id,order_version:order.link_review?.version,
              vendor_order_number:orderNum.value,bill_number:num.value,amount:amount.value,
              bill_date:day.value,due_date:due.value,file_id:original.selectedIndex?original.value:''});
            await filed();
          }catch(err){b.disabled=false;status.textContent=err.message;}
        },true);
        record.disabled=!select.value;
        select.addEventListener('change',()=>{record.disabled=!select.value;});
        area.append(read,status,record);
        if(bills.length&&!previous.parentNode)area.append(previous);
        if(original.selectedIndex>0&&/\.(pdf|png|jpe?g)$/i.test(original.selectedOptions[0].text)&&(!select.selectedIndex||!num.value||!amount.value||!day.value)){
          status.textContent='Reading the selected bill attachment…';read.click();
        }
      });
    }
  });}
  try{
    if(tools.linkedJob){
      const data=await fetchJSON(base+'/ticket-mails/'+encodeURIComponent(tools.linkedJob)+'/'+encodeURIComponent(tools.caseId));
      if(document.body.dataset.platform!=='pds')return;
      rows=[data.item];owners=data.owners;return review(data.item);
    }
    async function firstLoad(){
      await reload();
      if(!root.isConnected || document.body.dataset.platform!=='pds')return;
      const initial=tools.caseId && rows.find(row=>row.id===tools.caseId);
      if(initial)review(initial);
    }
    msg.textContent='Loading inbox…';
    try{await firstLoad();}catch(error){
      if(calendar)throw error;
      CenterReview.retry(msg,error,firstLoad);
    }
  }catch(err){
    msg.textContent=err.message;
    if(calendar||tools.linkedJob)throw err;
  }
};

window.pdsMorningReview=(()=>{
  let timer,session='',lastDay='',running=false;
  const clock=new Intl.DateTimeFormat('en-US',{timeZone:'America/Los_Angeles',year:'numeric',month:'2-digit',day:'2-digit',hour:'2-digit',hourCycle:'h23'});
  let revision=0;
  let openJob;
  function start(identity,request,open,fetchJSON,job){
    openJob=identity?job:null;
    if(identity && session===identity && timer)return;
    clearInterval(timer);revision++;
    document.querySelector('#pdsMorningReview .morning-dismiss')?.click();
    if(session!==identity){session=identity;lastDay='';}
    if(!identity)return;
    const url=new URL(location.href);
    const mode=url.searchParams.get('morning');
    const direct=['1','sample'].includes(mode) && fetchJSON;
    if(direct){
      url.searchParams.delete('morning');
      history.replaceState(history.state,'',url);
      if(mode==='sample')sample();else preview(fetchJSON,open);
    }
    async function check(){
      if(document.hidden||running||session!==identity||document.querySelector('#pdsMorningReview'))return;
      const t=Object.fromEntries(clock.formatToParts(new Date()).map(x=>[x.type,x.value]));
      const day=[t.year,t.month,t.day].join('-');
      if(Number(t.hour)<8||day===lastDay)return;
      running=true;
      try{
        const ticket=revision;
        const result=await request();
        if(session!==identity||ticket!==revision)return;
        lastDay=day;
        if(result.show)render(result,open);
      }catch{/* Retry while the office session is active. */}finally{running=false;}
    }
    if(!direct)check();
    timer=setInterval(check,60000);
  }
  async function preview(fetchJSON,open,days=1){
    document.querySelector('#pdsMorningReview .morning-dismiss')?.click();
    const ticket=++revision;
    const update=period=>preview(fetchJSON,open,period);
    render({loading:true},open,update);
    try{
      const result=await fetchJSON('/pds-moses-center/morning-update?days='+days,{cache:'no-store'});
      if(ticket===revision)render(result,open,update);
    }catch{
      if(ticket===revision)render({failed:true,days},open,update);
    }
  }
  // This preview is entirely local. Its examples have no production record IDs.
  function sample(){
    document.querySelector('#pdsMorningReview .morning-dismiss')?.click();
    revision++;
    const examples=(...rows)=>rows.map(([title,description])=>({title,description}));
    const jobs=examples(
      ['Cedar Plaza','Closer replacement · Approved, ready to schedule'],
      ['Oak Street Clinic','Entry door repair · Approved, ready to schedule'],
      ['Juniper Market','Threshold replacement · Approved, ready to schedule'],
      ['Bayview Center','Exit device repair · Approved, ready to schedule']);
    const leads=examples(
      ['Aspen Offices','Quote for a pair of storefront doors'],
      ['Harbor Cafe','Walkthrough for an automatic operator'],
      ['Lakeview Library','Estimate for new panic hardware']);
    const schedule=examples(['Cedar Plaza','Prefers early Wednesday if parts arrive. No date confirmed.'],
      ['Oak Street Clinic','Asked for an update on the return visit.']);
    const billing=examples(['Juniper Market','Review a new invoice address and revised payment terms.']);
    render({sample:true,completed:{groups:[
      {label:'Jobs in Open Work',items:jobs},
      {label:'PO shipment updates',items:examples(['PO · Door closers','Tracking linked'],['PO · Panic hardware','Delivery estimate updated'])},
      {label:'Supplier bill filed',items:examples(['Door hardware supplier','Matched to a purchase order'])},
      {label:'Receipts',items:examples(['Fuel receipt','Saved in Expenses'],['Job materials','Saved in Expenses'])},
      {label:'Payment confirmation matched',items:examples(['Bank notice','Linked to an existing payment'])}
    ]},ready_work:{'Potential sales leads':leads,'Scheduling requests':schedule,'Flagged messages':billing},
      review_brief:{actions:[
        {name:'Potential sales leads',label:'Sales lead drafts',count:3},
        {name:'Scheduling requests',label:'Scheduling requests',count:2},
        {name:'Flagged messages',label:'Billing correction',count:1}],
        spoken:'Three sales lead drafts, two scheduling requests and a billing correction are ready for review.'}
    },()=>{});
  }
  function render(result,open,update){
    document.getElementById('pdsMorningReview')?.remove();
    const box=document.createElement('aside');box.id='pdsMorningReview';box.setAttribute('aria-label','Moses morning review');
    const make=(tag,text,cls)=>{const n=document.createElement(tag);n.textContent=text;if(cls)n.className=cls;return n;};
    const head=make('header',''),titles=make('div','');
    const icon=make('span','✉','morning-icon');icon.setAttribute('aria-hidden','true');
    titles.append(make('small',result.sample?'Moses Center · Sample only':'Moses Center'),make('h3',update?'Morning update':'Morning review'));
    if(result.sample)box.dataset.sample='true';
    const dismiss=make('button','×','morning-dismiss');dismiss.type='button';dismiss.setAttribute('aria-label','Dismiss');
    const brief=result.review_brief||{actions:[],spoken:'No messages need review.'};
    const done=result.completed?.groups||[];
    const synth=window.speechSynthesis;
    let reading=null;
    const stop=()=>{
      if(reading){reading=null;synth.cancel();}
    };
    const close=()=>{revision++;stop();box.remove();};
    dismiss.onclick=close;head.append(icon,titles,dismiss);box.append(head);
    const list=make('div','','morning-queues');box.append(list);
    const queue=(name,label,count,filter=name)=>{
      const link=make('button','','morning-queue');link.type='button';link.dataset.queue=name;
      if(count!=null)link.append(make('strong',String(count),'morning-count'));
      const arrow=make('span','›','morning-arrow');arrow.setAttribute('aria-hidden','true');
      link.append(make('span',label),arrow);link.onclick=()=>{close();open(filter);};list.append(link);
    };
    function group(label,items,folder,flagged=false){
      const drop=make('details','','morning-records'),summary=make('summary','','morning-queue');
      if(flagged){
        drop.classList.add('morning-flagged');
        const flag=make('span','⚑','morning-flag');flag.setAttribute('aria-hidden','true');summary.append(flag);
      }
      summary.append(make('strong',String(items.length),'morning-count'),make('span',label),make('span','⌄','morning-arrow'));
      drop.append(summary);
      for(const item of items){
        const record=make(result.sample?'div':'button',item.title,'morning-item');
        if(item.description || item.address)record.append(make('small',[item.address,item.description].filter(Boolean).join(' · ')));
        if(!result.sample){
          record.type='button';
          record.onclick=()=>{
            close();
            if(item.job_id && openJob)return openJob(item.job_id);
            open(folder,item.id);
          };
        }
        drop.append(record);
      }
      list.append(drop);
    }
    if(result.sample)list.append(make('small','Sample data · Tap any row for details.','morning-example'));
    if(update){
      document.body.append(box);
      if(result.loading){
        list.append(make('p','Checking Moses Center…'));return;
      }
      const controls=make('div','','morning-period');
      for(const [days,title] of [[1,'Last 24 hours'],[7,'Last 7 days'],[result.days,'Refresh']]){
        const b=make('button',title);b.type='button';
        if(title!=='Refresh')b.setAttribute('aria-pressed',String(result.days===days));
        b.onclick=()=>update(days);controls.append(b);
      }
      list.append(controls);
      if(result.failed){
        list.append(make('p','Unable to load your update. Check your connection or sign in again.'));return;
      }
      const received=result.received;
      const drop=make('details','','morning-records'),summary=make('summary','','morning-queue');
      summary.append(make('strong',String(received.count),'morning-count'),make('span','Emails received'),make('span','⌄','morning-arrow'));
      drop.append(summary);
      if(!received.count)drop.append(make('p','No incoming email recorded for this period.'));
      if(received.count>received.items.length)drop.append(make('small','Showing the latest '+received.items.length));
      const stamp=new Intl.DateTimeFormat('en-US',{month:'short',day:'numeric',hour:'numeric',minute:'2-digit',timeZone:'America/Los_Angeles'});
      for(const item of received.items){
        const record=make('button',item.title,'morning-item');record.type='button';
        record.append(make('small',item.status+' · '+item.kind+' · '+stamp.format(new Date(item.at))));
        if(item.reason)record.append(make('small',item.reason));
        record.onclick=()=>{close();open(['Needs review','Awaiting PO sync'].includes(item.status)?'Inbox':'History',item.id);};
        drop.append(record);
      }
      list.append(drop);
    }
    if(done.length||update){
      list.append(make('strong','Handled by Moses','morning-done'));
      if(!update)list.append(make('small',result.completed.first?'Last 24 hours':'Since your last morning review'));
      if(!done.length)list.append(make('small','No automatic actions recorded in this period.'));
      for(const section of done)group(section.label,section.items,'History');
    }
    if(result.waiting_for_sync?.length){
      list.append(make('strong','Waiting on QuickBooks','morning-done'));
      group('Waiting for PO sync', result.waiting_for_sync,'Inbox');
    }
    if(brief.actions.length||done.length||update||result.waiting_for_sync?.length){
      const bar=make('div','','morning-breakdown');
      bar.append(make('strong',update?'Needs your review · All dates':'Needs your review'));list.append(bar);
      if(synth && window.SpeechSynthesisUtterance){
        const play=make('button','Read aloud','morning-play');play.type='button';bar.append(play);
        const status=make('small','','morning-status');status.setAttribute('role','status');bar.after(status);
        play.onclick=()=>{
          if(reading){stop();play.textContent='Read aloud';return;}
          if(synth.speaking || synth.pending){status.textContent='Finish the current voice playback first.';return;}
          status.textContent='';
          const speech=new window.SpeechSynthesisUtterance((result.sample?'Sample reminder. ':'')+(done.length?'Handled by Moses. '+done.map(g=>g.items.length+' '+g.label.toLowerCase()).join(', ')+'. ':'')+(result.waiting_for_sync?.length?result.waiting_for_sync.length+' waiting for QuickBooks. ':'')+brief.spoken);
          speech.lang='en-US';
          try{speech.rate=Number(localStorage.getItem('moses.voice.pace'))||1.15;}catch{}
          speech.onend=speech.onerror=event=>{
            if(reading!==speech)return;
            reading=null;play.textContent='Read aloud';
            if(event?.type==='error')status.textContent='Voice playback is unavailable on this device.';
          };
          reading=speech;play.textContent='Stop reading';
          try{synth.resume();synth.speak(speech);}catch{speech.onerror({type:'error'});}
        };
      }
      if(!brief.actions.length)list.append(make('small','No open items to review.'));
      const flagged=brief.actions.find(action=>action.name==='Flagged messages');
      if(flagged){
        const issues=result.ready_work?.[flagged.name]||[];
        if(issues.length===flagged.count)group(flagged.label,issues,'Flagged',true);
        else queue('Flagged',flagged.label,flagged.count);
      }
      const ordinary=brief.actions.filter(action=>action!==flagged);
      if(brief.pending){
        queue('Inquiries',brief.pending===1?'New inquiry':'New inquiries',brief.pending,'Review · New inquiries');
        list.append(make('small','New inquiries are included in the categories below.','morning-caption'));
      }
      for(const action of ordinary){
        const drafts=result.ready_work?.[action.name]||[];
        if(!drafts.length){
          queue(action.name,action.label,action.count,'Review · '+action.name);
          continue;
        }
        const kind=drafts[0].bucket;
        const draftName={dispatch:'Dispatch draft',sales_lead:'Sales lead draft',approvals:'Approval ready for review'}[kind];
        const name=action.count===drafts.length && draftName?
          (action.count===1?draftName:kind==='approvals'?'Approvals ready for review':draftName+'s'):action.label;
        if(action.count===drafts.length)group(name,drafts,'Inbox');
        else queue(action.name,name+' · '+drafts.length+' ready',action.count,'Review · '+action.name);
      }
    }else{
      list.append(make('p','You’re all caught up.'));
      queue('Inbox','Open Moses Center');
    }
    if(update){
      const demo=make('button','Preview a sample reminder','morning-sample-link');
      demo.type='button';demo.onclick=sample;list.append(demo);
    }
    if(!update)document.body.append(box);
  }
  start.preview=preview;
  return start;
})();

// The document stays editable while its office-only source loads.
window.pdsDocumentSource=async function(host,editor,fetchJSON,caseId,jobId){
  const prior=host.querySelector(':scope > .pds-thread-reference');
  prior?.remove();
  delete editor.dataset.threadSource;
  if(!caseId&&!jobId)return;
  const pane=document.createElement('section');
  pane.className='pds-thread-reference';pane.hidden=true;host.prepend(pane);
  editor.dataset.threadSource='loading';
  try{
    if(!(await fetchJSON('/pds-moses-center/access')).unlocked)return;
    const key=caseId?'case_id':'job_id';
    const result=await fetchJSON('/pds-moses-center/document-source?'+key+'='+encodeURIComponent(caseId||jobId));
    if(!pane.isConnected||!result.items.length)return;
    const heading=document.createElement('h4');heading.textContent='Source email';pane.append(heading);
    for(const [index,msg] of result.items.entries()){
      const entry=document.createElement('details'),caption=document.createElement('summary');
      caption.textContent=pdsMailView.subject(msg);entry.open=index===result.items.length-1;
      const from=document.createElement('small');from.textContent=msg.sender;
      const note=document.createElement('p');note.textContent=msg.excerpt;
      entry.append(caption,from,note);
      for(const file of msg.files){
        const link=document.createElement('a');link.textContent=file.name;link.className='btn';link.target='_blank';link.rel='noopener';
        link.href='/pds-moses-center/files/'+encodeURIComponent(file.id)+(file.photo_type||/\.pdf$/i.test(file.name)?'?preview=true':'');entry.append(link);
      }
      pane.append(entry);
    }
    pane.hidden=false;editor.dataset.threadSource='ready';
  }catch{
    if(caseId && pane.isConnected){pane.hidden=false;pane.textContent='Source email could not be loaded. Reopen the request to view its attachments.';}
  }finally{
    if(host.contains(pane)&&pane.hidden){pane.remove();delete editor.dataset.threadSource;}
    if(editor.isConnected)editor.dispatchEvent(new Event('pds-thread-source-ready',{bubbles:true}));
  }
};
