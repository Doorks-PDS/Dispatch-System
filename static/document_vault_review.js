// Keep the original single-document submitter, permissions and expense review.
// Additional files stay in memory until each one is opened and saved by the user.
window.DoorksVaultReview = function ({platform,form,q,mount}) {
  if(!['pds','sdc'].includes(platform))return;
  const editor=q('dvEditor'), file=form.elements.file, type=form.elements.document_type;
  const save=q('dvSave'), analyze=q('dvAnalyze'), add=q('dvNew'), cancel=q('dvCancel');
  const submit=form.onsubmit, read=analyze.onclick, start=add.onclick, close=cancel.onclick;
  const status=q('dvStatus'), aiStatus=q('dvAiStatus'), initialAI=aiStatus.textContent;
  const active=()=>form.isConnected&&document.body.dataset.platform===platform;
  const node=(tag,text,cls='')=>{
    const el=document.createElement(tag);el.textContent=text;el.className=cls;return el;
  };
  const action=(text,handler,primary=false)=>{
    const btn=node('button',text,primary?'btn btn-orange':'btn');
    btn.type='button';btn.onclick=handler;return btn;
  };
  // A job-specific upload already has a reference and is deliberately single-file.
  const canQueue=!mount&&editor.hidden&&typeof DataTransfer==='function';
  if(canQueue){
    file.multiple=true;
    file.closest('label').after(node('small','Select one or more files. Review and save each separately.','hint'));
  }
  const banner=node('section','','card');
  banner.setAttribute('aria-label','Document uploads');
  banner.setAttribute('aria-live','polite');
  banner.style.cssText='padding:14px;overflow-wrap:anywhere;min-width:0';
  banner.hidden=true;
  q('dvList').before(banner);
  const title=editor.querySelector('h3'), originalTitle=title.textContent;
  title.style.overflowWrap='anywhere';
  const skip=action('Skip this file',()=>{
    if(busy||!files.length||editor.hidden||!active())return;
    if(dirty&&!confirm('Skip this file and discard its unsaved edits?'))return;
    finish(null);
  });
  skip.hidden=true;
  cancel.after(skip);
  cancel.parentElement.style.flexWrap='wrap';
  const suggested=new Map();
  let files=[],index=0,saved=0,existing=0,skipped=0,busy=false,dirty=false;
  let batchType='',refreshFailed=false;
  function lock(on){
    busy=on;
    form.inert=on;
    form.setAttribute('aria-busy',String(on));
    for(const btn of [save,analyze,cancel,skip,q('dvBack'),q('dvAddPart')])btn.disabled=on;
    add.disabled=on||!!files.length;
  }
  function clear(){
    files=[];index=saved=existing=skipped=0;batchType='';refreshFailed=false;
    title.textContent=originalTitle;
    skip.hidden=true;
    file.disabled=false;
    cancel.textContent='Cancel';save.textContent='Save Document';
    add.disabled=false;
  }
  function hideBanner(){banner.replaceChildren();banner.hidden=true;}
  function abandon(){
    if(busy||!active())return;
    if(files.length&&!confirm('Stop reviewing the remaining files? Saved documents will stay in the library.'))return;
    clear();hideBanner();form.reset();close();
  }
  cancel.onclick=abandon;
  add.onclick=()=>{
    if(busy||files.length||!active())return;
    if(!editor.hidden&&(dirty||file.files.length)&&!confirm('Discard the current document and start a new one?'))return;
    hideBanner();start();
  };
  function selectCurrent(){
    const transfer=new DataTransfer();
    transfer.items.add(files[index]);
    file.files=transfer.files;
    if(file.files.length!==1)throw new Error('Could not select this file.');
    file.disabled=true;add.disabled=true;
    skip.hidden=false;cancel.textContent='Stop review';
    title.textContent='File '+(index+1)+' of '+files.length+' · '+files[index].name;
    save.textContent='Save this document';
    file.dispatchEvent(new Event('change',{bubbles:true}));
  }
  function selectSafely(){
    try{selectCurrent();}
    catch{
      clear();file.multiple=false;file.value='';
      status.textContent='Select one file at a time in this browser.';
    }
  }
  function next(){
    if(busy||!files.length||!editor.hidden||!active())return;
    hideBanner();start();
    type.value=batchType;
    type.dispatchEvent(new Event('change',{bubbles:true}));
    selectSafely();
    title.tabIndex=-1;title.focus({preventScroll:true});
  }
  function finish(result){
    if(!active())return;
    const queued=files.length>0;
    const filename=queued?files[index].name:file.files[0]?.name||'Document';
    if(result?.refreshFailed)refreshFailed=true;
    if(!result)skipped++;
    else if(result.already_saved)existing++;
    else saved++;
    editor.hidden=true;
    const more=queued&&++index<files.length;
    form.reset();
    const label=result?(result.already_saved?'Already in the library':'Saved'):'Skipped';
    const summary=node('strong',label+' · '+filename);
    banner.replaceChildren(summary);
    if(queued){
      banner.append(node('p',saved+' saved · '+existing+' already on file · '+skipped+' skipped','hint'));
    }
    if(refreshFailed)banner.append(node('p','The library list did not refresh. Reload it to see saved documents. Avoid re-uploading them.'));
    const choices=node('div','');
    choices.style.cssText='display:flex;gap:8px;flex-wrap:wrap;margin-top:8px';
    if(more){
      choices.append(action('Review next file ('+(index+1)+' of '+files.length+')',next,true),action('Stop review',abandon));
      banner.append(node('p',files[index].name,'hint'),choices);
    }else{
      clear();
      if(canQueue){
        choices.append(action('Upload another',()=>add.click()));
        banner.append(choices);
      }
    }
    banner.hidden=false;
    banner.scrollIntoView({block:'start'});
  }
  // Clear only unchanged suggestions. Keep manually edited fields intact.
  function invalidate(){
    for(const [entry,value] of suggested)if(entry.value===value)entry.value='';
    suggested.clear();aiStatus.textContent=initialAI;
  }
  form.addEventListener('reset',()=>{
    suggested.clear();dirty=false;aiStatus.textContent=initialAI;
  });
  form.addEventListener('input',e=>{
    suggested.delete(e.target);
    if(e.target!==file)dirty=true;
  });
  form.elements.paste.addEventListener('input',invalidate);
  type.addEventListener('change',invalidate);
  file.addEventListener('change',()=>{
    invalidate();
    if(!canQueue||busy||file.files.length<2||files.length)return;
    files=Array.from(file.files);batchType=type.value;
    selectSafely();
  });
  analyze.onclick=async()=>{
    if(busy||editor.hidden||!active())return;
    const source=file.files[0],paste=form.elements.paste.value,kind=type.value;
    const empty=Array.from(form.elements).filter(e=>e.name&&!e.value&&e!==file);
    lock(true);
    try{
      await read();
      if(!active())return;
      for(const entry of empty)if(entry.value)suggested.set(entry,entry.value);
      if(source!==file.files[0]||paste!==form.elements.paste.value||kind!==type.value){
        invalidate();aiStatus.textContent='The source changed. Analyze the current document again.';
      }
    }finally{lock(false);}
  };
  form.onsubmit=async event=>{
    event.preventDefault();
    if(busy||editor.hidden||!active())return;
    if(file.files.length>1||(files.length&&file.files[0]!==files[index])){
      status.textContent='The selected file changed. Stop review and choose the correct file again.';
      return;
    }
    lock(true);
    try{
      const result=await submit(event);
      if(result?.item&&active())finish(result);
    }finally{lock(false);}
  };
};
