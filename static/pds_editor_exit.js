window.pdsEditorExit=function(host,context,serialize,restore,api){
  const url='/pds-purchase-orders/editor-drafts/'+encodeURIComponent(context);
  let baseline=JSON.stringify(serialize()),version='',finished=false;
  const init=api(url).then(saved=>{
    version=saved.version||'';
    if(saved.content&&host.isConnected&&!host.hidden&&!finished&&window.confirm('Resume your saved draft for this editor?')){
      restore(saved.content);baseline=JSON.stringify(serialize());
    }
    return true;
  }).catch(()=>false);
  const dirty=()=>host.isConnected&&!host.hidden&&!finished&&JSON.stringify(serialize())!==baseline;
  const write=content=>api(url,{method:'PUT',headers:{'Content-Type':'application/json'},body:JSON.stringify({content,version})});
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
    dirty,
    async done(){await init;teardown();if(version)await write(null);},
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
              if(!await init)throw Error('Draft storage could not be loaded. Keep editing and retry.');
              await write(serialize());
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
