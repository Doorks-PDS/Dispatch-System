// Project drafts are saved in the owner's server-side workspace.
window.JesusFiles = function ({fetchJSON, submit, panel}) {
  const dialog=document.createElement('dialog');
  dialog.className='jesus-terminal jesus-files';
  dialog.setAttribute('aria-label','Project files');
  dialog.innerHTML='<header><strong>Project files</strong><button type="button">Back to chat</button></header><fieldset><label>Project<select aria-label="Project"></select></label><label>Saved files<select aria-label="Saved files"></select></label><label>File path<input placeholder="src/calendar.js" maxlength="200"></label><label>Contents<textarea spellcheck="false" rows="11"></textarea></label><footer><button type="button">Save file</button><button type="button">Review for build</button><button type="button">Download</button></footer></fieldset><p role="status"></p>';
  document.body.append(dialog);
  const [projects,list]=dialog.querySelectorAll('select'), name=dialog.querySelector('input'), editor=dialog.querySelector('textarea');
  const [close,save,review,download]=dialog.querySelectorAll('button'), box=dialog.querySelector('fieldset'), status=dialog.querySelector('[role=status]');
  let canReview=false,project='',selected='',revision='',dirty=false,serial=0;
  const url=()=>'/doorks-assistant/atlas/projects/'+encodeURIComponent(project)+'/files';
  function reset(){name.value=editor.value=selected=revision='';dirty=false;review.disabled=true;name.readOnly=false;}
  function discard(){return !dirty||confirm('Discard your unsaved file changes?');}
  async function task(work,writing=false){
    close.disabled=writing;
    const stamp=++serial;box.disabled=true;status.textContent='';
    try{await work(()=>stamp===serial&&dialog.open);}
    catch(error){if(stamp===serial)status.textContent=error.message;}
    finally{if(stamp===serial)box.disabled=close.disabled=false;}
  }
  async function refresh(active){
    const result=await fetchJSON(url());
    if(!active())return;
    list.replaceChildren(new Option('New file',''));
    result.files.forEach(file=>list.add(new Option(file,file)));
    list.value=selected;
  }
  async function open(alias){
    if(panel.hidden||document.body.dataset.platform!=='sdc')return;
    dialog.showModal();projects.replaceChildren();list.replaceChildren();reset();
    await task(async active=>{
      const data=await fetchJSON('/doorks-assistant/atlas/file-projects');
      if(!active())return;
      canReview=data.can_review;review.hidden=!canReview;
      for(const [key,repo] of Object.entries(data.projects))projects.add(new Option(repo,key));
      projects.value=data.projects[alias]?alias:projects.options[0].value;
      project=projects.value;await refresh(active);
    });
  }
  projects.onchange=()=>{if(!discard()){projects.value=project;return;}project=projects.value;reset();list.replaceChildren();task(refresh);};
  list.onchange=()=>{if(!discard()){list.value=selected;return;}const next=list.value;reset();if(!next)return;
    task(async active=>{const file=await fetchJSON(url()+'?'+new URLSearchParams({name:next}));
      if(active()){name.value=selected=next;name.readOnly=true;editor.value=file.content;revision=file.revision;review.disabled=!canReview;}});
  };
  name.oninput=editor.oninput=()=>{dirty=true;review.disabled=true;};
  save.onclick=()=>task(async active=>{
    const filename=name.value.trim();
    const result=await fetchJSON(url(),{method:'PUT',headers:{'Content-Type':'application/json'},body:JSON.stringify({name:filename,content:editor.value,revision})});
    if(!active())return;
    revision=result.revision;name.value=selected=filename;name.readOnly=true;dirty=false;review.disabled=!canReview;
    await refresh(active);if(active())status.textContent='Saved to this project.';
  },true);
  download.onclick=()=>{if(!selected||dirty||!revision){status.textContent='Save or select a file to download.';return;}
    const url=URL.createObjectURL(new Blob([editor.value],{type:'application/octet-stream'}));
    const a=document.createElement('a');a.href=url;a.download=selected.split('/').pop();a.click();setTimeout(()=>URL.revokeObjectURL(url),5000);};
  review.onclick=()=>{if(!revision||dirty)return;dialog.close();submit('Review project file '+project+' '+revision+' '+selected);};
  // Leave a pending read immediately. Its response cannot update a later session.
  // Keep the dialog locked while a save is in flight.
  close.onclick=()=>{
    if(close.disabled||!discard())return;
    ++serial;box.disabled=false;dialog.close();
  };
  dialog.oncancel=e=>{e.preventDefault();close.click();};
  new MutationObserver(()=>{if(panel.hidden||document.body.dataset.platform!=='sdc'){serial++;dialog.close();reset();}}).observe(panel,{attributes:true,attributeFilter:['hidden']});
  new MutationObserver(()=>{serial++;dialog.close();reset();}).observe(document.body,{attributes:true,attributeFilter:['data-platform']});
  return {open};
};
