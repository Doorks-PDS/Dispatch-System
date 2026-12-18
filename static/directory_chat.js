/* Recheck the current record before review and again at the explicit office decision. */
window.DirectoryChat=(()=>{
  const node=(tag,text)=>Object.assign(document.createElement(tag),{textContent:text});
  const button=(text,action)=>Object.assign(node('button',text),{type:'button',className:'btn',onclick:action});
  async function review(platform,n,fetchJSON){
    const product=n.collection==='parts';
    const active=()=>document.body.dataset.platform===platform;
    if(!active()||!['pds','sdc'].includes(platform)||product&&platform!=='sdc')return;
    const base='/platform-layout/'+(product?'parts-action':'directory-action')+'/'+platform+'/';
    const post=route=>fetchJSON(base+route,{method:'POST',headers:{'Content-Type':'application/json'},
      body:JSON.stringify({command:n.command,token:n.token})});
    const noun=product?'product':'customer',title='Review '+noun+' change';
    const dialog=Object.assign(document.createElement('dialog'),{className:'office-correction'});
    dialog.setAttribute('aria-label',title);
    dialog.style.cssText='margin:auto;width:min(450px,92vw);max-height:86dvh;overflow:auto;box-sizing:border-box;box-shadow:0 15px 60px #13293444';
    const status=node('p','Checking the current record…');
    status.setAttribute('role','status');
    const fields=node('div','');
    const close=button('Cancel',()=>dialog.close());
    const approve=button('Yes, save '+noun,async()=>{
      if(!active()||!dialog.open||approve.disabled)return;
      approve.disabled=close.disabled=true;status.textContent='Saving…';
      try{
        const saved=await post('apply');
        if(!saved.applied)throw Error('Reopen this record to verify the change.');
        status.textContent='Saved in '+platform.toUpperCase()+'. Nothing sent.';
        fields.replaceChildren(node('strong',saved.customer),node('p',saved.label+' · '+saved.value));
      }catch(e){status.textContent=e.message+' Check the record before trying again.'}
      finally{approve.remove();close.disabled=false;close.textContent='Close';}
    });
    approve.hidden=true;approve.classList.add('btn-orange');
    dialog.append(node('h3',title),fields,status,approve,close);
    const scope=new MutationObserver(()=>{if(!active())dialog.close()});
    scope.observe(document.body,{attributes:true,attributeFilter:['data-platform']});
    dialog.onclose=()=>{scope.disconnect();dialog.remove()};
    dialog.oncancel=e=>{if(close.disabled)e.preventDefault()};
    document.body.append(dialog);dialog.showModal();
    try{
      const info=await post('preview');
      if(!active()||!dialog.open)return;
      fields.append(node('strong',info.customer),node('p',info.label),
        node('small','Current'),node('p',info.current||'Not set'),
        node('small','Proposed'),node('b',info.value));
      status.textContent=info.note;approve.hidden=false;
    }catch(err){status.textContent=err.message+' Ask again for a fresh review.';close.textContent='Close'}
  }
  return {review};
})();
