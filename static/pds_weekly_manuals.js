(() => {
  const box=document.getElementById('weekly-manuals'), q=document.getElementById('weekly-query'),
    status=document.getElementById('weekly-status'), more=document.getElementById('weekly-more'),
    list=document.getElementById('weekly-list');
  let serial=0,timer;
  async function load(append=false){
    const id=++serial,offset=append?list.children.length:0;
    if(!append)list.replaceChildren();
    more.hidden=true;status.textContent='Reading the weekly index…';
    try{
      const response=await fetch('/pds/technical-documents/api/weekly-index?'+new URLSearchParams({q:q.value,offset}));
      if(!response.ok)throw Error();
      const data=await response.json();
      if(id!==serial)return;
      for(const item of data.items){
        const li=document.createElement('li'),a=document.createElement('a');a.href=item.url;a.target='_blank';
        a.rel='noopener noreferrer';a.textContent=item.directory+' · '+item.title;li.append(a);list.append(li);
      }
      status.textContent=data.checked_at?data.total+' matches · Last checked '+new Date(data.checked_at*1000).toLocaleDateString()+' · '+data.checked.length+' of '+data.total_sources+' directories returned documents.':'The first weekly scan is pending.';
      more.hidden=list.children.length>=data.total;
    }catch{if(id===serial)status.textContent='The index could not be loaded. Reopen to retry.';}
  }
  box.addEventListener('toggle',()=>{if(box.open)load();});more.onclick=()=>load(true);
  q.oninput=()=>{serial++;clearTimeout(timer);timer=setTimeout(()=>load(),220);};
})();
