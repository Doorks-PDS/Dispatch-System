window.AssistantSwitch=function({fetchJSON,recent,thread,id,menu,panel,closeMenu,user}){
  const trigger=document.createElement('button');trigger.type='button';trigger.className='btn';trigger.hidden=true;menu.prepend(trigger);
  const dialog=document.createElement('dialog');dialog.className='jesus-terminal companion-chat';
  dialog.innerHTML='<header><strong></strong><button type="button">Back</button></header><button type="button" class="companion-context">Discuss recent Moses replies</button><section role="log" aria-live="polite"></section><form><textarea aria-label="Message assistant" rows="3" maxlength="24000" required></textarea><button>Send</button></form><p role="status"></p>';
  document.body.append(dialog);
  const title=dialog.querySelector('strong'),back=dialog.querySelector('header button'),log=dialog.querySelector('section');
  const input=dialog.querySelector('textarea'),form=dialog.querySelector('form'),send=form.querySelector('button'),status=dialog.querySelector('[role=status]');
  let epoch=0, url='', who='',retry=null, priorOrigin='', accessEpoch=0;
  const contextButton=dialog.querySelector('.companion-context');
  contextButton.onclick=()=>{
    if(who!=='Jesus'||input.readOnly)return;
    const excerpt=recent().map(r=>(r.role==='user'?'Me':'Moses')+': '+r.content).join('\n');
    input.value='Help me review this conversation with Moses.\n\n'+excerpt;input.focus();
  };
  const target=()=>document.body.dataset.platform==='sdc'?'Moses':'Jesus';
  async function refresh(){
    const seq=++accessEpoch;trigger.hidden=true;
    if(panel.hidden||user()?.role!=='office_admin')return;
    try{const r=await fetchJSON('/doorks-assistant/companions');
      if(accessEpoch===seq&&!panel.hidden){trigger.hidden=!r.enabled;trigger.textContent='Switch to '+target();}
    }catch{}
  }
  function showTurn(row,latest){
    const block=document.createElement('article');
    for(const [label,text] of [['You',row.display_question||row.question],[who,row.answer]]){
      const name=document.createElement('b'),body=document.createElement('p');name.textContent=label;body.textContent=text;block.append(name,body);
    }
    const opts=row.clarification;
    const choices=opts?opts.choices.map((label,i)=>[label,'Answer '+opts.id+' option '+(i+1)]):[];
    for(const name of row.conversation_bins||[])choices.push([name,'Open conversation bin '+name]);
    const review=row.assistant_review;
    if(review)choices.push([review.label,review.approve],['Dismiss',review.decline]);
    if(latest)for(const [label,command] of choices){
      const btn=document.createElement('button');btn.type='button';btn.textContent=label;btn.onclick=()=>post(command);block.append(btn);
    }
    log.append(block);
  }
  async function load(stamp){
    const data=await fetchJSON(url);
    if(stamp!==epoch)return;
    log.replaceChildren();data.turns.forEach((row,i)=>showTurn(row,i===data.turns.length-1));log.scrollTop=log.scrollHeight;
  }
  async function post(message){
    if(send.disabled||!message.trim())return;
    const stamp=epoch;send.disabled=true;input.readOnly=true;status.textContent='Working…';
    if(retry?.message!==message)retry={message,turn:id()};
    try{
      await fetchJSON(url,{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(retry)});
      if(stamp!==epoch)return;
      await load(stamp);
      if(stamp===epoch){input.value='';retry=null;status.textContent='';}
    }catch(err){if(stamp===epoch)status.textContent=err.message;}
    finally{if(stamp===epoch){send.disabled=input.readOnly=false;input.focus();}}
  }
  trigger.onclick=async()=>{
    closeMenu();const stamp=++epoch;who=target();
    const origin=thread(),next='/doorks-assistant/companions/'+who+'/'+origin;
    if(next!==priorOrigin){input.value='';retry=null;}priorOrigin=url=next;
    contextButton.hidden=who!=='Jesus'||!recent().length;
    title.textContent=who+' · '+(who==='Jesus'?'SDC':'PDS');back.textContent='Back to '+(who==='Jesus'?'Moses':'Jesus');
    log.replaceChildren();status.textContent='';dialog.setAttribute('aria-label','Chat with '+who);dialog.showModal();send.disabled=true;
    try{await load(stamp);if(stamp===epoch){send.disabled=input.readOnly=false;input.focus();}}
    catch(err){if(stamp===epoch)status.textContent=err.message;}
  };
  back.onclick=()=>dialog.close();dialog.onclose=()=>{epoch++;};
  form.onsubmit=e=>{e.preventDefault();post(input.value);};
  new MutationObserver(()=>{if(panel.hidden)dialog.close();refresh();}).observe(panel,{attributes:true,attributeFilter:['hidden']});
  new MutationObserver(()=>{dialog.close();refresh();}).observe(document.body,{attributes:true,attributeFilter:['data-platform']});
};
