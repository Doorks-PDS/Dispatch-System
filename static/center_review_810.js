/* Each inbox indexes only its own authorized listing. Never persist mail or filters. */
window.CenterReview=(()=>{
  const received=new Intl.DateTimeFormat('en-US',{timeZone:'America/Los_Angeles',month:'short',day:'numeric',year:'numeric',hour:'numeric',minute:'2-digit'});
  function timestamp(container,value){
    const when=value && new Date(value);
    if(!when||!Number.isFinite(when.getTime()))return;
    const node=document.createElement('time');
    node.dateTime=when.toISOString();node.textContent=received.format(when);
    node.title='Received · Pacific time';container.append(node);
  }
  const normalize=value=>String(value).toLowerCase().normalize('NFKD')
    .replace(/\p{M}/gu,'').replace(/[^\p{L}\p{N}]+/gu,' ').trim();
  function search(input,fields,redraw){
    const index=new WeakMap();
    let across=false;
    function reset(){across=false;}
    function match(row,terms){
      if(!terms.length)return true;
      let text=index.get(row);
      if(!text){
        text=fields(row).filter(v=>v!=null && v!=='').map(normalize).filter(Boolean);
        // Index joined references like "PO-00739" without joining unrelated fields.
        index.set(row,text={plain:text.join(' '),compact:text.map(v=>v.replaceAll(' ','')).join(' ')});
      }
      return terms.every(word=>text.plain.includes(word)||text.compact.includes(word));
    }
    function filter(rows,candidates,trash,localOnly=false){
      const terms=normalize(input.value).split(' ').filter(Boolean);
      if(!terms.length || localOnly)reset();
      const within=candidates.filter(row=>match(row,terms));
      const all=terms.length&&!localOnly?rows.filter(row=>!trash(row)&&match(row,terms)):[];
      return {rows:across?all:within,across,all:all.length,local:within.length};
    }
    function controls(results,heading,selected,clearExtra){
      const region=document.createElement('div');region.className='center-result-tools';
      function action(label,run){
        const b=document.createElement('button');b.type='button';b.className='btn';b.textContent=label;
        b.onclick=()=>{run();redraw();input.focus({preventScroll:true});};region.append(b);return b;
      }
      if(results.across || (input.value.trim() && selected!=='Trash' && results.all>results.local)){
        const label=results.across?'Back to '+selected+' ('+results.local+')':'All except Trash ('+results.all+')';
        action(label,()=>{across=!across;});
      }
      if(input.value || clearExtra)action('Clear filters',()=>{reset();input.value='';clearExtra?.();});
      if(region.children.length)heading.append(region);
    }
    return {filter,controls,reset};
  }
  function retry(target,error,read,lead=''){
    target.replaceChildren();
    const note=document.createElement('span'),control=document.createElement('button');
    note.textContent=[lead,error.message||'Could not load messages.'].filter(Boolean).join(' ');
    control.type='button';control.className='btn';control.textContent='Retry loading';
    control.onclick=async()=>{
      control.disabled=true;
      try{await read();}catch(e){if(target.isConnected)retry(target,e,read,lead);}
      finally{control.disabled=false;}
    };
    target.append(note,' ',control);
  }
  function delivery(fetchJSON,platform,caseId=''){
    const host=document.createElement('span'),button=document.createElement('button'),output=document.createElement('span');
    button.type='button';button.className='btn';button.textContent=caseId?'Verify delivery':'Email status';
    output.setAttribute('role','status');output.style.cssText='display:block;white-space:pre-line;line-height:1.55;max-width:42rem;font-weight:normal;overflow-wrap:anywhere';
    host.style.cssText='display:inline-block;max-width:100%;min-width:0;grid-column:1/-1';
    button.style.cssText='max-width:100%;white-space:normal;overflow-wrap:anywhere';
    button.onclick=async()=>{
      if(button.disabled||document.body.dataset.platform!==platform)return;
      const scope=window.MosesOffice613?.scopeToken();
      button.disabled=true;output.textContent='Checking delivery…';
      try{
        const data=await fetchJSON('/doorks-assistant/'+platform+'/center-delivery'+(caseId?'?case_id='+encodeURIComponent(caseId):''));
        const current=()=>host.isConnected&&document.body.dataset.platform===platform&&scope===window.MosesOffice613?.scopeToken();
        if(!current())return;
        output.textContent=data.answer;
        if(!caseId&&platform==='pds'&&data.document_checks?.length){
          const group=document.createElement('span');
          group.style.cssText='display:flex;flex-wrap:wrap;gap:6px;margin-top:8px';
          const labels={bounced:'Bounced',accepted:'Awaiting confirmation',uncertain:'Check delivery',failed:'Failed',complaint:'Complaint',delayed:'Delayed',suppressed:'Suppressed'};
          for(const row of data.document_checks){
            if(!labels[row.status]||!['invoice','estimate'].includes(row.kind))continue;
            const open=document.createElement('button');
            open.type='button';open.className='btn';open.textContent=labels[row.status]+' · '+row.number+' · History';
            open.style.cssText='max-width:100%;white-space:normal;overflow-wrap:anywhere';
            open.onclick=()=>{
              if(current())document.dispatchEvent(new CustomEvent('pds-billing-deliver',{detail:{mode:'history',row}}));
            };
            group.append(open);
          }
          output.append(group);
        }
      }catch(e){output.textContent=e.message||'Unable to verify delivery.';}
      finally{button.disabled=false;}
    };
    host.append(button,output);return host;
  }
  return {timestamp,search,retry,delivery};
})();
