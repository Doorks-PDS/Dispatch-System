(() => {
  'use strict';
  const labels = {job_number:'Job number', customer:'Customer', description:'Description', entered_by:'Entered by',
    caller_name:'Called in by', contact:'On-site contact', address:'Address', logged_date:'Date logged'};
  function node(tag, text, className) {
    const el = document.createElement(tag);
    if (text != null) el.textContent = text;
    if (className) el.className = className;
    return el;
  }
  function button(label, action, className='btn') {
    const el = node('button',label,className);
    el.type='button'; el.onclick=action;
    return el;
  }
  function field(title, value) {
    const group=node('div',null,'jl-field');
    group.append(node('dt',title),node('dd',value || '—'));
    return group;
  }
  function monthName(month) {
    return new Intl.DateTimeFormat('en-US',{year:'numeric',month:'long',timeZone:'UTC'}).format(new Date(month+'-15T12:00:00Z'));
  }
  function move(month, delta) {
    const date=new Date(month+'-15T12:00:00Z');
    date.setUTCMonth(date.getUTCMonth()+delta);
    return date.toISOString().slice(0,7);
  }
  function mount(host,{api, back, backLabel, job, directory}) {
    const root=node('section',null,'card jl-page');
    const toolbar=node('div',null,'jl-toolbar'), months=node('div',null,'jl-months');
    const month=node('input'); month.type='month'; month.min='2000-01'; month.max='2099-12';
    month.setAttribute('aria-label','Job Log month');
    const previous=button('‹',()=>changeMonth(move(month.value,-1)));
    const next=button('›',()=>changeMonth(move(month.value,1)));
    previous.setAttribute('aria-label','Previous month');next.setAttribute('aria-label','Next month');
    months.append(previous,month,next);
    const header=node('div',null,'jl-summary'), title=node('h2'), count=node('span'), nextRef=node('strong');
    header.append(title,count,nextRef);
    const search=node('input',null,'input');search.type='search';search.placeholder='Search jobs, customers or callers';
    search.maxLength=250;search.setAttribute('aria-label',search.placeholder);
    const filters=node('div',null,'jl-filters');
    filters.append(search);
    const list=node('div',null,'jl-list'),status=node('p',null,'hint');
    status.setAttribute('role','status');
    const pager=node('div',null,'jl-pager');
    toolbar.append(months,button(backLabel,back));root.append(toolbar,header,filters,status,list,pager);host.replaceChildren(root);
    let offset=0,serial=0,timer;
    const page=75;
    function changeMonth(value) {
      if (!/^20\d{2}-(0[1-9]|1[0-2])$/.test(value)) return;
      month.value=value;offset=0;load();
    }
    month.onchange=()=>changeMonth(month.value);
    search.oninput=()=>{clearTimeout(timer);offset=0;timer=setTimeout(load,160);};
    function details(row) {
      window.PDSOfficePanels('Job '+row.job_number,body=>{
        const info=node('dl',null,'jl-details');
        for(const [k,name] of Object.entries(labels)){
          if(k==='caller_name' && row.caller_name && row.caller_name===row.contact)continue;
          const group=field(name,row[k]);
          const id={customer:row.customer_id,caller_name:row.caller_contact_id,contact:row.contact_id}[k];
          if(id)group.lastElementChild.replaceChildren(button(row[k],()=>directory(k,id,row.customer_id),'jl-link'));
          info.append(group);
        }
        if(row.status)info.append(field('Status',row.status));
        for(const [name,value] of row.extra || [])info.append(field(name,value));
        body.append(info);
        if(row.job_id)body.append(button('Open dispatch ticket',()=>job(row.job_id,load),'btn btn-orange'));
        for(const other of row.other_records || []){
          const label=[other.customer,other.contact,other.description].filter(Boolean).join(' · ') || other.job_number;
          if(other.job_id)body.append(button(label,()=>job(other.job_id,load),'btn'));
          else body.append(node('p',label));
        }
      });
    }
    async function load() {
      const rev=++serial;
      const params=new URLSearchParams({month:month.value,q:search.value,offset:String(offset),limit:String(page)});
      previous.disabled=next.disabled=!month.value;
      list.replaceChildren();pager.replaceChildren();status.textContent='Loading jobs…';
      try {
        const data=await api('/pds-job-log?'+params);
        if(rev!==serial || !root.isConnected)return;
        month.value=data.month; previous.disabled=data.month===month.min; next.disabled=data.month===month.max;
        title.textContent=monthName(data.month);count.textContent=data.total+' '+(data.total===1?'job':'jobs');
        nextRef.textContent='Next #'+data.next_number;
        if(!data.rows.length){status.textContent=search.value?'No matching jobs.':'No jobs logged this month.';return;}
        status.textContent=search.value?data.matched+' matching jobs':'';
        const table=node('table'),head=table.createTHead().insertRow(),body=table.createTBody();
        for(const label of ['Job #','Customer','Contact','Description'])head.append(node('th',label));
        for(const row of data.rows){
          const tr=body.insertRow();tr.onclick=()=>details(row);
          const ref=button(row.job_number,event=>{event.stopPropagation();details(row);},'jl-link');
          tr.insertCell().append(ref);
          for(const k of ['customer','contact','description']){
            const td=tr.insertCell();td.dataset.label=labels[k];td.append(node('span',row[k] || '—'));
          }
        }
        list.replaceChildren(table);
        if(data.matched>page){
          const prev=button('Previous',()=>{offset-=page;load();}), more=button('Next',()=>{offset+=page;load();});
          prev.disabled=offset===0;more.disabled=offset+page>=data.matched;
          pager.append(prev,node('span',(offset+1)+'–'+Math.min(offset+page,data.matched)+' of '+data.matched),more);
        }
      } catch(e){if(rev===serial && root.isConnected){status.textContent=e.message;pager.append(button('Retry',load));}}
    }
    load();return load;
  }
  window.PdsJobLog={mount};
})();
