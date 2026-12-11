window.PdsDocumentBrief = (() => {
  const displayTime=value=>{
    const match=/^(\d{1,2}):(\d{2})$/.exec(value);
    if(!match)return value;
    const hour=Number(match[1]);
    return (hour%12||12)+':'+match[2]+' '+(hour>=12?'PM':'AM');
  };
  const el=(tag,text='')=>{const n=document.createElement(tag);n.textContent=text;return n;};
  const button=(text,run)=>{const b=el('button',text);b.type='button';b.className='btn';b.onclick=run;return b;};
  function mount(host,{job,forms,source,invoiceSource,kind,request,photos,openForm,manual}){
    let serial=0,ready,using=false,bill=null,userHistory=[];
    const summary=el('div'),billing=el('div'),history=el('div'),chat=el('form');
    const toggle=el('input');toggle.type='checkbox';toggle.setAttribute('role','switch');toggle.className='billing-switch';toggle.checked=true;
    const prompt=el('input');prompt.className='input';prompt.placeholder='Ask about these visits…';prompt.maxLength=900;
    prompt.setAttribute('aria-label','Ask Moses about these forms');
    const send=button('Ask Moses',()=>{});send.type='submit';chat.append(prompt,send);
    const review=el('div'),status=el('div');
    review.className='doc-brief-content';
    review.append(chat,history,summary);
    let renderPaperwork=null;
    const disclosure=button('Moses',()=>{
      window.PDSOfficePanels('Moses · Field paperwork',panel=>panel.append(review));
      if(!ready)refresh();
      else if(renderPaperwork)renderPaperwork();
    });
    disclosure.classList.add('pds-moses-tool');disclosure.title='Review field paperwork';
    disclosure.setAttribute('aria-haspopup','dialog');
    host.append(status,billing,disclosure);
    function selection(){
      if(source.value==='')return null;
      const index=Number(source.value.replace(/^idx:/,'')),f=forms[index];
      return f?{id:f.id||'',index,identity:[String(f.form_date||f.date||'').slice(0,10),f.technician_name||'',f.door_location||'']}:null;
    }
    function post(question=''){
      return request('/calendar/jobs/'+encodeURIComponent(job.id)+'/document-brief',{method:'POST',headers:{'Content-Type':'application/json'},
        body:JSON.stringify({selection:selection(),question,previous_questions:userHistory.slice(-4)})});
    }
    function sync(){
      const independent=kind==='invoice' && !invoiceSource.value;
      billing.hidden=kind==='invoice' && !independent;
      using=independent && !!bill && toggle.checked;
      manual(using ? bill.labor : [], serial, using ? bill.parts : []);
    }
    async function load(){
      if(!host.isConnected)return;
      const rev=++serial;bill=null;sync();userHistory=[];history.replaceChildren();billing.replaceChildren();
      renderPaperwork=null;summary.textContent='Reading saved forms…';
      status.textContent=kind==='invoice' && !invoiceSource.value?'Checking reported labor and parts…':'';prompt.disabled=send.disabled=true;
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
            if(kind==='estimate' && f.estimated_time)section.append(el('p','Time required · '+f.estimated_time));
            section.append(button('Open '+f.kind.toLowerCase()+' form',()=>openForm(f)));
            summary.append(section);
          }
          if(!result.forms.length)summary.append(el('p','No saved field forms yet.'));
          if(result.photos.length)summary.append(photos(result.photos.map(f=>({filename:f.name,url:f.url})),'Photos from this job'));
          renderPaperwork=null;
        };
        if(review.isConnected)renderPaperwork();
        status.replaceChildren();
        if(kind==='invoice' && (result.labor.length||result.parts.length)){
          bill={forms:result.billing_indices.map(i=>forms[i]).filter(Boolean),labor:result.labor.map(r=>({...r})),parts:result.parts.map(r=>({...r}))};
          const totals=el('div');
          totals.className='doc-brief-totals';
          const hours=bill.labor.reduce((sum,row)=>sum+Number(row.hours||0),0);
          const hoursText=hours?Number(hours.toFixed(2))+' hr'+(bill.labor.every(row=>row.crew)?' crew labor':' labor'):'';
          const count=bill.parts.length;
          const metrics=[hoursText,count?count+' catalog part'+(count===1?'':'s'):''].filter(Boolean);
          const heading=button('Reported labor & parts',()=>window.PDSOfficePanels('Reported labor & parts',panel=>panel.append(lines)));
          heading.append(el('small',metrics.join(' · ')));
          const lines=el('div');
          lines.className='doc-brief-lines';
          lines.append(el('strong','Labor by visit'));
          bill.labor.forEach((row,index)=>{
            const item=el('article');item.className='doc-brief-visit';
            item.append(el('strong',row.date+' · '+(row.crew?'Crew':'Single technician')+' · '+row.hours+' hr'));
            for(const report of result.labor_reports?.[index]||[]){
              const time=[displayTime(report.start),displayTime(report.end)].filter(Boolean).join(' – ');
              item.append(el('small',[report.technician,time,report.hours==null?'':report.hours+' hr reported'].filter(Boolean).join(' · ')));
            }
            lines.append(item);
          });
          if(!bill.labor.length)lines.append(el('small','No billable hours recorded.'));
          lines.append(el('strong','Catalog parts'));
          for(const part of bill.parts){
            const row=el('div');
            row.className='doc-reported-part';
            row.append(el('b',part.quantity+' × '+part.Item),el('span',part.Description||''));
            for(const evidence of result.part_reports?.[part.id]||[]){
              row.append(el('small',[evidence.day,evidence.technician,evidence.opening,evidence.source+' · '+evidence.quantity].filter(Boolean).join(' · ')));
            }
            lines.append(row);
          }
          if(!count)lines.append(el('small','No catalog parts linked to this visit.'));
          if(selection())lines.append(el('small','Includes completion forms from the same visit.'));
          totals.append(heading);
          const label=el('label');
          label.className='doc-billing-choice';
          label.append(toggle,el('span','Use reported labor and parts in this invoice'));
          billing.append(totals,label);
          toggle.onchange=sync;
          sync();
        }
        if(result.warnings.length){
          billing.append(button('Office review ('+result.warnings.length+')',()=>window.PDSOfficePanels('Office review',panel=>{
            for(const text of result.warnings)panel.append(el('p',text));
          })));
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
    source.addEventListener('change',()=>{
      if((kind==='invoice' && !invoiceSource.value)||review.isConnected)refresh();
      else{serial++;ready=null;bill=null;sync();renderPaperwork=null;summary.replaceChildren();status.replaceChildren();billing.replaceChildren();history.replaceChildren();}
    });
    if(kind==='invoice'){
      invoiceSource.addEventListener('change',()=>{
        sync();
        if(!invoiceSource.value && !ready)refresh();
      });
      sync();
      if(!invoiceSource.value)refresh();
    }
    return async()=>{
      let pending;
      do { pending=ready;await pending; } while(pending!==ready);
      return using?bill:null;
    };
  }
  return {mount};
})();
