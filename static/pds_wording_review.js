// Render only the customer text in the work field. The review, warnings and
// prior wording live in this editor instance and never enter document payloads.
window.PdsWordingReview = function({host,work,current,source,request,preview,applied,busy}){
  // Keep several visits legible at once, with a bounded field on small screens.
  if(CSS.supports('field-sizing','content')){
    work.style.setProperty('field-sizing','content');
    work.style.height='auto';
    work.style.maxHeight='max(160px,48vh)';
    work.style.minHeight='132px';
  }else work.rows=Math.max(8,work.rows);
  const node=(tag,text)=>{
    const n=document.createElement(tag);
    if(text)n.textContent=text;
    return n;
  };
  const button=(label,run,primary=false)=>{
    const b=node('button',label);b.type='button';b.onclick=run;
    b.className=primary?'btn btn-orange':'btn';
    return b;
  };
  const copy=text=>{
    const body=node('div',text);
    body.style.cssText='white-space:pre-wrap;overflow-wrap:anywhere;line-height:1.48;font-size:.95rem';
    return body;
  };
  const panel=node('section');
  panel.setAttribute('aria-label','Moses description review');
  panel.setAttribute('aria-live','polite');
  panel.style.cssText='border:1px solid #b3d5d0;background:#f3faf8;color:#183e45;border-radius:10px;padding:12px;min-width:0;overflow-wrap:anywhere;margin-top:6px';
  panel.hidden=true;host.append(panel);
  const actions=(...buttons)=>{
    const div=node('div');div.style.cssText='display:flex;align-items:center;flex-wrap:wrap;gap:7px;margin-top:8px';
    div.append(...buttons);return div;
  };
  let revision=0, internal=false, waiting=false, prior=null;
  function lock(value){
    if(waiting===value)return;
    waiting=value;busy?.(value);
  }
  const valid=()=>panel.isConnected && current();
  function clear(){
    ++revision;
    prior=null;
    panel.hidden=true;panel.replaceChildren();
    lock(false);
  }
  function show(...items){
    panel.replaceChildren(...items);
    panel.hidden=false;
  }
  function write(text){
    work.value=text;
    work.scrollTop=0;
    internal=true;
    try{
      work.dispatchEvent(new Event('input',{bubbles:true}));
      applied?.(text);
    }finally{internal=false;}
  }
  work.addEventListener('input',()=>{if(!internal)clear();});
  async function run(){
    if(!valid()||waiting)return;
    const id=++revision, key=source(), before=work.value;
    const origin=document.activeElement;
    const here=()=>id===revision&&valid()&&source()===key;
    // A slow reply must not jump away from charges the office is editing.
    const reveal=target=>{
      if(here() && (document.activeElement===origin || document.activeElement===document.body ||
        host.contains(document.activeElement)))target.scrollIntoView({block:'nearest'});
    };
    const cancel=()=>{if(id===revision)clear();};
    const stillEditing=()=>{
      if(here()&&work.value===before)return true;
      cancel();
      return false;
    };
    lock(true);
    show(node('span','Reading field forms…'),actions(button('Cancel rewrite',cancel)));
    reveal(panel);
    // A second read of the same forms should not forfeit Undo.
    function previousActions(){
      if(!prior||prior.key!==key||prior.after!==work.value)return [];
      const {before,after}=prior;
      const previous=node('details');
      previous.append(node('summary','Previous wording'),copy(before));
      const undo=button('Undo wording',()=>{
        if(!here()||work.value!==after){cancel();return;}
        write(before);clear();work.focus();
      });
      return [...(before.trim()?[previous]:[]),undo];
    }
    try{
      const result=await request();
      if(!stillEditing())return;
      let text=String(result.description||'').trim();
      // A deposit credit belongs to the chosen estimate. Never drop its reference.
      const deposit=before.match(/Remaining work for estimate [^\n]+?\(materials deposit [^\n)]+\)/i)?.[0];
      if(text && deposit && !text.includes(deposit)){
        const lines=text.split('\n');
        lines.splice(1,0,'',deposit);text=lines.join('\n');
      }
      const warnings=[...new Set((result.office_review||[]).filter(Boolean))];
      function notes(){
        if(!warnings.length)return [];
        const list=node('ul');
        list.style.cssText='margin:5px 0 8px;padding-left:18px;color:#7a4408';
        for(const message of warnings)list.append(node('li',message));
        return [node('strong','Office review · excluded from the PDF'),list];
      }
      if(!text||text===before.trim()){
        lock(false);
        show(node('p',text?'The wording already matches the field forms.':'No supported wording found. Your description was kept.'),
          ...notes(),actions(...previousActions(),button('Dismiss',cancel)));
        reveal(panel);
        return;
      }
      function apply(){
        if(!stillEditing())return;
        write(text);
        prior={key,before,after:text};
        lock(false);
        show(node('strong','Description updated for review'),...notes(),
          actions(...previousActions(),button('Done',cancel)));
        reveal(work);
      }
      if(!preview()&&!warnings.length){apply();return;}
      const previous=node('details');
      previous.append(node('summary','Current wording'),copy(before));
      show(node('strong','Suggested customer description'),copy(text),
        ...(before.trim()?[previous]:[]),...notes(),
        actions(button('Use wording',apply,true),button('Keep current wording',cancel)));
      reveal(panel);
    }catch(error){
      if(!stillEditing())return;
      lock(false);
      show(node('p',error.message||'Could not read the forms. Your description was kept.'),
        actions(...previousActions(),button('Try again',run,true),button('Dismiss',cancel)));
      reveal(panel);
    }
  }
  return {run,clear};
};
