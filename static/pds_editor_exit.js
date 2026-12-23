window.pdsEditorExit=function(host,context,serialize,restore,api,resume=false,saveBoardDraft=null){
  const url='/pds-purchase-orders/editor-drafts/'+encodeURIComponent(context);
  let baseline=JSON.stringify(serialize()),version='',finished=false;
  // A board invoice has one shared draft. Never load or save the separate
  // Dispatch recovery copy against it, even when both reference the same job.
  const init=saveBoardDraft?Promise.resolve(true):api(url).then(saved=>{
    version=saved.version||'';
    if(saved.content&&host.isConnected&&!host.hidden&&!finished&&(resume||window.confirm('Resume your saved draft for this editor?'))){
      restore(saved.content);baseline=JSON.stringify(serialize());
    }
    if(resume&&!saved.content)throw Error('This draft is no longer available. Refresh the Draft Board.');
    return true;
  }).catch(()=>false);
  const dirty=()=>host.isConnected&&!host.hidden&&!finished&&JSON.stringify(serialize())!==baseline;
  const write=content=>api(url,{method:'PUT',headers:{'Content-Type':'application/json'},body:JSON.stringify({content,version})});
  let saving;
  async function persist(){
    if(!await init)throw Error('Draft storage could not be loaded. Keep editing and retry.');
    if(finished)throw Error('This editor has already closed.');
    const content=serialize(), snapshot=JSON.stringify(content);
    if(saveBoardDraft)await saveBoardDraft();
    else version=(await write(content)).version;
    baseline=snapshot;
    document.dispatchEvent(new Event('pds-job-work-changed'));
  }
  function saveDraft(){
    if(!saving)saving=persist().finally(()=>{saving=null;});
    return saving;
  }
  const unload=e=>{if(dirty()){e.preventDefault();e.returnValue='';}};
  window.addEventListener('beforeunload',unload);
  const navigate=e=>{
    const target=e.target.closest('#pdsSidebar .navbtn,#upoBack,#upoReceiving');
    if(!target||!dirty())return;
    e.preventDefault();e.stopImmediatePropagation();guard.leave(()=>{target.click();});
  };
  document.addEventListener('click',navigate,true);
  const teardown=()=>{finished=true;document.removeEventListener('click',navigate,true);window.removeEventListener('beforeunload',unload);observer.disconnect();};
  const observer=new MutationObserver(()=>{if(!host.isConnected||host.hidden)teardown();});
  observer.observe(document.body,{childList:true,subtree:true,attributes:true,attributeFilter:['hidden']});
  let dialog;
  const guard={
    dirty,saveDraft,ready:init,
    async done(){await init;if(saving)await saving;teardown();if(version)await write(null);},
    leave(close){
      if(!dirty()){teardown();close();return;}
      if(dialog?.open)return;
      dialog=document.createElement('dialog');dialog.className='pds-exit-dialog';
      const title=document.createElement('h3');title.textContent='Save your changes before closing?';dialog.append(title);
      const note=document.createElement('p');note.setAttribute('role','status');
      for(const label of ['Keep editing','Discard changes','Save draft']){
        const b=document.createElement('button');b.type='button';b.className=label==='Save draft'?'btn btn-orange':'btn';b.textContent=label;
        b.onclick=async()=>{
          if(label==='Keep editing'){dialog.close();return;}
          const buttons=[...dialog.querySelectorAll('button')];buttons.forEach(n=>n.disabled=true);
          try{
            if(label==='Save draft'){
              await saveDraft();
            }
            teardown();dialog.close();close();
          }catch(e){note.textContent=e.message;buttons.forEach(n=>n.disabled=false);}
        };dialog.append(b);
      }
      dialog.append(note);dialog.onclose=()=>dialog.remove();document.body.append(dialog);dialog.showModal();
    }
  };
  return guard;
};
