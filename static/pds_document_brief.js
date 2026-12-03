window.PdsDocumentBrief = (() => {
  const el=(tag,text='')=>{const n=document.createElement(tag);n.textContent=text;return n;};
  const button=(text,run)=>{const b=el('button',text);b.type='button';b.className='btn';b.onclick=run;return b;};
  function mount(host,{job,forms,source,kind,request,photos,openForm,manual}){
    let serial=0,ready,using=false,bill=null,userHistory=[];
    const summary=el('div'),billing=el('div'),history=el('div'),chat=el('form');
    const toggle=el('input');toggle.type='checkbox';toggle.checked=true;
    const prompt=el('input');prompt.className='input';prompt.placeholder='Ask about these visits…';prompt.maxLength=900;
    prompt.setAttribute('aria-label','Ask Moses about these forms');
    const send=button('Ask Moses',()=>{});send.type='submit';chat.append(prompt,send);
    const disclosure=el('details');disclosure.className='doc-brief-disclosure';
    const caption=el('summary','Moses · Field paperwork');
    const review=el('div'),status=el('div');
    review.className='doc-brief-content';
    review.append(chat,history,summary);
    disclosure.append(caption,review);
    host.append(status,billing,disclosure);
    let renderPaperwork=null;
    function selection(){
      if(source.value==='')return null;
      const index=Number(source.value),f=forms[index];
      return f?{id:f.id||'',index,identity:[String(f.form_date||f.date||'').slice(0,10),f.technician_name||'',f.door_location||'']}:null;
    }
    function post(question=''){
      return request('/calendar/jobs/'+encodeURIComponent(job.id)+'/document-brief',{method:'POST',headers:{'Content-Type':'application/json'},
        body:JSON.stringify({selection:selection(),question,previous_questions:userHistory.slice(-4)})});
    }
    function sync(){
      using=!!bill && toggle.checked;manual(using && bill.labor.length>0);
    }
    async function load(){
      const rev=++serial;bill=null;sync();userHistory=[];history.replaceChildren();billing.replaceChildren();
      renderPaperwork=null;summary.textContent='Reading saved forms…';
      status.textContent=kind==='invoice'?'Checking reported labor and parts…':'';prompt.disabled=send.disabled=true;
      try{
        const result=await post();if(rev!==serial||!host.isConnected)return;
        renderPaperwork=()=>{
          summary.replaceChildren();
          summary.append(el('strong',result.scope+' · '+result.days+' recorded service day'+(result.days===1?'':'s')));
          if(result.requested)summary.append(el('p',result.requested));
          for(const f of result.forms){
            const section=el('article');section.className='doc-brief-visit';
            section.append(el('strong',[f.day||'Date missing',f.technician||'Technician missing',f.location].filter(Boolean).join(' · ')));
            const hours=f.hours==null?'':' ('+f.hours+' hr)';
            if(f.start||f.end||hours)section.append(el('small',([f.start,f.end].filter(Boolean).join(' – ')+hours).trim()));
            if(f.summary && f.kind==='Completion')section.append(el('p',f.summary));
            else if(f.notes)section.append(el('p',f.notes));
            if(f.parts)section.append(el('p','Parts used · '+f.parts));
            if(f.recommended||f.required)section.append(el('p','Recommended · '+[f.recommended,f.required].filter(Boolean).join(' · ')));
            section.append(button('Open '+f.kind.toLowerCase()+' form',()=>openForm(f)));
            summary.append(section);
          }
          if(!result.forms.length)summary.append(el('p','No saved field forms yet.'));
          if(result.photos.length)summary.append(photos(result.photos.map(f=>({filename:f.name,url:f.url})),'Photos from this job'));
          renderPaperwork=null;
        };
        if(disclosure.open)renderPaperwork();
        status.replaceChildren();
        if(kind==='invoice' && (result.labor.length||result.parts.length)){
          bill={forms:result.billing_indices.map(i=>forms[i]).filter(Boolean),labor:result.labor.map(r=>({...r})),parts:result.parts.map(r=>({...r}))};
          const label=el('label');label.append(toggle,document.createTextNode(' Use reported labor and parts in this invoice'));billing.append(label);
          const lines=el('div');lines.className='doc-brief-lines';
          if(selection())lines.append(el('small','The invoice description, labor and parts include other completion forms from the selected visit.'));
          for(const row of bill.labor)lines.append(el('div',row.date+' · '+(row.crew?'Crew':'Single technician')+' · '+row.hours+' hr'));
          for(const p of bill.parts)lines.append(el('div',p.quantity+' × '+p.Item+' · '+p.Description));
          const totals=el('details');totals.className='doc-brief-totals';
          const hours=bill.labor.reduce((sum,row)=>sum+Number(row.hours||0),0);
          const hoursText=hours?Number(hours.toFixed(2))+' hr'+(bill.labor.every(row=>row.crew)?' crew labor':' labor'):'';
          totals.append(el('summary',[hoursText,bill.parts.length?bill.parts.length+' catalog line'+(bill.parts.length===1?'':'s'):''].filter(Boolean).join(' · ')),lines);
          billing.append(totals);toggle.onchange=sync;sync();
        }
        if(result.warnings.length){
          const notes=el('details');notes.append(el('summary','Office review ('+result.warnings.length+')'));
          for(const text of result.warnings)notes.append(el('p',text));billing.append(notes);
        }
        prompt.disabled=send.disabled=false;
      }catch(error){if(rev!==serial)return;summary.replaceChildren();status.textContent=error.message;status.append(button('Retry',refresh));}
    }
    function refresh(){ready=load();}
    chat.onsubmit=async event=>{
      event.preventDefault();const question=prompt.value.trim();if(!question||send.disabled)return;
      const rev=serial;send.disabled=true;prompt.disabled=true;
      try{
        const result=await post(question);
        if(serial!==rev||!host.isConnected)return;
        history.append(el('strong',question),el('p',result.answer));userHistory.push(question);
        prompt.value='';
      }catch(error){if(rev===serial)history.append(el('p',error.message));}
      finally{if(rev===serial){send.disabled=prompt.disabled=false;prompt.focus();}}
    };
    disclosure.addEventListener('toggle',()=>{
      if(!disclosure.open)return;
      if(!ready)refresh();
      else if(renderPaperwork)renderPaperwork();
    });
    source.addEventListener('change',()=>{
      if(kind==='invoice'||disclosure.open)refresh();
      else{serial++;ready=null;renderPaperwork=null;summary.replaceChildren();status.replaceChildren();billing.replaceChildren();history.replaceChildren();}
    });
    if(kind==='invoice')refresh();
    return async()=>{
      let pending;
      do { pending=ready;await pending; } while(pending!==ready);
      return using?bill:null;
    };
  }
  return {mount};
})();
