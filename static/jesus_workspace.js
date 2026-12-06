// Workspace chrome only. All messages use the authenticated SDC chat endpoint.
window.JesusWorkspace = function ({panel, header, history, input, send, fetchJSON, current, restore, start, tools}) {
  const element=(tag,cls,text)=>{const node=document.createElement(tag);node.className=cls;if(text)node.textContent=text;return node;};
  const button=(label,action)=>{const node=element('button','jesus-link',label);node.type='button';node.onclick=action;return node;};
  const rail=element('aside','jesus-rail');
  rail.setAttribute('aria-label','Jesus conversations and tools');
  const studio=element('div','jesus-studio','Saddleback Design Co.');
  const list=element('nav','jesus-list');list.setAttribute('aria-label','Saved conversations');
  const feedback=element('small','jesus-status');feedback.setAttribute('role','status');
  const tip=element('section','jesus-tip');tip.hidden=true;
  const toggle=button('Chats & tools',()=>panel.classList.toggle('jesus-nav-open'));
  toggle.classList.add('jesus-mobile-toggle');header.prepend(toggle);
  const intro=element('div','jesus-intro');
  intro.append(element('h2','','What are we working on?'));
  function fill(text){input.value=text;input.dispatchEvent(new Event('input'));input.focus();panel.classList.remove('jesus-nav-open');}
  for(const [label,text] of [['Review orders','Review SDC orders that need my attention.'],['Plan Atlas marketing','Draft a marketing plan for Atlas.']]){
    intro.append(button(label,()=>fill(text)));
  }
  history.before(intro);
  const newChat=button('＋  New chat',()=>{if(send.disabled)return;start();panel.classList.remove('jesus-nav-open');refresh();});
  newChat.classList.add('jesus-new');
  rail.append(studio,newChat,element('h3','','Conversations'),list);
  const connect=document.createElement('dialog');connect.className='jesus-terminal jesus-files';connect.setAttribute('aria-label','Connect Metricool');
  connect.innerHTML='<header><strong>Connect Metricool</strong><button type="button">Close</button></header><form><fieldset><label>Brand alias<input name="alias" required placeholder="atlas"></label><label>User ID<input name="user" inputmode="numeric" required></label><label>Brand ID<input name="brand" inputmode="numeric" required></label><label>API token<input type="password" name="token" autocomplete="off" required></label><button>Verify and save</button></fieldset></form><p role="status"></p>';
  document.body.append(connect);
  const linkForm=connect.querySelector('form'),linkStatus=connect.querySelector('[role=status]');
  let epoch=0;
  connect.querySelector('header button').onclick=()=>connect.close();
  connect.onclose=()=>{epoch++;linkForm.reset();linkStatus.textContent='';linkForm.querySelector('fieldset').disabled=false;};
  linkForm.onsubmit=async event=>{
    event.preventDefault();const ticket=++epoch;
    const values=Object.fromEntries(new FormData(linkForm));linkForm.querySelector('fieldset').disabled=true;
    try{
      const result=await fetchJSON('/doorks-assistant/jesus/connections/metricool',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(values)});
      if(ticket===epoch){linkForm.reset();linkStatus.textContent='Verified and saved · '+result.brand+' · '+result.blogId;}
    }catch(err){if(ticket===epoch)linkStatus.textContent=err.message;}
    finally{if(ticket===epoch)linkForm.querySelector('fieldset').disabled=false;}
  };
  tools['Connect Metricool']=()=>connect.showModal();
  new MutationObserver(()=>{if(document.body.dataset.platform!=='sdc'||panel.hidden)connect.close();}).observe(panel,{attributes:true,attributeFilter:['hidden']});
  new MutationObserver(()=>{if(document.body.dataset.platform!=='sdc')connect.close();}).observe(document.body,{attributes:true,attributeFilter:['data-platform']});
  const groups={'Design & code':['AI coding','Track latest build','Review latest release','Project files','Terminal','Improvement bin','Research pins','Setup guides','Connection status'],
                'Marketing':['Connect Metricool','Reel planner','Weekly posting schedule','My schedules','Schedule reel','Campaign results'],
                'Create & research':['AI research','Research notebook','Create a form','Read an image','Create an image','Research the web'],
                'Operations':['Command center','Direct PDS','Workspace lessons','Teach Jesus']};
  for(const [group,labels] of Object.entries(groups)){
    const details=element('details','jesus-tool-group');
    details.open=group==='Design & code';details.append(element('summary','',group));
    for(const label of labels)details.append(button(label,()=>{panel.classList.remove('jesus-nav-open');tools[label]();}));
    rail.append(details);
  }
  const shortcuts=element('nav','jesus-quick-tools');shortcuts.setAttribute('aria-label','Chat workspace tools');
  for(const [label,tool] of [['Files','Project files'],['Terminal','Terminal'],['Research','Research the web'],['Reels','Reel planner']])shortcuts.append(button(label,()=>tools[tool]()));
  header.after(shortcuts);
  rail.append(feedback);panel.append(rail);header.after(tip);
  let serial=0;
  const active=()=>document.body.dataset.platform==='sdc' && !panel.hidden;
  async function refresh(){
    if(!active())return;
    const stamp=++serial;
    try{
      const data=await fetchJSON('/doorks-assistant/jesus/chats');
      if(!active()||stamp!==serial)return;
      list.replaceChildren();feedback.textContent='';
      for(const row of data.chats){
        const item=button(row.title,async()=>{
          if(send.disabled)return;
          const ticket=++serial;
          try{
            const chat=await fetchJSON('/doorks-assistant/jesus/chats/'+row.id);
            if(active()&&ticket===serial&&!send.disabled){restore(chat);panel.classList.remove('jesus-nav-open');await refresh();}
          }catch(error){feedback.textContent=error.message;}
        });
        if(row.id===current())item.setAttribute('aria-current','page');
        list.append(item);
      }
      if(!data.chats.length)list.append(element('small','','Your chats will appear here.'));
      tip.replaceChildren();tip.hidden=!data.suggestion?.title;
      if(!tip.hidden){
        const info=element('div','');info.append(element('small','','Daily suggestion'),element('strong','',data.suggestion.title),element('p','',data.suggestion.text));
        tip.append(info,button('Review',()=>fill(data.suggestion.command)));
      }
    }catch(error){if(active()&&stamp===serial)feedback.textContent=error.message;}
  }
  new MutationObserver(()=>{intro.hidden=!!history.childElementCount;}).observe(history,{childList:true});
  new MutationObserver(()=>{if(active())refresh();else{serial++;panel.classList.remove('jesus-nav-open');list.replaceChildren();tip.hidden=true;}}).observe(panel,{attributes:true,attributeFilter:['hidden']});
  return {refresh};
};
