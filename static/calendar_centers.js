(() => {
  const node=(tag,text,cls)=>{const e=document.createElement(tag);if(text)e.textContent=text;if(cls)e.className=cls;return e;};
  const button=(label,run)=>{const b=node('button',label);b.type='button';b.onclick=run;return b;};
  function atlas(calendar,fetchJSON,active){
    const grid=node('div','','atlas-day-grid'),side=node('aside','','day-inbox'),head=node('header'),list=node('div');
    side.setAttribute('aria-label','Atlas Center');
    const count=node('span'),refresh=button('Refresh',load);
    head.append(node('strong','Atlas Center'),count,refresh);
    side.append(head,list,button('Open Atlas Center',()=>active()&&window.atlasInbox.open()));
    calendar.before(grid);grid.append(calendar,side);
    async function load(){
      if(!active()||!side.isConnected)return;
      refresh.disabled=true;
      try{
        const data=await fetchJSON('/sdc/accounting/inbox');
        if(!active()||!side.isConnected)return;
        const pending=data.items.filter(r=>r.inbox_folder?r.inbox_folder==='Inbox':r.state==='Review'||['Draft','Check delivery'].includes(r.reply_status));
        count.textContent=String(pending.length);
        list.replaceChildren();
        if(!pending.length)list.append(node('p','No messages waiting for review.'));
        for(const r of pending){
          const item=button('',()=>active()&&window.atlasInbox.detail(r.id,load));
          item.append(node('small',[r.kind,r.reply_status==='Draft'?'Draft ready':r.vendor||r.original_sender].filter(Boolean).join(' · ')),node('span',r.subject||'Open message'));
          list.append(item);
        }
      }catch{count.textContent='';list.replaceChildren(node('p','Unable to load messages. Refresh to try again.'));}
      finally{refresh.disabled=false;}
    }
    load();
  }
  function moses(rail,heading,body,title,mount,active){
    const bar=node('div','','day-tabs'),panel=node('div','','day-moses');
    bar.setAttribute('role','group');bar.setAttribute('aria-label','Calendar side panel');
    const work=button('Open work',()=>switchTo(false)),mail=button('Moses Center',()=>switchTo(true));
    function switchTo(on){
      if(on&&!active())return;
      rail.classList.toggle('reading-mail',on);
      panel.hidden=!on;
      work.setAttribute('aria-pressed',String(!on));mail.setAttribute('aria-pressed',String(on));
      if(on&&!panel.childNodes.length){
        panel.textContent='Loading inbox…';
        Promise.resolve(mount(panel)).catch(()=>panel.replaceChildren(button('Retry inbox',()=>{panel.replaceChildren();switchTo(true);})));
      }
    }
    bar.append(work,mail);rail.prepend(bar);rail.append(panel);
    title.classList.add('day-work-caption');switchTo(false);
  }
  window.CalendarCenters={atlas,moses};
})();
