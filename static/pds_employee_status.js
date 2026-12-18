/* A chat request opens a fresh, server-checked review. A chat "yes" cannot submit it. */
window.PdsEmployeeStatus=(()=>{
  const el=(tag,text='')=>Object.assign(document.createElement(tag),{textContent:text});
  async function review(proposal,fetchJSON){
    if(document.body.dataset.platform!=='pds'||document.getElementById('employee-status-review'))return;
    const panel=el('dialog');
    panel.id='employee-status-review';
    panel.setAttribute('aria-label','Review employee status');
    panel.style.cssText='width:min(425px,92vw);box-sizing:border-box;border:1px solid #d6dce0;border-radius:16px;padding:20px;color:#1d2c39;overflow-wrap:anywhere;line-height:1.45';
    const title=el('h3','Review employee status'),content=el('section'),note=el('div','Checking the roster and calendar…');
    title.style.marginTop='0';note.setAttribute('role','status');
    const cancel=Object.assign(el('button','Cancel'),{type:'button',className:'btn',onclick:()=>panel.close()});
    const bar=el('div');bar.style.cssText='display:flex;flex-wrap:wrap;justify-content:flex-end;gap:10px;margin-top:18px';
    bar.append(cancel);panel.append(title,content,note,bar);document.body.append(panel);
    const observer=new MutationObserver(()=>{if(document.body.dataset.platform!=='pds')panel.close()});
    observer.observe(document.body,{attributes:true,attributeFilter:['data-platform']});
    panel.onclose=()=>{observer.disconnect();panel.remove()};
    panel.showModal();
    const active=()=>panel.open&&document.body.dataset.platform==='pds';
    const send=step=>fetchJSON('/employees/status/'+step,{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(proposal)});
    try{
      const data=await send('review');
      if(!active())return;
      content.append(el('strong',data.name),el('p',data.current+' → '+data.target),el('p',data.note));
      note.textContent=data.scope;
      const apply=Object.assign(el('button','Mark '+data.target.toLowerCase()),{type:'button',className:'btn btn-orange'});
      apply.onclick=async()=>{
        if(!active()||apply.disabled)return;
        panel.oncancel=e=>e.preventDefault();cancel.disabled=apply.disabled=true;
        note.textContent='Rechecking the roster…';
        try{
          const saved=await send('apply');
          if(!active())return;
          title.textContent='Employee status updated';
          content.replaceChildren(el('strong',saved.name+' · '+saved.status),el('p',data.note));
          note.textContent=data.scope;
        }catch(error){
          note.textContent=error.message+' Check the roster before trying again.';
        }finally{
          panel.oncancel=null;apply.remove();cancel.disabled=false;cancel.textContent='Close';cancel.focus();
        }
      };
      bar.append(apply);
    }catch(error){note.textContent=error.message;cancel.textContent='Close'}
  }
  return {review};
})();
