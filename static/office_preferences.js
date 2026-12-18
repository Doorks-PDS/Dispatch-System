/* Keep settings discovery local. Only the server can derive a customer update from a message. */
window.OfficePreferences=(()=>{
  const el=(tag,text='')=>Object.assign(document.createElement(tag),{textContent:text});
  const btn=(title,act)=>Object.assign(el('button',title),{type:'button',className:'btn',onclick:act});
  const active=p=>document.body.dataset.platform===p;
  function search(host,p,extra){
    const options=[
      ['Reply & scheduling preferences','draft lead days morning window appointment tone style email replies scheduling',()=>PDSOperations.preferences(p)],
      ['Platform Editor','layout pages sidebar menu hide rename sort move navigation cards dashboard',()=>PDSOperations.editor(p)],
      ...extra
    ];
    const area=el('section');area.className='office-find';
    const field=Object.assign(el('input'),{className:'input',type:'search',placeholder:'Find a setting…',maxLength:100});
    field.setAttribute('aria-label','Find a setting');
    const results=el('div'),note=el('small');note.setAttribute('role','status');
    const draw=()=>{
      const words=field.value.toLowerCase().trim().split(/\s+/).filter(Boolean);
      results.replaceChildren();
      for(const [i,[title,tags,run]] of options.entries()){
        if(words.length ? !words.every(w=>(title+' '+tags).toLowerCase().includes(w)) : i>1)continue;
        results.append(btn(title,()=>{if(active(p))run()}));
      }
      note.textContent=results.childElementCount?'':'No settings found. Try “morning” or “layout”.';
    };
    field.oninput=draw;
    field.onkeydown=e=>{if(e.key==='Enter'&&results.childElementCount===1){e.preventDefault();results.firstElementChild.click()}};
    area.append(field,results,note);host.before(area);draw();
  }
  async function correction(host,p,row,fetchJSON,useDraft){
    if(!active(p)||row.state!=='Review'||!(p==='pds'?['Invoice correspondence','Question','Payment inquiry','Invoice receipt confirmation']:['Inquiry']).includes(row.kind))return;
    const path='/platform-layout/'+p+'/customer-request/'+encodeURIComponent(row.id);
    const panel=el('section');panel.className='office-correction';panel.hidden=true;
    host.before(panel);
    const relevant=()=>panel.isConnected&&active(p);
    function display(data){
      if(!relevant()||!data.label)return;
      panel.hidden=false;panel.replaceChildren();
      if(data.reason){panel.append(el('strong','Check '+data.label.toLowerCase()),el('p',data.reason));return;}
      if(data.applied){
        panel.append(el('strong',data.label+' updated for '+data.customer),el('p',data.value+' · Nothing sent.'));
        const draft=el('p',data.draft);draft.style.whiteSpace='pre-wrap';
        const details=el('details');details.append(el('summary','Preview confirmation'),draft);
        panel.append(details);
        if(useDraft)panel.append(btn('Use confirmation in reply',()=>useDraft(data.draft)));
        return;
      }
      const status=el('small');status.setAttribute('role','status');
      const review=el('p');review.append(el('span',data.current||'Not set'),el('b',' → '+data.value));
      const change=btn('Yes, update customer',async()=>{
        change.disabled=true;skip.disabled=true;
        try{
          const saved=await fetchJSON(path,{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({token:data.token})});
          display(saved);
        }catch(err){status.textContent=err.message+' Reopen this request to check the saved value.';}
      });
      const skip=btn('Leave unchanged',()=>{panel.replaceChildren(el('small','Customer left unchanged. Reopen the request to review it again.'))});
      change.classList.add('btn-orange');
      panel.append(el('strong','Update '+data.label.toLowerCase()+' for '+data.customer+'?'),review,
        el('p',(data.forwarded?'Forwarded request from ':'Requested by ')+data.sender+'. Verify the request before approving. '+(data.add_term?'Adds '+data.value+' to the terms list. ':'')+(data.label==='Invoice email'?'Changes the default for future invoice sends. ':'Applies to new documents. ')+'Saved invoices and QuickBooks records stay unchanged.'),
        change,skip,status);
    }
    try{display(await fetchJSON(path))}
    catch(err){if(relevant()){panel.hidden=false;panel.textContent='Customer review unavailable. Check the directory before confirming a change.'}}
  }
  return {search,correction};
})();
