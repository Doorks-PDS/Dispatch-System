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
    root.innerHTML=`<header><h2>Business email</h2><button type="button" class="btn" data-back>← Business Hub</button></header>
      <div class="mail-grid"><section class="card mail-compose">
      <div class="mail-heading"><h3 data-title>Draft email</h3><span data-state></span></div>
      <p class="hint mail-sender" data-sender></p>
      <fieldset data-fields>
      <label>Start with<select class="input" data-template><option value="blank">Blank message</option><option value="rfq">Supplier quote request</option><option value="availability">Availability &amp; lead time</option><option value="followup">Follow-up</option></select></label>
      <label>To<input class="input" data-to placeholder="Name or email address" autocomplete="off"></label><div data-to-list></div>
      <label>CC<input class="input" data-cc placeholder="Optional · separate addresses with semicolons" autocomplete="off"></label><div data-cc-list></div>
      <label>Subject<input class="input" data-subject maxlength="180"></label>
      <label>Message<textarea class="input" data-body rows="9" maxlength="12000"></textarea></label>
      <label>Attachments<input data-file type="file" multiple accept=".pdf,.png,.jpg,.jpeg,.webp"></label><div data-files></div>
      <footer><button class="btn" type="button" data-save>Save draft</button><button class="btn btn-orange" type="button" data-review>Review email</button></footer>
      </fieldset><div data-preview hidden></div><p class="hint" data-status role="status" aria-live="polite"></p></section>
      <aside class="card"><div class="mail-heading"><h3>My emails</h3><button class="btn" type="button" data-new>New email</button></div><div data-history></div></aside></div>`;
    const q=k=>root.querySelector('[data-'+k+']');
    let id='',version=0,files=[],directory=[],settings={},dirty=false,busy=false,review=null;
    const status=s=>{q('status').textContent=s;};
    function renderFiles(){
      q('files').replaceChildren();
      for(const item of files){
        const wrap=element('span',item.filename,'mail-file');
        wrap.append(button('Remove',()=>{files=files.filter(f=>f.id!==item.id);dirty=true;renderFiles();}));
        q('files').append(wrap);
      }
    }
    function render(row){
      id=row?.id||crypto.randomUUID().replaceAll('-','');version=row?.version||0;files=row?.attachments||[];
      q('to').value=(row?.to||[]).join('; ');q('cc').value=(row?.cc||[]).join('; ');
      q('subject').value=row?.subject||'';q('body').value=row?.body||'';q('template').value='blank';q('file').value='';
      q('to-list').replaceChildren();q('cc-list').replaceChildren();renderFiles();dirty=false;review=null;
      q('sender').textContent='From '+(row?.from||settings.from||'PDS sender not configured')+' · Replies to '+(row?.reply_to||settings.reply_to||'PDS reception');
      if(row&&row.status!=='draft'){showPreview(row,false);return;}
      q('title').textContent='Draft email';q('state').textContent='';q('fields').hidden=false;q('preview').hidden=true;
      status('');
    }
    function showPreview(row,canSend){
      review=row;q('fields').hidden=true;const p=q('preview');p.hidden=false;p.replaceChildren();
      q('title').textContent=canSend?'Review email':'Email details';q('state').textContent=canSend?'':states[row.status];
      for(const [name,value] of [['To',row.to.join('; ')],['CC',row.cc.join('; ')],['Subject',row.subject],['Attachments',row.attachments.map(f=>f.filename).join(', ')]]){
        if(!value)continue;const line=element('div','','mail-meta');line.append(element('strong',name),element('span',value));p.append(line);
      }
      p.append(element('p',row.body,'mail-body'));
      if(canSend){
        const bar=element('footer','');bar.append(button('Edit message',()=>render(row)),button('Send email',()=>run(async()=>{
          const result=await fetchJSON(api+'/'+id+'/send',json('POST',{version:review.version,approve:true}));
          render(result);status('Submitted to Resend.');await refreshList();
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
    const leave=()=>!dirty||window.confirm('Leave without saving these edits?');
    for(const field of ['to','cc']){
      const input=q(field),list=q(field+'-list');
      function suggest(){
        const tokens=input.value.split(/[;,]/);const term=tokens.pop().trim().toLowerCase();list.replaceChildren();
        if(!term)return;
        const rows=directory.filter(r=>[r.name,r.email,r.company].some(v=>v.toLowerCase().includes(term))).slice(0,8);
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
    q('fields').addEventListener('input',()=>dirty=true);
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
    void run(async()=>{
      await refreshList();render(requestedId?await fetchJSON(api+'/'+requestedId):null);
      directory=(await fetchJSON(api+'/directory')).items;
    });
  }
  window.PdsBusinessMail={mount};
})();
