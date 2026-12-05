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
    const filters=node('div',null,'jl-filters'),setup=button('Import starting CSV',openSetup);setup.hidden=true;
    filters.append(search,setup);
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
          const group=field(name,row[k]);
          const id={customer:row.customer_id,caller_name:row.caller_contact_id,contact:row.contact_id}[k];
          if(id)group.lastElementChild.replaceChildren(button(row[k],()=>directory(k,id,row.customer_id),'jl-link'));
          info.append(group);
        }
        if(row.status)info.append(field('Status',row.status));
        for(const [name,value] of row.extra || [])info.append(field(name,value));
        body.append(info);
        if(row.job_id)body.append(button('Open dispatch ticket',()=>job(row.job_id,load),'btn btn-orange'));
      });
    }
    async function load() {
      const rev=++serial;
      const params=new URLSearchParams({month:month.value,q:search.value,offset:String(offset),limit:String(page)});
      previous.disabled=next.disabled=!month.value;setup.hidden=true;
      list.replaceChildren();pager.replaceChildren();status.textContent='Loading jobs…';
      try {
        const data=await api('/pds-job-log?'+params);
        if(rev!==serial || !root.isConnected)return;
        month.value=data.month; previous.disabled=data.month===month.min; next.disabled=data.month===month.max;
        title.textContent=monthName(data.month);count.textContent=data.total+' '+(data.total===1?'job':'jobs');
        nextRef.textContent='Next #'+data.next_number;
        setup.hidden=!!data.setup;
        if(!data.rows.length){status.textContent=search.value?'No matching jobs.':'No jobs logged this month.';return;}
        status.textContent=search.value?data.matched+' matching jobs':'';
        const table=node('table'),head=table.createTHead().insertRow(),body=table.createTBody();
        for(const label of ['Job #','Customer','Description','Called in by','Entered by'])head.append(node('th',label));
        for(const row of data.rows){
          const tr=body.insertRow();tr.onclick=()=>details(row);
          const ref=button(row.job_number,event=>{event.stopPropagation();details(row);},'jl-link');
          tr.insertCell().append(ref);
          for(const k of ['customer','description','caller_name','entered_by']){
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
    function openSetup() {
      const period=month.value;
      window.PDSOfficePanels('Import starting CSV',body=>{
        const box=node('section',null,'jl-import'),file=node('input'),result=node('div'),mapping=node('div',null,'jl-mapping');
        file.type='file';file.accept='.csv,text/csv';file.setAttribute('aria-label','Starting job log CSV');
        const announce=node('p',null,'hint');announce.setAttribute('role','status');
        const finish=button('Complete one-time import',()=>send(true),'btn btn-orange');
        finish.hidden=true;box.append(node('h3',monthName(period)),
          node('p','Choose your Excel CSV. Imported rows stay in the log, and new dispatches continue the numbering.'),file,mapping,announce,result,finish);
        body.append(box);
        let columns={}, sequence=0;
        async function send(commit=false) {
          const id=++sequence;
          finish.hidden=true;result.replaceChildren();
          if(!file.files[0]){mapping.replaceChildren();announce.textContent='Choose a CSV.';return;}
          if(file.files[0].size>5*1024*1024){mapping.replaceChildren();announce.textContent='Choose a CSV under 5 MB.';return;}
          const fd=new FormData();fd.set('upload',file.files[0]);fd.set('month',period);
          fd.set('columns',JSON.stringify(columns));fd.set('commit',String(commit));
          if(commit){file.disabled=true;for(const select of mapping.querySelectorAll('select'))select.disabled=true;}
          announce.textContent=commit?'Saving the Job Log…':'Reading preview…';
          try {
            const data=await api('/pds-job-log/setup',{method:'POST',body:fd});
            if(id!==sequence || !box.isConnected){if(commit && root.isConnected)load();return;}
            if(data.setup){
              box.replaceChildren(node('h3','Import complete'),node('p',data.setup.added+(data.setup.added===1?' job added to ':' jobs added to ')+monthName(data.setup.month)+'.'));
              load();return;
            }
            mapping.replaceChildren();
            for(const [key,label] of Object.entries(labels)){
              const line=node('label',label),select=node('select',null,'input');select.append(new Option(key==='job_number'?'Choose column':'Skip',''));
              data.headers.forEach((header,i)=>select.append(new Option(header || 'Column '+(i+1),String(i))));
              select.value=String(data.mapping[key]??'');
              select.onchange=()=>{columns[key]=select.value===''?null:Number(select.value);send();};line.append(select);mapping.append(line);
            }
            if(data.errors.length){announce.textContent=data.errors.join(' ');return;}
            if(data.mapping.job_number===undefined){announce.textContent='Choose the column containing your job numbers.';return;}
            announce.textContent=data.add+(data.add===1?' job to import · ':' jobs to import · ')+data.duplicates+(data.duplicates===1?' duplicate skipped.':' duplicates skipped.');
            for(const row of data.sample)result.append(node('p',[row.job_number,row.customer,row.description].filter(Boolean).join(' · ')));
            finish.hidden=!data.add && !data.duplicates;
          } catch(e){if(id===sequence)announce.textContent=e.message;}
          finally{if(id===sequence){file.disabled=false;for(const select of mapping.querySelectorAll('select'))select.disabled=false;}}
        }
        file.onchange=()=>{columns={};send();};
      });
    }
    load();return load;
  }
  window.PdsJobLog={mount};
})();
