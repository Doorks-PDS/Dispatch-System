/* References are independent of job edits, message delivery and financial posting. */
window.PdsTicketMail=(()=>{
  const base='/pds-moses-center';
  const el=(tag,text='',cls='')=>Object.assign(document.createElement(tag),{textContent:text,className:cls});
  const btn=(label,fn,cls='btn')=>Object.assign(el('button',label,cls),{type:'button',onclick:fn});
  const active=host=>host.isConnected&&document.body.dataset.platform==='pds';
  const time=value=>{
    const d=value&&new Date(value);
    return d&&Number.isFinite(d.getTime())?d.toLocaleDateString('en-US',{month:'short',day:'numeric',year:'numeric'}):'';
  };
  const clean=value=>String(value||'').replace(/[\r\n\t]+/g,' ').trim();
  const ticket=j=>(j.kind==='sales_lead'?'Sales lead ':'Job ')+j.job_number;
  function mount(header,job,fetchJSON,open){
    const box=el('details','','pds-ticket-mail'),heading=el('summary'),total=el('span','…','mail-total');
    const content=el('section'),path=base+'/ticket-mails/'+encodeURIComponent(job.id);
    box.dataset.mailJob=job.id;
    heading.append(el('strong','Moses Center links'),total);
    box.append(heading,content);header.after(box);
    let version=0;
    const load=async()=>{
      const seq=++version;
      try{
        const result=await fetchJSON(path);
        if(seq!==version||!active(box))return;
        total.textContent=(result.incomplete?'≥ ':'')+result.total;
        content.replaceChildren();
        if(result.incomplete)content.append(el('p','Some order links could not be checked. Refresh before relying on this count.'));
        if(!result.items.length)content.append(el('p','No messages linked yet. In Moses Center, open a message and choose Link ticket.'));
        let offset=0;
        function more(){
          for(const row of result.items.slice(offset,offset+8)){
            const link=btn('',async()=>{
              if(!active(box))return;
              link.disabled=true;
              try{await open(row.id)}
              catch(e){alert(e.message||'Reopen the ticket to check this link.');await load()}
              finally{link.disabled=false}
            },'ticket-mail-entry');
            const kind=row.channel==='Phone'?'Phone call':row.kind||'Email';
            link.append(el('small',[kind,time(row.created),row.state].filter(Boolean).join(' · ')),
              el('strong',clean(row.subject)||'(No subject)'),
              el('span',[clean(row.sender),row.via].filter(Boolean).join(' · ')));
            link.title='Open in Moses Center';
            content.append(link);
          }
          offset+=8;
          if(offset<result.total)content.append(btn('More messages',e=>{e.currentTarget.remove();more()}));
        }
        more();
        content.append(btn('Refresh links',load,'btn mail-refresh'));
      }catch(error){
        if(active(box)&&seq===version){
          total.textContent='Retry';
          content.replaceChildren(el('p','Links unavailable. Recheck your connection and office access.'),btn('Try again',load));
        }
      }
    };
    box.addEventListener('refresh-mail',load);
    load();
  }
  function refresh(){
    document.querySelectorAll('.pds-ticket-mail').forEach(b=>b.dispatchEvent(new Event('refresh-mail')));
  }
  function bind(host,row,fetchJSON,tools,updated){
    if(['Spam','Trash'].includes(row.state)||row.kind==='Spam'||row.reply_example||['Spam','Trash'].includes(row.inbox_folder))return;
    const wrap=el('section','','ticket-association'),notice=el('p'),buttons=el('div'),editor=el('section');
    notice.setAttribute('role','status');host.append(wrap);wrap.append(buttons,notice,editor);
    const path=base+'/cases/'+encodeURIComponent(row.id)+'/ticket-link';
    const current=()=>active(wrap);
    let seq=0;
    async function save(data){
      if(!current()||wrap.inert)return;
      wrap.inert=true;
      try{
        const links=await fetchJSON(path,{method:'POST',headers:{'Content-Type':'application/json'},
          body:JSON.stringify({version:row.version,...data})});
        if(!current())return;
        row.version=links.version;row.ticket_detached=!!data.detach;row.ticket_override=data.job_id||'';
        row.ticket_reference_changed=links.reply_warning;
        updated?.(row);paint(links);refresh();
        for(const target of document.querySelectorAll('[data-reply-reference]')){
          if(target.dataset.replyReference===String(row.id))target.dispatchEvent(new CustomEvent('reference-changed',{detail:row}));
        }
        notice.textContent=(data.detach?'Ticket reference removed. ':'Saved. Open Moses Center links on the ticket to return here. ')+
          (links.reply_warning?'Check the existing reply before sending. Its wording is unchanged.':'Nothing was sent.');
      }catch(e){notice.textContent=e.message||'Reopen the message to try again.'}
      finally{wrap.inert=false}
    }
    function edit(data){
      const field=el('input','','input'),results=el('div'),status=el('p');
      field.type='search';field.placeholder='Address, customer, ticket or estimate';field.setAttribute('aria-label','Find ticket to link');
      status.setAttribute('role','status');
      const note='Adds a reference only. Existing work, accounting records and reply text stay unchanged.';
      editor.replaceChildren(el('small',note),field,btn('Cancel',()=>{seq++;editor.replaceChildren()}),status,results);
      field.focus();
      async function draw(){
        const query=field.value.trim(),attempt=++seq;
        results.replaceChildren();
        if(query.length===1){status.textContent='Enter at least two characters.';return}
        status.textContent='Checking tickets…';
        try{
          const found=await fetchJSON(query?base+'/po-jobs?q='+encodeURIComponent(query):base+'/cases/'+encodeURIComponent(row.id)+'/related-jobs');
          if(!current()||!field.isConnected||attempt!==seq)return;
          status.textContent=found.items.length?(query?'Matching tickets':'Suggested tickets'):'Search by another address or ticket number.';
          for(const job of found.items){
            const linked=data.tickets.some(t=>t.id===job.id);
            results.append(window.PdsTicketMatch(job,{open:tools.job,label:linked?'':'Link this message',
              select:()=>{if(!linked&&attempt===seq&&field.isConnected)save({job_id:job.id,stamp:job.stamp})}}));
          }
        }catch(e){if(attempt===seq)status.textContent=e.message}
      }
      let timer;
      field.oninput=()=>{seq++;results.replaceChildren();clearTimeout(timer);timer=setTimeout(draw,220)};
      field.onkeydown=e=>{if(e.key==='Enter'){e.preventDefault();clearTimeout(timer);draw()}};
      draw();
    }
    function paint(data){
      seq++;buttons.replaceChildren();editor.replaceChildren();notice.textContent='';
      if(data.version!==row.version){notice.textContent='The message changed. Reopen it to review the latest links.';return}
      for(const job of data.tickets){
        const b=btn('',()=>tools.job(job.id),'btn ticket-jump');
        b.append(el('small',job.link_label+' · '+ticket(job)),el('strong',job.address||job.customer||'Jobsite missing'));
        buttons.append(b);
      }
      if(data.missing||data.incomplete)notice.textContent='Some linked records are unavailable. Check the original message.';
      if(data.reply_warning)notice.textContent+=' The reference changed. Check the existing reply before sending.';
      if(!row.reply_id||row.my_reply){
        buttons.append(btn(data.has_reference?'Change reference':'Link ticket',()=>edit(data)));
        if(data.has_reference)buttons.append(btn('Remove reference',()=>{
          if(confirm('Remove only the message reference? Existing jobs, order links and reply text stay unchanged.'))save({detach:true})
        }));
      }
    }
    function check(){
      fetchJSON(path).then(data=>{if(current())paint(data)}).catch(()=>{
        if(current())buttons.replaceChildren(btn('Retry ticket links',check));
      });
    }
    check();
  }
  return {mount,bind,refresh};
})();
