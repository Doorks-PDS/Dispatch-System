window.AssistantLibrary = function({panel,header,fetchJSON,admin,openCenter}){
  const make=(tag,text,cls)=>{const n=document.createElement(tag);if(text)n.textContent=text;if(cls)n.className=cls;return n;};
  function button(text,act){const b=make('button',text,'al-button');b.type='button';b.onclick=act;return b;}
  const root='/doorks-assistant/',scope=()=>document.body.dataset.platform;
  const rail=make('aside',null,'moses-tool-rail'),toggle=button('☰',()=>reveal(rail.hidden));
  rail.hidden=true;rail.id='moses-tool-rail';rail.setAttribute('aria-label','Moses tools');
  toggle.className='moses-tool-toggle';toggle.setAttribute('aria-controls',rail.id);toggle.setAttribute('aria-label','Moses tools');
  function reveal(open){rail.hidden=!open;toggle.setAttribute('aria-expanded',String(open));if(open)rail.querySelector('button')?.focus();}
  header.prepend(toggle);panel.append(rail);reveal(false);
  const dialog=make('dialog',null,'assistant-library-dialog');document.body.append(dialog);
  const top=make('header'),title=make('h2'),close=button('Close',()=>dialog.close()),body=make('div',null,'al-body');
  const status=make('p',null,'al-status');status.setAttribute('role','status');top.append(title,close);dialog.append(top,body,status);
  let epoch=0;
  function open(name){
    epoch++;reveal(false);title.textContent=name;dialog.setAttribute('aria-label',name);
    body.replaceChildren();status.textContent='';if(!dialog.open)dialog.showModal();return epoch;
  }
  const active=id=>id===epoch&&dialog.open;
  function dismiss(){reveal(false);if(dialog.open)dialog.close();}
  dialog.addEventListener('close',()=>{epoch++;body.replaceChildren();});
  panel.addEventListener('keydown',e=>{if(e.key==='Escape'&&!rail.hidden){reveal(false);toggle.focus();}});
  new MutationObserver(()=>{if(panel.hidden||panel.classList.contains('moses-action-view'))reveal(false);}).observe(panel,{attributes:true,attributeFilter:['hidden','class']});
  new MutationObserver(dismiss).observe(document.body,{attributes:true,attributeFilter:['data-platform']});
  function bins(start=''){
    const view=open('Technical bins'),bar=make('div',null,'al-filters'),q=make('input'),kind=make('select');
    q.type='search';q.placeholder='Search a model, part, or manual';q.setAttribute('aria-label','Search technical bins');
    kind.setAttribute('aria-label','Record type');
    const trail=make('div',null,'al-trail'),heading=make('div'),rows=make('div',null,'al-results'),more=button('Show more',()=>load(true));
    bar.append(q,kind);body.append(trail,bar,heading,rows,more);let node=start,history=[],serial=0,timer;
    function visit(id){history.push({node,q:q.value,kind:kind.value});node=id;q.value='';kind.value='';load();}
    async function load(append=false){
      const ticket=++serial,offset=append?rows.childElementCount:0;
      status.textContent='Reading technical records…';more.hidden=true;
      if(!append){heading.replaceChildren();rows.replaceChildren();}
      try{
        const data=await fetchJSON(root+'technical-bins?'+new URLSearchParams({node,q:q.value,kind:kind.value,offset}));
        if(!active(view)||ticket!==serial)return;
        if(!kind.options.length){kind.add(new Option('All record types',''));for(const label of Object.keys(data.counts).sort())kind.add(new Option(label,label));}
        if(!append){
          trail.replaceChildren();
          if(node)trail.append(button('‹ Back',()=>{const prior=history.pop()||{node:'',q:'',kind:''};node=prior.node;q.value=prior.q;kind.value=prior.kind;load();}));
          const n=data.node;
          if(n){
            heading.append(make('small',[n.kind,n.maker].filter(Boolean).join(' · ')),make('h3',n.title));
            if(n.detail)heading.append(make('p',n.detail));
            if(n.url){const a=make('a','Open source document');a.href=n.url;a.target='_blank';a.rel='noopener noreferrer';heading.append(a);}
            if(admin()){
              const learn=button('Suggest a learning bin',async()=>{
                learn.disabled=true;
                try{const result=await fetchJSON(root+'technical-bins/'+n.id+'/propose',{method:'POST'});
                  if(active(view)&&ticket===serial){status.textContent=result.status==='pending'?'Suggested in '+result.path+'. Review it in the assistant center.':'Suggestion already '+result.status+'.';}
                }catch(e){if(active(view))status.textContent=e.message;}
                finally{learn.disabled=false;}
              });
              heading.append(learn,button('Review in assistant center',()=>{dialog.close();openCenter();}));
            }
          }
        }
        for(const row of data.items){
          const b=button(row.title,()=>visit(row.id));b.append(make('small',[row.kind,row.maker,row.reason].filter(Boolean).join(' · ')));rows.append(b);
        }
        status.textContent=data.total.toLocaleString()+(node?' connected records':' records');
        more.hidden=offset+data.items.length>=data.total;
      }catch(e){if(active(view)&&ticket===serial)status.textContent=e.message;}
    }
    q.oninput=()=>{serial++;clearTimeout(timer);timer=setTimeout(()=>load(),180);};kind.onchange=()=>load();load();
  }
  function shortcuts(){
    const view=open('My shortcuts'),list=make('div',null,'al-results'),form=make('form');
    const name=make('input'),instructions=make('textarea'),example=make('textarea');
    for(const [text,field,max] of [['When I type',name,55],['How to write the draft',instructions,3000],['Example of my preferred output (optional)',example,3500]]){
      const label=make('label',text);label.append(field);field.maxLength=max;form.append(label);
    }
    name.required=instructions.required=true;instructions.rows=4;example.rows=3;
    let selected=null;
    const save=make('button','Save shortcut','al-button');save.type='submit';
    const remove=button('Remove shortcut',async()=>{if(!selected||!confirm('Remove this shortcut?'))return;
      try{await fetchJSON(root+'shortcuts/'+encodeURIComponent(selected.trigger)+'?'+new URLSearchParams({revision:selected.revision}),{method:'DELETE'});
        if(active(view)){edit(null);await reload();status.textContent='Shortcut removed.';}
      }catch(e){if(active(view))status.textContent=e.message;}});
    form.append(save,remove);
    function edit(item){selected=item;name.readOnly=!!item;name.value=item?.trigger||'';instructions.value=item?.instructions||'';example.value=item?.example||'';remove.hidden=!item;}
    async function reload(){
      const data=await fetchJSON(root+'shortcuts');if(!active(view))return;
      list.replaceChildren();for(const item of data.items)list.append(button(item.trigger,()=>edit(item)));
    }
    body.append(list,button('New shortcut',()=>{edit(null);name.focus();}),form);
    form.onsubmit=async e=>{e.preventDefault();save.disabled=true;
      try{const row=await fetchJSON(root+'shortcuts',{method:'PUT',headers:{'Content-Type':'application/json'},body:JSON.stringify({trigger:name.value,instructions:instructions.value,example:example.value,revision:selected?.revision||''})});
        if(active(view)){edit(row);await reload();status.textContent='Saved. Type '+row.trigger+' in chat, then paste your notes.';}
      }catch(err){if(active(view))status.textContent=err.message;}finally{save.disabled=false;}};
    edit(null);reload().catch(e=>{if(active(view))status.textContent=e.message;});
  }
  function tool(label,action){rail.append(button(label,()=>{reveal(false);action();}));}
  rail.append(make('h3','Moses tools'));tool('Technical bins',()=>bins());tool('My shortcuts',shortcuts);
  for(const [label,id] of [['Technical Library','navTechnicalLibrary'],['Door records','navDoorLogs'],['Receipts','navFormsReceipts'],['Time card','navFormsTimeCard']]){
    tool(label,()=>{if(id!=='navTechnicalLibrary')panel.hidden=true;document.getElementById(id)?.click();});
  }
  const center=button('Moses Center',()=>{reveal(false);openCenter();});rail.append(center);
  toggle.addEventListener('click',()=>{center.hidden=!admin();});
  return {bins,shortcuts};
};
